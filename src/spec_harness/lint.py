"""Layer 1 deterministic lint for Timeless Snapshot specs.

Python owns the format / structure rules and the vocabulary compiler; the phrase lists
live in ``assets/vocab/{ja,en}.jsonc`` and are adjusted per project with
``lint.vocab.<lang>.add`` / ``remove`` in ``.spec-harness.jsonc`` (no regular
expressions from project configuration).

There is deliberately no ``lint-disable`` syntax so the Writer cannot opt out.
"""

import re
from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass
from importlib.resources import files
from typing import Literal

from spec_harness.config import VOCAB_CATEGORIES, HarnessConfig, VocabOverride
from spec_harness.jsonc import loads_jsonc
from spec_harness.locales import SupportedLanguage, normalize_language

Category = Literal[
    "forbidden_headings",
    "past_diff_phrases",
    "future_temporary_phrases",
    "decision_ghost_phrases",
    "adr_reference_phrases",
    "past_meta_verb_stems",
]

VOCAB_RULE_CODES: frozendict[str, str] = frozendict(
    {
        "forbidden_headings": "FORBIDDEN_HEADING",
        "past_diff_phrases": "PAST_DIFF_PHRASE",
        "future_temporary_phrases": "FUTURE_TEMPORARY_PHRASE",
        "decision_ghost_phrases": "DECISION_GHOST_PHRASE",
        "adr_reference_phrases": "ADR_REFERENCE_PHRASE",
        "past_meta_verb_stems": "PAST_META_VERB",
    }
)

FIXES: frozendict[str, str] = frozendict(
    {
        "FORBIDDEN_HEADING": "Delete the heading and its section. History, decisions and "
        "roadmaps do not belong in a spec.",
        "PAST_DIFF_PHRASE": "Remove the before/after wording and describe only the current "
        "behaviour.",
        "FUTURE_TEMPORARY_PHRASE": "Remove the provisional or future wording; state the "
        "current behaviour or invariant instead.",
        "DECISION_GHOST_PHRASE": "Remove the decision narrative. Keep the resulting rule and "
        "move the rationale to an ADR.",
        "ADR_REFERENCE_PHRASE": "Remove the reference to decision records. Specs never "
        "reference ADRs.",
        "PAST_META_VERB": "Rewrite as a present-tense rule (e.g. '〜を使用する') or delete "
        "the sentence.",
        "FORBIDDEN_ADR_HEADING": "Delete the ADR heading and its section. ADRs live in the "
        "ADR directory, not in specs.",
        "NO_ADR_REFERENCE_FORMAT": "Remove the ADR id or ADR path. References go ADR -> spec only.",
        "NO_ISO_DATE": "Remove the date. Dates and change history are discarded noise.",
        "NO_FUTURE_PHASE": "Remove the phase plan and state the current behaviour instead.",
        "NO_JP_DATE": "Remove the date. Dates and change history are discarded noise.",
        "NO_MEETING_DATE": "Remove the meeting or decision date. Decision history is "
        "discarded noise.",
        "NO_JP_FUTURE_PHASE": "Remove the phase plan and state the current behaviour instead.",
    }
)

_MASKABLE = re.compile(r"`[^`\n]*`|https?://\S+")
_FENCE_OPEN = re.compile(r"(`{3,}|~{3,})")


@dataclass(frozen=True)
class LintViolation:
    """One rule hit with everything the Writer needs to fix it."""

    line: int
    code: str
    matched: str
    line_text: str
    fix: str

    def format(self) -> str:
        snippet = self.line_text if len(self.line_text) <= 160 else self.line_text[:157] + "..."
        return (
            f"Line {self.line}: [{self.code}] matched '{self.matched}' / "
            f"Line: {snippet} / Fix: {self.fix}"
        )


@dataclass(frozen=True)
class LintRule:
    """A compiled Layer 1 rule. ``heading_only`` rules must match from the line start."""

    code: str
    pattern: re.Pattern[str]
    fix: str
    heading_only: bool = False


