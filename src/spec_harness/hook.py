"""PreToolUse hook: block direct edits to specs so ``spec-harness run`` does the writing.

Standard library only and fast to start; this module never imports pydantic.
"""

import re
import sys
from collections.abc import Mapping
from pathlib import Path

from spec_harness.config import DEFAULT_SPEC_DIR, HarnessConfig, find_config_path, load_config
from spec_harness.hosts.base import HookEvent, HookResponse
from spec_harness.hosts.registry import create_host

RUN_EXAMPLE = 'spec-harness run --spec "{target}" --instruction-file /tmp/spec_instruction.md'

BLOCK_MESSAGE = f"""\
Direct edits to design specs are blocked. Specs are generated as Timeless Snapshots.
Write your instruction to /tmp/spec_instruction.md, then run:
  {RUN_EXAMPLE}
"""

WRITE_COMMAND = re.compile(
    r">>?|\btee\b|\bsed\s+-i\b|\bperl\s+-i\b|\bmv\b|\bcp\b|\bpython3?\s+-c\b"
)


def _spec_dir_pattern(spec_dir: str) -> re.Pattern[str]:
    return re.compile(rf"(?<![\w-]){re.escape(spec_dir)}(?=[/\s\"']|$)")


def _deny(target: str) -> HookResponse:
    return HookResponse(exit_code=2, stderr=BLOCK_MESSAGE.format(target=target))


def decide(event: HookEvent, *, repo_root: Path, config: HarnessConfig) -> HookResponse | None:
    """Return a deny response when ``event`` must be blocked, otherwise ``None``."""
    if event.kind == "write_file":
        target = Path(event.target_path)
        if not target.is_absolute():
            target = repo_root / target
        target = target.resolve()
        spec_root = (repo_root / config.spec_dir).resolve()
        if target.suffix == ".md" and target.is_relative_to(spec_root):
            try:
                shown = target.relative_to(repo_root).as_posix()
            except ValueError:
                shown = str(target)
            return _deny(shown)
        return None
    if event.kind == "shell_command":
        if "spec-harness" in event.command:
            return None
        if _spec_dir_pattern(config.spec_dir).search(event.command) and WRITE_COMMAND.search(
            event.command
        ):
            return _deny(f"{config.spec_dir}/<name>.md")
        return None
    return None


def run_hook(
    *,
    host: str,
    repo_root: Path,
    raw_input: str | None = None,
    environ: Mapping[str, str] | None = None,
) -> int:
    """Execute the hook for ``repo_root`` and return the process exit code."""
    root = repo_root.resolve()
    config_path = find_config_path(root)
    if config_path is None and not (root / DEFAULT_SPEC_DIR).is_dir():
        return 0  # unrelated repository: global installs must stay harmless
    if raw_input is None:
        if sys.stdin.isatty():  # interactive use: nothing to judge
            return 0
        raw_input = sys.stdin.read()
    if not raw_input.strip():
        return 0
    config = load_config(root, config_path=config_path, environ=environ)
    adapter = create_host(host)
    try:
        event = adapter.parse_hook_input(raw_input)
    except ValueError:
        return 0  # never block on input we do not understand
    denied = decide(event, repo_root=root, config=config)
    response = adapter.format_allow() if denied is None else denied
    if response.stdout:
        sys.stdout.write(response.stdout)
    if response.stderr:
        sys.stderr.write(response.stderr)
    return response.exit_code
