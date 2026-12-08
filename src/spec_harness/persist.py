"""Persistence: path safety, ADR numbering, non-destructive ADR updates and atomic writes.

Standard library only (no YAML dependency): frontmatter edits are done line by line. The
ADR domain is a sum type: a brand-new ADR is rendered from a template, an existing ADR is
only linked to the spec through its ``related_specs``.
"""

import contextlib
import json
import os
import re
import stat
import tempfile
from collections.abc import Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import assert_never

from spec_harness.config import HarnessConfig
from spec_harness.markdown import split_frontmatter

_ADR_FILE = re.compile(r"^(\d{4})-(.+)\.md$")
_NON_SLUG = re.compile(r"[^a-z0-9]+")
_RELATED_SPECS = re.compile(r"^(?:related_specs|'related_specs'|\"related_specs\"):(.*)$")
_LIST_ITEM = re.compile(r"^( *)-[ \t]+(.*)$")
_QUOTED = r'"(?:[^"\\]|\\.)*"' r"|'(?:[^']|'')*'"
_QUOTED_SCALAR = re.compile(_QUOTED)
_FLOW_LIST = re.compile(rf"\[(?P<items>(?:{_QUOTED}|[^\[\]\"'{{}}#])*)\][ \t]*(?:#.*)?$")
_FLOW_ITEM = re.compile(rf"{_QUOTED}|[^,\"']+|,")


@dataclass(frozen=True)
class NewAdr:
    """A decision that gets a new numbered file rendered from the template."""

    title: str
    slug: str
    decision: str
    context: str = ""
    consequences: str = ""
    rejected_alternatives: tuple[str, ...] = ()
    related_specs: tuple[str, ...] = ()


@dataclass(frozen=True)
class ExistingAdrLink:
    """An ADR that already exists; only its ``related_specs`` frontmatter is extended."""

    path: str  # relative to the repository root
    related_specs: tuple[str, ...] = ()


type AdrWrite = NewAdr | ExistingAdrLink


def _parse_path(value: str, *, name: str) -> Path:
    if not value.strip():
        raise ValueError(f"{name} must be a non-empty path")
    if any(ord(char) < 32 or ord(char) == 127 for char in value):
        raise ValueError(f"{name} must not contain control characters: {value!r}")
    path = Path(value)
    if ".." in path.parts or not path.parts:
        raise ValueError(f"{name} must be a path without '..'; got {value!r}")
    return path


def resolve_dir(repo_root: Path, rel_dir: str) -> Path:
    """Resolve a configured directory under ``repo_root``, including through symlinks."""
    root = repo_root.resolve()
    relative = _parse_path(rel_dir, name="Directory")
    if relative.anchor:
        raise ValueError(f"Directory must be relative to {root}: {rel_dir!r}")
    directory = (root / relative).resolve()
    if directory == root or not directory.is_relative_to(root):
        raise ValueError(f"Directory {rel_dir!r} must stay inside {root}")
    if directory.exists() and not directory.is_dir():
        raise ValueError(f"Path {rel_dir!r} must name a directory")
    return directory


def safe_target(repo_root: Path, base_dir: Path, rel_path: str) -> Path:
    """Resolve ``rel_path`` to an existing or future file under ``repo_root/base_dir``.

    Absolute paths are accepted only when they already point inside ``base_dir``. Escapes
    and directories raise :class:`ValueError`.
    """
    root = repo_root.resolve()
    base = resolve_dir(root, base_dir.as_posix())
    candidate = (root / _parse_path(rel_path, name="Target path")).resolve()
    if not candidate.is_relative_to(base):
        raise ValueError(f"Path {rel_path!r} must stay inside {base} (resolved: {candidate})")
    if candidate == base or candidate.is_dir():
        raise ValueError(f"Path {rel_path!r} must name a file inside {base}, not a directory")
    if candidate.exists() and not candidate.is_file():
        raise ValueError(f"Path {rel_path!r} must name a regular file")
    return candidate


def resolve_existing_adr(repo_root: Path, adr_dir: str, path: str) -> Path:
    existing = safe_target(repo_root, Path(adr_dir), path)
    if not existing.is_file():
        raise ValueError(
            f"existing_adr_path {path!r} does not exist. Link an ADR listed in the request "
            "or omit existing_adr_path to create a new ADR."
        )
    return existing


