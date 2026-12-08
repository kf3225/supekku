"""Find frontmatter and fenced code blocks without a Markdown parser."""

import re
from collections.abc import Iterator, Sequence

_FENCE_OPEN = re.compile(r"(`{3,}|~{3,})")
_INLINE_CODE = re.compile(r"`[^`\n]*`")
_MASKABLE = re.compile(r"`[^`\n]*`|https?://\S+")


def split_frontmatter(lines: Sequence[str]) -> int | None:
    """Index of the line closing a leading YAML frontmatter block (``---`` or ``...``).

    Returns ``None`` when the document does not start with ``---`` or never closes the block;
    such a block is not frontmatter and is treated as prose.
    """
    if not lines or lines[0].rstrip() != "---":
        return None
    for index in range(1, len(lines)):
        if lines[index].rstrip() in ("---", "..."):
            return index
    return None


def _fence_open(line: str) -> tuple[str, int] | None:
    stripped = line.lstrip()
    match = _FENCE_OPEN.match(stripped)
    if match is None:
        return None
    marker = match.group(1)
    if marker[0] == "`" and "`" in stripped[match.end() :]:
        return None
    return marker[0], len(marker)


def iter_prose(lines: Sequence[str]) -> Iterator[tuple[int, str]]:
    """Yield ``(index, line)`` for every prose line: outside frontmatter and fenced code."""
    start = 0
    end = split_frontmatter(lines)
    if end is not None:
        start = end + 1
    index = start
    while index < len(lines):
        opened = _fence_open(lines[index])
        if opened is not None:
            char, length = opened
            closing = re.compile(rf"{re.escape(char)}{{{length},}}\s*")
            index += 1
            while index < len(lines) and closing.fullmatch(lines[index].lstrip()) is None:
                index += 1
            index += 1  # step over the closing fence (or run past an unterminated one)
            continue
        yield index, lines[index]
        index += 1


def blank_non_prose(lines: Sequence[str]) -> list[str]:
    """Copy of ``lines`` with frontmatter, fences and fenced bodies replaced by ``""``."""
    prose = {index for index, _ in iter_prose(lines)}
    return [line if index in prose else "" for index, line in enumerate(lines)]


def mask_markdown(text: str) -> list[str]:
    """Line-by-line copy of ``text`` with frontmatter, code and URLs blanked.

    Line numbers (1-based) and lengths are preserved so violations point at the original.
    """

    def _blank(match: re.Match[str]) -> str:
        return " " * len(match.group())

    return [_MASKABLE.sub(_blank, line) for line in blank_non_prose(text.split("\n"))]


def strip_non_prose(text: str) -> str:
    """Prose lines only: frontmatter, fenced code and inline code removed."""
    return "\n".join(_INLINE_CODE.sub("", line) for _, line in iter_prose(text.split("\n")))
