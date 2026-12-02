"""Run context shared with every tool call of one agent run."""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import TYPE_CHECKING, Any

if TYPE_CHECKING:
    from ..services import Services


@dataclass
class AgentContext:
    services: "Services"
    case_id: str
    role: str                    # clarify | supervisor | researcher | reviewer | synthesizer | editor | illustrator | copilot
    stage: str
    task_id: str | None = None
    max_searches: int = 8
    max_fetches: int = 6
    searches: int = 0
    fetches: int = 0
    queries: list[str] = field(default_factory=list)
    fetched_sources: list[str] = field(default_factory=list)
    refs: list[int] = field(default_factory=list)        # reference numbers recorded / extended in this run
    # True during the post-max_turns salvage phase: web search/fetch are disabled.
    finalizing: bool = False
    # Live AgentSandbox for this run (illustrator custom charts), if any.
    sandbox: Any = None
    # Report version being illustrated / per-run scratch state for report tools.
    report_version: int = 0
    scratch: dict[str, Any] = field(default_factory=dict)

    @classmethod
    def for_role(
        cls, services: "Services", case_id: str, role: str, stage: str, task_id: str | None = None
    ) -> "AgentContext":
        wf = services.workflow_for(case_id)
        return cls(
            services=services,
            case_id=case_id,
            role=role,
            stage=stage,
            task_id=task_id,
            max_searches=wf.search_budget.get(role, 6),
            max_fetches=wf.fetch_budget.get(role, 4),
        )

    def reset_budget(self) -> None:
        self.searches = 0
        self.fetches = 0

    @property
    def agent_label(self) -> str:
        return f"{self.role}:{self.task_id}" if self.task_id else self.role

    def emit(self, kind: str, message: str, data: dict[str, Any] | None = None) -> None:
        self.services.events.emit(
            self.case_id or None, kind, message, stage=self.stage, agent=self.agent_label, data=data
        )
