import asyncio
import json
import os
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass, replace
from pathlib import Path
from typing import Any, Literal, cast

import pytest
from pydantic import BaseModel

from spec_harness import cli
from spec_harness.config import CONFIG_FILENAME, default_config, load_config
from spec_harness.debug import DebugRecorder
from spec_harness.locales import EN_PROFILE, JA_PROFILE
from spec_harness.runners.base import RunnerError, RunnerResult, RunnerUsage
from spec_harness.runners.claude_cli import ClaudeCliRunner
from spec_harness.runners.registry import create_runner
from spec_harness.schemas import ReviewResult, ScoutReport, SpecBundle
from spec_harness.scout import SCOUT_MAX_TURNS
from spec_harness.writer import ensure_target, resolve_language

TARGET = "docs/specs/auth.md"
INSTRUCTION = "認証設計書を更新する"
MARKER = "REASON-MARKER-EDIT-LOG"

OLD_SPEC = (
    "# 認証\n\n## 変更履歴\n- 2024/01/31 JWTを採用した。\n\n"
    "## 仕様\n- 期限切れ時は401を返す。\n- タイムアウトは30秒とする。\n"
)
CLEAN_SPEC_JA = (
    "# 認証\n\n## 仕様\n- 期限切れ時は401を返す。\n"
    "- タイムアウトは30秒とする。\n- CSV出力は対象外とする。\n"
)
SPEC_MISSING_TIMEOUT = "# 認証\n\n## 仕様\n- 期限切れ時は401を返す。\n- CSV出力は対象外とする。\n"
DIRTY_SPEC_JA = (
    "# 認証\n\n## 変更履歴\n- 2024/01/31 JWTを採用した。\n\n## 仕様\n- 期限切れ時は401を返す。\n"
)
CLEAN_SPEC_EN = (
    "# Authentication\n\n## Behaviour\n- On token expiration, returns `401 Unauthorized`.\n"
    "- CSV export is out of scope.\n"
)


@dataclass(frozen=True)
class Turn:
    """One FakeRunner call."""

    response_model: type[BaseModel]
    system_prompt: str
    user_prompt: str
    model: str
    read_only_tools: bool
    cwd: Path | None
    max_turns: int


type Handler = Callable[[Turn], dict[str, Any]]


class FakeRunner:
    """Scripted stand-in for the Claude CLI runner (AgentRunner Protocol)."""

    def __init__(self, handler: Handler) -> None:
        self.handler = handler
        self.turns: list[Turn] = []

    async def run_structured[T: BaseModel](
        self,
        *,
        response_model: type[T],
        system_prompt: str,
        user_prompt: str,
        model: str,
        read_only_tools: bool = False,
        cwd: Path | None = None,
        max_turns: int = 5,
    ) -> RunnerResult[T]:
        turn = Turn(
            response_model, system_prompt, user_prompt, model, read_only_tools, cwd, max_turns
        )
        self.turns.append(turn)
        payload = self.handler(turn)
        return RunnerResult(
            output=response_model.model_validate(payload),
            usage=RunnerUsage(input_tokens=100, output_tokens=50, cost_usd=0.01),
            raw_stdout=json.dumps({"structured_output": payload}, ensure_ascii=False),
            raw_stderr="",
        )

    def calls(self, model: type[BaseModel]) -> list[Turn]:
        return [turn for turn in self.turns if turn.response_model is model]


def scout_payload(
    *,
    language: str = "ja",
    existing: str = "",
    adrs: Sequence[dict[str, Any]] = (),
) -> dict[str, Any]:
    return {
        "target_spec_path": TARGET,
        "document_language": language,
        "existing_spec_content": existing,
        "existing_related_adrs": list(adrs),
        "code_facts": ["src/auth/token.py: refresh() rotates the token"],
        "inspected_files": ["src/auth/token.py"],
    }


def adr(title: str, slug: str, **extra: Any) -> dict[str, Any]:
    return {
        "title": title,
        "slug": slug,
        "context": "Context",
        "decision": "Decision",
        "consequences": "Consequences",
        "rejected_alternatives": [],
        "related_specs": [],
        **extra,
    }


def edit(action: str, before: str, after: str, reason: str = MARKER) -> dict[str, Any]:
    return {"action": action, "before_excerpt": before, "after_target": after, "reason": reason}


def bundle_payload(
    spec: str,
    adrs: Sequence[dict[str, Any]] = (),
    edit_log: Sequence[dict[str, Any]] = (),
    noise: Sequence[str] = (),
) -> dict[str, Any]:
    return {
        "target_spec_path": TARGET,
        "spec_markdown": spec,
        "adrs": list(adrs),
        "edit_log": list(edit_log),
        "discarded_noise": list(noise),
    }


def finding(
    category: str, quote: str, fix: str, severity: str = "Blocking", reason: str = "reason"
) -> dict[str, Any]:
    return {
        "category": category,
        "severity": severity,
        "quote": quote,
        "reason": reason,
        "suggested_fix": fix,
    }


