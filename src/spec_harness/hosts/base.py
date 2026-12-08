"""Host adapters translate between tool events, decisions, and host-specific responses."""

from dataclasses import dataclass
from pathlib import Path
from typing import Protocol


@dataclass(frozen=True)
class WriteFileEvent:
    """The agent is about to create or modify ``target_path``."""

    tool_name: str
    target_path: str


@dataclass(frozen=True)
class ShellCommandEvent:
    """The agent is about to run ``command`` in a shell."""

    tool_name: str
    command: str


@dataclass(frozen=True)
class OtherToolEvent:
    """Any tool the harness does not police."""

    tool_name: str


type HookEvent = WriteFileEvent | ShellCommandEvent | OtherToolEvent


@dataclass(frozen=True)
class Allow:
    """Let the tool call proceed."""


@dataclass(frozen=True)
class Deny:
    """Block the tool call; ``message`` is fed back to the model by the host."""

    target: str
    message: str


type HookDecision = Allow | Deny


@dataclass(frozen=True)
class HookResponse:
    """Process responses in the selected host's hook protocol."""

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
