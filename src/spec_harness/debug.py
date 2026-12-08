"""``--debug-dir`` trace recorder.

With ``debug_dir=None`` every method is a no-op and no directory is created. Otherwise the
run trace is written incrementally, so a crash or an exhausted retry still leaves every
artifact produced so far.
"""

import json
import re
from collections.abc import Mapping, Sequence
from dataclasses import fields, is_dataclass
from difflib import unified_diff
from pathlib import Path

from spec_harness.config import HarnessConfig

_SAFE_NAME = re.compile(r"[^A-Za-z0-9_-]+")


def unified_diff_text(a: str, b: str, *, fromfile: str, tofile: str) -> str:
    """Unified diff of ``a`` -> ``b`` with explicit ``fromfile`` / ``tofile`` headers."""
    return "".join(
        unified_diff(
            a.splitlines(keepends=True),
            b.splitlines(keepends=True),
            fromfile=fromfile,
            tofile=tofile,
        )
    )


def _jsonable(value: object) -> object:
    if isinstance(value, Mapping):
        return {str(key): _jsonable(item) for key, item in value.items()}
    if isinstance(value, list | tuple | set):
        return [_jsonable(item) for item in value]
    if isinstance(value, Path):
        return str(value)
    if is_dataclass(value) and not isinstance(value, type):
        return {field.name: _jsonable(getattr(value, field.name)) for field in fields(value)}
    return value


def _dumps(data: object) -> str:
    return json.dumps(_jsonable(data), indent=2, ensure_ascii=False, default=str) + "\n"


def _safe(name: str) -> str:
    return _SAFE_NAME.sub("_", name.strip()) or "unnamed"


def _table_cell(value: object) -> str:
    text = str(value).replace("|", "\\|").replace("\r\n", "\n").replace("\n", "<br>").strip()
    return text or "(empty)"


def render_edit_log_markdown(entries: Sequence[Mapping[str, object]]) -> str:
    """Render edit log entries as a Markdown table that can be pasted into a PR description."""
    counts: dict[str, int] = {}
    for entry in entries:
        action = str(entry.get("action", ""))
        counts[action] = counts.get(action, 0) + 1
    breakdown = ", ".join(f"{action}: {count}" for action, count in sorted(counts.items()))
    lines = [
        "# Edit log",
        "",
        f"{len(entries)} entries ({breakdown})" if entries else "No entries.",
        "",
        "| Action | Before | After | Reason |",
        "| --- | --- | --- | --- |",
    ]
    for entry in entries:
        action = _table_cell(entry.get("action"))
        before = _table_cell(entry.get("before_excerpt"))
        after = _table_cell(entry.get("after_target"))
        reason = _table_cell(entry.get("reason"))
        lines.append(f"| `{action}` | {before} | {after} | {reason} |")
    return "\n".join(lines) + "\n"


class DebugRecorder:
    """Writes ``input.json``, ``scout_report.json``, ``raw/``, ``attempts/`` and ``summary.json``.

    Also renders ``edit_log.md`` for the final bundle.
    """

    def __init__(self, debug_dir: Path | None) -> None:
        self.debug_dir = debug_dir
        self._raw_calls = 0
        if debug_dir is not None:
            (debug_dir / "raw").mkdir(parents=True, exist_ok=True)
            (debug_dir / "attempts").mkdir(parents=True, exist_ok=True)

    @property
    def enabled(self) -> bool:
        return self.debug_dir is not None

    def _write(self, relative: Path, content: str) -> None:
        if self.debug_dir is None:
            return
        path = self.debug_dir / relative
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(content, encoding="utf-8")

    def record_input(
        self, *, spec_path: str, instruction: str, hints: Sequence[str], config: HarnessConfig
    ) -> None:
        self._write(
            Path("input.json"),
            _dumps(
                {
                    "spec_path": spec_path,
                    "instruction": instruction,
                    "hints": list(hints),
                    "config": config,
                }
            ),
        )

    def record_scout_report(self, report: Mapping[str, object]) -> None:
        self._write(Path("scout_report.json"), _dumps(report))

    def record_raw(self, label: str, *, stdout: str, stderr: str = "") -> None:
        """Save raw output under ``raw/NN_<label>_stdout.txt`` (stderr only when non-empty)."""
        if self.debug_dir is None:
            return
        self._raw_calls += 1
        prefix = f"{self._raw_calls:02d}_{_safe(label)}"
        self._write(Path("raw") / f"{prefix}_stdout.txt", stdout)
        if stderr.strip():
            self._write(Path("raw") / f"{prefix}_stderr.txt", stderr)

    def record_attempt(
        self,
        name: str,
        *,
        spec_markdown: str | None = None,
        bundle: object | None = None,
        review: object | None = None,
        lint_report: str | None = None,
        diff: str | None = None,
    ) -> None:
        """Save one Writer / Reviewer attempt under ``attempts/``."""
        if self.debug_dir is None:
            return
        safe = _safe(name)
        base = Path("attempts")
        if spec_markdown is not None:
            self._write(base / f"{safe}_spec.md", spec_markdown)
        if bundle is not None:
            self._write(base / f"{safe}_bundle.json", _dumps(bundle))
        if review is not None:
            self._write(base / f"{safe}_review.json", _dumps(review))
        if lint_report is not None:
            self._write(base / f"{safe}_lint.txt", lint_report)
        if diff is not None:
            self._write(base / f"{safe}_diff.patch", diff)

    def record_summary(self, summary: Mapping[str, object]) -> None:
        self._write(Path("summary.json"), _dumps(summary))

    def record_edit_log(self, entries: Sequence[Mapping[str, object]]) -> None:
        """Write ``edit_log.md`` (PR-ready Markdown table) for the final bundle."""
        self._write(Path("edit_log.md"), render_edit_log_markdown(entries))