def review_payload(
    verdict: str = "PASS", findings: Sequence[dict[str, Any]] = ()
) -> dict[str, Any]:
    return {"verdict": verdict, "findings": list(findings), "summary": "summary"}


def scripted(
    scout: dict[str, Any], bundles: Sequence[dict[str, Any]], reviews: Sequence[dict[str, Any]]
) -> Handler:
    """Handler that plays the Scout once, then the Writer and Reviewer scripts in order."""
    bundles_iter = iter(bundles)
    reviews_iter = iter(reviews)

    def handler(turn: Turn) -> dict[str, Any]:
        if turn.response_model is ScoutReport:
            return scout
        if turn.response_model is SpecBundle:
            return next(bundles_iter)
        if turn.response_model is ReviewResult:
            return next(reviews_iter)
        raise AssertionError(f"unexpected model {turn.response_model}")

    return handler


@pytest.fixture
def repo(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    monkeypatch.setenv("HOME", str(tmp_path / "home"))
    root = (tmp_path / "repo").resolve()
    (root / "docs" / "specs").mkdir(parents=True)
    (root / "docs" / "adr").mkdir(parents=True)
    return root


def run(
    repo: Path,
    runner: FakeRunner,
    capsys: pytest.CaptureFixture[str],
    *extra: str,
    instruction: str = INSTRUCTION,
) -> tuple[int, dict[str, Any], str]:
    rc = cli.main(
        [
            "run",
            "--spec",
            TARGET,
            "--instruction",
            instruction,
            "--repo-root",
            str(repo),
            *extra,
        ],
        runner_factory=lambda config: runner,
    )
    captured = capsys.readouterr()
    if rc == 0:
        return rc, json.loads(captured.out), captured.err
    return rc, parse_json_after_logs(captured.err), captured.err


def parse_json_after_logs(text: str) -> dict[str, Any]:
    """Failure details are printed as JSON after the ``spec-harness: ...`` progress lines."""
    lines = text.splitlines()
    start = next(index for index, line in enumerate(lines) if line.startswith("{"))
    return json.loads("\n".join(lines[start:]))


# (1) One-shot PASS, with the Japanese profile and vocabulary ---------------------


def test_pass_writes_japanese_spec_and_adr(repo: Path, capsys: pytest.CaptureFixture[str]) -> None:
    (repo / TARGET).write_text(OLD_SPEC, encoding="utf-8")
    runner = FakeRunner(
        scripted(
            scout_payload(language="ja", existing=OLD_SPEC),
            [
                bundle_payload(
                    CLEAN_SPEC_JA,
                    adrs=[adr("Use JWT", "use-jwt")],
                    edit_log=[
                        edit("dropped_noise", "2024/01/31 JWTを採用した。", "discarded"),
                        edit("moved_to_adr", "並列不可のためJWTを使う", "use-jwt"),
                    ],
                    noise=["2024/01/31"],
                )
            ],
            [review_payload()],
        )
    )
    rc, result, _ = run(repo, runner, capsys)
    assert rc == 0
    assert result["status"] == "PASS"
    assert result["language"] == "ja"
    assert result["review_rounds"] == 1
    assert result["lint_attempts"] == 1
    assert result["written"] == [str(repo / TARGET), str(repo / "docs" / "adr" / "0001-use-jwt.md")]
    assert [entry["after_target"] for entry in result["edit_log"]] == ["discarded", "use-jwt"]
    assert result["edit_log_count"] == 2
    assert result["discarded_noise"] == ["2024/01/31"]
    assert result["usage"]["input_tokens"] == 300
    assert "debug_dir" not in result

    spec = (repo / TARGET).read_text(encoding="utf-8")
    assert spec == CLEAN_SPEC_JA  # Clean Rewrite, trailing newline added
    assert MARKER not in spec and "edit_log" not in spec and "変更履歴" not in spec
    adr_text = (repo / "docs" / "adr" / "0001-use-jwt.md").read_text(encoding="utf-8")
    assert 'related_specs:\n  - "docs/specs/auth.md"\n' in adr_text
    assert "# ADR-0001: Use JWT" in adr_text
    assert MARKER not in adr_text

    (scout,) = runner.calls(ScoutReport)
    assert scout.read_only_tools is True
    assert scout.max_turns == SCOUT_MAX_TURNS == 14
    assert scout.cwd == repo
    assert scout.model == "haiku"
    assert INSTRUCTION in scout.user_prompt
    (writer,) = runner.calls(SpecBundle)
    assert writer.model == "sonnet"
    assert writer.read_only_tools is False
    assert writer.max_turns == 5
    assert "Write `spec_markdown` and `adrs` strictly in Japanese (`ja`)." in writer.system_prompt
    assert JA_PROFILE.writer_addendum in writer.system_prompt
    assert "edit_log" in writer.system_prompt
    assert OLD_SPEC in writer.user_prompt and INSTRUCTION in writer.user_prompt
    (reviewer,) = runner.calls(ReviewResult)
    assert reviewer.model == "sonnet"
    assert JA_PROFILE.reviewer_addendum in reviewer.system_prompt
    assert "SPEC_LOSS" in reviewer.system_prompt
    assert "# Existing spec content" in reviewer.user_prompt
    assert OLD_SPEC in reviewer.user_prompt and INSTRUCTION in reviewer.user_prompt
    assert "# Edit log" in reviewer.user_prompt and MARKER in reviewer.user_prompt


def test_english_profile_and_rules_switch_with_scout_language(
    repo: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    runner = FakeRunner(
        scripted(scout_payload(language="en"), [bundle_payload(CLEAN_SPEC_EN)], [review_payload()])
    )
    rc, result, _ = run(repo, runner, capsys)
    assert rc == 0
    assert result["language"] == "en"
    (writer,) = runner.calls(SpecBundle)
    (reviewer,) = runner.calls(ReviewResult)
    assert "Write `spec_markdown` and `adrs` strictly in English (`en`)." in writer.system_prompt
    assert EN_PROFILE.writer_addendum in writer.system_prompt
    assert JA_PROFILE.writer_addendum not in writer.system_prompt
    assert EN_PROFILE.reviewer_addendum in reviewer.system_prompt
    assert (repo / TARGET).read_text(encoding="utf-8") == CLEAN_SPEC_EN
    assert "# Edit log" not in reviewer.user_prompt  # empty edit log is omitted
    assert "# Existing spec content" not in reviewer.user_prompt

    # The Japanese past-tense rule is not compiled for English documents ...
    ja_only_violation = bundle_payload("# 認証\n\nJWTを採用した。\n")
    switched = FakeRunner(
        scripted(scout_payload(language="en"), [ja_only_violation], [review_payload()])
    )
    assert run(repo, switched, capsys)[1]["lint_attempts"] == 1
    # ... but it fires for Japanese documents and forces a retry.
    retry = FakeRunner(
        scripted(
            scout_payload(language="ja"),
            [ja_only_violation, bundle_payload(CLEAN_SPEC_JA)],
            [review_payload()],
        )
    )
    rc, result, _ = run(repo, retry, capsys)
    assert rc == 0 and result["lint_attempts"] == 2
    assert "[PAST_META_VERB]" in retry.calls(SpecBundle)[1].user_prompt


# (2) Layer 1 lint failure -> self-repair -> PASS ---------------------------------


def test_layer1_lint_failure_triggers_self_repair(
    repo: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    runner = FakeRunner(
        scripted(
            scout_payload(),
            [bundle_payload(DIRTY_SPEC_JA), bundle_payload(CLEAN_SPEC_JA)],
            [review_payload()],
        )
    )
    rc, result, _ = run(repo, runner, capsys)
    assert rc == 0
    assert result["status"] == "PASS"
    assert result["lint_attempts"] == 2
    assert result["usage"]["input_tokens"] == 400
    assert (repo / TARGET).read_text(encoding="utf-8") == CLEAN_SPEC_JA
    first, second = runner.calls(SpecBundle)
    assert "Layer 1 lint violations" not in first.user_prompt
    assert "Layer 1 lint violations" in second.user_prompt
    assert "[FORBIDDEN_HEADING]" in second.user_prompt and "[NO_ISO_DATE]" in second.user_prompt
    assert "Your previous draft" in second.user_prompt and DIRTY_SPEC_JA in second.user_prompt
    assert len(runner.calls(ReviewResult)) == 1  # the reviewer only sees the clean draft


def test_layer1_exhausted_leaves_files_untouched(
    repo: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    runner = FakeRunner(scripted(scout_payload(), [bundle_payload(DIRTY_SPEC_JA)] * 2, []))
    rc, result, err = run(repo, runner, capsys, "--max-lint-retries", "1")
    assert rc == 1
    assert result["status"] == "LAYER1_LINT_EXHAUSTED"
    assert result["attempts"] == 2
    assert result["violations"] and result["violations"][0].startswith(
        "Line 3: [FORBIDDEN_HEADING]"
    )
    assert result["written"] == []
    assert result["language"] == "ja"
    assert err.strip()  # details go to stderr
    assert len(runner.calls(SpecBundle)) == 2
    assert runner.calls(ReviewResult) == []
    assert not (repo / TARGET).exists()
    assert list((repo / "docs" / "adr").iterdir()) == []


# (3) Layer 2 FAIL (SPEC_LOSS) -> sent back -> PASS ------------------------------


def test_layer2_spec_loss_is_sent_back_to_writer(
    repo: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    (repo / TARGET).write_text(OLD_SPEC, encoding="utf-8")
    runner = FakeRunner(
        scripted(
            scout_payload(language="ja", existing=OLD_SPEC),
            [
                bundle_payload(
                    SPEC_MISSING_TIMEOUT,
                    edit_log=[
                        edit(
                            "dropped_noise",
                            "タイムアウトは30秒とする。",
                            "discarded",
                            "looked like noise",
                        )
                    ],
                ),
                bundle_payload(
                    CLEAN_SPEC_JA,
                    edit_log=[edit("dropped_noise", "2024/01/31 JWTを採用した。", "discarded")],
                ),
            ],
            [
                review_payload(
                    "FAIL",
                    [
                        finding(
                            "SPEC_LOSS",
                            "タイムアウトは30秒とする。",
                            "Restore the line: タイムアウトは30秒とする。",
                            reason="threshold dropped as noise",
                        )
                    ],
                ),
                review_payload(),
            ],
        )
    )
    rc, result, _ = run(repo, runner, capsys)
    assert rc == 0
    assert result["status"] == "PASS"
    assert result["review_rounds"] == 2
    assert result["usage"]["input_tokens"] == 500
    assert (repo / TARGET).read_text(encoding="utf-8") == CLEAN_SPEC_JA
    assert result["edit_log"][0]["before_excerpt"] == "2024/01/31 JWTを採用した。"

    first_review, second_review = runner.calls(ReviewResult)
    assert "# Existing spec content" in first_review.user_prompt
    assert OLD_SPEC in first_review.user_prompt
    assert INSTRUCTION in first_review.user_prompt
    assert "dropped_noise | before: タイムアウトは30秒とする。" in first_review.user_prompt
    assert SPEC_MISSING_TIMEOUT in first_review.user_prompt
    assert "SPEC_LOSS" in first_review.system_prompt
    assert second_review.user_prompt != first_review.user_prompt

    first_writer, second_writer = runner.calls(SpecBundle)
    assert "Reviewer feedback" not in first_writer.user_prompt
    assert "# Reviewer feedback (round 1)" in second_writer.user_prompt
    assert "[SPEC_LOSS / Blocking]" in second_writer.user_prompt
    assert "Restore the line" in second_writer.user_prompt
    assert (
        "# Your previous draft\n<<<PREVIOUS\n" + SPEC_MISSING_TIMEOUT in second_writer.user_prompt
    )


def test_spec_loss_warning_alone_does_not_fail(
    repo: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    (repo / TARGET).write_text(OLD_SPEC, encoding="utf-8")
    runner = FakeRunner(
        scripted(
            scout_payload(existing=OLD_SPEC),
            [bundle_payload(CLEAN_SPEC_JA)],
            [review_payload("FAIL", [finding("SPEC_LOSS", "quote", "fix", severity="Warning")])],
        )
    )
    rc, result, _ = run(repo, runner, capsys)
    assert rc == 0  # verdict is derived from Blocking findings only
    assert result["review_rounds"] == 1


# (4) Layer 2 retries exhausted -> files unchanged, exit 1 -----------------------


def test_layer2_exhausted_keeps_existing_file_unchanged(
    repo: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    (repo / TARGET).write_text(OLD_SPEC, encoding="utf-8")
    runner = FakeRunner(
        scripted(
            scout_payload(existing=OLD_SPEC),
            [bundle_payload(CLEAN_SPEC_JA, adrs=[adr("Use JWT", "use-jwt")])] * 2,
            [review_payload("FAIL", [finding("SPEC_LOSS", "q", "f")])] * 2,
        )
    )
    rc, result, err = run(repo, runner, capsys, "--max-review-retries", "1")
    assert rc == 1
    assert result["status"] == "LAYER2_REVIEW_EXHAUSTED"
    assert result["review_rounds"] == 2
    assert result["findings"][0]["category"] == "SPEC_LOSS"
    assert result["written"] == []
    assert "LAYER2_REVIEW_EXHAUSTED" in err
    assert (repo / TARGET).read_text(encoding="utf-8") == OLD_SPEC
    assert list((repo / "docs" / "adr").iterdir()) == []
    assert len(runner.calls(SpecBundle)) == 2 and len(runner.calls(ReviewResult)) == 2
    assert "Reviewer feedback (round 1)" in runner.calls(SpecBundle)[1].user_prompt


# (5) --debug-dir trace ---------------------------------------------------------


def test_debug_dir_records_the_full_trace(
    repo: Path, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    (repo / TARGET).write_text(OLD_SPEC, encoding="utf-8")
    debug_dir = tmp_path / "debug"
    runner = FakeRunner(
        scripted(
            scout_payload(language="ja", existing=OLD_SPEC),
            [
                bundle_payload(DIRTY_SPEC_JA),
                bundle_payload(
                    CLEAN_SPEC_JA,
                    adrs=[adr("Use JWT", "use-jwt")],
                    edit_log=[
                        edit("strengthened_invariant", "並列は避けるべき", "並列実行は禁止とする")
                    ],
                ),
                bundle_payload(
                    CLEAN_SPEC_JA + "\n## 監視\n- ヘルスチェックは必須とする。\n",
                    adrs=[adr("Use JWT", "use-jwt")],
                    edit_log=[edit("dropped_noise", "2024/01/31 JWTを採用した。", "discarded")],
                ),
            ],
            [review_payload("FAIL", [finding("WEAKENED_INVARIANT", "q", "f")]), review_payload()],
        )
    )
    rc, result, _ = run(repo, runner, capsys, "--debug-dir", str(debug_dir))
    assert rc == 0 and result["review_rounds"] == 2
    assert result["debug_dir"] == str(debug_dir)

    inputs = json.loads((debug_dir / "input.json").read_text(encoding="utf-8"))
    assert inputs["spec_path"] == TARGET
    assert inputs["instruction"] == INSTRUCTION
    assert inputs["hints"] == []
    assert inputs["config"]["spec_dir"] == "docs/specs"
    assert inputs["config"]["models"]["writer"] == "sonnet"
    scout_report = json.loads((debug_dir / "scout_report.json").read_text(encoding="utf-8"))
    assert scout_report["document_language"] == "ja"
    assert scout_report["existing_spec_content"] == OLD_SPEC

    raw = sorted(path.name for path in (debug_dir / "raw").iterdir())
    assert raw == [
        "01_scout_stdout.txt",
        "02_writer_r1_l1_stdout.txt",
        "03_writer_r1_l2_stdout.txt",
        "04_reviewer_r1_stdout.txt",
        "05_writer_r2_l1_stdout.txt",
        "06_reviewer_r2_stdout.txt",
    ]  # no stderr files: FakeRunner stderr is empty
    assert (
        json.loads((debug_dir / "raw" / "01_scout_stdout.txt").read_text(encoding="utf-8"))[
            "structured_output"
        ]["document_language"]
        == "ja"
    )

    attempts = sorted(path.name for path in (debug_dir / "attempts").iterdir())
    assert attempts == [
        "r1_l1_bundle.json",
        "r1_l1_diff.patch",
        "r1_l1_lint.txt",
        "r1_l1_spec.md",
        "r1_l2_bundle.json",
        "r1_l2_diff.patch",
        "r1_l2_spec.md",
        "r1_review.json",
        "r2_l1_bundle.json",
        "r2_l1_diff.patch",
        "r2_l1_spec.md",
        "r2_review.json",
    ]
    assert (debug_dir / "attempts" / "r1_l1_spec.md").read_text(encoding="utf-8") == DIRTY_SPEC_JA
    assert "[FORBIDDEN_HEADING]" in (debug_dir / "attempts" / "r1_l1_lint.txt").read_text(
        encoding="utf-8"
    )
    first_diff = (debug_dir / "attempts" / "r1_l1_diff.patch").read_text(encoding="utf-8")
    assert first_diff.startswith("--- existing:docs/specs/auth.md\n+++ attempt:r1_l1\n")
    assert "- タイムアウトは30秒とする。\n" in first_diff  # removed relative to the existing spec
    second_diff = (debug_dir / "attempts" / "r1_l2_diff.patch").read_text(encoding="utf-8")
    assert second_diff.startswith("--- attempt:r1_l1\n+++ attempt:r1_l2\n")
    round2_diff = (debug_dir / "attempts" / "r2_l1_diff.patch").read_text(encoding="utf-8")
    assert round2_diff.startswith("--- attempt:r1_l2\n+++ attempt:r2_l1\n")
    assert "+## 監視" in round2_diff
    review = json.loads((debug_dir / "attempts" / "r1_review.json").read_text(encoding="utf-8"))
    assert review["verdict"] == "FAIL"

    edit_log_md = (debug_dir / "edit_log.md").read_text(encoding="utf-8")
    assert "| Action | Before | After | Reason |" in edit_log_md
    assert (
        "| `dropped_noise` | 2024/01/31 JWTを採用した。 | discarded | " + MARKER + " |"
        in edit_log_md
    )
    summary = json.loads((debug_dir / "summary.json").read_text(encoding="utf-8"))
    assert summary["status"] == "PASS"
    assert summary["language"] == "ja"
    assert summary["edit_log_count"] == 1
    assert summary["written"] == result["written"]
    assert summary["usage"]["input_tokens"] == 600


def test_runner_error_is_recorded_and_exits_1(
    repo: Path, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    debug_dir = tmp_path / "debug"

    def handler(turn: Turn) -> dict[str, Any]:
        raise RunnerError("claude exploded", raw_stdout="RAW-STDOUT", raw_stderr="RAW-STDERR")

    rc, result, _ = run(repo, FakeRunner(handler), capsys, "--debug-dir", str(debug_dir))
    assert rc == 1
    assert result["status"] == "RUNNER_ERROR"
    assert result["error"] == "claude exploded"
    assert result["written"] == []
    assert (debug_dir / "raw" / "01_scout_stdout.txt").read_text(encoding="utf-8") == "RAW-STDOUT"
    assert (debug_dir / "raw" / "01_scout_stderr.txt").read_text(encoding="utf-8") == "RAW-STDERR"
    assert (
        json.loads((debug_dir / "summary.json").read_text(encoding="utf-8"))["status"]
        == "RUNNER_ERROR"
    )
    assert not (repo / TARGET).exists()


def test_no_debug_output_without_debug_dir(
    repo: Path, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    runner = FakeRunner(
        scripted(scout_payload(), [bundle_payload(CLEAN_SPEC_JA)], [review_payload()])
    )
    rc, result, _ = run(repo, runner, capsys)
    assert rc == 0 and "debug_dir" not in result
    leftovers = [
        path
        for path in tmp_path.rglob("*")
        if path.name in {"summary.json", "input.json", "edit_log.md"}
    ]
    assert leftovers == []
    assert not (tmp_path / "raw").exists() and not (tmp_path / "attempts").exists()
    recorder = DebugRecorder(None)
    assert not recorder.enabled
    recorder.record_input(spec_path=TARGET, instruction="x", hints=[], config=default_config(repo))
    recorder.record_raw("scout", stdout="x", stderr="y")
    recorder.record_attempt("r1_l1", spec_markdown="x", diff="", lint_report="")
    recorder.record_summary({"status": "PASS"})
    recorder.record_edit_log([{"action": "dropped_noise"}])
    assert not (tmp_path / "raw").exists() and not (tmp_path / "summary.json").exists()


# Dry run ------------------------------------------------------------------------


def test_dry_run_previews_without_writing(repo: Path, capsys: pytest.CaptureFixture[str]) -> None:
    runner = FakeRunner(
        scripted(
            scout_payload(),
            [
                bundle_payload(
                    CLEAN_SPEC_JA,
                    adrs=[adr("Use JWT", "use-jwt")],
                    edit_log=[edit("rewrote_present_tense", "採用した", "使用する")],
                )
            ],
            [review_payload()],
        )
    )
    rc, result, _ = run(repo, runner, capsys, "--dry-run")
    assert rc == 0
    assert result["status"] == "DRY_RUN"
    assert result["written"] == []
    assert result["planned_writes"] == [
        str(repo / TARGET),
        str(repo / "docs" / "adr" / "0001-use-jwt.md"),
    ]
    assert result["spec_preview"] == CLEAN_SPEC_JA
    assert result["adrs"][0]["slug"] == "use-jwt"
    assert result["edit_log"] == [
        {
            "action": "rewrote_present_tense",
            "before_excerpt": "採用した",
            "after_target": "使用する",
            "reason": MARKER,
        }
    ]
    assert not (repo / TARGET).exists()
    assert list((repo / "docs" / "adr").iterdir()) == []


# Existing ADRs are linked, never rewritten ---------------------------------------


def test_existing_adr_is_linked_not_rewritten(
    repo: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    existing_adr = repo / "docs" / "adr" / "0002-lock-order.md"
    existing_adr.write_text(
        "---\nadr_id: ADR-0002\nstatus: accepted\nrelated_specs:\n  - docs/specs/payments.md\n"
        "---\n\n## Decision\nHand-written.\n",
        encoding="utf-8",
    )
    listed = {
        "adr_id": "ADR-0002",
        "title": "Lock order",
        "path": "docs/adr/0002-lock-order.md",
        "summary": "Lock order",
    }
    runner = FakeRunner(
        scripted(
            scout_payload(adrs=[listed]),
            [
                bundle_payload(
                    CLEAN_SPEC_JA,
                    adrs=[adr("Lock order", "", existing_adr_path="docs/adr/0002-lock-order.md")],
                )
            ],
            [review_payload()],
        )
    )
    rc, result, _ = run(repo, runner, capsys)
    assert rc == 0
    assert result["written"] == [str(repo / TARGET), str(existing_adr)]
    text = existing_adr.read_text(encoding="utf-8")
    assert "Hand-written." in text
    assert 'related_specs:\n  - docs/specs/payments.md\n  - "docs/specs/auth.md"\n---' in text
    assert "## Context" not in text
    assert sorted(path.name for path in (repo / "docs" / "adr").iterdir()) == ["0002-lock-order.md"]
    (writer,) = runner.calls(SpecBundle)
    assert "existing_adr_path" in writer.system_prompt
    assert "docs/adr/0002-lock-order.md" in writer.user_prompt


# Language resolution --------------------------------------------------------------


def test_cli_lang_overrides_scout_detection(repo: Path, capsys: pytest.CaptureFixture[str]) -> None:
    runner = FakeRunner(
        scripted(scout_payload(language="ja"), [bundle_payload(CLEAN_SPEC_EN)], [review_payload()])
    )
    rc, result, _ = run(repo, runner, capsys, "--lang", "en")
    assert rc == 0 and result["language"] == "en"
    assert "strictly in English (`en`)" in runner.calls(SpecBundle)[0].system_prompt


def test_config_language_is_used_when_cli_lang_is_auto(
    repo: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    (repo / CONFIG_FILENAME).write_text('{"language": "ja"}', encoding="utf-8")
    runner = FakeRunner(
        scripted(scout_payload(language="en"), [bundle_payload(CLEAN_SPEC_JA)], [review_payload()])
    )
    rc, result, _ = run(repo, runner, capsys)
    assert rc == 0 and result["language"] == "ja"
    assert result["scout_document_language"] == "en"
    assert load_config(repo).language == "ja"


def test_resolve_language_precedence() -> None:
    config = default_config(Path("/tmp/x"))
    for cli_lang, setting, detected, expected in [
        ("en", "ja", "ja", "en"),  # --lang beats the config file
        (None, "ja", "en", "ja"),  # config file beats the Scout
        ("auto", "auto", "ja", "ja"),  # auto defers to the Scout
        (None, "auto", "en", "en"),
        ("auto", "en", "ja", "en"),
    ]:
        tuned = replace(config, language=setting)
        detected_lang = cast(Literal["ja", "en"], detected)
        report = ScoutReport(target_spec_path=TARGET, document_language=detected_lang)
        assert resolve_language(tuned, report, cli_lang) == expected


# Exit code 2: configuration / CLI / path errors ----------------------------------


def test_existing_bundle_is_pinned_to_the_target(tmp_path: Path) -> None:
    draft = bundle_payload(CLEAN_SPEC_JA, adrs=[adr("Use JWT", "use-jwt")])
    bundle = SpecBundle.model_validate(draft | {"target_spec_path": "docs/specs/other.md"})
    assert bundle.adrs[0].related_specs == ["docs/specs/other.md"]
    pinned = ensure_target(bundle, TARGET)
    assert pinned.target_spec_path == TARGET
    assert pinned.adrs[0].related_specs == ["docs/specs/other.md", TARGET]
    assert ensure_target(pinned, TARGET) is pinned


def test_path_and_instruction_errors_exit_2(
    repo: Path, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    (repo / "docs" / "specs" / "keep.md").write_text("KEEP", encoding="utf-8")
    runner = FakeRunner(
        scripted(scout_payload(), [bundle_payload(CLEAN_SPEC_JA)], [review_payload()])
    )
    debug_dir = tmp_path / "debug"
    cases = [
        (["--spec", "../evil.md", "--instruction", "update"], "without '..'"),
        (["--spec", "docs/adr/0001-x.md", "--instruction", "update"], "must stay inside"),
        (["--spec", "docs/specs", "--instruction", "update"], "not a directory"),
        (["--spec", "docs/specs/keep.md", "--instruction", ""], "empty"),
        (
            ["--spec", "docs/specs/keep.md", "--instruction-file", str(tmp_path / "missing.md")],
            "No such file",
        ),
    ]
    for args, message in cases:
        rc = cli.main(
            ["run", "--repo-root", str(repo), "--debug-dir", str(debug_dir), *args],
            runner_factory=lambda config: runner,
        )
        captured = capsys.readouterr()
        assert rc == 2, args
        payload = parse_json_after_logs(captured.err)
        assert payload["status"] == "ERROR" and payload["written"] == []
        assert payload["spec_path"] == args[1]
        assert message in payload["error"]
        assert payload["debug_dir"] == str(debug_dir)
    assert runner.turns == []  # the LLM is never called for invalid input
    assert (repo / "docs" / "specs" / "keep.md").read_text(encoding="utf-8") == "KEEP"
    assert not (tmp_path / "evil.md").exists()
    summary = json.loads((debug_dir / "summary.json").read_text(encoding="utf-8"))
    assert summary["status"] == "ERROR"


def test_missing_instruction_is_a_cli_error(repo: Path) -> None:
    with pytest.raises(SystemExit) as excinfo:
        cli.main(["run", "--spec", TARGET, "--repo-root", str(repo)])
    assert excinfo.value.code == 2
    with pytest.raises(SystemExit):
        cli.main(
            [
                "run",
                "--spec",
                TARGET,
                "--repo-root",
                str(repo),
                "--instruction",
                "a",
                "--instruction-file",
                "b",
            ]
        )


def test_unknown_runner_provider_exits_2(repo: Path, capsys: pytest.CaptureFixture[str]) -> None:
    (repo / CONFIG_FILENAME).write_text('{"runner": {"provider": "openai-cli"}}', encoding="utf-8")
    rc = cli.main(["run", "--spec", TARGET, "--instruction", "x", "--repo-root", str(repo)])
    assert rc == 2
    assert "Unknown runner provider" in capsys.readouterr().err


# ADR entries are validated before anything is persisted ---------------------------


def test_broken_adr_entries_are_sent_back_to_the_writer(
    repo: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    """A hallucinated existing_adr_path or a new ADR without a decision is never persisted."""
    broken = bundle_payload(
        CLEAN_SPEC_JA,
        adrs=[
            adr("Lock order", "", existing_adr_path="docs/adr/0009-missing.md"),
            adr("No decision", "no-decision", decision=""),
        ],
    )
    runner = FakeRunner(
        scripted(
            scout_payload(),
            [broken, bundle_payload(CLEAN_SPEC_JA, adrs=[adr("Use JWT", "use-jwt")])],
            [review_payload()],
        )
    )
    rc, result, _ = run(repo, runner, capsys)
    assert rc == 0 and result["lint_attempts"] == 2
    second = runner.calls(SpecBundle)[1]
    assert "# Problems in the ADR entries of your previous draft" in second.user_prompt
    assert "'docs/adr/0009-missing.md' does not exist" in second.user_prompt
    assert "'No decision' has neither existing_adr_path nor a decision" in second.user_prompt
    assert "# Layer 1 lint violations" not in second.user_prompt
    assert (repo / "docs" / "adr" / "0001-use-jwt.md").is_file()
    assert not (repo / "docs" / "adr" / "0009-missing.md").exists()
    assert not (repo / "docs" / "adr" / "0002-no-decision.md").exists()


def test_broken_adr_entries_exhaust_the_retries(
    repo: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    broken = bundle_payload(CLEAN_SPEC_JA, adrs=[adr("Lock order", "", existing_adr_path="x.md")])
    runner = FakeRunner(scripted(scout_payload(), [broken], []))
    rc, result, _ = run(repo, runner, capsys, "--max-lint-retries", "0")
    assert rc == 1
    assert result["status"] == "LAYER1_LINT_EXHAUSTED"
    assert result["violations"] == []
    assert result["usage"]["input_tokens"] == 200
    assert result["problems"] and "must stay inside" in result["problems"][0]
    assert result["written"] == [] and not (repo / TARGET).exists()


# Claude CLI runner plumbing (no real claude binary needed) ------------------------


@pytest.fixture
def sleepy_cli(tmp_path: Path) -> Path:
    script = tmp_path / "fake-claude.sh"
    script.write_text("#!/bin/sh\nexec sleep 30\n", encoding="utf-8")
    script.chmod(0o755)
    return script


def test_claude_cli_command_and_env() -> None:
    runner = ClaudeCliRunner(cli_path="/opt/claude", extra_args=("--verbose",))
    command = runner.build_command(
        binary="/opt/claude",
        model="sonnet",
        schema="{}",
        system_prompt="SYS",
        read_only_tools=False,
        max_turns=2,
    )
    assert command[:2] == ["/opt/claude", "-p"]
    assert command[command.index("--tools") + 1] == ""
    assert command[command.index("--max-turns") + 1] == "5"  # never below the minimum
    assert command[command.index("--setting-sources") + 1] == ""
    assert command[command.index("--system-prompt") + 1] == "SYS"
    assert command[-1] == "--verbose"
    readonly = runner.build_command(
        binary="x", model="m", schema="{}", system_prompt="s", read_only_tools=True, max_turns=14
    )
    assert readonly[readonly.index("--tools") + 1] == "Read,Grep,Glob"
    assert readonly[readonly.index("--max-turns") + 1] == "14"
    assert ClaudeCliRunner.build_env({"CLAUDECODE": "1", "PATH": "/bin"}) == {"PATH": "/bin"}


def test_claude_cli_rejects_flag_like_models_before_spawning() -> None:
    async def scenario() -> None:
        with pytest.raises(RunnerError, match="Invalid model alias"):
            await ClaudeCliRunner(cli_path="/nonexistent/claude").run_structured(
                response_model=ScoutReport,
                system_prompt="s",
                user_prompt="u",
                model="--dangerously-skip-permissions",
            )

    asyncio.run(scenario())


@pytest.mark.parametrize("cancel", [False, True], ids=["timeout", "cancellation"])
def test_claude_cli_reaps_interrupted_process(
    sleepy_cli: Path, monkeypatch: pytest.MonkeyPatch, cancel: bool
) -> None:
    async def scenario() -> None:
        started: asyncio.Future[asyncio.subprocess.Process] = (
            asyncio.get_running_loop().create_future()
        )
        spawn = asyncio.create_subprocess_exec

        async def record_spawn(
            program: str,
            *args: str,
            cwd: Path | None,
            env: Mapping[str, str],
            stdin: int,
            stdout: int,
            stderr: int,
        ) -> asyncio.subprocess.Process:
            process = await spawn(
                program, *args, cwd=cwd, env=env, stdin=stdin, stdout=stdout, stderr=stderr
            )
            started.set_result(process)
            return process

        monkeypatch.setattr(asyncio, "create_subprocess_exec", record_spawn)
        runner = ClaudeCliRunner(cli_path=str(sleepy_cli), timeout_sec=0.5)
        task = asyncio.create_task(
            runner.run_structured(
                response_model=ScoutReport, system_prompt="s", user_prompt="u", model="haiku"
            )
        )
        process = await asyncio.wait_for(started, timeout=5)
        error, message = (asyncio.CancelledError, None) if cancel else (RunnerError, "timed out")
        if cancel:
            task.cancel()
        try:
            with pytest.raises(error, match=message):
                await task
            with pytest.raises(ProcessLookupError):
                os.kill(process.pid, 0)
        finally:
            if process.returncode is None:
                process.kill()
                await process.wait()

    asyncio.run(scenario())


def test_create_runner_uses_trusted_machine_options(tmp_path: Path) -> None:
    config = replace(
        default_config(tmp_path),
        runner_options=frozendict({"cli_path": "/opt/claude", "extra_args": ["--verbose"]}),
        timeout_sec=7,
    )
    runner = create_runner(config)
    assert isinstance(runner, ClaudeCliRunner)
    assert runner.resolve_binary() == "/opt/claude"
    with pytest.raises(ValueError, match="cli_path must be a string"):
        create_runner(replace(config, runner_options=frozendict({"cli_path": 42})))
    with pytest.raises(ValueError, match="extra_args must be a list"):
        create_runner(replace(config, runner_options=frozendict({"extra_args": "--verbose"})))
