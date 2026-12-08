import json

import pytest

from spec_harness.jsonc import loads_jsonc, strip_jsonc


def test_strips_line_and_block_comments() -> None:
    text = '{\n  // line comment\n  "a": 1, /* block\n     comment */\n  "b": 2\n}\n'
    assert loads_jsonc(text) == {"a": 1, "b": 2}


def test_strips_trailing_commas() -> None:
    text = '{"a": [1, 2,], "b": {"c": 3,}, "d": [{"e": 1,},],}'
    assert loads_jsonc(text) == {"a": [1, 2], "b": {"c": 3}, "d": [{"e": 1}]}


def test_trailing_comma_after_comment_before_closing_brace() -> None:
    text = '{\n  "a": 1, // trailing comment\n  "b": [\n    2, /* another */\n  ]\n}'
    assert loads_jsonc(text) == {"a": 1, "b": [2]}


def test_preserves_strings_containing_comment_and_url_markers() -> None:
    text = (
        '{"u": "https://example.com/x?y=1", '
        '"c": "/* not a comment */", '
        '"l": "// not a comment", '
        '"t": ",}", '
        '"tc": ",]"}'
    )
    assert loads_jsonc(text) == {
        "u": "https://example.com/x?y=1",
        "c": "/* not a comment */",
        "l": "// not a comment",
        "t": ",}",
        "tc": ",]",
    }


def test_strings_with_escaped_quotes_are_kept_intact() -> None:
    text = r'{"q": "say \"// ok\"", "p": "a\"b"} // trailing'
    assert loads_jsonc(text) == {"q": 'say "// ok"', "p": 'a"b'}


def test_block_comments_keep_line_count() -> None:
    stripped = strip_jsonc('{\n/* a\n   b */ "x": 1\n}')
    assert stripped.count("\n") == 3
    assert loads_jsonc(stripped) == {"x": 1}


def test_invalid_json_still_raises() -> None:
    with pytest.raises(json.JSONDecodeError):
        loads_jsonc('{"a": }')
