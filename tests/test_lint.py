import re
from dataclasses import replace
from pathlib import Path

import pytest

from spec_harness.config import HarnessConfig, VocabOverride, default_config
from spec_harness.lint import (
    build_rules,
    compile_vocab,
    format_violations,
    lint_spec_markdown,
    mask_markdown,
    merge_vocab,
)
from spec_harness.locales import normalize_language


def make_config(repo_root: Path, **overrides: object) -> HarnessConfig:
    return replace(default_config(repo_root), **overrides)


def override(
    lang: str,
    config: HarnessConfig,
    *,
    add: dict[str, list[str]] | None = None,
    remove: dict[str, list[str]] | None = None,
) -> HarnessConfig:
    vocab = VocabOverride(
        add=frozendict({category: tuple(items) for category, items in (add or {}).items()}),
        remove=frozendict({category: tuple(items) for category, items in (remove or {}).items()}),
    )
    return replace(config, lint_vocab_overrides=frozendict({lang: vocab}))


def codes(markdown: str, lang: str, config: HarnessConfig) -> list[str]:
    return [violation.code for violation in lint_spec_markdown(markdown, config=config, lang=lang)]


@pytest.fixture
def config(tmp_path: Path) -> HarnessConfig:
    return make_config(tmp_path)


# --- Japanese vocabulary categories -------------------------------------------


def test_ja_forbidden_heading(config: HarnessConfig) -> None:
    assert codes("## 変更履歴\n- 2024/01/31 追加", "ja", config)[0] == "FORBIDDEN_HEADING"
    assert "FORBIDDEN_HEADING" in codes("# ロードマップ", "ja", config)
    assert "FORBIDDEN_HEADING" not in codes("変更履歴という見出しは本文に書かない", "ja", config)


def test_ja_past_diff_phrase(config: HarnessConfig) -> None:
    assert codes("以前はセッション認証だった。", "ja", config) == ["PAST_DIFF_PHRASE"]
    assert codes("旧仕様のAPIを使う。", "ja", config) == ["PAST_DIFF_PHRASE"]


def test_ja_future_temporary_phrase(config: HarnessConfig) -> None:
    assert codes("現時点では未対応である。", "ja", config) == ["FUTURE_TEMPORARY_PHRASE"]
    assert codes("一旦このままにする。", "ja", config) == ["FUTURE_TEMPORARY_PHRASE"]


def test_ja_longest_match_wins(config: HarnessConfig) -> None:
    violations = lint_spec_markdown("暫定的に無効化する。", config=config, lang="ja")
    assert [violation.code for violation in violations] == ["FUTURE_TEMPORARY_PHRASE"]
    assert violations[0].matched == "暫定的"


def test_ja_decision_ghost_phrase(config: HarnessConfig) -> None:
    assert codes("決定によりJWTを使用する。", "ja", config) == ["DECISION_GHOST_PHRASE"]
    assert codes("案Aは却下された。", "ja", config) == ["DECISION_GHOST_PHRASE"]


def test_ja_adr_reference_phrase(config: HarnessConfig) -> None:
    assert codes("詳細は意思決定記録を参照。", "ja", config) == ["ADR_REFERENCE_PHRASE"]


def test_ja_past_meta_verb_only_at_sentence_end(config: HarnessConfig) -> None:
    assert codes("認証方式にはJWTを採用した。", "ja", config) == ["PAST_META_VERB"]
    assert codes("ログ形式をJSONに変更した", "ja", config) == ["PAST_META_VERB"]
    assert codes("変更した日時を記録する。", "ja", config) == []
    assert codes("暗号化されたデータを保存する。", "ja", config) == []
    assert codes("追加されたカラムを返す。", "ja", config) == []


# --- English vocabulary categories ---------------------------------------------


def test_en_forbidden_heading_is_case_insensitive(config: HarnessConfig) -> None:
    assert codes("## Change Log", "en", config)[0] == "FORBIDDEN_HEADING"
    assert codes("### rejected ALTERNATIVES", "en", config) == ["FORBIDDEN_HEADING"]
    assert codes("## Changelog Management", "en", config) == ["FORBIDDEN_HEADING"]


def test_en_past_diff_phrase(config: HarnessConfig) -> None:
    assert codes("The API previously used cookies.", "en", config) == ["PAST_DIFF_PHRASE"]
    assert codes("This was   Migrated    From the old service.", "en", config) == [
        "PAST_DIFF_PHRASE"
    ]