def load_vocab(lang: SupportedLanguage) -> frozendict[str, tuple[str, ...]]:
    """Load the bundled vocabulary for ``lang`` from ``assets/vocab/<lang>.jsonc``."""
    resource = files("spec_harness.assets").joinpath("vocab", f"{lang}.jsonc")
    data = loads_jsonc(resource.read_text(encoding="utf-8"))
    if not isinstance(data, dict):
        raise ValueError(f"assets/vocab/{lang}.jsonc must contain an object of category lists")
    vocab: dict[str, tuple[str, ...]] = {}
    for category, items in data.items():
        if category not in VOCAB_CATEGORIES:
            raise ValueError(
                f"assets/vocab/{lang}.jsonc: unknown category {category!r}. "
                f"Known categories: {', '.join(VOCAB_CATEGORIES)}"
            )
        valid = isinstance(items, list) and all(isinstance(item, str) and item for item in items)
        if not valid:
            raise ValueError(f"assets/vocab/{lang}.jsonc: {category} must be a list of strings")
        vocab[category] = tuple(items)
    return frozendict(vocab)


def merge_vocab(
    base: Mapping[str, tuple[str, ...]], override: VocabOverride | None
) -> frozendict[str, tuple[str, ...]]:
    """Apply a project's ``add`` / ``remove`` to a vocabulary; emptied categories drop out."""
    merged: dict[str, list[str]] = {category: list(items) for category, items in base.items()}
    if override is not None:
        for category, extra in override.add.items():
            merged.setdefault(category, []).extend(extra)
        for category, removed in override.remove.items():
            if category in merged:
                gone = set(removed)
                merged[category] = [item for item in merged[category] if item not in gone]
    return frozendict(
        {category: tuple(dict.fromkeys(items)) for category, items in merged.items() if items}
    )


def _compile_en_item(item: str) -> str:
    tokens = item.split()
    body = r"\s+".join(re.escape(token) for token in tokens)
    lead = r"\b" if re.match(r"\w", tokens[0]) else ""
    trail = r"\b" if re.search(r"\w$", tokens[-1]) else ""
    return f"{lead}{body}{trail}"


def compile_vocab(items: Sequence[str], lang: SupportedLanguage) -> str:
    """Compile plain phrases into one ``(?:...)`` alternation.

    Every phrase is escaped, phrases are ordered longest-first (longest match wins), and
    English phrases get ``\\s+`` for whitespace runs plus ``\\b`` guards.
    """
    ordered = sorted(
        {item.strip() for item in items if item.strip()}, key=lambda item: (-len(item), item)
    )
    if lang == "en":
        bodies = [_compile_en_item(item) for item in ordered]
    else:
        bodies = [re.escape(item) for item in ordered]
    return "(?:" + "|".join(bodies) + ")"


def _wrap_category(category: str, body: str, lang: SupportedLanguage) -> tuple[str, int]:
    flags = re.IGNORECASE if lang == "en" else 0
    if category == "forbidden_headings":
        return rf"^#{{1,6}}\s*{body}", flags
    if category == "past_meta_verb_stems":
        # Sentence end only: attributive modifiers such as 「暗号化されたデータ」 stay legal.
        return rf"{body}した[。.\s]*$", flags
    return body, flags


def build_rules(config: HarnessConfig, lang: SupportedLanguage | str) -> tuple[LintRule, ...]:
    """Compile the vocabulary rules plus the format rules that apply to ``lang``."""
    resolved: SupportedLanguage = normalize_language(lang)
    vocab = merge_vocab(load_vocab(resolved), config.lint_vocab_overrides.get(resolved))
    rules: list[LintRule] = []
    for category in VOCAB_CATEGORIES:
        items = vocab.get(category)
        if not items:
            continue
        code = VOCAB_RULE_CODES[category]
        pattern, flags = _wrap_category(category, compile_vocab(items, resolved), resolved)
        rules.append(
            LintRule(
                code=code,
                pattern=re.compile(pattern, flags),
                fix=FIXES[code],
                heading_only=category == "forbidden_headings",
            )
        )
    rules.extend(_format_rules(config, resolved))
    return tuple(rules)


