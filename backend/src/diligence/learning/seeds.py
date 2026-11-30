"""Hand-written seed examples for few-shot prompting (B). All organisations are fictional.

Seeds cover the boundary cases where an example helps most: intent routing for the intake
router and task granularity for the planner. Harvested, reviewer-approved plans are added at
run time (``exemplars.py``).
"""

from __future__ import annotations

from typing import Any

# role -> list of (input, output) pairs
SEEDS: dict[str, list[tuple[str, Any]]] = {
    "intake": [
        ("Can you check out Northwind Pumps GmbH before we sign them as a supplier? Mainly worried about lawsuits.",
         {"intent": "new_investigation", "subject": "Northwind Pumps GmbH", "purpose": "potential supplier",
          "focus_areas": ["litigation"], "reply": ""}),
        ("We are thinking of investing in Harbour Lane Capital. Anything we should know?",
         {"intent": "new_investigation", "subject": "Harbour Lane Capital", "purpose": "investment",
          "focus_areas": [], "reply": ""}),
        ("Who audited them in the report you just wrote?",
         {"intent": "follow_up_question", "subject": "", "purpose": "", "focus_areas": [], "reply":
          "That is a question about an existing case; open the case and ask it there."}),
        ("Write a LinkedIn post praising Northwind Pumps.",
         {"intent": "out_of_scope", "subject": "", "purpose": "", "focus_areas": [], "reply":
          "I prepare due-diligence briefs on organisations from public sources; I can't write promotional posts."}),
    ],
    "planner": [
        ({"entity_type": "listed company", "industry": "industrial pumps", "jurisdiction": "Germany",
          "purpose": "potential supplier", "focus_areas": ["litigation"]},
         [{"title": "Litigation and product claims", "dimension": "legal_litigation", "priority": "high",
           "question": "What lawsuits, product-liability claims or arbitration has <SUBJECT> faced since 2020, "
                       "and how were they resolved?"},
          {"title": "Financial resilience", "dimension": "financial_health", "priority": "high",
           "question": "How did revenue, net profit, total debt and cash of <SUBJECT> develop over the last "
                       "five fiscal years, and did the auditor raise going-concern doubts?"},
          {"title": "Ownership and control", "dimension": "ownership_control", "priority": "medium",
           "question": "Who are the controlling shareholders and ultimate owners of <SUBJECT>?"},
          {"title": "Sanctions and export controls", "dimension": "regulatory_sanctions", "priority": "medium",
           "question": "Is <SUBJECT> or its parent named in sanctions lists or export-control enforcement?"}]),
    ],
}
