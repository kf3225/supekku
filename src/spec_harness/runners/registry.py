"""Resolve ``runner.provider`` to an :class:`AgentRunner` implementation."""

from spec_harness.config import HarnessConfig
from spec_harness.runners.base import AgentRunner
from spec_harness.runners.claude_cli import ClaudeCliRunner


def create_runner(config: HarnessConfig) -> AgentRunner:
    """Return the runner named by ``config.runner_provider``; unknown names are an error."""
    if config.runner_provider != "claude-cli":
        raise ValueError(
            f"Unknown runner provider {config.runner_provider!r}; expected 'claude-cli'"
        )
    cli_path = config.runner_options.get("cli_path")
    if cli_path is not None and not isinstance(cli_path, str):
        raise ValueError("runner.options.cli_path must be a string")
    extra = config.runner_options.get("extra_args")
    if extra is not None and not (
        isinstance(extra, list) and all(isinstance(arg, str) for arg in extra)
    ):
        raise ValueError("runner.options.extra_args must be a list of strings")
    return ClaudeCliRunner(
        cli_path=cli_path,
        timeout_sec=config.timeout_sec,
        extra_args=tuple(extra) if isinstance(extra, list) else (),
    )
