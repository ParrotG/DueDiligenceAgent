"""Runtime settings for the web UI.

Only whitelisted, non-secret fields can be changed. Changes are written to
``data/settings.override.toml`` (a layer between ``.env.local`` / environment and
``config.toml``) and applied by rebuilding the service components. Secrets (API keys) are
never readable or writable here: the UI only learns whether they are configured.
"""

from __future__ import annotations

import logging
import typing
from typing import Any, Literal, get_args, get_origin

import tomli_w
import tomllib
from fastapi import APIRouter, HTTPException, Request
from pydantic import BaseModel, ValidationError

from ..config import OVERRIDES_FILE, Settings

log = logging.getLogger(__name__)
router = APIRouter()

ROLES = ("clarify", "supervisor", "researcher", "reviewer", "synthesizer", "editor", "illustrator", "copilot",
         "curator", "guardrail")

# group -> [(path, label, help)]
FIELDS: dict[str, list[tuple[str, str, str]]] = {
    "Models": [
        ("llm.api", "API transport", "chat_completions (any OpenAI-compatible provider) or responses (official OpenAI only)."),
        ("llm.base_url", "Base URL", "OpenAI-compatible endpoint ('' = provider default)."),
        ("llm.model", "Default model", "Used by every role without an override."),
        ("llm.structured_output", "Structured output", "json_schema when the provider supports it, else prompt."),
        ("llm.reasoning_effort", "Default reasoning effort", "'' = provider default (not sent)."),
        ("llm.temperature", "Temperature", "Empty = provider default."),
        ("llm.compact_keep_outputs", "Context compaction: keep newest outputs",
         "Older long tool outputs are cut to a stub before each model call (0 = off)."),
        ("llm.compact_min_chars", "Context compaction: min length", "Tool outputs shorter than this stay whole."),
        *[(f"llm.role_models.{r}", f"Model: {r}", "'' = default model.") for r in ROLES],
        *[(f"llm.role_reasoning_effort.{r}", f"Effort: {r}", "'' = default effort.") for r in ROLES],
    ],
    "Vision": [
        ("llm.vision.mode", "Vision mode", "off / tool (separate review call) / native (image returned to the agent)."),
        ("llm.vision.model", "Vision model", "'' = main model."),
        ("llm.vision.api", "Vision transport", "'' = same as the main model."),
        ("llm.vision.detail", "Image detail", "auto / low / high."),
        ("llm.vision.max_image_px", "Max image size (px)", "Longest side sent to the model."),
    ],
    "Workflow": [
        ("workflow.confirm_scope", "Confirm scope", "Stop for a human to agree on the subject and the questions."),
        ("workflow.review_report", "Review report", "Stop for a human after the report."),
        ("workflow.depth", "Default depth", "quick / standard / deep: preset of new cases (each case can change it)."),
        ("workflow.token_budget", "Default token budget", "Tokens per case (0 = unlimited); each case can change it."),
        ("workflow.budget_wrap_up", "Wrap up at budget share", "Share of the budget at which no new research is "
                                                              "dispatched (e.g. 0.8)."),
        ("workflow.max_parallel_research", "Parallel research agents", ""),
        ("workflow.max_research_tasks", "Research tasks (reference)", "Guide for the supervisor, not a hard limit."),
        ("workflow.supervisor_max_rounds", "Supervisor max rounds", ""),
        ("workflow.review_every_tasks", "Review every N tasks", "Reviewer checks in after this many finished tasks "
                                                                "(0 = off)."),
        ("workflow.review_midpoint", "Mid-point review", "One review when about half of the research tasks are done."),
        ("workflow.max_finish_reviews", "Finish requests the reviewer can block", "Then open issues become "
                                                                                 "limitations in the report."),
        ("workflow.reviewer_max_items", "Comments per review", "Blocking comments first."),
        ("workflow.research_transport", "Research transport", "local (in-process) or a2a (Agent2Agent JSON-RPC)."),
        ("workflow.researcher_max_turns", "Research agent max turns", ""),
        ("workflow.reviewer_max_turns", "Reviewer max turns", ""),
        ("workflow.illustrator_max_turns", "Illustrator max turns", ""),
        ("workflow.light_revisions", "Light revisions", "The editor applies local report fixes itself; "
                                                       "only report-wide changes trigger a full rewrite."),
        ("workflow.render_fix_rounds", "Render-fix rounds", "Editor rounds fixing raw Markdown / broken tables "
                                                            "found by the render check (0 = report only)."),
    ],
    "Research": [
        ("search.backend", "Search backend", "DDGS backend ('auto' rotates engines)."),
        ("search.region", "Search region", ""),
        ("search.max_results", "Results per search", ""),
        ("fetch.playwright_enabled", "Render JS pages", "Use Playwright for pages that need JavaScript."),
        ("fetch.pdf_engine", "PDF text engine", "docling (page-marked layout text) or pypdf."),
        ("fetch.concurrency", "Fetch concurrency", ""),
    ],
    "Report": [
        ("report.formats", "Output formats", "md / html / pdf (HTML is always written)."),
        ("report.page_size", "Page size", ""),
        ("report.organisation", "Organisation", "Shown on the cover and header."),
        ("report.illustrate", "Illustrator agent", "Off = standard figures only."),
        ("report.max_figures", "Max figures", ""),
        ("report.max_custom_charts", "Max sandbox charts", ""),
        ("report.evidence_screenshots", "Evidence screenshots", ""),
        ("report.reference_images", "Reference images", "Openly licensed Wikimedia Commons images."),
        ("report.allow_people_images", "Allow images of people", ""),
        ("report.layout_review_pages", "Layout-review pages", "PDF pages checked by the vision model (0 = off)."),
    ],
    "Guardrails": [
        ("guardrails.enabled", "Guardrails", "Responsible-AI guardrails on requests, web input and outputs."),
        ("guardrails.classify_requests", "Request classifier", "LLM intent classifier (input guardrail) after "
                                                              "the deterministic rules."),
        ("guardrails.injection_scan", "Injection firewall", "Drop hidden HTML and instruction-like passages from "
                                                           "fetched pages."),
        ("guardrails.pii_redaction", "Redact personal data", "Private e-mails, phones, ID numbers, home addresses "
                                                            "in excerpts and the report."),
        ("guardrails.figure_check", "Check cited figures", "Figures in cited report sentences must occur in the "
                                                            "cited sources; mismatches are listed in the event log."),
    ],
    "Retrieval": [
        ("rag.enabled", "Semantic retrieval (ask_library)", "Chunks + embeddings + BM25 over the case library."),
        ("rag.embedding_model", "Embedding model", "OpenAI-compatible /embeddings model."),
        ("rag.dimensions", "Embedding dimensions", "0 = model default."),
        ("rag.top_k", "Passages per question", ""),
        ("rag.chunk_chars", "Chunk size (characters)", "Applies to sources indexed from now on."),
    ],
    "Sandbox": [
        ("sandbox.backend", "Sandbox backend", "none / unix_local / docker."),
        ("sandbox.docker_memory", "Memory", "e.g. 2g"),
        ("sandbox.docker_cpus", "CPUs", ""),
        ("sandbox.exec_timeout_s", "Command timeout (s)", ""),
    ],
    "Memory": [
        ("memory.enabled", "Learning", "Agents nominate lessons; the curator files them; prompts carry them."),
        ("memory.max_per_role", "Lessons per prompt", "Most lessons injected into one agent's instructions."),
        ("memory.max_notes_per_run", "Nominations per run", "How many lessons one agent run may nominate."),
        ("memory.auto_activate_case", "Case lessons apply at once", "Off = every lesson waits for your approval. "
                                                                    "Inferred lessons for all investigations "
                                                                    "always wait."),
        ("memory.curator_max_turns", "Curator max turns", ""),
        ("memory.few_shot", "Worked examples", "Few-shot examples (weak vs strong) in the role prompts."),
    ],
    "Assistant": [
        ("api.copilot_max_turns", "Assistant max turns", "Tool turns of the case assistant per message."),
        ("api.copilot_mcp", "Assistant reads via MCP", "The assistant's library tools come from the case-library "
                                                       "MCP server."),
    ],
    "Protocols": [
        ("api.mcp_enabled", "MCP server at /mcp", "The case library for MCP clients (after a restart)."),
        ("api.a2a_enabled", "A2A research agent at /a2a", "Agent card at /.well-known/agent-card.json."),
        ("api.a2a_url", "A2A endpoint", "Used with research transport a2a ('' = this server)."),
    ],
}
ALLOWED = {path for group in FIELDS.values() for path, _, _ in group}