def sanitize_slug(raw: str) -> str:
    """Reduce ``raw`` to ``[a-z0-9-]+``; ``decision`` when nothing survives."""
    slug = _NON_SLUG.sub("-", raw.strip().lower()).strip("-")
    return slug or "decision"


def max_adr_number(adr_dir: Path) -> int:
    """Highest existing ADR number in ``adr_dir`` (0 when none)."""
    highest = 0
    if adr_dir.is_dir():
        for entry in adr_dir.iterdir():
            match = _ADR_FILE.match(entry.name)
            if match is not None:
                highest = max(highest, int(match.group(1)))
    return highest


def next_adr_number(adr_dir: Path) -> int:
    """Next free 4-digit ADR number: existing maximum + 1."""
    return max_adr_number(adr_dir) + 1


def _yaml_scalar(value: str) -> str:
    """JSON strings are valid YAML double-quoted scalars; newlines never break the frontmatter."""
    return json.dumps(value, ensure_ascii=False)


def render_adr_markdown(adr: NewAdr, *, adr_id: str) -> str:
    """Render a new ADR file with the ``ADR -> spec`` reference in its frontmatter.

    Empty sections are omitted. YAML scalars from the draft use JSON string quoting.
    """
    related = "".join(f"  - {_yaml_scalar(path)}\n" for path in adr.related_specs).rstrip("\n")
    lines = [
        "---",
        f"adr_id: {adr_id}",
        f"title: {_yaml_scalar(adr.title)}",
        "status: accepted",
        "related_specs:",
        related or "  []",
        "---",
        f"# {adr_id}: {adr.title}",
        "",
    ]
    for heading, body in (
        ("Context", adr.context),
        ("Decision", adr.decision),
        ("Consequences", adr.consequences),
    ):
        if body.strip():
            lines.extend([f"## {heading}", body.strip(), ""])
    if adr.rejected_alternatives:
        lines.append("## Rejected Alternatives")
        lines.extend(f"- {alternative.strip()}" for alternative in adr.rejected_alternatives)
        lines.append("")
    return "\n".join(lines)


def _read_scalar(value: str) -> str:
    value = value.strip()
    quoted = _QUOTED_SCALAR.match(value)
    if quoted is not None:
        token = quoted.group()
        suffix = value[quoted.end() :].strip()
        if suffix and not suffix.startswith("#"):
            raise ValueError("related_specs must contain single-line paths")
        if token.startswith("'"):
            return token[1:-1].replace("''", "'")
        decoded: str = json.loads(token)
        return decoded
    plain = re.split(r"\s+#", value, maxsplit=1)[0].rstrip()
    if not plain or plain[0] in "#'\"{}[]*!&|>?" or ": " in plain:
        raise ValueError("related_specs must contain single-line paths")
    return plain


def _append_flow(line: str, paths: Sequence[str]) -> str:
    start = line.index("[")
    match = _FLOW_LIST.fullmatch(line[start:].rstrip("\r"))
    if match is None:
        raise ValueError("related_specs must be a block list or a single-line flow list")
    items = match["items"]
    existing = {_read_scalar(item) for item in _FLOW_ITEM.findall(items) if item.strip(" ,\t")}
    missing = [path for path in paths if path not in existing]
    if not missing:
        return line
    tail = items.rstrip()
    separator = " " if tail.endswith(",") else ", " if tail else ""
    append_at = start + 1 + len(tail)
    added = ", ".join(_yaml_scalar(path) for path in missing)
    return line[:append_at] + separator + added + line[append_at:]


def _append_block(
    lines: list[str], paths: Sequence[str], *, start: int, end: int, carriage: str
) -> None:
    existing: set[str] = set()
    indent = "  "
    insert_at = start
    for index in range(start, end):
        line = lines[index].rstrip("\r")
        if not line.strip() or line.lstrip().startswith("#"):
            continue
        item = _LIST_ITEM.fullmatch(line)
        if item is None:
            if line[0].isspace():
                raise ValueError("related_specs must contain only single-line paths")
            break
        if existing and item[1] != indent:
            raise ValueError("related_specs entries must share an indentation level")
        indent = item[1]
        existing.add(_read_scalar(item[2]))
        insert_at = index + 1
    lines[insert_at:insert_at] = [
        f"{indent}- {_yaml_scalar(path)}{carriage}" for path in paths if path not in existing
    ]


