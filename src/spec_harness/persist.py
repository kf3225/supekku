"""Persistence: path safety, ADR numbering, non-destructive ADR updates and atomic writes.

Standard library only (no YAML dependency): frontmatter edits are done line by line.
"""

import contextlib
import json
import os
import re
import tempfile
from collections.abc import Sequence
from pathlib import Path, PurePosixPath
from typing import Protocol

from spec_harness.config import HarnessConfig

_ADR_FILE = re.compile(r"^(\d{4})-(.+)\.md$")
_NON_SLUG = re.compile(r"[^a-z0-9]+")
_FRONTMATTER_KEY = re.compile(r"^([A-Za-z_][\w-]*):(.*)$")
_LIST_ITEM = re.compile(r"^(\s*)-\s*(.*?)\s*$")


class AdrRecord(Protocol):
    """Structural type satisfied by ``schemas.AdrDraft``; keeps this module pydantic-free."""

    title: str
    slug: str
    context: str
    decision: str
    consequences: str
    rejected_alternatives: list[str]
    related_specs: list[str]
    existing_adr_path: str | None


def safe_target(repo_root: Path, base_dir: Path, rel_path: str) -> Path:
    """Resolve ``rel_path`` under ``repo_root/base_dir`` or raise :class:`ValueError`.

    Absolute paths are accepted only when they already point inside ``base_dir``.
    """
    if not isinstance(rel_path, str) or not rel_path.strip():
        raise ValueError("Target path must be a non-empty string")
    root = repo_root.resolve()
    base = (root / base_dir).resolve()
    cleaned = rel_path.strip()
    pure = PurePosixPath(cleaned)
    candidate = Path(cleaned)
    if not candidate.is_absolute():
        candidate = root / candidate
    candidate = candidate.resolve()
    inside = candidate.is_relative_to(root) and candidate.is_relative_to(base)
    if ".." in pure.parts or not inside:
        raise ValueError(f"Path {rel_path!r} must stay inside {base} (resolved: {candidate})")
    return candidate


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


def render_adr_markdown(adr: AdrRecord, *, adr_id: str) -> str:
    """Render a new ADR file with the ``ADR -> spec`` reference in its frontmatter."""
    related = "".join(f"  - {path}\n" for path in adr.related_specs).rstrip("\n") or "  []"
    lines = [
        "---",
        f"adr_id: {adr_id}",
        f"title: {json.dumps(adr.title, ensure_ascii=False)}",
        "status: accepted",
        "related_specs:",
        related,
        "---",
        f"# {adr_id}: {adr.title}",
        "",
        "## Context",
        adr.context.strip(),
        "",
        "## Decision",
        adr.decision.strip(),
        "",
        "## Consequences",
        adr.consequences.strip(),
        "",
    ]
    if adr.rejected_alternatives:
        lines.append("## Rejected Alternatives")
        lines.extend(f"- {alternative.strip()}" for alternative in adr.rejected_alternatives)
        lines.append("")
    return "\n".join(lines)


def split_frontmatter(lines: Sequence[str]) -> int | None:
    """Index of the closing ``---`` when ``lines`` starts with YAML frontmatter, else ``None``."""
    if not lines or lines[0].strip() != "---":
        return None
    for index in range(1, len(lines)):
        stripped = lines[index].strip()
        if stripped in ("---", "..."):
            return index
    return None


def _unquote(value: str) -> str:
    value = value.strip()
    if len(value) >= 2 and value[0] == value[-1] and value[0] in "\"'":
        return value[1:-1]
    return value


def _parse_flow_list(inner: str) -> list[str]:
    """Raw (still quoted) items of a ``[a, 'b']`` flow sequence."""
    return [item.strip() for item in inner.strip().strip("[]").split(",") if item.strip()]


