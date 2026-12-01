"""Execution sandbox for agents (shell / python / file tools).

Backends (``[sandbox] backend`` in ``config.toml``):

* ``none``        sandbox disabled; researchers only get web/library tools.
* ``docker``      (recommended) one separate, hardened container per agent instance
                  (= per research task, reused across its researcher rounds), created from
                  the ``diligencebrief-sandbox`` image with no network, resource limits and an
                  unprivileged user. ``work/`` is exported to the host when the task ends.
* ``unix_local``  Agents SDK ``UnixLocalSandboxClient``: commands run on the host in the
                  per-agent workspace directory with a scrubbed environment.
                  **No OS isolation** – development only.

Workspace layout inside the sandbox::

    library/   copy of the case's shared document library (S#.txt + S#.json)
    work/      the agent's scratch space (scripts, tables, notes)

Host layout: ``data/cases/<case>/workspaces/<agent-key>/`` (live for unix_local, exported for docker).
If the sandbox cannot be started (Docker unavailable, image missing) the agent runs without
it and a warning event is emitted, so investigations never fail because of the sandbox.
"""

from __future__ import annotations

import logging
import sys
import sysconfig
from collections.abc import AsyncIterator, Callable
from contextlib import asynccontextmanager
from pathlib import Path

from ..config import SandboxSettings
from .tools import WorkspaceTools, sync_library_into

log = logging.getLogger(__name__)

MAX_EXPORT_FILE_BYTES = 5_000_000
MAX_EXPORT_TOTAL_BYTES = 30_000_000


class AgentSandbox:
    """A live sandbox session bound to one agent instance."""

    def __init__(self, *, backend: str, client, session, library_dir: Path, workspace_dir: Path):
        self.backend = backend
        self.client = client
        self.session = session
        self.library_dir = library_dir
        self.workspace_dir = workspace_dir

    def run_config(self):
        """``SandboxRunConfig`` that reuses this live session (the runner will not close it)."""
        from agents.run_config import SandboxRunConfig

        return SandboxRunConfig(session=self.session)

    async def sync_library(self) -> str:
        return await sync_library_into(self.session, self.library_dir)

    async def exec(self, command: str, timeout: float = 60):
        return await self.session.exec(command, timeout=timeout)

    async def export_work(self) -> int:
        """Copy ``work/`` out of a Docker sandbox to the host workspace dir. Returns file count."""
        if self.backend != "docker":
            return 0
        res = await self.session.exec(
            "find", "work", "-type", "f", "-size", f"-{MAX_EXPORT_FILE_BYTES // 1024}k",
            shell=False, timeout=30,
        )
        if res.exit_code != 0:
            return 0
        total, count = 0, 0
        for rel in res.stdout.decode("utf-8", "replace").splitlines():
            rel = rel.strip()
            if not rel or ".." in Path(rel).parts:
                continue
            data = (await self.session.read(Path(rel))).read()
            total += len(data)
            if total > MAX_EXPORT_TOTAL_BYTES:
                break
            dest = self.workspace_dir / rel
            dest.parent.mkdir(parents=True, exist_ok=True)
            dest.write_bytes(data)
            count += 1
        return count

    async def close(self) -> None:
        try:
            await self.export_work()
        except Exception:
            log.exception("sandbox work export failed")
        try:
            await self.session.shutdown()
        finally:
            await self.client.delete(self.session)


