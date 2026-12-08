"""Language profiles that are injected into the English prompt skeletons.

The prompt skeleton (principles, procedure, output contract) is always English; only
style rules and few-shot examples are language specific and live in ``ja.py`` / ``en.py``.
"""

import re
from dataclasses import dataclass
from typing import Literal

from spec_harness.locales import en, ja
from spec_harness.markdown import strip_non_prose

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

_KANA = re.compile("[\u3040-\u30ff]")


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


def detect_language_offline(markdown: str) -> SupportedLanguage:
    """Detect the document language without an LLM: kana in the prose means ``"ja"``."""
    return "ja" if _KANA.search(strip_non_prose(markdown)) else "en"