def _get(obj: Any, path: str) -> Any:
    for part in path.split("."):
        obj = getattr(obj, part)
    return obj


def _field_info(path: str):
    model: type[BaseModel] = Settings
    parts = path.split(".")
    for part in parts[:-1]:
        ann = model.model_fields[part].annotation
        model = ann  # nested BaseModel
    return model.model_fields[parts[-1]]


def _describe(tp: Any) -> dict[str, Any]:
    origin = get_origin(tp)
    if origin is Literal:
        return {"type": "enum", "options": list(get_args(tp))}
    if origin in (typing.Union, getattr(__import__("types"), "UnionType", object)):
        args = [a for a in get_args(tp) if a is not type(None)]
        d = _describe(args[0]) if args else {"type": "string"}
        d["nullable"] = True
        return d
    if origin is list:
        inner = get_args(tp)[0] if get_args(tp) else str
        d = _describe(inner)
        return {"type": "multi" if d.get("type") == "enum" else "list", "options": d.get("options", [])}
    if tp is bool:
        return {"type": "bool"}
    if tp is int:
        return {"type": "int"}
    if tp is float:
        return {"type": "float"}
    return {"type": "string"}


def read_overrides() -> dict[str, Any]:
    if OVERRIDES_FILE.is_file():
        try:
            return tomllib.loads(OVERRIDES_FILE.read_text("utf-8"))
        except (OSError, tomllib.TOMLDecodeError):
            log.warning("ignoring unreadable %s", OVERRIDES_FILE)
    return {}


