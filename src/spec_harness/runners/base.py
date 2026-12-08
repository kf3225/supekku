"""Runner abstractions: the pipeline talks to this Protocol, never to a specific CLI."""

from dataclasses import dataclass, field
from pathlib import Path
from typing import Protocol

from pydantic import BaseModel


@dataclass(frozen=True)
class RunnerUsage:
    """Token and cost accounting for one runner call."""

    input_tokens: int = 0
    output_tokens: int = 0
    cost_usd: float = 0.0

    def __add__(self, other: RunnerUsage) -> RunnerUsage:
        return RunnerUsage(
            input_tokens=self.input_tokens + other.input_tokens,
            output_tokens=self.output_tokens + other.output_tokens,
            cost_usd=self.cost_usd + other.cost_usd,
        )

    def as_dict(self) -> dict[str, float]:
        return {
            "input_tokens": self.input_tokens,
            "output_tokens": self.output_tokens,
            "cost_usd": self.cost_usd,
        }


@dataclass(frozen=True)
class RunnerResult[T: BaseModel]:
    """Validated structured output plus raw process output for debugging."""

    output: T
    usage: RunnerUsage = field(default_factory=RunnerUsage)
    raw_stdout: str = ""
    raw_stderr: str = ""


class RunnerError(RuntimeError):
    """A runner call failed; raw outputs are attached so callers can save them."""

    def __init__(self, message: str, *, raw_stdout: str = "", raw_stderr: str = "") -> None:
        super().__init__(message)
        self.raw_stdout = raw_stdout
        self.raw_stderr = raw_stderr


class AgentRunner(Protocol):
    """Execution backend contract. ``read_only_tools`` keeps the tool names backend-specific."""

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
    ) -> RunnerResult[T]: ...
