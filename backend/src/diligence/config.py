"""Global configuration.

Resolution order (highest priority first):
1. Explicit keyword arguments to ``Settings(...)``
2. Process environment variables (``DILIGENCE_`` prefix, ``__`` nesting)
3. ``.env.local`` at the project root (secrets)
4. ``data/settings.override.toml`` (runtime settings changed from the web UI; never secrets)
5. ``config.toml`` at the project root (non-secret defaults)
6. Defaults declared in this module

The project root is located by walking up from the current directory until a
``config.toml`` is found; ``DILIGENCE_ROOT`` overrides the search.
"""

from __future__ import annotations

import os
from functools import lru_cache
from pathlib import Path
from typing import Any, Literal

from pydantic import BaseModel, Field, SecretStr
from pydantic_settings import (
    BaseSettings,
    PydanticBaseSettingsSource,
    SettingsConfigDict,
    TomlConfigSettingsSource,
)


def find_project_root() -> Path:
    """Return the directory that holds ``config.toml``."""
    env_root = os.environ.get("DILIGENCE_ROOT")
    if env_root:
        return Path(env_root).resolve()
    candidates = [Path.cwd(), *Path.cwd().parents, Path(__file__).resolve().parents[3]]
    for directory in candidates:
        if (directory / "config.toml").is_file():
            return directory
    return Path.cwd()


PROJECT_ROOT = find_project_root()


class RoleModels(BaseModel):
    """Per-agent-role model overrides. Empty string falls back to ``LLMSettings.model``."""

    clarify: str = ""
    supervisor: str = ""
    researcher: str = ""
    reviewer: str = ""
    synthesizer: str = ""
    editor: str = ""
    illustrator: str = ""
    copilot: str = ""
    curator: str = ""


ReasoningEffort = Literal["", "none", "minimal", "low", "medium", "high", "xhigh", "max"]


class RoleReasoningEffort(BaseModel):
    """Per-role reasoning-effort overrides. Empty string falls back to ``LLMSettings.reasoning_effort``."""

    clarify: ReasoningEffort = ""
    supervisor: ReasoningEffort = ""
    researcher: ReasoningEffort = ""
    reviewer: ReasoningEffort = ""
    synthesizer: ReasoningEffort = ""
    editor: ReasoningEffort = ""
    illustrator: ReasoningEffort = ""
    copilot: ReasoningEffort = ""
    curator: ReasoningEffort = ""


class VisionSettings(BaseModel):
    """Image understanding (figure self-review, reference-image vetting, layout QA).

    * ``off``    no image understanding; figures are linted deterministically only.
    * ``tool``   (generic) ``inspect_image`` sends the image in a separate request to the vision
                 model and returns its textual review. Works with any OpenAI-compatible
                 multimodal endpoint and with every ``llm.api``.
    * ``native`` the image is returned to the calling agent itself as a tool-output image, so its
                 own model looks at it. Needs ``llm.api = "responses"`` or ``"litellm"``; with
                 ``chat_completions`` it falls back to ``tool``.
    Empty ``model`` / ``api`` / ``base_url`` / ``api_key`` inherit the main ``[llm]`` values.
    """

    mode: Literal["off", "tool", "native"] = "tool"
    model: str = ""
    api: Literal["", "chat_completions", "litellm"] = ""
    base_url: str = ""
    api_key: SecretStr = SecretStr("")
    max_image_px: int = 1280
    detail: Literal["auto", "low", "high"] = "auto"
    timeout_s: float = 90


class LLMSettings(BaseModel):
    base_url: str = ""
    api_key: SecretStr = SecretStr("")
    # chat_completions / responses: OpenAI SDK client against ``base_url``.
    # litellm: LiteLLM provider-native APIs (e.g. model "gemini/gemini-2.5-flash" -> Gemini API).
    api: Literal["chat_completions", "responses", "litellm"] = "chat_completions"
    model: str = "gpt-5-mini"
    structured_output: Literal["json_schema", "json_object", "prompt"] = "json_schema"
    temperature: float | None = None
    request_timeout_s: float = 120
    max_retries: int = 3
    retry_attempts: int = 4
    resume_attempts: int = 2
    role_models: RoleModels = Field(default_factory=RoleModels)
    # Thinking/reasoning effort for reasoning models ("" = provider default, parameter not sent).
    reasoning_effort: ReasoningEffort = ""
    role_reasoning_effort: RoleReasoningEffort = Field(default_factory=RoleReasoningEffort)
    # Provider-specific extra request-body fields (e.g. a vendor's thinking on/off switch).
    extra_body: dict[str, Any] = Field(default_factory=dict)
    vision: VisionSettings = Field(default_factory=VisionSettings)

    def model_for(self, role: str) -> str:
        """Return the model name configured for an agent role."""
        override = getattr(self.role_models, role, "")
        return override or self.model

    def reasoning_effort_for(self, role: str) -> str:
        """Return the reasoning effort for an agent role ('' = not sent)."""
        override = getattr(self.role_reasoning_effort, role, "")
        return override or self.reasoning_effort


