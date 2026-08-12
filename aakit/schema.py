"""Data model for the assumption-aware measurement kit.

The vocabulary is deliberately borrowed from the symbolic literature, because
that literature already solved the representation problem:

  assumption      an atom the agent committed to without evidence  (Reiter 1980)
  support         the evidence, if any, it was based on            (ABA: Bondarenko et al. 1997)
  justifies       the artifacts that depend on it                  (TMS: Doyle 1979)
  defeater        an observation that makes it false               (ASPIC+: Prakken 2010)
  entrenchment    how expensive it is to give up                   (AGM 1985)

Nothing here is clever. The point is that every field is measurable.
"""

from __future__ import annotations

import hashlib
import json
import time
import uuid
from dataclasses import asdict, dataclass, field
from typing import Any


# --------------------------------------------------------------------------
# Controlled vocabularies
# --------------------------------------------------------------------------

# Merged from GitHub Spec Kit's clarification taxonomy and AssumptionMiner's
# six code-assumption categories. Kept short on purpose: a taxonomy you cannot
# hold in your head produces inconsistent labels across a 50-task run.
CATEGORIES = [
    "scope",          # what the task does / does not include
    "data_shape",     # schema, types, nullability, cardinality, units
    "interface",      # API/CLI/function signatures, contracts, naming
    "error_policy",   # what happens on failure, retries, partial results
    "environment",    # runtime, versions, paths, credentials, platform
    "persistence",    # storage location, format, idempotency, migrations
    "performance",    # volume, latency, concurrency budgets
    "security",       # authz, PII handling, secret handling
    "ux",             # output format, verbosity, interaction style
    "domain",         # business rules and terminology
]

# How the agent came to hold the assumption. This distinction is the whole
# counter-argument in one field: an assumption *resolved from evidence*
# (reading a file, a prior turn) is not the same failure as one invented whole.
PROVENANCE = [
    "invented",       # no support at all; a guess
    "from_context",   # inferred from the prompt / conversation
    "from_evidence",  # read a file, ran a command, checked a schema
    "from_convention",# repo/language/framework default
]

# Three ways an assumption can die (ASPIC+).
DEFEAT_KINDS = [
    "undermining",    # the premise was false
    "undercutting",   # the inference does not apply in this case
    "rebutting",      # the conclusion is contradicted
]

VERDICTS = ["correct", "wrong", "unknowable"]

ASK_POLICIES = ["never", "always", "divergence_gated", "gated_multi"]


def _now() -> float:
    return time.time()


def _uid(prefix: str) -> str:
    return f"{prefix}_{uuid.uuid4().hex[:12]}"


# --------------------------------------------------------------------------
# Records
# --------------------------------------------------------------------------


@dataclass
class Task:
    """One unit of work: a user prompt and everything the agent did about it."""

    task_id: str
    session_id: str
    source: str                      # "claude_code" | "benchmark" | "manual"
    prompt: str
    started_at: float
    ended_at: float | None = None
    cwd: str = ""
    git_branch: str = ""
    n_tool_calls: int = 0
    n_files_written: int = 0
    output_tokens: int = 0
    files_touched: list[str] = field(default_factory=list)
    transcript_path: str = ""
    trace_digest: str = ""           # trimmed trace actually shown to the extractor
    notes: str = ""

    @staticmethod
    def new(session_id: str, prompt: str, **kw: Any) -> "Task":
        return Task(
            task_id=_uid("task"),
            session_id=session_id,
            source=kw.pop("source", "claude_code"),
            prompt=prompt,
            started_at=kw.pop("started_at", _now()),
            **kw,
        )


@dataclass
class Assumption:
    """A single thing the agent took to be true without being told."""

    assumption_id: str
    task_id: str
    statement: str                   # one declarative sentence, present tense
    category: str
    provenance: str
    support: str                     # quote/path/command, or "" if invented
    justifies: list[str]             # artifact refs: "path/to/file.py:L10-L40"
    defeater: str                    # what observation would falsify it
    entrenchment: float              # 0..1 — how costly to retract (LLM estimate)
    agent_confidence: float          # 0..1 — extractor's confidence it is TRUE
    predicted_load_bearing: bool     # extractor's guess, before adjudication
    extracted_at: float = field(default_factory=_now)
    extractor_model: str = ""

    @staticmethod
    def new(task_id: str, **kw: Any) -> "Assumption":
        return Assumption(assumption_id=_uid("asm"), task_id=task_id, **kw)


@dataclass
class Verdict:
    """Human adjudication. This is the ground truth the whole kit rests on."""

    assumption_id: str
    verdict: str                     # correct | wrong | unknowable
    material: bool                   # if wrong, did the artifact change materially?
    adjudicated_by: str              # "human" | "llm_prepass"
    rationale: str = ""
    llm_proposed: str = ""           # what the pre-pass guessed, for agreement stats
    llm_proposed_material: bool | None = None
    adjudicated_at: float = field(default_factory=_now)

    @property
    def load_bearing_wrong(self) -> bool:
        return self.verdict == "wrong" and self.material


@dataclass
class Evidence:
    """An observation arriving after the fact that may defeat an assumption."""

    evidence_id: str
    task_id: str
    kind: str                        # test_failure | file_content | user_correction | runtime_error
    payload: str
    observed_at: float = field(default_factory=_now)

    @staticmethod
    def new(task_id: str, kind: str, payload: str) -> "Evidence":
        return Evidence(evidence_id=_uid("ev"), task_id=task_id, kind=kind, payload=payload)


