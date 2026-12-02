"""FastAPI application: REST API, AG-UI endpoints and the built web UI (single user, localhost)."""

from __future__ import annotations

import asyncio
import logging
from contextlib import asynccontextmanager
from pathlib import Path

from fastapi import FastAPI, HTTPException, Request
from fastapi.responses import FileResponse, JSONResponse

from ..config import PROJECT_ROOT
from ..services import Services
from . import a2a, agui_workflow, copilot, memory_api, routes, settings_api
from .runs import RunManager
from .state import case_state

log = logging.getLogger(__name__)


def create_app(services: Services | None = None, *, web_dist: Path | None = None) -> FastAPI:
    owned = services is None

    @asynccontextmanager
    async def lifespan(app: FastAPI):
        svc = app.state.services
        if svc is None:
            svc = Services.create()
            app.state.services = svc
        app.state.runs = RunManager(svc)
        svc.live.state_fn = lambda case_id: case_state(app.state.services, app.state.runs, case_id)
        app.state.approvals = None
        if svc.memory is not None:
            svc.memory.kick()  # nominations left pending by an earlier process
        mcp_task = stop_mcp = None
        if mcp is not None:  # in its own task: the session manager's cancel scope must not cross tasks
            stop_mcp = asyncio.Event()
            ready = asyncio.Event()

            async def serve_mcp():
                async with mcp.session_manager.run():
                    ready.set()
                    await stop_mcp.wait()

            mcp_task = asyncio.create_task(serve_mcp(), name="mcp-session-manager")
            await ready.wait()
        try:
            yield
        finally:
            if mcp_task is not None:
                stop_mcp.set()
                await asyncio.gather(mcp_task, return_exceptions=True)
            await app.state.runs.shutdown()
            if owned:
                await app.state.services.aclose()

    app = FastAPI(title="DiligenceBrief", version="0.2", lifespan=lifespan, docs_url="/api/docs",
                  openapi_url="/api/openapi.json")
    app.state.services = services
    app.include_router(routes.router)
    app.include_router(settings_api.router)
    app.include_router(memory_api.router)
    app.include_router(agui_workflow.router)
    app.include_router(copilot.router)
    app.include_router(a2a.router)

    # The case library over MCP (streamable HTTP). Services may be created later, in the lifespan.
    mcp = None
    settings = services.settings if services is not None else _settings()
    if settings.api.mcp_enabled:
        from ..mcp_server import build_mcp, http_app

        mcp = build_mcp(lambda: app.state.services)
        extra = [settings.api.host] if settings.api.host not in ("", "0.0.0.0", "::") else []
        app.mount("/mcp", http_app(mcp, extra))
        app.add_middleware(_McpPath)

    @app.get("/api/health")
    async def health() -> dict:
        return {"ok": True}

    dist = web_dist or _web_dist(services)
    if dist is not None and (dist / "index.html").is_file():
        index = dist / "index.html"

        @app.get("/{path:path}", include_in_schema=False)
        async def spa(path: str, request: Request):
            if path.startswith("api/"):
                raise HTTPException(404)
            target = (dist / path).resolve()
            if path and dist.resolve() in target.parents and target.is_file():
                return FileResponse(target)
            return FileResponse(index, headers={"Cache-Control": "no-cache"})
    else:
        @app.get("/", include_in_schema=False)
        async def no_ui() -> JSONResponse:
            return JSONResponse({"message": "DiligenceBrief API. Build the web UI with `pnpm build` in frontend/ "
                                            "or run its dev server (`pnpm dev`)."})

    return app


class _McpPath:
    """Pure ASGI middleware: ``/mcp`` and ``/mcp/`` both reach the MCP endpoint (MCP clients use either)."""

    def __init__(self, app):
        self.app = app

    async def __call__(self, scope, receive, send):
        if scope["type"] == "http" and scope["path"] == "/mcp":
            scope = dict(scope, path="/mcp/", raw_path=b"/mcp/")
        await self.app(scope, receive, send)


def _settings():
    from ..config import get_settings

    return get_settings()


def _web_dist(services: Services | None) -> Path | None:
    configured = services.settings.api.web_dist if services else ""
    if not configured:
        from ..config import get_settings

        try:
            configured = get_settings().api.web_dist
        except Exception:  # noqa: BLE001
            configured = ""
    path = Path(configured) if configured else PROJECT_ROOT / "frontend" / "dist"
    return path if path.is_absolute() else PROJECT_ROOT / path