class SandboxProvider:
    def __init__(self, settings: SandboxSettings):
        self.settings = settings
        self._client = None

    @property
    def _local_macos(self) -> bool:
        return self.settings.backend == "unix_local" and sys.platform == "darwin"

    @property
    def enabled(self) -> bool:
        return self.settings.backend != "none"

    # ------------------------------------------------------------- clients
    def _get_client(self):
        if self._client is not None:
            return self._client
        if self.settings.backend == "unix_local":
            from agents.sandbox.sandboxes import UnixLocalSandboxClient

            # Do not leak API keys or other host secrets into agent-run commands.
            self._client = UnixLocalSandboxClient(inherit_host_environment=False)
        elif self.settings.backend == "docker":
            import docker

            from .docker_client import HardenedDockerSandboxClient

            self._client = HardenedDockerSandboxClient(
                docker_client=docker.from_env(),
                memory=self.settings.docker_memory,
                cpus=self.settings.docker_cpus,
                pids_limit=self.settings.docker_pids_limit,
            )
        else:
            raise RuntimeError("sandbox backend is 'none'")
        return self._client

    def _options(self):
        if self.settings.backend == "docker":
            from agents.sandbox.sandboxes import DockerSandboxClientOptions

            network = "none" if self.settings.docker_network == "none" else None
            return DockerSandboxClientOptions(
                image=self.settings.docker_image, network_mode=network, labels={"app": "diligencebrief"}
            )
        from agents.sandbox.sandboxes import UnixLocalSandboxClientOptions

        return UnixLocalSandboxClientOptions()

    def _manifest(self, workspace_dir: Path, library_dir: Path):
        from agents.sandbox import Dir, Manifest, SandboxPathGrant
        from agents.sandbox.entries import LocalDir

        library_dir = library_dir.resolve()
        library_dir.mkdir(parents=True, exist_ok=True)
        entries = {"library": LocalDir(src=library_dir), "work": Dir()}
        # The SDK only copies host directories under the process cwd or under an explicit grant.
        # A grant without host_path authorises the copy without bind-mounting anything.
        grants = (SandboxPathGrant(path=str(library_dir), read_only=True, description="case library"),)
        if self.settings.backend == "unix_local":
            if self._local_macos:
                # /usr/bin/python3 is an Xcode launcher. Use the running backend's Python
                # installation and grant read-only access to its runtime dependencies.
                runtime = [Path(sysconfig.get_path("stdlib"))]
                libdir = sysconfig.get_config_var("LIBDIR")
                library = sysconfig.get_config_var("LDLIBRARY")
                if libdir and library and (Path(libdir) / library).is_file():
                    runtime.append(Path(libdir) / library)
                grants += tuple(SandboxPathGrant(path=str(p.resolve()), read_only=True,
                                                description="Python runtime") for p in runtime)
            workspace_dir.mkdir(parents=True, exist_ok=True)
            return Manifest(root=str(workspace_dir.resolve()), entries=entries, extra_path_grants=grants)
        return Manifest(entries=entries, extra_path_grants=grants)  # /workspace inside the container

    # -------------------------------------------------------------- public
    @asynccontextmanager
    async def open(
        self,
        *,
        workspace_dir: Path,
        library_dir: Path,
        on_warning: Callable[[str], None] | None = None,
    ) -> AsyncIterator[AgentSandbox | None]:
        """Start a sandbox for one agent instance; yields ``None`` when disabled/unavailable."""
        if not self.enabled:
            yield None
            return
        try:
            client = self._get_client()
            session = await client.create(manifest=self._manifest(workspace_dir, library_dir), options=self._options())
            await session.start()
        except Exception as exc:
            message = f"sandbox ({self.settings.backend}) unavailable, continuing without it: {exc}"
            log.warning(message)
            if on_warning:
                on_warning(message)
            yield None
            return
        sandbox = AgentSandbox(
            backend=self.settings.backend, client=client, session=session,
            library_dir=library_dir.resolve(), workspace_dir=workspace_dir,
        )
        try:
            yield sandbox
        finally:
            await sandbox.close()

    def build_agent(self, *, library_dir: Path, **agent_kwargs):
        """Create a ``SandboxAgent`` with shell (``exec_command``) + workspace tools.

        The SDK filesystem capability (``apply_patch``) needs the Responses API, so file
        access is provided by :class:`WorkspaceTools` instead (works with any endpoint).
        """
        from agents.sandbox import SandboxAgent
        from agents.sandbox.capabilities import Shell

        capabilities = [
            Shell(),
            WorkspaceTools(library_dir=str(library_dir.resolve()), exec_timeout_s=self.settings.exec_timeout_s,
                           python_executable=str(Path(sys.executable).resolve()) if self._local_macos else "python3"),
        ]
        return SandboxAgent(capabilities=capabilities, **agent_kwargs)