class SearchSettings(BaseModel):
    backend: str = "auto"
    region: str = "us-en"
    safesearch: str = "moderate"
    max_results: int = 8
    min_interval_s: float = 1.0
    retries: int = 2


class FetchSettings(BaseModel):
    timeout_s: float = 20
    max_bytes: int = 8_000_000
    max_chars: int = 60_000
    # PDFs: larger downloads, page-marked layout text from docling (native, model-free pipeline).
    pdf_engine: Literal["docling", "pypdf"] = "docling"
    max_pdf_bytes: int = 40_000_000
    max_pdf_pages: int = 400
    max_pdf_chars: int = 1_500_000
    max_links: int = 400                # hyperlinks kept per archived page
    min_text_chars: int = 400
    playwright_enabled: bool = True
    playwright_timeout_s: float = 30
    cache_ttl_hours: float = 72
    concurrency: int = 4
    user_agent: str = "Mozilla/5.0 DiligenceBrief/0.1"
    blocked_domains: list[str] = Field(default_factory=list)
    domain_user_agents: dict[str, str] = Field(default_factory=dict)


class StorageSettings(BaseModel):
    data_dir: str = "data"
    cases_db: str = "cases.db"
    sessions_db: str = "sessions.db"


class WorkflowSettings(BaseModel):
    report_language: str = "English"
    # Human checkpoints (the CLI `--auto` flag bypasses them).
    confirm_scope: bool = True
    review_report: bool = True
    clarify_max_turns: int = 16
    # Investigation. Token usage is monitored and shown, never limited; the loop is bounded by
    # the round / task / per-agent turn and search caps below.
    max_parallel_research: int = 3
    max_research_tasks: int = 16        # reference for the supervisor, not a hard limit
    supervisor_max_turns: int = 16      # tool calls within one supervisor round
    supervisor_max_rounds: int = 30
    review_every_tasks: int = 3         # reviewer runs after this many completed tasks (0 = on request only)
    max_finish_reviews: int = 2         # reviewer objections a finish request can meet before it goes through
    researcher_max_turns: int = 30
    reviewer_max_turns: int = 16
    salvage_turns: int = 6
    synthesizer_max_turns: int = 14
    light_revisions: bool = True
    render_fix_rounds: int = 2          # editor rounds fixing render-check problems (0 = report only)
    illustrator_max_turns: int = 24
    search_budget: dict[str, int] = Field(
        default_factory=lambda: {"clarify": 8, "researcher": 14, "reviewer": 6, "copilot": 3}
    )
    fetch_budget: dict[str, int] = Field(
        default_factory=lambda: {"clarify": 6, "researcher": 14, "reviewer": 6, "copilot": 3}
    )


class MemorySettings(BaseModel):
    """Learning across runs: agents nominate lessons, the curator files them, prompts carry them.

    Lessons scoped to one case activate at once (``auto_activate_case``); an inferred lesson for
    every investigation always waits for the user's approval.
    """

    enabled: bool = True
    max_per_role: int = 12              # lessons injected into one agent's prompt
    max_notes_per_run: int = 3          # nominations one agent run may make
    auto_activate_case: bool = True
    curator_max_turns: int = 8
    curator_batch: int = 8              # nominations reviewed together


class SandboxSettings(BaseModel):
    backend: Literal["none", "unix_local", "docker"] = "none"
    docker_image: str = "diligencebrief-sandbox:latest"
    docker_network: Literal["none", "default"] = "none"
    docker_memory: str = "2g"
    docker_cpus: float = 2.0
    docker_pids_limit: int = 512
    exec_timeout_s: float = 120