def test_en_future_temporary_phrase(config: HarnessConfig) -> None:
    assert codes("This is disabled for now.", "en", config) == ["FUTURE_TEMPORARY_PHRASE"]
    assert codes("Refresh will be supported.", "en", config) == ["FUTURE_TEMPORARY_PHRASE"]
    assert codes("Only in MVP.", "en", config) == ["FUTURE_TEMPORARY_PHRASE"]


def test_en_decision_ghost_phrase(config: HarnessConfig) -> None:
    assert codes("We decided to use JWT.", "en", config) == ["DECISION_GHOST_PHRASE"]


def test_en_adr_reference_phrase(config: HarnessConfig) -> None:
    assert codes("See the architecture decision record.", "en", config) == ["ADR_REFERENCE_PHRASE"]


def test_en_word_boundaries(config: HarnessConfig) -> None:
    assert codes("The actor formerly known as X", "en", config) == ["PAST_DIFF_PHRASE"]
    assert codes("Unformerly spelled words", "en", config) == []


# --- Format rules --------------------------------------------------------------


def test_adr_heading_and_reference_formats(config: HarnessConfig) -> None:
    found = codes("## ADR-0003 Lock order", "en", config)
    assert "FORBIDDEN_ADR_HEADING" in found
    assert "NO_ADR_REFERENCE_FORMAT" in found
    assert codes("see ADR_12 and adr 7", "en", config) == ["NO_ADR_REFERENCE_FORMAT"] * 2
    assert codes("See docs/adr/0001-lock.md for details.", "en", config) == [
        "NO_ADR_REFERENCE_FORMAT"
    ]
    assert codes("The AdrRepository class maps rows.", "en", config) == []


def test_iso_dates_and_future_phases(config: HarnessConfig) -> None:
    assert codes("Released 2024-01-31 and 2024/1/5.", "en", config) == ["NO_ISO_DATE"] * 2
    assert codes("On 2024/01/31にリリースした。", "ja", config) == ["NO_ISO_DATE"]
    assert codes("Phase 2 adds refresh.", "en", config) == ["NO_FUTURE_PHASE"]
    assert codes("Phase 2で対応する。", "ja", config) == ["NO_FUTURE_PHASE"]
    assert codes("Phase 1 is the current phase.", "en", config) == []


def test_japanese_extra_formats(config: HarnessConfig) -> None:
    assert codes("2024年1月の件", "ja", config) == ["NO_JP_DATE"]
    assert codes("12/5の決定でJSONに統一する。", "ja", config) == ["NO_MEETING_DATE"]
    assert codes("3/4の会議で話す。", "ja", config) == ["NO_MEETING_DATE"]
    assert codes("フェーズ2で対応予定。", "ja", config) == [
        "FUTURE_TEMPORARY_PHRASE",
        "NO_JP_FUTURE_PHASE",
    ]


# --- Exclusions ----------------------------------------------------------------


def test_frontmatter_code_inline_code_and_urls_are_excluded(config: HarnessConfig) -> None:
    markdown = """---
adr_id: ADR-0001
date: 2024/01/31
---

# Spec

```text
Previously used sessions. for now. ADR-009
```

~~~
Phase 2 roadmap
~~~

The service returns 401 (see `ADR-0004` and https://example.com/docs/adr/0001-x.md).
"""
    assert codes(markdown, "ja", config) == []
    assert codes(markdown, "en", config) == []


def test_line_numbers_point_at_the_original_document(config: HarnessConfig) -> None:
    markdown = "# Title\n\n```text\nfor now\n```\n\nThe API previously used cookies.\n"
    violations = lint_spec_markdown(markdown, config=config, lang="en")
    assert [violation.line for violation in violations] == [7]
    assert violations[0].line_text == "The API previously used cookies."
    assert mask_markdown(markdown) == [
        "# Title",
        "",
        "",
        "",
        "",
        "",
        "The API previously used cookies.",
        "",
    ]


def test_unclosed_frontmatter_is_not_masked(config: HarnessConfig) -> None:
    # A `---` block that never closes is not frontmatter; its lines stay linted.
    assert codes("---\ntitle: for now\n", "en", config) == ["FUTURE_TEMPORARY_PHRASE"]


# --- Legitimate business prose is not flagged ----------------------------------


