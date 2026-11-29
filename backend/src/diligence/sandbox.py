"""Execution sandbox for agents (shell / python / file work).

Backends (``[sandbox] backend`` in ``config.toml``):

* ``none``        sandbox disabled; researchers only get web/library tools.
* ``unix_local``  Agents SDK ``UnixLocalSandboxClient``: commands run on the
                  host inside a per-agent workspace directory with a scrubbed
                  environment. **No OS isolation** – development only.
* ``docker``      Agents SDK ``DockerSandboxClient``: every agent run gets a
                  separate, short-lived container (``network_mode=none`` by
                  default), so commands influenced by untrusted web content
                  cannot reach the network or the backend's secrets.

Each agent run receives a fresh workspace containing a read-only snapshot of
the case's shared document library under ``library/``; work files written by
the agent go to ``work/`` (persisted for ``unix_local``).
"""

from __future__ import annotations

from pathlib import Path

from .config import SandboxSettings

SANDBOX_INSTRUCTIONS = """
## Sandbox
You have a sandboxed shell (`exec_command`). The workspace contains `library/` (a snapshot of
archived sources as S#.txt plus S#.json metadata) and `work/` for your own scripts and notes.
Use it only when computation helps (parsing tables, comparing numbers, scanning many sources with
grep/python). The sandbox has no internet access; use the web tools for that.
"""


class SandboxProvider:
    def __init__(self, settings: SandboxSettings):
        self.settings = settings
        self._client = None

    @property
    def enabled(self) -> bool:
        return self.settings.backend != "none"

    def _get_client(self):
        if self._client is not None:
            return self._client
        if self.settings.backend == "unix_local":
            from agents.sandbox.sandboxes import UnixLocalSandboxClient

            # Do not leak API keys or other host secrets into agent-run commands.
            self._client = UnixLocalSandboxClient(inherit_host_environment=False)
        elif self.settings.backend == "docker":
            import docker
            from agents.sandbox.sandboxes import DockerSandboxClient

            self._client = DockerSandboxClient(docker_client=docker.from_env())
        else:
            raise RuntimeError("sandbox backend is 'none'")
        return self._client

    def _options(self):
        if self.settings.backend == "docker":
            from agents.sandbox.sandboxes import DockerSandboxClientOptions

            network = "none" if self.settings.docker_network == "none" else None
            return DockerSandboxClientOptions(
                image=self.settings.docker_image,
                network_mode=network,
                labels={"app": "diligencebrief"},
            )
        from agents.sandbox.sandboxes import UnixLocalSandboxClientOptions

        return UnixLocalSandboxClientOptions()

    def run_config(self, workspace_dir: Path, library_dir: Path):
        """Build a ``SandboxRunConfig`` for one agent run."""
        from agents.run_config import SandboxRunConfig
        from agents.sandbox import Dir, Manifest, SandboxPathGrant
        from agents.sandbox.entries import LocalDir

        library_dir = library_dir.resolve()
        entries = {"library": LocalDir(src=library_dir), "work": Dir()}
        # The SDK only copies host directories that lie under the process cwd or under an
        # explicit grant; grant the case library read-only so it can be materialised.
        grants = (SandboxPathGrant(path=str(library_dir), read_only=True, description="case library"),)
        if self.settings.backend == "unix_local":
            workspace_dir.mkdir(parents=True, exist_ok=True)
            manifest = Manifest(root=str(workspace_dir.resolve()), entries=entries, extra_path_grants=grants)
        else:  # default root /workspace inside the container
            manifest = Manifest(entries=entries, extra_path_grants=grants)
        return SandboxRunConfig(client=self._get_client(), options=self._options(), manifest=manifest)

    def build_agent(self, **agent_kwargs):
        """Create a ``SandboxAgent`` exposing only the shell capability (``exec_command``).

        The filesystem capability's ``apply_patch`` tool requires the Responses API,
        so it is omitted to stay compatible with Chat Completions endpoints.
        """
        from agents.sandbox import SandboxAgent
        from agents.sandbox.capabilities import Shell

        instructions = agent_kwargs.pop("instructions", "") + SANDBOX_INSTRUCTIONS
        return SandboxAgent(capabilities=[Shell()], instructions=instructions, **agent_kwargs)
