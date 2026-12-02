"""Agent2Agent (A2A) protocol, minimal: the research agent as an A2A server, and a client.

The supervisor delegates research tasks; a task has a lifecycle (queued, running, done, failed,
cancelled) and a result. That is exactly an A2A *Task*, so the delegation can run over the A2A
protocol (JSON-RPC 2.0, protocol 0.3 subset):

* ``GET /.well-known/agent-card.json`` – the Agent Card: who the agent is, where to call it, its
  skill ``research_question`` and its input / output modes;
* ``POST /a2a`` – JSON-RPC methods ``message/send`` (blocking: runs the research and returns the
  completed Task with a ``research_report`` artifact), ``tasks/get`` and ``tasks/cancel``.

Task states map one to one: pending -> submitted, running -> working, done / partial -> completed,
failed -> failed, cancelled -> canceled.

With ``workflow.research_transport = "a2a"`` the investigation sends every research task through
:class:`A2AResearchClient` instead of calling the agent in-process; by default it calls this
server's own endpoint, but ``api.a2a_url`` may point to another deployment. The message carries a
structured data part (case id + task), so the receiving side knows exactly what to do.
"""

from __future__ import annotations

import asyncio
import uuid
from datetime import datetime, timezone
from typing import Any

import httpx
from fastapi import APIRouter, Request
from fastapi.responses import JSONResponse

from ..schemas import ResearchTask

router = APIRouter()
PROTOCOL_VERSION = "0.3.0"
STATE = {"pending": "submitted", "running": "working", "done": "completed", "partial": "completed",
         "failed": "failed", "cancelled": "canceled"}
# JSON-RPC / A2A error codes
INVALID_REQUEST, METHOD_NOT_FOUND, INVALID_PARAMS, INTERNAL = -32600, -32601, -32602, -32603
TASK_NOT_FOUND, NOT_CANCELABLE = -32001, -32002

_running: dict[str, asyncio.Task] = {}


def _now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def agent_card(base_url: str) -> dict[str, Any]:
    return {
        "protocolVersion": PROTOCOL_VERSION,
        "name": "DiligenceBrief research agent",
        "description": "Investigates one focused due-diligence question about an organisation from public sources "
                       "(web search, filings, PDFs) and returns an evidence-backed answer with verified, "
                       "assessed references.",
        "url": base_url.rstrip("/") + "/a2a",
        "preferredTransport": "JSONRPC",
        "version": "0.2",
        "capabilities": {"streaming": False, "pushNotifications": False, "stateTransitionHistory": False},
        "defaultInputModes": ["application/json", "text/plain"],
        "defaultOutputModes": ["application/json", "text/plain"],
        "skills": [{
            "id": "research_question",
            "name": "Research one due-diligence question",
            "description": "Input: a data part {case_id, task: {id?, question, guidance, question_ids, claim_ids}} "
                           "or a text part with the question and contextId = case id. Output: a task whose "
                           "artifact 'research_report' holds the answer, confidence, leads, open issues and the "
                           "reference numbers recorded in the case.",
            "tags": ["due diligence", "research", "evidence", "references"],
            "examples": ["Did Acme Water's auditor qualify its FY2022 accounts?"],
            "inputModes": ["application/json", "text/plain"],
            "outputModes": ["application/json"],
        }],
    }


def _base_url(request: Request) -> str:
    return str(request.base_url).rstrip("/")


@router.get("/.well-known/agent-card.json")
@router.get("/.well-known/agent.json", include_in_schema=False)
async def well_known_card(request: Request) -> dict[str, Any]:
    return agent_card(_base_url(request))


