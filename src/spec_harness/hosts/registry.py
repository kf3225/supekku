"""Resolve ``host`` names to :class:`HostAdapter` implementations."""

from spec_harness.hosts.base import HostAdapter
from spec_harness.hosts.claude import ClaudeHost


def create_host(name: str) -> HostAdapter:
    """Return the adapter registered for ``name``; unknown names are an error."""
    if name == "claude":
        return ClaudeHost()
    raise ValueError(f"Unknown host {name!r}; expected 'claude'")
