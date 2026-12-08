"""Host (calling-agent) integration contract."""

from dataclasses import dataclass
from pathlib import Path
from typing import Literal, Protocol

HookEventKind = Literal["write_file", "shell_command", "other"]


@dataclass(frozen=True)
class HookEvent:
    """Normalised PreToolUse payload, independent of the host's wire format."""

    kind: HookEventKind
    tool_name: str
    target_path: str = ""
    command: str = ""


@dataclass(frozen=True)
class HookResponse:
    """Hook decision: ``exit_code`` 0 allows, 2 denies with ``stderr`` fed back to the model."""

    exit_code: int = 0
    stdout: str = ""
    stderr: str = ""


class HostAdapter(Protocol):
    """Contract for host-specific hook parsing, response formatting and installation."""

    name: str

    def parse_hook_input(self, raw: str) -> HookEvent: ...

    def format_allow(self, message: str = "") -> HookResponse: ...

    def format_deny(self, message: str) -> HookResponse: ...

    def install(self, *, repo_root: Path, global_install: bool) -> list[Path]: ...
