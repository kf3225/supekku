"""Host (calling-agent) integrations. Hook code depends on :class:`HostAdapter` only."""

from spec_harness.hosts.base import HookEvent, HookResponse, HostAdapter

__all__ = ["HookEvent", "HookResponse", "HostAdapter"]
