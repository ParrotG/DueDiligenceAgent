"""Sandbox tests: workspace tools on unix_local (always) and Docker (when available)."""

from __future__ import annotations

import pytest

from .fakes import stream_from_response
from agents import RunConfig, Runner
from agents.items import ModelResponse
from agents.models.interface import Model, ModelProvider
from agents.testing.model import assistant_message, function_call
from agents.usage import Usage

from diligence.config import SandboxSettings
from diligence.sandbox import SandboxProvider

SCRIPT = [
    ("sync_library", {}),
    ("list_files", {"path": "library", "max_depth": 1}),
    ("run_python", {"code": "print(sum(int(x) for x in open('library/S1.txt').read().split()))", "timeout_s": 30}),
    ("write_file", {"path": "work/out/result.txt", "content": "line1\n", "append": False}),
    ("write_file", {"path": "work/out/result.txt", "content": "line2\n", "append": True}),
    ("read_file", {"path": "work/out/result.txt", "offset": 0, "length": 100}),
    ("write_file", {"path": "library/S1.txt", "content": "tamper", "append": False}),
    ("read_file", {"path": "../../etc/passwd", "offset": 0, "length": 100}),
    ("exec_command", {"cmd": "cat library/S1.txt"}),
]


class ScriptModel(Model):
    def __init__(self):
        self.outputs: list[str] = []
        self.tool_names: list[str] = []

    async def get_response(self, **kw) -> ModelResponse:
        self.tool_names = [t.name for t in kw["tools"]]
        items = kw["input"] if isinstance(kw["input"], list) else []
        self.outputs = [str(i.get("output")) for i in items if isinstance(i, dict) and i.get("type") == "function_call_output"]
        n = len(self.outputs)
        if n < len(SCRIPT):
            name, args = SCRIPT[n]
            out = [function_call(name, args, call_id=f"c{n}")]
        else:
            out = [assistant_message("done")]
        return ModelResponse(output=out, usage=Usage(), response_id=None)

    def stream_response(self, *a, **k):
        return stream_from_response(self, *a, **k)


class ScriptProvider(ModelProvider):
    def __init__(self):
        self.model = ScriptModel()

    def get_model(self, name):
        return self.model


def _docker_ready(image: str) -> bool:
    try:
        import docker

        client = docker.from_env()
        client.ping()
        client.images.get(image)
        return True
    except Exception:
        return False


BACKENDS = [
    "unix_local",
    pytest.param("docker", marks=pytest.mark.skipif(
        not _docker_ready("diligencebrief-sandbox:latest"), reason="Docker or sandbox image unavailable")),
]


@pytest.mark.parametrize("backend", BACKENDS)
async def test_workspace_tools(tmp_path, backend):
    library = tmp_path / "library"
    library.mkdir()
    (library / "S1.txt").write_text("1 2 3 4\n")
    provider = SandboxProvider(SandboxSettings(backend=backend, docker_image="diligencebrief-sandbox:latest"))
    workspace = tmp_path / "workspace"
    async with provider.open(workspace_dir=workspace, library_dir=library) as sbx:
        assert sbx is not None
        (library / "S2.txt").write_text("added later\n")  # must arrive via sync_library
        agent = provider.build_agent(library_dir=library, name="probe", instructions="test", model="m")
        script = ScriptProvider()
        await Runner.run(agent, "go", max_turns=len(SCRIPT) + 2,
                         run_config=RunConfig(model_provider=script, sandbox=sbx.run_config(), tracing_disabled=True))
    out = script.model.outputs
    assert {"exec_command", "run_python", "read_file", "write_file", "list_files", "sync_library"} <= set(script.model.tool_names)
    assert "1 new file" in out[0]
    assert "S1.txt" in out[1] and "S2.txt" in out[1]
    assert "exit_code: 0" in out[2] and "10" in out[2]
    assert "line1\nline2" in out[5]
    assert "read-only" in out[6]
    assert out[7].startswith("Cannot read")       # path escape rejected by the SDK
    assert "1 2 3 4" in out[8]                     # library untouched
    # work/ is available on the host afterwards (live for unix_local, exported for docker)
    assert (workspace / "work" / "out" / "result.txt").read_text() == "line1\nline2\n"


async def test_unavailable_sandbox_degrades_gracefully(tmp_path):
    provider = SandboxProvider(SandboxSettings(backend="docker", docker_image="diligencebrief-no-such-image:0"))
    warnings: list[str] = []
    async with provider.open(workspace_dir=tmp_path / "w", library_dir=tmp_path / "lib", on_warning=warnings.append) as sbx:
        assert sbx is None
    assert warnings and "continuing without it" in warnings[0]
