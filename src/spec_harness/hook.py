"""PreToolUse hook: block direct edits to specs so ``spec-harness run`` does the writing.

Standard library only and fast to start; this module never imports pydantic. Decisions are
made as :class:`HookDecision` values and rendered by the host adapter, so the policy here is
independent of the calling agent.
"""

import re
import shlex
import sys
from collections.abc import Iterator, Mapping, Sequence
from itertools import pairwise
from pathlib import Path, PurePosixPath
from typing import assert_never

from spec_harness.config import DEFAULT_SPEC_DIR, HarnessConfig, find_config_path, load_config
from spec_harness.hosts.base import (
    Allow,
    Deny,
    HookDecision,
    HookEvent,
    OtherToolEvent,
    ShellCommandEvent,
    WriteFileEvent,
)
from spec_harness.hosts.registry import create_host

RUN_EXAMPLE = 'spec-harness run --spec "{target}" --instruction-file /tmp/spec_instruction.md'

BLOCK_MESSAGE = (
    """\
Direct edits to design specs are blocked. Specs are generated as Timeless Snapshots.
Write your instruction to /tmp/spec_instruction.md, then run:
  """
    + RUN_EXAMPLE
    + "\n"
)

_SHELL_TOKEN = re.compile(
    r"#[^\n]*|(?P<redirect>>\||&?>>?|<>|<<<|<<?)|(?P<break>[;|&()\n]+)|"
    r"(?P<word>(?:\\[\s\S]|'[^']*'|\"(?:\\[\s\S]|[^\"\\])*\"|[^\s\\'\";|&()<>])+)"
)
_ASSIGNMENT = re.compile(r"[A-Za-z_][A-Za-z_0-9]*=")
_OUTPUT_REDIRECTS = frozenset({">", ">>", ">|", "&>", "&>>", "<>"})


def _shell_segments(command: str) -> Iterator[list[tuple[str, str]]]:
    # Keep operators separate from quoted arguments, without evaluating shell expansions.
    segment: list[tuple[str, str]] = []
    for token in _SHELL_TOKEN.finditer(command):
        match token.lastgroup:
            case "break":
                if segment:
                    yield segment
                segment = []
            case "redirect":
                segment.append(("redirect", token.group()))
            case "word":
                segment.append(("word", shlex.split(token.group())[0]))
    if segment:
        yield segment


def _is_writer(args: Sequence[str]) -> bool:
    if not args:
        return False
    name = PurePosixPath(args[0]).name
    match name:
        case "tee" | "mv" | "cp":
            return True
        case "sed" | "perl":
            return any(arg.startswith("-i") for arg in args[1:])
        case "python" | "python3" | "bash" | "sh" | "zsh":
            return "-c" in args[1:]
        case _:
            return False


def _writes_to_spec_dir(segment: Sequence[tuple[str, str]], spec_dir: re.Pattern[str]) -> bool:
    for (kind, value), (next_kind, path) in pairwise(segment):
        if (
            kind == "redirect"
            and value in _OUTPUT_REDIRECTS
            and next_kind == "word"
            and spec_dir.search(path)
        ):
            return True
    words = [value for kind, value in segment if kind == "word"]
    start = next((i for i, word in enumerate(words) if not _ASSIGNMENT.match(word)), len(words))
    args = words[start:]
    return _is_writer(args) and any(spec_dir.search(arg) for arg in args[1:])


def _decide_write(event: WriteFileEvent, *, repo_root: Path, config: HarnessConfig) -> HookDecision:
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
        return Deny(target=shown, message=BLOCK_MESSAGE.format(target=shown))
    return Allow()


def _decide_shell(event: ShellCommandEvent, *, config: HarnessConfig) -> HookDecision:
    """Catch common writes to literal spec paths, not arbitrary shell behaviour."""
    spec_dir = re.compile(rf"(?<![\w-]){re.escape(config.spec_dir)}(?=/|$)")
    if any(_writes_to_spec_dir(part, spec_dir) for part in _shell_segments(event.command)):
        shown = f"{config.spec_dir}/<name>.md"
        return Deny(target=shown, message=BLOCK_MESSAGE.format(target=shown))
    return Allow()


def decide(event: HookEvent, *, repo_root: Path, config: HarnessConfig) -> HookDecision:
    """Decide whether ``event`` may proceed. The ``match`` is exhaustive over ``HookEvent``."""
    match event:
        case WriteFileEvent():
            return _decide_write(event, repo_root=repo_root, config=config)
        case ShellCommandEvent():
            return _decide_shell(event, config=config)
        case OtherToolEvent():
            return Allow()
        case _:
            assert_never(event)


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
    config = load_config(root, environ=environ)
    adapter = create_host(host)
    try:
        event = adapter.parse_hook_input(raw_input)
    except ValueError:
        return 0  # never block on input we do not understand
    decision = decide(event, repo_root=root, config=config)
    match decision:
        case Allow():
            response = adapter.format_allow()
        case Deny(message=message):
            response = adapter.format_deny(message)
        case _:
            assert_never(decision)
    if response.stdout:
        sys.stdout.write(response.stdout)
    if response.stderr:
        sys.stderr.write(response.stderr)
    return response.exit_code
