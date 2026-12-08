"""Language profiles that are injected into the English prompt skeletons.

The prompt skeleton (principles, procedure, output contract) is always English; only
style rules and few-shot examples are language specific and live in ``ja.py`` / ``en.py``.
"""

import re
from dataclasses import dataclass
from typing import Literal

from spec_harness.locales import en, ja

SupportedLanguage = Literal["ja", "en"]


@dataclass(frozen=True)
class LanguageProfile:
    """Writer / reviewer addenda for one supported document language."""

    code: SupportedLanguage
    display_name: str
    writer_addendum: str
    reviewer_addendum: str


JA_PROFILE = LanguageProfile(
    code="ja",
    display_name="Japanese",
    writer_addendum=ja.WRITER_ADDENDUM,
    reviewer_addendum=ja.REVIEWER_ADDENDUM,
)
EN_PROFILE = LanguageProfile(
    code="en",
    display_name="English",
    writer_addendum=en.WRITER_ADDENDUM,
    reviewer_addendum=en.REVIEWER_ADDENDUM,
)

PROFILES: frozendict[str, LanguageProfile] = frozendict({"ja": JA_PROFILE, "en": EN_PROFILE})

_KANA = re.compile(r"[\u3040-\u30ff]")
_FENCE_OPEN = re.compile(r"(`{3,}|~{3,})")
_INLINE_CODE = re.compile(r"`[^`\n]*`")


def normalize_language(raw: str) -> SupportedLanguage:
    """Map any language tag to ``"ja"`` or ``"en"``.

    Japanese (``ja``, ``ja-*``, ``japanese``) maps to ``"ja"``; English and every other
    language fall back to ``"en"``.
    """
    key = raw.strip().lower().replace("_", "-")
    if key in ("ja", "japanese") or key.startswith("ja-"):
        return "ja"
    return "en"


def get_language_profile(lang: str) -> LanguageProfile:
    """Return the profile for ``lang`` after :func:`normalize_language`."""
    return PROFILES[normalize_language(lang)]


def strip_non_prose(markdown: str) -> str:
    """Drop frontmatter, fenced code blocks and inline code from ``markdown``."""
    lines = markdown.split("\n")
    kept: list[str] = []
    start = 0
    if lines and lines[0].strip() == "---":
        for index in range(1, len(lines)):
            if lines[index].strip() == "---":
                start = index + 1
                break
    in_fence = False
    marker = ""
    for line in lines[start:]:
        stripped = line.lstrip()
        if in_fence:
            if stripped.startswith(marker * 3):
                in_fence = False
            continue
        opened = _FENCE_OPEN.match(stripped)
        if opened is not None:
            in_fence = True
            marker = opened.group(1)[0]
            continue
        kept.append(_INLINE_CODE.sub("", line))
    return "\n".join(kept)


def detect_language_offline(markdown: str) -> SupportedLanguage:
    """Detect the document language without an LLM: kana in the prose means ``"ja"``."""
    return "ja" if _KANA.search(strip_non_prose(markdown)) else "en"