def merge_adr_related_specs(markdown: str, spec_paths: Sequence[str]) -> str:
    """Append the missing ``spec_paths`` to an existing ADR's frontmatter ``related_specs``.

    The body is never touched. Handles a frontmatter with a ``related_specs`` list
    (block or flow style), a frontmatter without the key, and a file without frontmatter.
    """
    lines = markdown.split("\n")
    end = split_frontmatter(lines)
    if end is None:
        header = ["---", "status: accepted", "related_specs:"]
        header.extend(f"  - {path}" for path in spec_paths)
        header.append("---")
        body = lines if not lines or lines[0] == "" else ["", *lines]
        return "\n".join(header + body)
    key_index = next(
        (
            index
            for index in range(1, end)
            if (match := _FRONTMATTER_KEY.match(lines[index])) is not None
            and match.group(1) == "related_specs"
        ),
        None,
    )
    if key_index is None:
        block = ["related_specs:", *(f"  - {path}" for path in spec_paths)]
        lines[end:end] = block
        return "\n".join(lines)
    key_match = _FRONTMATTER_KEY.match(lines[key_index])
    inline = key_match.group(2).strip() if key_match is not None else ""
    if inline.startswith("["):
        raw_items = _parse_flow_list(inline)
        existing = [_unquote(item) for item in raw_items]
        missing = [path for path in spec_paths if path not in existing]
        if not missing:
            return markdown
        lines[key_index] = "related_specs: [" + ", ".join([*raw_items, *missing]) + "]"
        return "\n".join(lines)
    if inline:
        lines[key_index] = "related_specs:"
    item_indexes: list[int] = []
    existing: list[str] = []
    indent = "  "
    index = key_index + 1
    while index < end:
        item = _LIST_ITEM.match(lines[index])
        if item is None:
            break
        if not item_indexes:
            indent = item.group(1)
        item_indexes.append(index)
        existing.append(_unquote(item.group(2)))
        index += 1
    missing = [path for path in spec_paths if path not in existing]
    if not missing:
        return markdown
    insert_at = item_indexes[-1] + 1 if item_indexes else key_index + 1
    lines[insert_at:insert_at] = [f"{indent}- {path}" for path in missing]
    return "\n".join(lines)


def atomic_write_text(path: Path, content: str) -> None:
    """Write ``content`` to ``path`` via ``mkstemp`` + ``os.replace``."""
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp_name = tempfile.mkstemp(dir=path.parent, prefix=f".{path.name}.", suffix=".tmp")
    try:
        with os.fdopen(fd, "w", encoding="utf-8", newline="\n") as handle:
            handle.write(content)
            handle.flush()
            os.fsync(handle.fileno())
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
    adrs: Sequence[AdrRecord],
    dry_run: bool = False,
) -> list[Path]:
    """Write the spec and its ADRs; with ``dry_run`` only compute the planned paths.

    New ADRs get ``max existing number + 1`` and the template. An ADR whose
    ``existing_adr_path`` exists on disk is updated in place: only the missing
    ``related_specs`` entries are added to its frontmatter, the body is preserved.
    """
    spec_path = safe_target(repo_root, Path(config.spec_dir), target_spec_path)
    adr_dir = safe_target(repo_root, Path(config.adr_dir), config.adr_dir)
    planned: list[Path] = [spec_path]
    writes: list[tuple[Path, str]] = []
    next_number = next_adr_number(adr_dir)
    for adr in adrs:
        if adr.existing_adr_path:
            existing = safe_target(repo_root, Path(config.adr_dir), adr.existing_adr_path)
            if existing.is_file():
                original = existing.read_text(encoding="utf-8")
                writes.append((existing, merge_adr_related_specs(original, adr.related_specs)))
                planned.append(existing)
                continue
        number = next_number
        next_number += 1
        adr_id = f"ADR-{number:04d}"
        slug = sanitize_slug(adr.slug or adr.title)
        path = adr_dir / f"{number:04d}-{slug}.md"
        writes.append((path, render_adr_markdown(adr, adr_id=adr_id)))
        planned.append(path)
    if dry_run:
        return planned
    content = spec_markdown if spec_markdown.endswith("\n") else spec_markdown + "\n"
    atomic_write_text(spec_path, content)
    for path, body in writes:
        atomic_write_text(path, body)
    return planned
