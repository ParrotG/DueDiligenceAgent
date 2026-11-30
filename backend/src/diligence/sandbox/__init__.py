"""Agent execution sandbox (Docker container per agent instance, or local workspace)."""

from .provider import AgentSandbox, SandboxProvider

__all__ = ["AgentSandbox", "SandboxProvider"]