def _task_object(services, case_id: str, row: dict, message: dict | None = None) -> dict[str, Any]:
    task: ResearchTask = row["task"]
    state = STATE.get(row["status"], "unknown")
    obj: dict[str, Any] = {
        "kind": "task", "id": f"{case_id}/{task.id}", "contextId": case_id,
        "status": {"state": state, "timestamp": _now()},
        "metadata": {"case_id": case_id, "task_id": task.id, "status": row["status"]},
    }
    if row.get("error"):
        obj["status"]["message"] = {"kind": "message", "role": "agent", "messageId": uuid.uuid4().hex,
                                    "parts": [{"kind": "text", "text": row["error"]}]}
    result = row.get("result")
    if result is not None:
        data = {**result.model_dump(), "refs": row.get("refs") or []}
        obj["artifacts"] = [{"artifactId": f"{task.id}-report", "name": "research_report",
                             "parts": [{"kind": "data", "data": data}, {"kind": "text", "text": result.answer}]}]
    if message is not None:
        obj["history"] = [message]
    return obj


def _error(rid: Any, code: int, message: str) -> JSONResponse:
    return JSONResponse({"jsonrpc": "2.0", "id": rid, "error": {"code": code, "message": message}})


def _ok(rid: Any, result: Any) -> JSONResponse:
    return JSONResponse({"jsonrpc": "2.0", "id": rid, "result": result})


def _parse_task(services, message: dict) -> tuple[str, ResearchTask]:
    """(case_id, task) from an A2A message; creates the task in the case when it is new."""
    store = services.store
    data: dict[str, Any] = {}
    text = ""
    for part in message.get("parts") or []:
        if part.get("kind") == "data" and isinstance(part.get("data"), dict):
            data.update(part["data"])
        elif part.get("kind") == "text":
            text += part.get("text") or ""
    case_id = str(data.get("case_id") or message.get("contextId") or "")
    if not case_id or store.get_case(case_id) is None:
        raise ValueError("a known case id is required (data part 'case_id' or contextId)")
    spec = dict(data.get("task") or {})
    if not spec and (data.get("question") or text.strip()):
        spec = {"question": data.get("question") or text.strip(), "guidance": data.get("guidance", "")}
    if spec.get("id") and (row := store.get_task(case_id, spec["id"])) is not None:
        return case_id, row["task"]
    if not str(spec.get("question") or "").strip():
        raise ValueError("the message needs a research question")
    task = ResearchTask(id=store.next_id(case_id, "T"), question=str(spec["question"]).strip(),
                        guidance=str(spec.get("guidance") or ""), question_ids=list(spec.get("question_ids") or []),
                        claim_ids=list(spec.get("claim_ids") or []), follow_up_of=str(spec.get("follow_up_of") or ""))
    store.add_task(case_id, task)
    services.events.emit(case_id, "task_created", f"{task.id} (via A2A): {task.question[:140]}", agent="a2a",
                         data={"task_id": task.id})
    return case_id, task


@router.post("/a2a")
async def a2a_endpoint(request: Request) -> JSONResponse:
    services = request.app.state.services
    if not services.settings.api.a2a_enabled:
        return JSONResponse({"error": "A2A is disabled"}, status_code=404)
    try:
        body = await request.json()
    except Exception:  # noqa: BLE001
        return _error(None, -32700, "parse error")
    rid = body.get("id") if isinstance(body, dict) else None
    if not isinstance(body, dict) or body.get("jsonrpc") != "2.0" or "method" not in body:
        return _error(rid, INVALID_REQUEST, "invalid JSON-RPC request")
    method, params = body["method"], body.get("params") or {}
    store = services.store

    if method == "message/send":
        message = params.get("message") or {}
        try:
            case_id, task = _parse_task(services, message)
        except ValueError as exc:
            return _error(rid, INVALID_PARAMS, str(exc))
        key = f"{case_id}/{task.id}"
        if key in _running and not _running[key].done():
            return _error(rid, INVALID_PARAMS, f"{key} is already running")
        from ..roles.research import run_research

        fut = asyncio.create_task(run_research(services, case_id, task), name=f"a2a-{key}")
        _running[key] = fut
        blocking = (params.get("configuration") or {}).get("blocking", True)
        if blocking:
            try:
                await asyncio.shield(fut)
            except asyncio.CancelledError:
                if fut.cancelled():
                    store.update_task(case_id, task.id, status="cancelled", error="cancelled via A2A")
                else:  # the HTTP request went away: stop the research too
                    fut.cancel()
                    raise
            except Exception as exc:  # noqa: BLE001 - reported as a failed task
                store.update_task(case_id, task.id, status="failed", error=f"{type(exc).__name__}: {exc}"[:500])
            finally:
                _running.pop(key, None)
        return _ok(rid, _task_object(services, case_id, store.get_task(case_id, task.id), message))

    if method in ("tasks/get", "tasks/cancel"):
        tid = str(params.get("id") or "")
        case_id, _, task_id = tid.partition("/")
        row = store.get_task(case_id, task_id) if case_id and task_id else None
        if row is None:
            return _error(rid, TASK_NOT_FOUND, f"task {tid} not found")
        if method == "tasks/cancel":
            fut = _running.get(tid)
            if row["status"] not in ("pending", "running"):
                return _error(rid, NOT_CANCELABLE, f"task {tid} is {STATE.get(row['status'], row['status'])}")
            if fut is not None:
                fut.cancel()
            store.update_task(case_id, task_id, status="cancelled", error="cancelled via A2A")
            row = store.get_task(case_id, task_id)
        return _ok(rid, _task_object(services, case_id, row))

    return _error(rid, METHOD_NOT_FOUND, f"method {method} not supported")