@pytest.mark.parametrize(
    "line",
    [
        "ユーザーがパスワードを変更する。",
        "暗号化されたデータを保存する。",
        "期限切れ時は401を返す。",
        "CSV出力は対象外とする。",
        "並列実行は禁止とする。",
        "トークンを検証し、失敗時は403を返す。",
    ],
)
def test_japanese_false_positives(line: str, config: HarnessConfig) -> None:
    assert codes(line, "ja", config) == []


@pytest.mark.parametrize(
    "line",
    [
        "On token expiration, returns 401.",
        "CSV export is out of scope.",
        "The service uses JWT and returns `401 Unauthorized`.",
        "Passwords MUST NOT be stored in plaintext.",
        "Legacy import is not supported.",
        "Lock order MUST be Table A then Table B. Concurrent execution is prohibited.",
    ],
)
def test_english_false_positives(line: str, config: HarnessConfig) -> None:
    assert codes(line, "en", config) == []


# --- Project overrides ---------------------------------------------------------


def test_add_extends_a_category_and_escapes_regex_metacharacters(config: HarnessConfig) -> None:
    tuned = override("en", config, add={"future_temporary_phrases": ["v1.2 (beta)"]})
    assert codes("Running v1.2 (beta) build.", "en", tuned) == ["FUTURE_TEMPORARY_PHRASE"]
    assert codes("Running v1x2 beta build.", "en", tuned) == []
    ja_tuned = override("ja", config, add={"forbidden_headings": ["経緯"]})
    assert codes("## 経緯", "ja", ja_tuned) == ["FORBIDDEN_HEADING"]


def test_remove_drops_exact_phrases_and_can_disable_a_rule(config: HarnessConfig) -> None:
    tuned = override("en", config, remove={"future_temporary_phrases": ["for now"]})
    assert codes("Disabled for now.", "en", tuned) == []
    assert codes("Disabled temporarily.", "en", tuned) == ["FUTURE_TEMPORARY_PHRASE"]
    emptied = override(
        "en", config, remove={"adr_reference_phrases": ["architecture decision record"]}
    )
    assert codes("See the architecture decision record.", "en", emptied) == []
    assert not any(rule.code == "ADR_REFERENCE_PHRASE" for rule in build_rules(emptied, "en"))
    assert any(rule.code == "ADR_REFERENCE_PHRASE" for rule in build_rules(config, "en"))


def test_merge_vocab_deduplicates_and_preserves_order() -> None:
    base = {"future_temporary_phrases": ("for now", "temporarily")}
    vocab_override = VocabOverride(
        add=frozendict({"future_temporary_phrases": ("temporarily", "once")}),
        remove=frozendict({"past_diff_phrases": ("previously",)}),
    )
    merged = merge_vocab(base, vocab_override)
    assert merged == frozendict({"future_temporary_phrases": ("for now", "temporarily", "once")})
    assert merge_vocab(base, None) == frozendict(base)


def test_compile_vocab_escapes_and_sorts_longest_first() -> None:
    body = compile_vocab(["b.x", "a+", "longer-phrase"], "en")
    assert body.startswith("(?:")
    positions = [body.index(re.escape(item)) for item in ("longer-phrase", "b.x", "a+")]
    assert positions == sorted(positions)
    japanese = compile_vocab(["暫定", "暫定的"], "ja")
    assert japanese == "(?:暫定的|暫定)"


# --- Output format -------------------------------------------------------------


def test_format_violations_is_llm_readable(config: HarnessConfig) -> None:
    text = format_violations(lint_spec_markdown("Disabled for now.", config=config, lang="en"))
    assert text.startswith(
        "Line 1: [FUTURE_TEMPORARY_PHRASE] matched 'for now' / Line: Disabled for now. / Fix: "
    )
    assert "Remove the provisional" in text


def test_unknown_language_tags_fall_back_to_english(config: HarnessConfig) -> None:
    assert normalize_language("fr") == "en"
    assert codes("Disabled for now.", "fr", config) == ["FUTURE_TEMPORARY_PHRASE"]


def test_taller_fence_is_not_closed_by_a_shorter_marker(config: HarnessConfig) -> None:
    markdown = "# T\n\n````md\n```\nfor now\n```\n````\n\nProse here.\n"
    assert codes(markdown, "en", config) == []
    assert mask_markdown(markdown)[:8] == ["# T", "", "", "", "", "", "", ""]


def test_frontmatter_may_end_with_dots_like_the_adr_editor(config: HarnessConfig) -> None:
    assert codes("---\ntitle: for now\n...\n\nfor now\n", "en", config) == [
        "FUTURE_TEMPORARY_PHRASE"
    ]