def _format_rules(config: HarnessConfig, lang: SupportedLanguage) -> list[LintRule]:
    adr_dir = re.escape(config.adr_dir.rstrip("/")) + "/"
    rules = [
        LintRule(
            code="FORBIDDEN_ADR_HEADING",
            pattern=re.compile(r"^#{1,6}\s*ADR\b", re.IGNORECASE),
            fix=FIXES["FORBIDDEN_ADR_HEADING"],
            heading_only=True,
        ),
        LintRule(
            code="NO_ADR_REFERENCE_FORMAT",
            pattern=re.compile(r"(?<![A-Za-z])ADR[-_\s]?\d+", re.IGNORECASE),
            fix=FIXES["NO_ADR_REFERENCE_FORMAT"],
        ),
        LintRule(
            code="NO_ADR_REFERENCE_FORMAT",
            pattern=re.compile(adr_dir),
            fix=FIXES["NO_ADR_REFERENCE_FORMAT"],
        ),
        LintRule(
            code="NO_ISO_DATE",
            pattern=re.compile(r"(?<!\d)20\d{2}[/-]\d{1,2}[/-]\d{1,2}(?!\d)"),
            fix=FIXES["NO_ISO_DATE"],
        ),
        LintRule(
            code="NO_FUTURE_PHASE",
            pattern=re.compile(r"(?<![A-Za-z])Phase\s*[2-9](?!\d)", re.IGNORECASE),
            fix=FIXES["NO_FUTURE_PHASE"],
        ),
    ]
    if lang == "ja":
        rules.extend(
            [
                LintRule(
                    code="NO_JP_DATE",
                    pattern=re.compile(r"(?<!\d)20\d{2}年\d{1,2}月"),
                    fix=FIXES["NO_JP_DATE"],
                ),
                LintRule(
                    code="NO_MEETING_DATE",
                    pattern=re.compile(r"\d{1,2}/\d{1,2}の?(決定|合意|会議|MTG)"),
                    fix=FIXES["NO_MEETING_DATE"],
                ),
                LintRule(
                    code="NO_JP_FUTURE_PHASE",
                    pattern=re.compile(r"フェーズ\s*[2-9](?!\d)"),
                    fix=FIXES["NO_JP_FUTURE_PHASE"],
                ),
            ]
        )
    return rules


def mask_markdown(text: str) -> list[str]:
    """Return ``text`` line by line with frontmatter, code and URLs blanked.

    Line numbers (1-based) and line lengths are preserved so violations point at the
    original document.
    """

    def _blank(match: re.Match[str]) -> str:
        return " " * len(match.group())

    lines = text.split("\n")
    masked = [_MASKABLE.sub(_blank, line) for line in lines]
    start = 0
    if lines and lines[0].strip() == "---":
        for index in range(1, len(lines)):
            if lines[index].strip() == "---":
                for front in range(index + 1):
                    masked[front] = ""
                start = index + 1
                break
    in_fence = False
    marker = ""
    for index in range(start, len(lines)):
        stripped = lines[index].lstrip()
        if in_fence:
            masked[index] = ""
            if stripped.startswith(marker * 3):
                in_fence = False
            continue
        opened = _FENCE_OPEN.match(stripped)
        if opened is not None:
            in_fence = True
            marker = opened.group(1)[0]
            masked[index] = ""
    return masked


def lint_text(text: str, rules: Iterable[LintRule]) -> list[LintViolation]:
    """Run ``rules`` over ``text`` and return violations ordered by line."""
    lines = mask_markdown(text)
    violations: list[LintViolation] = []
    for number, line in enumerate(lines, start=1):
        for rule in rules:
            matches = (
                [rule.pattern.match(line)]
                if rule.heading_only
                else list(rule.pattern.finditer(line))
            )
            for match in matches:
                if match is not None:
                    violations.append(
                        LintViolation(
                            line=number,
                            code=rule.code,
                            matched=match.group().strip(),
                            line_text=line.strip(),
                            fix=rule.fix,
                        )
                    )
    return violations


def lint_spec_markdown(
    markdown: str, *, config: HarnessConfig, lang: SupportedLanguage | str
) -> list[LintViolation]:
    """Lint a spec with the vocabulary of ``lang`` plus the project's overrides."""
    return lint_text(markdown, build_rules(config, lang))


def format_violations(violations: Iterable[LintViolation]) -> str:
    """Render violations in the ``Line N: [CODE] matched '...' / Line: ... / Fix: ...`` form."""
    return "\n".join(violation.format() for violation in violations)