# ----------------------------------------------------------------------------- client
class A2AResearchClient:
    """Sends a research task to an A2A research agent and waits for the completed Task."""

    def __init__(self, base_url: str, *, transport: httpx.AsyncBaseTransport | None = None, timeout: float = 3600):
        self.base_url = base_url.rstrip("/")
        self.transport = transport
        self.timeout = timeout

    def _client(self) -> httpx.AsyncClient:
        return httpx.AsyncClient(base_url=self.base_url, transport=self.transport, timeout=self.timeout)

    async def card(self) -> dict[str, Any]:
        async with self._client() as c:
            r = await c.get("/.well-known/agent-card.json")
            r.raise_for_status()
            return r.json()

    async def _call(self, c: httpx.AsyncClient, url: str, method: str, params: dict) -> dict[str, Any]:
        r = await c.post(url, json={"jsonrpc": "2.0", "id": uuid.uuid4().hex, "method": method, "params": params})
        r.raise_for_status()
        body = r.json()
        if "error" in body:
            raise RuntimeError(f"A2A {method} failed: {body['error'].get('message')}")
        return body["result"]

    async def run_task(self, case_id: str, task: ResearchTask) -> dict[str, Any]:
        """Delegate ``task`` (blocking). Cancelling the caller cancels the remote task."""
        card = await self.card()
        url = card.get("url") or ""
        if not url.startswith(self.base_url):   # use the card's endpoint only on the same deployment
            url = f"{self.base_url}/a2a"
        message = {"kind": "message", "role": "user", "messageId": uuid.uuid4().hex, "contextId": case_id,
                   "parts": [{"kind": "data", "data": {"case_id": case_id, "task": task.model_dump()}},
                             {"kind": "text", "text": task.question}]}
        try:
            async with self._client() as c:
                result = await self._call(c, url, "message/send",
                                          {"message": message, "configuration": {"blocking": True}})
        except asyncio.CancelledError:
            try:
                async with self._client() as c2:
                    await self._call(c2, url, "tasks/cancel", {"id": f"{case_id}/{task.id}"})
            except Exception:  # noqa: BLE001 - best effort
                pass
            raise
        state = result.get("status", {}).get("state")
        if state == "failed":
            msg = ((result["status"].get("message") or {}).get("parts") or [{}])[0].get("text", "failed")
            raise RuntimeError(f"remote research failed: {msg}")
        return result


def research_client(services) -> A2AResearchClient:
    api = services.settings.api
    base = api.a2a_url or f"http://{'127.0.0.1' if api.host in ('0.0.0.0', '::', '') else api.host}:{api.port}"
    transport = getattr(services, "a2a_transport", None)
    return A2AResearchClient("http://a2a.local" if transport is not None and not api.a2a_url else base,
                             transport=transport)