def merge_adr_related_specs(markdown: str, spec_paths: Sequence[str]) -> str:
    """Append the missing ``spec_paths`` to an existing ADR's frontmatter ``related_specs``.

    The body is never touched. Handles a frontmatter with a ``related_specs`` list
    (block or flow style), a frontmatter without the key, and a file without frontmatter.
    """
    paths = tuple(dict.fromkeys(spec_paths))
    if not paths:
        return markdown
    lines = markdown.split("\n")
    end = split_frontmatter(lines)
    carriage = "\r" if lines[0].endswith("\r") else ""
    newline = carriage + "\n"
    block = ["related_specs:", *(f"  - {_yaml_scalar(path)}" for path in paths)]
    if end is None:
        prefix = newline.join(["---", "status: accepted", *block, "---", ""])
        return prefix + (newline if lines[0].strip() else "") + markdown
    keys = [
        (index, match[1].strip())
        for index in range(1, end)
        if (match := _RELATED_SPECS.fullmatch(lines[index].rstrip("\r"))) is not None
    ]
    match keys:
        case []:
            lines[end:end] = [line + carriage for line in block]
        case [(index, inline)] if inline.startswith("["):
            lines[index] = _append_flow(lines[index], paths)
        case [(index, inline)] if not inline or inline.startswith("#"):
            _append_block(lines, paths, start=index + 1, end=end, carriage=carriage)
        case _:
            raise ValueError("Expected a single related_specs key with a list of paths")
    return "\n".join(lines)


def atomic_write_text(path: Path, content: str) -> None:
    """Replace a file atomically, preserving its existing access permissions."""
    path.parent.mkdir(parents=True, exist_ok=True)
    try:
        mode = path.stat().st_mode & (stat.S_IRWXU | stat.S_IRWXG | stat.S_IRWXO)
    except FileNotFoundError:
        mode = None
    fd, tmp_name = tempfile.mkstemp(dir=path.parent, prefix=f".{path.name}.", suffix=".tmp")
    try:
        with os.fdopen(fd, "w", encoding="utf-8", newline="") as handle:
            handle.write(content)
            handle.flush()
            os.fsync(handle.fileno())
        if mode is not None:
            os.chmod(tmp_name, mode)
        os.replace(tmp_name, path)
    except BaseException:
        with contextlib.suppress(OSError):
            os.unlink(tmp_name)
        raise


def persist_bundle(
    repo_root: Path,
    config: HarnessConfig,
    *,
    target_spec_path: str,
    spec_markdown: str,
    adrs: Sequence[AdrWrite],
    dry_run: bool = False,
) -> list[Path]:
    """Write the spec and its ADRs; with ``dry_run`` only compute the planned paths.

    New ADRs get ``max existing number + 1`` and the template. An :class:`ExistingAdrLink`
    must point at a file that exists; it is updated in place by adding the missing
    ``related_specs`` entries to its frontmatter, the body is preserved.
    """
    spec_path = safe_target(repo_root, Path(config.spec_dir), target_spec_path)
    adr_dir = resolve_dir(repo_root, config.adr_dir)
    writes = {spec_path: spec_markdown.removesuffix("\n") + "\n"}
    next_number = next_adr_number(adr_dir)
    for adr in adrs:
        match adr:
            case ExistingAdrLink(path=path):
                existing = resolve_existing_adr(repo_root, config.adr_dir, path)
                if existing == spec_path:
                    raise ValueError("Spec and ADR must be different files")
                original = writes.get(existing)
                if original is None:
                    original = existing.read_text(encoding="utf-8", newline="")
                updated = merge_adr_related_specs(original, adr.related_specs)
                if updated != original:
                    writes[existing] = updated
            case NewAdr():
                if next_number > 9999:
                    raise ValueError("No four-digit ADR numbers remain")
                slug = sanitize_slug(adr.slug or adr.title)
                path = adr_dir / f"{next_number:04d}-{slug}.md"
                if path == spec_path:
                    raise ValueError("Spec and ADR must be different files")
                writes[path] = render_adr_markdown(adr, adr_id=f"ADR-{next_number:04d}")
                next_number += 1
            case _:
                assert_never(adr)
    if not dry_run:
        for path, body in writes.items():
            atomic_write_text(path, body)
    return list(writes)
