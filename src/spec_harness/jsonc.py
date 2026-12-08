"""Minimal JSONC support on top of the standard library.

Removes ``//`` line comments, ``/* */`` block comments and trailing commas before
``}`` / ``]`` while leaving the contents of double-quoted string literals intact.
"""

import json
import re
from typing import Any

_STRING_OR_COMMENT = re.compile(r'"(?:[^"\\]|\\.)*"|//[^\n]*|/\*.*?\*/', re.DOTALL)
_STRING_OR_TRAILING_COMMA = re.compile(r'"(?:[^"\\]|\\.)*"|,(?=\s*[}\]])')


def strip_jsonc(text: str) -> str:
    """Return ``text`` with comments and trailing commas removed.

    String literals are copied verbatim, so values such as ``"https://host"`` or
    ``"/* not a comment */"`` survive. Newlines inside block comments are kept so
    error positions still point at the original lines.
    """

    def _drop_comment(match: re.Match[str]) -> str:
        token = match.group()
        if token.startswith('"'):
            return token
        if token.startswith("/*"):
            return "\n" * token.count("\n")
        return ""

    without_comments = _STRING_OR_COMMENT.sub(_drop_comment, text)
    return _STRING_OR_TRAILING_COMMA.sub(
        lambda match: "" if match.group() == "," else match.group(), without_comments
    )


def loads_jsonc(text: str) -> Any:
    """Parse JSONC ``text`` into Python objects (same contract as ``json.loads``)."""
    return json.loads(strip_jsonc(text))