class ReportSettings(BaseModel):
    """Report production: figures, reference images and document formats."""

    formats: list[Literal["md", "html", "pdf"]] = Field(default_factory=lambda: ["md", "html", "pdf"])
    illustrate: bool = True             # run the illustrator agent (else standard figures only)
    max_figures: int = 8
    max_custom_charts: int = 3          # charts drawn by the illustrator in the sandbox
    evidence_screenshots: int = 2       # max highlighted screenshots of evidence pages
    reference_images: int = 1           # max external reference images (Wikimedia Commons)
    allowed_image_licenses: list[str] = Field(
        default_factory=lambda: ["cc0", "public domain", "pd", "cc by", "cc by-sa"]
    )
    allow_people_images: bool = False
    figure_dpi: int = 200
    page_size: Literal["A4", "Letter"] = "A4"
    layout_review_pages: int = 2        # PDF pages checked by the vision model (0 = off)
    organisation: str = "DiligenceBrief"  # shown on the cover / header


class ApiSettings(BaseModel):
    """Local web server (``diligence serve``). Single-user, binds to localhost by default."""

    host: str = "127.0.0.1"
    port: int = 8765
    copilot_max_turns: int = 12
    web_dist: str = ""                  # built frontend directory ("" = auto: <root>/frontend/dist)


OVERRIDES_FILE = Path(os.environ.get("DILIGENCE_OVERRIDES_FILE") or PROJECT_ROOT / "data" / "settings.override.toml")


class Settings(BaseSettings):
    """Top-level settings object; obtain it through :func:`get_settings`."""

    model_config = SettingsConfigDict(
        env_prefix="DILIGENCE_",
        env_nested_delimiter="__",
        env_file=PROJECT_ROOT / ".env.local",
        env_file_encoding="utf-8",
        toml_file=PROJECT_ROOT / "config.toml",
        extra="ignore",
    )

    llm: LLMSettings = Field(default_factory=LLMSettings)
    search: SearchSettings = Field(default_factory=SearchSettings)
    fetch: FetchSettings = Field(default_factory=FetchSettings)
    storage: StorageSettings = Field(default_factory=StorageSettings)
    workflow: WorkflowSettings = Field(default_factory=WorkflowSettings)
    sandbox: SandboxSettings = Field(default_factory=SandboxSettings)
    report: ReportSettings = Field(default_factory=ReportSettings)
    memory: MemorySettings = Field(default_factory=MemorySettings)
    api: ApiSettings = Field(default_factory=ApiSettings)

    @classmethod
    def settings_customise_sources(
        cls,
        settings_cls: type[BaseSettings],
        init_settings: PydanticBaseSettingsSource,
        env_settings: PydanticBaseSettingsSource,
        dotenv_settings: PydanticBaseSettingsSource,
        file_secret_settings: PydanticBaseSettingsSource,
    ) -> tuple[PydanticBaseSettingsSource, ...]:
        return (
            init_settings,
            env_settings,
            dotenv_settings,
            TomlConfigSettingsSource(settings_cls, toml_file=OVERRIDES_FILE),
            TomlConfigSettingsSource(settings_cls),
        )

    # ---- derived paths -------------------------------------------------
    @property
    def data_dir(self) -> Path:
        path = Path(self.storage.data_dir)
        return path if path.is_absolute() else PROJECT_ROOT / path

    @property
    def cases_db_path(self) -> Path:
        return self.data_dir / self.storage.cases_db

    @property
    def sessions_db_path(self) -> Path:
        return self.data_dir / self.storage.sessions_db

    @property
    def cache_dir(self) -> Path:
        return self.data_dir / "cache"

    def case_dir(self, case_id: str) -> Path:
        return self.data_dir / "cases" / case_id

    def resolved_api_key(self) -> str:
        """API key from settings, falling back to the conventional ``OPENAI_API_KEY``."""
        return self.llm.api_key.get_secret_value() or os.environ.get("OPENAI_API_KEY", "")

    def resolved_vision_key(self) -> str:
        return self.llm.vision.api_key.get_secret_value() or self.resolved_api_key()


@lru_cache(maxsize=1)
def get_settings() -> Settings:
    settings = Settings()
    settings.data_dir.mkdir(parents=True, exist_ok=True)
    return settings
