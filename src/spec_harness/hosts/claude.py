"""Claude Code host adapter: hook I/O, SKILL.md placement and ``settings.json`` merge."""

import json
from importlib.resources import files
from pathlib import Path
from typing import Any

from spec_harness.hosts.base import (
    HookEvent,
    HookResponse,
    OtherToolEvent,
    ShellCommandEvent,
    WriteFileEvent,
)
from spec_harness.persist import atomic_write_text

SKILL_NAME = "stateless-spec-writer"
SKILL_DIR = Path(".claude/skills") / SKILL_NAME
SETTINGS_PATH = Path(".claude/settings.json")
HOOK_MATCHER = "Write|Edit|MultiEdit|Bash"
HOOK_COMMAND = "spec-harness hook --host claude"


def read_skill_template() -> str:
    """Return the bundled skill (``assets/stateless-spec-writer/SKILL.md``).

    The same file is what ``npx skills add <this repository>`` discovers, so the skill
    placed by ``init`` and the skill installed through the Agent Skills CLI never diverge.
    """
    resource = files("spec_harness.assets").joinpath(SKILL_NAME, "SKILL.md")
    return resource.read_text(encoding="utf-8")


def load_settings(path: Path) -> dict[str, Any]:
    """Load ``settings.json`` if present; invalid JSON is a hard error (never destroys it)."""
    if not path.is_file():
        return {}
    text = path.read_text(encoding="utf-8")
    if not text.strip():
        return {}
    try:
        data = json.loads(text)
    except json.JSONDecodeError as exc:
        raise ValueError(f"{path} is not valid JSON ({exc}); fix or remove it before init") from exc
    if not isinstance(data, dict):
        raise ValueError(f"{path} must contain a JSON object")
    return data


def _has_our_hook(entry: object) -> bool:
    if not isinstance(entry, dict) or entry.get("matcher") != HOOK_MATCHER:
        return False
    hooks = entry.get("hooks")
    if not isinstance(hooks, list):
        return False
    return any(isinstance(hook, dict) and hook.get("command") == HOOK_COMMAND for hook in hooks)


def merge_settings(settings: dict[str, Any]) -> tuple[dict[str, Any], bool]:
    """Add the PreToolUse hook unless present; returns ``(settings, already_present)``."""
    hooks = settings.setdefault("hooks", {})
    if not isinstance(hooks, dict):
        raise ValueError("settings.json: 'hooks' must be an object")
    pre_tool_use = hooks.setdefault("PreToolUse", [])
    if not isinstance(pre_tool_use, list):
        raise ValueError("settings.json: 'hooks.PreToolUse' must be an array")
    if any(_has_our_hook(entry) for entry in pre_tool_use):
        return settings, True
    pre_tool_use.append(
        {"matcher": HOOK_MATCHER, "hooks": [{"type": "command", "command": HOOK_COMMAND}]}
    )
    return settings, False


class ClaudeHost:
    """Claude Code integration."""

    name = "claude"

    def parse_hook_input(self, raw: str) -> HookEvent:
        """Normalise a Claude Code PreToolUse JSON payload."""
        data = json.loads(raw)
        if not isinstance(data, dict):
            raise ValueError("Hook input must be a JSON object")
        tool_name = data.get("tool_name")
        tool_input = data.get("tool_input", {})
        if not isinstance(tool_name, str) or not isinstance(tool_input, dict):
            raise ValueError("Hook input must have a tool name and tool_input object")
        if tool_name in ("Write", "Edit", "MultiEdit"):
            path = tool_input.get("file_path")
            if not isinstance(path, str):
                raise ValueError("file_path must be a string")
            return WriteFileEvent(tool_name=tool_name, target_path=path)
        if tool_name == "Bash":
            command = tool_input.get("command")
            if not isinstance(command, str):
                raise ValueError("command must be a string")
            return ShellCommandEvent(tool_name=tool_name, command=command)
        return OtherToolEvent(tool_name=tool_name)

    def format_allow(self, message: str = "") -> HookResponse:
        return HookResponse(exit_code=0, stdout=message)

    def format_deny(self, message: str) -> HookResponse:
        return HookResponse(exit_code=2, stderr=message)

    def install(self, *, repo_root: Path, global_install: bool) -> list[Path]:
        """Place SKILL.md and merge the hook into settings.json (project or ``~/.claude``)."""
        base = Path.home() if global_install else repo_root
        skill_path = base / SKILL_DIR / "SKILL.md"
        atomic_write_text(skill_path, read_skill_template())
        settings_path = base / SETTINGS_PATH
        settings, already_present = merge_settings(load_settings(settings_path))
        if not already_present:
            atomic_write_text(
                settings_path, json.dumps(settings, indent=2, ensure_ascii=False) + "\n"
            )
        return [skill_path, settings_path]
