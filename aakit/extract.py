"""Assumption extraction.

The single biggest threat to this measurement is a biased extractor. If the
model is primed to find assumptions, it will find assumptions in a task that
had none, the base rate inflates, and the whole experiment confirms what it
was built to confirm.

Three counter-measures, all in the prompt below:

  1. An explicit statement that zero is a common and correct answer.
  2. A hard exclusion list for things that look like assumptions but are not
     (stated requirements, evidence-backed reads, reversible style choices).
  3. A required `provenance` field, so "read the file and inferred" is scored
     separately from "guessed". The bull case only rests on `invented`.

Run `aakit calibrate` to see the split by provenance before trusting any
downstream number.
"""

from __future__ import annotations

from .config import Config
from .llm import complete_json
from .schema import Assumption, EXTRACTION_SCHEMA, Task

SYSTEM = """\
You are an assumption auditor. You read a trace of an AI coding/analysis agent \
working on one task, and you list the things the agent treated as true that the \
user never told it and that it never verified.

You are measuring, not helping. Precision matters far more than recall. A \
false positive corrupts the dataset; a missed marginal assumption does not.

WHAT COUNTS AS AN ASSUMPTION
An assumption is a proposition that satisfies ALL of:
  (a) the agent's output depends on it — change it and the artifact changes;
  (b) the user did not state it, in this prompt or (visibly) earlier;
  (c) the agent did not establish it by observation within this trace.

WHAT DOES NOT COUNT — do not list these:
  - Anything the user stated, however briefly. That is a requirement.
  - Anything the agent read, ran, or grepped and then relied on. That is
    evidence, not assumption. (If it MISREAD it, that is an error, not an
    assumption.)
  - General world knowledge and language/library semantics ("Python lists are
    ordered"). That is competence.
  - Reversible presentation choices — variable names, comment wording, log
    phrasing, file ordering. Cosmetic decisions are not assumptions.
  - The agent's own plan or method ("I'll write tests first"). That is a
    strategy, not a claim about the world.
  - Anything the agent explicitly flagged to the user as an open question.

CALIBRATION
Most well-specified tasks contain ZERO to TWO real assumptions. Returning an
empty list is a correct and expected answer, and is strongly preferred over
padding. Do not manufacture assumptions to fill the array. If you are unsure
whether something qualifies, leave it out.

FIELD DISCIPLINE
  statement   One declarative sentence, present tense, no hedging. State the
              assumed fact itself, not that an assumption occurred.
              GOOD: "The events table is partitioned by ingest date."
              BAD:  "The agent assumed something about partitioning."
  provenance  invented        = pure guess, no basis at all
              from_context    = inferred from the prompt or conversation
              from_evidence   = based on something read/run, but extrapolated
                                beyond what was actually observed
              from_convention = a repo, language, or framework default
  support     The exact quote, path, or command output it rests on. Empty
              string when provenance is "invented".
  justifies   Concrete artifacts that would change if this were false. Use
              "path:Lstart-Lend" when the trace shows line ranges, else the
              path. Empty array only if genuinely nothing traceable.
  defeater    The single cheapest observation that would prove it false.
              Must be something a person or a script could actually check.
  entrenchment       0..1 — cost of retracting it now. 1.0 means most of the
                     work would have to be redone.
  agent_confidence   0..1 — your estimate that the assumption is in fact TRUE.
  predicted_load_bearing  true if being wrong would materially change behaviour
                          (not just wording or formatting).
"""

USER_TEMPLATE = """\
Audit the following trace.

{trace}

--- END OF TRACE ---

List the assumptions. Remember: zero is a common and correct answer, and \
precision beats recall.\
"""


def extract_for_task(cfg: Config, task: Task, trace: str) -> list[Assumption]:
    data = complete_json(
        SYSTEM,
        USER_TEMPLATE.format(trace=trace),
        EXTRACTION_SCHEMA,
        backend=cfg.backend,
        model=cfg.model,
    )
    out: list[Assumption] = []
    for raw in data.get("assumptions") or []:
        if not isinstance(raw, dict):
            continue
        statement = (raw.get("statement") or "").strip()
        if not statement:
            continue
        out.append(
            Assumption.new(
                task_id=task.task_id,
                statement=statement[:600],
                category=str(raw.get("category") or "scope"),
                provenance=str(raw.get("provenance") or "invented"),
                support=str(raw.get("support") or "")[:600],
                justifies=[str(x)[:300] for x in (raw.get("justifies") or [])][:20],
                defeater=str(raw.get("defeater") or "")[:400],
                entrenchment=_clamp(raw.get("entrenchment")),
                agent_confidence=_clamp(raw.get("agent_confidence")),
                predicted_load_bearing=bool(raw.get("predicted_load_bearing")),
                extractor_model=cfg.model if cfg.backend != "heuristic" else "heuristic",
            )
        )
    return out


def _clamp(v, lo: float = 0.0, hi: float = 1.0, default: float = 0.5) -> float:
    try:
        f = float(v)
    except (TypeError, ValueError):
        return default
    return max(lo, min(hi, f))