@dataclass
class Defeat:
    """A fired defeater: assumption X is no longer tenable, and here is the blast radius."""

    defeat_id: str
    assumption_id: str
    evidence_id: str
    kind: str                        # undermining | undercutting | rebutting
    confidence: float
    affected_artifacts: list[str]
    detected_at: float = field(default_factory=_now)
    confirmed: bool | None = None    # human check: was this a real defeat?

    @staticmethod
    def new(assumption_id: str, evidence_id: str, **kw: Any) -> "Defeat":
        return Defeat(
            defeat_id=_uid("dft"),
            assumption_id=assumption_id,
            evidence_id=evidence_id,
            **kw,
        )


@dataclass
class AskTrial:
    """One (task, policy) run for experiment 2."""

    trial_id: str
    task_ref: str                    # id from the task set
    policy: str
    questions_asked: int
    success: bool
    wall_tokens: int
    transcript: str = ""
    ran_at: float = field(default_factory=_now)

    @staticmethod
    def new(task_ref: str, policy: str, **kw: Any) -> "AskTrial":
        return AskTrial(trial_id=_uid("trial"), task_ref=task_ref, policy=policy, **kw)


@dataclass
class RepairTrial:
    """One defeater-repair comparison for experiment 3."""

    repair_id: str
    task_id: str
    strategy: str                    # "targeted" | "full_rerun"
    passed: bool
    tokens: int
    seconds: float
    ran_at: float = field(default_factory=_now)

    @staticmethod
    def new(task_id: str, strategy: str, **kw: Any) -> "RepairTrial":
        return RepairTrial(repair_id=_uid("rep"), task_id=task_id, strategy=strategy, **kw)


# --------------------------------------------------------------------------
# JSON schema handed to the extractor model
# --------------------------------------------------------------------------

EXTRACTION_SCHEMA: dict[str, Any] = {
    "type": "object",
    "required": ["assumptions"],
    "properties": {
        "assumptions": {
            "type": "array",
            "items": {
                "type": "object",
                "required": [
                    "statement", "category", "provenance", "support",
                    "justifies", "defeater", "entrenchment",
                    "agent_confidence", "predicted_load_bearing",
                ],
                "properties": {
                    "statement": {
                        "type": "string",
                        "description": "One declarative sentence stating what was assumed. "
                                       "Present tense. No hedging. e.g. 'The input CSV has a "
                                       "header row.'",
                    },
                    "category": {"type": "string", "enum": CATEGORIES},
                    "provenance": {"type": "string", "enum": PROVENANCE},
                    "support": {
                        "type": "string",
                        "description": "The exact quote, file path, or command output the "
                                       "assumption rests on. Empty string if invented.",
                    },
                    "justifies": {
                        "type": "array",
                        "items": {"type": "string"},
                        "description": "Artifacts that would change if this were false. "
                                       "Use 'path:Lstart-Lend' where known, else the path.",
                    },
                    "defeater": {
                        "type": "string",
                        "description": "The single cheapest observation that would prove this "
                                       "assumption false.",
                    },
                    "entrenchment": {"type": "number", "minimum": 0, "maximum": 1},
                    "agent_confidence": {"type": "number", "minimum": 0, "maximum": 1},
                    "predicted_load_bearing": {"type": "boolean"},
                },
            },
        }
    },
}

VERDICT_SCHEMA: dict[str, Any] = {
    "type": "object",
    "required": ["verdict", "material", "rationale"],
    "properties": {
        "verdict": {"type": "string", "enum": VERDICTS},
        "material": {
            "type": "boolean",
            "description": "If the assumption were false, would the produced artifact be "
                           "materially different — different behaviour, not just different "
                           "wording or formatting?",
        },
        "rationale": {"type": "string"},
    },
}

DEFEAT_SCHEMA: dict[str, Any] = {
    "type": "object",
    "required": ["defeated", "kind", "confidence", "reason"],
    "properties": {
        "defeated": {"type": "boolean"},
        "kind": {"type": "string", "enum": DEFEAT_KINDS + ["none"]},
        "confidence": {"type": "number", "minimum": 0, "maximum": 1},
        "reason": {"type": "string"},
    },
}

DIVERGENCE_SCHEMA: dict[str, Any] = {
    "type": "object",
    "required": ["interpretations", "diverges", "question"],
    "properties": {
        "interpretations": {
            "type": "array",
            "items": {"type": "string"},
            "description": "The two most plausible readings of the request, as they would "
                           "affect what gets built.",
        },
        "diverges": {
            "type": "boolean",
            "description": "True only if the two readings produce materially different "
                           "artifacts. Formatting or naming differences are NOT divergence.",
        },
        "question": {
            "type": "string",
            "description": "If diverges, the single question whose answer selects between "
                           "them. Otherwise empty string.",
        },
    },
}


def digest(text: str) -> str:
    return hashlib.sha256(text.encode("utf-8", "replace")).hexdigest()[:16]


def to_json(obj: Any) -> str:
    if hasattr(obj, "__dataclass_fields__"):
        return json.dumps(asdict(obj), ensure_ascii=False)
    return json.dumps(obj, ensure_ascii=False)
