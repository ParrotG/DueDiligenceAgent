"""Token budget and wrap-up state of a case (user controls over resource use).

Tokens are counted live (``cases.total_tokens``). With a budget set for the case:

* ``ok``        below ``workflow.budget_wrap_up`` of the budget;
* ``wrap_up``   past that share, or the user pressed "wrap up": no new research is dispatched and
                the supervisor is told to settle its answers and finish;
* ``exhausted`` the budget is used up: research stops and the report is written from what exists.
"""

from __future__ import annotations

from dataclasses import dataclass


@dataclass
class BudgetState:
    used: int
    budget: int
    phase: str             # ok | wrap_up | exhausted
    requested: bool        # the user asked to wrap up

    @property
    def share(self) -> float:
        return self.used / self.budget if self.budget else 0.0


def budget_state(services, case_id: str) -> BudgetState:
    store = services.store
    case = store.get_case(case_id) or {}
    used = int(case.get("total_tokens") or 0)
    wf = services.workflow_for(case_id)
    budget = int(wf.token_budget or 0)
    requested = bool(store.get_meta(case_id).get("wrap_up"))
    phase = "ok"
    if budget and used >= budget:
        phase = "exhausted"
    elif requested or (budget and used >= budget * wf.budget_wrap_up):
        phase = "wrap_up"
    return BudgetState(used, budget, phase, requested)


def budget_line(services, case_id: str) -> str:
    st = budget_state(services, case_id)
    if st.requested:
        return ("\nThe USER ASKED TO WRAP UP: do not dispatch research; record your answers and claims from the "
                "evidence you have and finish (next=finish).")
    if not st.budget:
        return ""
    line = f"\nToken budget: {st.used:,} of {st.budget:,} used ({st.share:.0%})."
    if st.phase != "ok":
        line += (" The budget is nearly used up: no new research can be dispatched. Settle the answers and "
                 "claims from the evidence you have and finish (next=finish).")
    return line