def _flatten(d: dict[str, Any], prefix: str = "") -> dict[str, Any]:
    out = {}
    for k, v in d.items():
        key = f"{prefix}{k}"
        if isinstance(v, dict):
            out.update(_flatten(v, key + "."))
        else:
            out[key] = v
    return out


def _nest(flat: dict[str, Any]) -> dict[str, Any]:
    out: dict[str, Any] = {}
    for path, v in flat.items():
        node = out
        parts = path.split(".")
        for p in parts[:-1]:
            node = node.setdefault(p, {})
        node[parts[-1]] = v
    return out


def describe_settings(settings: Settings) -> dict[str, Any]:
    overrides = _flatten(read_overrides())
    groups = []
    for name, fields in FIELDS.items():
        rows = []
        for path, label, help_text in fields:
            info = _field_info(path)
            value = _get(settings, path)
            rows.append({"path": path, "label": label, "help": help_text, **_describe(info.annotation),
                         "value": value, "overridden": path in overrides})
        groups.append({"name": name, "fields": rows})
    return {
        "groups": groups,
        "secrets": {"llm_api_key": bool(settings.resolved_api_key()),
                    "vision_api_key": bool(settings.llm.vision.api_key.get_secret_value())},
        "overrides_file": str(OVERRIDES_FILE),
    }


def apply_changes(changes: dict[str, Any], reset: list[str]) -> Settings:
    """Validate and persist overrides; returns the new Settings. Raises ValueError."""
    bad = [p for p in [*changes, *reset] if p not in ALLOWED]
    if bad:
        raise ValueError(f"not adjustable from the UI: {bad}")
    flat = _flatten(read_overrides())
    for p in reset:
        flat.pop(p, None)
    for p, v in changes.items():
        if v is None and _describe(_field_info(p).annotation).get("nullable"):
            flat.pop(p, None)  # TOML has no null: removing the override restores the default
            continue
        flat[p] = v
    nested = _nest({k: v for k, v in flat.items() if v is not None})
    previous = OVERRIDES_FILE.read_text("utf-8") if OVERRIDES_FILE.is_file() else None
    OVERRIDES_FILE.parent.mkdir(parents=True, exist_ok=True)
    OVERRIDES_FILE.write_text(tomli_w.dumps(nested), "utf-8")
    try:
        return Settings()
    except ValidationError as exc:
        if previous is None:
            OVERRIDES_FILE.unlink(missing_ok=True)
        else:
            OVERRIDES_FILE.write_text(previous, "utf-8")
        raise ValueError("; ".join(f"{'.'.join(map(str, e['loc']))}: {e['msg']}" for e in exc.errors()[:6])) from exc


class SettingsUpdate(BaseModel):
    changes: dict[str, Any] = {}
    reset: list[str] = []


@router.get("/api/settings")
async def get_settings_view(request: Request) -> dict[str, Any]:
    return describe_settings(request.app.state.services.settings)


@router.put("/api/settings")
async def update_settings(body: SettingsUpdate, request: Request) -> dict[str, Any]:
    state = request.app.state
    if state.runs.running_cases():
        raise HTTPException(409, "Settings can only be changed while no case is running.")
    try:
        new = apply_changes(body.changes, body.reset)
    except ValueError as exc:
        raise HTTPException(422, str(exc)) from exc
    await state.services.reconfigure(new)
    state.approvals = None
    return describe_settings(new)
