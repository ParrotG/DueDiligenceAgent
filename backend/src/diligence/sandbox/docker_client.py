"""Hardened Docker sandbox client.

The Agents SDK ``DockerSandboxClient`` creates one container per sandbox session but does
not expose resource limits. This subclass re-implements ``_create_container`` to add:

* memory / CPU / process-count limits,
* ``no-new-privileges`` and dropped Linux capabilities,
* a recognisable container name and labels (for cleanup and auditing),
* no automatic image pulls: the sandbox image must be built locally
  (``docker compose build sandbox``) so that we never run an unexpected image.
"""

from __future__ import annotations

import uuid
from typing import Literal

from agents.sandbox.manifest import Manifest
from agents.sandbox.sandboxes.docker import (
    DockerSandboxClient,
    _build_docker_volume_mounts,
    _validate_docker_manifest,
)


class SandboxImageMissing(RuntimeError):
    pass


class HardenedDockerSandboxClient(DockerSandboxClient):
    def __init__(
        self,
        *,
        docker_client,
        memory: str = "1g",
        cpus: float = 1.0,
        pids_limit: int = 256,
        name_prefix: str = "diligence-sbx",
    ) -> None:
        super().__init__(docker_client=docker_client)
        self.memory = memory
        self.cpus = cpus
        self.pids_limit = pids_limit
        self.name_prefix = name_prefix

    async def _create_container(
        self,
        image: str,
        *,
        manifest: Manifest | None = None,
        exposed_ports: tuple[int, ...] = (),
        network_mode: Literal["none"] | None = None,
        session_id: uuid.UUID | None = None,
        labels: dict[str, str] | None = None,
    ):
        if manifest is not None:
            _validate_docker_manifest(manifest)
        if not self.image_exists(image):
            raise SandboxImageMissing(
                f"sandbox image {image!r} not found; build it with `docker compose build sandbox` "
                f"(or `docker build -t {image} sandbox/`)"
            )
        environment = await manifest.environment.resolve() if manifest is not None else None
        create_kwargs: dict[str, object] = {
            "entrypoint": ["tail"],
            "command": ["-f", "/dev/null"],
            "image": image,
            "detach": True,
            "environment": environment,
            "name": f"{self.name_prefix}-{(session_id or uuid.uuid4()).hex[:12]}",
            "labels": labels or {},
            # --- hardening ---
            "mem_limit": self.memory,
            "memswap_limit": self.memory,
            "nano_cpus": int(self.cpus * 1_000_000_000),
            "pids_limit": self.pids_limit,
            "security_opt": ["no-new-privileges"],
            "cap_drop": ["ALL"],
            "cap_add": ["CHOWN", "DAC_OVERRIDE", "FOWNER", "SETUID", "SETGID", "KILL"],
        }
        if network_mode is not None:
            create_kwargs["network_mode"] = network_mode
        if manifest is not None:
            mounts = _build_docker_volume_mounts(manifest, session_id=session_id)
            if mounts:
                create_kwargs["mounts"] = mounts
        if exposed_ports:
            create_kwargs["ports"] = {f"{p}/tcp": ("127.0.0.1", None) for p in exposed_ports}
        return self.docker_client.containers.create(**create_kwargs)
