"""``claude -p --output-format json --json-schema`` runner backend."""

import asyncio
import contextlib
import json
import os
import shutil
import subprocess
from collections.abc import Mapping, Sequence
from pathlib import Path
from typing import Any

from pydantic import BaseModel, ValidationError

from spec_harness.config import validate_model
from spec_harness.runners.base import RunnerError, RunnerResult, RunnerUsage

READ_ONLY_TOOLS = "Read,Grep,Glob"
MIN_TURNS = 5


async def _terminate(proc: asyncio.subprocess.Process) -> None:
    """Kill ``proc`` and reap it; safe to call on an already-exited process."""
    with contextlib.suppress(ProcessLookupError):
        proc.kill()
    await proc.wait()


def _as_int(value: object) -> int:
    return value if isinstance(value, int) and not isinstance(value, bool) else 0


def _as_float(value: object) -> float:
    return float(value) if isinstance(value, int | float) and not isinstance(value, bool) else 0.0


class ClaudeCliRunner:
    """Runs the local ``claude`` CLI in print mode and validates its structured output."""

    def __init__(
        self,
        *,
        cli_path: str | None = None,
        timeout_sec: float = 300.0,
        extra_args: Sequence[str] = (),
    ) -> None:
        self._cli_path = cli_path
        self._timeout_sec = timeout_sec
        self._extra_args = tuple(extra_args)

    def resolve_binary(self) -> str:
        """Return the CLI path, preferring ``cli_path`` over a PATH lookup."""
        if self._cli_path:
            return str(Path(self._cli_path).expanduser().absolute())
        found = shutil.which("claude")
        if found is None:
            raise RunnerError(
                "claude CLI not found on PATH; install it or set runner.options.cli_path"
            )
        return str(Path(found).absolute())

    def build_command(
        self,
        *,
        binary: str,
        model: str,
        schema: str,
        system_prompt: str,
        read_only_tools: bool,
        max_turns: int,
    ) -> list[str]:
        """Build the argv for one structured call."""
        return [
            binary,
            "-p",
            "--model",
            model,
            "--output-format",
            "json",
            "--json-schema",
            schema,
            "--tools",
            READ_ONLY_TOOLS if read_only_tools else "",
            "--max-turns",
            str(max(max_turns, MIN_TURNS)),
            "--permission-mode",
            "dontAsk",
            "--no-session-persistence",
            "--setting-sources",
            "",
            "--disable-slash-commands",
            "--strict-mcp-config",
            "--system-prompt",
            system_prompt,
            *self._extra_args,
        ]

    @staticmethod
    def build_env(base: Mapping[str, str]) -> dict[str, str]:
        """Copy ``base`` without ``CLAUDECODE`` so nested sessions can start."""
        env = dict(base)
        env.pop("CLAUDECODE", None)
        return env

    @staticmethod
    def _extract_result(payload: object, stdout: str, stderr: str) -> dict[str, Any]:
        if isinstance(payload, list):
            payload = next(
                (
                    item
                    for item in reversed(payload)
                    if isinstance(item, dict) and item.get("type") == "result"
                ),
                None,
            )
        if not isinstance(payload, dict):
            raise RunnerError(
                "claude CLI output has no result object", raw_stdout=stdout, raw_stderr=stderr
            )
        if payload.get("is_error") or payload.get("structured_output") is None:
            detail = payload.get("result") or payload.get("subtype") or "is_error"
            raise RunnerError(
                f"claude CLI returned no structured output ({detail})",
                raw_stdout=stdout,
                raw_stderr=stderr,
            )
        return payload

    async def run_structured[T: BaseModel](
        self,
        *,
        response_model: type[T],
        system_prompt: str,
        user_prompt: str,
        model: str,
        read_only_tools: bool = False,
        cwd: Path | None = None,
        max_turns: int = 5,
    ) -> RunnerResult[T]:
        try:
            model = validate_model(model, name="model")
        except ValueError as exc:
            raise RunnerError(f"Invalid model alias: {exc}") from exc
        binary = self.resolve_binary()
        schema = json.dumps(response_model.model_json_schema())
        command = self.build_command(
            binary=binary,
            model=model,
            schema=schema,
            system_prompt=system_prompt,
            read_only_tools=read_only_tools,
            max_turns=max_turns,
        )
        try:
            proc = await asyncio.create_subprocess_exec(
                *command,
                cwd=cwd,
                env=self.build_env(os.environ),
                stdin=subprocess.PIPE,
                stdout=subprocess.PIPE,
                stderr=subprocess.PIPE,
            )
        except OSError as exc:
            raise RunnerError(f"Failed to start claude CLI: {exc}") from exc
        try:
            stdout_b, stderr_b = await asyncio.wait_for(
                proc.communicate(user_prompt.encode("utf-8")), timeout=self._timeout_sec
            )
        except TimeoutError:
            await _terminate(proc)
            raise RunnerError(f"claude CLI timed out after {self._timeout_sec}s") from None
        except BaseException:
            await _terminate(proc)  # cancellation must not leave the CLI running
            raise
        if not isinstance(stdout_b, bytes) or not isinstance(stderr_b, bytes):
            await _terminate(proc)
            raise RunnerError("claude CLI produced non-byte output")
        stdout = stdout_b.decode("utf-8", errors="replace")
        stderr = stderr_b.decode("utf-8", errors="replace")
        if proc.returncode != 0:
            raise RunnerError(
                f"claude CLI exited with status {proc.returncode}",
                raw_stdout=stdout,
                raw_stderr=stderr,
            )
        try:
            payload = json.loads(stdout)
        except json.JSONDecodeError as exc:
            raise RunnerError(
                f"claude CLI output is not JSON: {exc}", raw_stdout=stdout, raw_stderr=stderr
            ) from exc
        result = self._extract_result(payload, stdout, stderr)
        try:
            output = response_model.model_validate(result["structured_output"])
        except ValidationError as exc:
            raise RunnerError(
                f"Structured output failed validation: {exc}",
                raw_stdout=stdout,
                raw_stderr=stderr,
            ) from exc
        usage_raw = result.get("usage")
        usage_map: Mapping[str, object] = usage_raw if isinstance(usage_raw, dict) else {}
        return RunnerResult(
            output=output,
            usage=RunnerUsage(
                input_tokens=_as_int(usage_map.get("input_tokens")),
                output_tokens=_as_int(usage_map.get("output_tokens")),
                cost_usd=_as_float(result.get("total_cost_usd")),
            ),
            raw_stdout=stdout,
            raw_stderr=stderr,
        )
