"""Learn stage: the system improves across cases through in-context learning.

Three complementary mechanisms share one store (the ``learnings`` table):

* **A – Learning Gate** (``gate.py``): reviewer feedback from the checkpoints is distilled into
  short, reusable *preferences*. Nothing takes effect before a human approves it.
* **B – Few-shot exemplars** (``exemplars.py``, ``seeds.py``): hand-written seed examples plus
  reviewer-approved research plans from earlier cases, retrieved by similarity and anonymised.
* **C – Process retrospective** (``signals.py``, ``reputation.py``): critic issues, unsupported
  findings and rejected quotes become *tactics* proposals (human-gated, through the same gate);
  per-domain evidence statistics give a deterministic, bandit-style source reputation.

``inject.py`` composes what applies to an agent role and appends it to the agent's
instructions (one hook in ``roles/runner.py``). Learned content is derived only from reviewer
input and the system's own verdicts, never from raw web text (prompt-injection safety).

This package deliberately has no imports here: ``roles.runner`` imports ``learning.inject``,
and ``learning.gate`` imports ``roles.runner``.
"""
