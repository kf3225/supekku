import pytest

from spec_harness.locales import (
    EN_PROFILE,
    JA_PROFILE,
    LanguageProfile,
    SupportedLanguage,
    detect_language_offline,
    get_language_profile,
    normalize_language,
)


@pytest.mark.parametrize(
    ("raw", "expected"),
    [
        ("ja", "ja"),
        ("JA", "ja"),
        ("ja-JP", "ja"),
        ("ja_JP", "ja"),
        ("japanese", "ja"),
        ("Japanese", "ja"),
        (" ja ", "ja"),
        ("en", "en"),
        ("en-US", "en"),
        ("fr", "en"),
        ("ko", "en"),
        ("zh-CN", "en"),
        ("de-DE", "en"),
        ("", "en"),
        ("klingon", "en"),
    ],
)
def test_normalize_language(raw: str, expected: SupportedLanguage) -> None:
    assert normalize_language(raw) == expected


def test_profiles_carry_language_specific_guidance() -> None:
    assert isinstance(JA_PROFILE, LanguageProfile)
    assert JA_PROFILE.code == "ja"
    assert JA_PROFILE.display_name == "Japanese"
    assert "である調" in JA_PROFILE.writer_addendum
    assert "隠れ Why" in JA_PROFILE.reviewer_addendum
    assert "SPEC_LOSS" in JA_PROFILE.reviewer_addendum
    assert EN_PROFILE.code == "en"
    assert EN_PROFILE.display_name == "English"
    assert "Simple present tense" in EN_PROFILE.writer_addendum
    assert "English-specific checks" in EN_PROFILE.reviewer_addendum
    assert "SPEC_LOSS" in EN_PROFILE.reviewer_addendum


@pytest.mark.parametrize(
    ("lang", "profile"), [("ja", JA_PROFILE), ("en", EN_PROFILE), ("fr", EN_PROFILE)]
)
def test_get_language_profile_falls_back_to_english(lang: str, profile: LanguageProfile) -> None:
    assert get_language_profile(lang) is profile


def test_detect_language_offline_ignores_code_blocks_and_frontmatter() -> None:
    markdown = """---
title: 認証
adr_id: ADR-0001
---

# Authentication

```python
print("これはコード内の日本語です")
```

~~~text
カタカナもコードブロック内
~~~

The API returns 401 and `日本語インラインコード` is ignored.
"""
    assert detect_language_offline(markdown) == "en"


def test_detect_language_offline_detects_kana_in_prose() -> None:
    markdown = """---
title: Auth
---

```js
console.log("x")
```

# 認証

APIは401を返す。
"""
    assert detect_language_offline(markdown) == "ja"


def test_detect_language_offline_handles_unterminated_frontmatter_and_fences() -> None:
    assert detect_language_offline("---\ntitle: 日本語\n") == "en"
    assert detect_language_offline("```\n日本語\n") == "en"
    assert detect_language_offline("") == "en"


def test_detect_language_offline_ignores_taller_fences() -> None:
    markdown = "# Title\n\n````text\n```\nこれはコード内の日本語です\n```\n````\n\nEnglish prose.\n"
    assert detect_language_offline(markdown) == "en"
