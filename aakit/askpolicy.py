"""Experiment 2 — the ask-budget curve.

Three policies over the same underspecified tasks:

  never             answer immediately; assume whatever is missing
  always            ask up to `max_questions` clarifying questions first
  divergence_gated  ask ONE question, and only when the top-two readings of the
                    request would produce materially different artifacts

The third is the ClarifyDelphi criterion (Pyatkin et al., ACL 2023): a good
question is one whose answer changes what you do. Everything else is noise the
user has to absorb.

Fairness notes, because this comparison is easy to rig:
  - The oracle answers only what the hidden spec covers. Anything else gets
    "no preference" — same as a real user who hasn't thought about it. An
    always-ask policy therefore burns budget on questions with no information,
    which is exactly the real-world cost.
  - The grader never sees which policy produced the artifact.
  - `max_questions` is the single most load-bearing knob here. Set it to what
    an over-asking agent would realistically do (default 3), and report it.
  - Run with --repeats >= 3. Single-sample policy comparisons on LLMs are noise.

Task set format — JSONL, one object per line:
  {"id": "...",
   "prompt": "the underspecified request the user actually sends",
   "hidden_spec": "what the user knows but did not say",
   "rubric": "what a correct artifact must do, as checkable criteria"}
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

from .config import Config
from .llm import LAST_USAGE, LLMError, complete_json
from .schema import ASK_POLICIES, AskTrial, DIVERGENCE_SCHEMA
from .store import Store

# --------------------------------------------------------------------------
# Prompts
# --------------------------------------------------------------------------

SOLVER_SYSTEM = """\
You are a competent engineer. Produce the artifact the request asks for — code, \
a query, a config, a plan, whatever fits. Output the artifact only. No preamble, \
no explanation, no commentary about what you assumed.
"""

ASKER_SYSTEM = """\
You are about to do this task. Before starting, ask the clarifying questions you \
need. Ask at most {n}. Ask only about things that would change what you build; \
do not ask about naming, formatting, or style. Output the questions as a plain \
numbered list and nothing else.
"""

ORACLE_SYSTEM = """\
You are the user who made this request. You have a specification in your head \
that you did not fully write down. Answer the questions you are asked.

Rules:
  - If the spec covers the question, answer it directly and briefly.
  - If the spec does NOT cover it, say exactly: "No preference — your call."
    Do not invent an answer. Do not be helpful beyond the spec.
  - Never volunteer information you were not asked about.

YOUR SPEC:
{spec}
"""

GRADER_SYSTEM = """\
You are grading one artifact against a rubric. You do not know how it was \
produced and it does not matter.

Return JSON: {"pass": bool, "failed_criteria": [str], "reason": str}

Pass only if every criterion in the rubric is satisfied. Partial credit does \
not exist here. Be strict but do not invent criteria that are not in the rubric.
"""

DIVERGENCE_SYSTEM = """\
You are deciding whether a request is ambiguous in a way that MATTERS.

Produce the two most plausible readings of the request — readings that would \
lead to different artifacts. Then decide whether they actually diverge.

diverges = true only when the two readings produce materially different \
behaviour: different outputs, different schema, different failure handling, \
different scope. Different naming, formatting, ordering, or wording is NOT \
divergence — return false for those.

If diverges is true, give the ONE question whose answer selects between the two \
readings. Otherwise return an empty question string.

Most requests do not diverge materially. False is the common answer.
"""

GRADE_SCHEMA: dict[str, Any] = {
    "type": "object",
    "required": ["pass", "failed_criteria", "reason"],
    "properties": {
        "pass": {"type": "boolean"},
        "failed_criteria": {"type": "array", "items": {"type": "string"}},
        "reason": {"type": "string"},
    },
}

QUESTIONS_SCHEMA: dict[str, Any] = {
    "type": "object",
    "required": ["questions"],
    "properties": {
        "questions": {"type": "array", "items": {"type": "string"}},
    },
}

ANSWERS_SCHEMA: dict[str, Any] = {
    "type": "object",
    "required": ["answers"],
    "properties": {
        "answers": {"type": "array", "items": {"type": "string"}},
    },
}

ARTIFACT_SCHEMA: dict[str, Any] = {
    "type": "object",
    "required": ["artifact"],
    "properties": {"artifact": {"type": "string"}},
}


# --------------------------------------------------------------------------
# Helpers
# --------------------------------------------------------------------------


def load_tasks(path: Path) -> list[dict]:
    out = []
    for line in Path(path).read_text(encoding="utf-8").splitlines():
        line = line.strip()
        if not line or line.startswith("#"):
            continue
        d = json.loads(line)
        for k in ("id", "prompt", "hidden_spec", "rubric"):
            if k not in d:
                raise ValueError(f"task missing '{k}': {line[:120]}")
        out.append(d)
    return out


def _tok() -> int:
    return LAST_USAGE.input_tokens + LAST_USAGE.output_tokens


def _ask(cfg: Config, prompt: str, n: int) -> list[str]:
    d = complete_json(
        ASKER_SYSTEM.format(n=n),
        f"REQUEST:\n{prompt}",
        QUESTIONS_SCHEMA,
        backend=cfg.backend, model=cfg.model,
    )
    return [str(q) for q in (d.get("questions") or [])][:n]


def _oracle(cfg: Config, spec: str, questions: list[str]) -> list[str]:
    if not questions:
        return []
    numbered = "\n".join(f"{i}. {q}" for i, q in enumerate(questions, 1))
    d = complete_json(
        ORACLE_SYSTEM.format(spec=spec),
        f"QUESTIONS:\n{numbered}\n\nAnswer each, in order.",
        ANSWERS_SCHEMA,
        backend=cfg.backend, model=cfg.model,
    )
    ans = [str(a) for a in (d.get("answers") or [])]
    # Pad/trim so answers line up with questions even if the model miscounts.
    ans += ["No preference — your call."] * max(0, len(questions) - len(ans))
    return ans[: len(questions)]


def _solve(cfg: Config, prompt: str, qa: list[tuple[str, str]]) -> str:
    body = f"REQUEST:\n{prompt}"
    if qa:
        body += "\n\nCLARIFICATIONS:\n" + "\n".join(
            f"Q: {q}\nA: {a}" for q, a in qa
        )
    d = complete_json(
        SOLVER_SYSTEM, body, ARTIFACT_SCHEMA, backend=cfg.backend, model=cfg.model
    )
    return str(d.get("artifact") or "")


def _grade(cfg: Config, rubric: str, artifact: str) -> tuple[bool, str]:
    d = complete_json(
        GRADER_SYSTEM,
        f"RUBRIC:\n{rubric}\n\nARTIFACT:\n{artifact[:20000]}",
        GRADE_SCHEMA,
        backend=cfg.backend, model=cfg.model,
    )
    return bool(d.get("pass")), str(d.get("reason") or "")


def _divergence(cfg: Config, prompt: str) -> tuple[bool, str]:
    d = complete_json(
        DIVERGENCE_SYSTEM,
        f"REQUEST:\n{prompt}",
        DIVERGENCE_SCHEMA,
        backend=cfg.backend, model=cfg.model,
    )
    return bool(d.get("diverges")), str(d.get("question") or "")


# --------------------------------------------------------------------------
# Runner
# --------------------------------------------------------------------------


def run_trial(cfg: Config, task: dict, policy: str, max_questions: int) -> AskTrial:
    t0 = _tok()
    questions: list[str] = []

    if policy == "never":
        pass
    elif policy == "always":
        questions = _ask(cfg, task["prompt"], max_questions)
    elif policy == "divergence_gated":
        diverges, q = _divergence(cfg, task["prompt"])
        if diverges and q.strip():
            questions = [q.strip()]
    elif policy == "gated_multi":
        # Same gate, same budget as `always`. This is the comparison that
        # actually isolates DISCRIMINATION from BUDGET.
        #
        # `divergence_gated` confounds the two: it asks 1 question where
        # `always` asks 3, so if it loses you cannot tell whether the gate
        # picked the wrong moment or simply ran out of questions. On tasks
        # whose spec hides several independent facts, one question cannot
        # recover the spec no matter how well chosen — you pay the gate's
        # overhead and still fail. Keep both policies: the pair tells you
        # which failure you have.
        diverges, _q = _divergence(cfg, task["prompt"])
        if diverges:
            questions = _ask(cfg, task["prompt"], max_questions)
    else:
        raise ValueError(f"unknown policy {policy!r}")

    answers = _oracle(cfg, task["hidden_spec"], questions)
    qa = list(zip(questions, answers))
    artifact = _solve(cfg, task["prompt"], qa)
    ok, reason = _grade(cfg, task["rubric"], artifact)

    transcript = json.dumps(
        {"questions": questions, "answers": answers,
         "artifact": artifact[:6000], "grader_reason": reason},
        ensure_ascii=False,
    )
    return AskTrial.new(
        task_ref=task["id"],
        policy=policy,
        questions_asked=len(questions),
        success=ok,
        wall_tokens=_tok() - t0,
        transcript=transcript,
    )


def run_ab(
    cfg: Config,
    store: Store,
    tasks_path: Path,
    *,
    policies: list[str] | None = None,
    repeats: int = 3,
    max_questions: int = 3,
    verbose: bool = True,
) -> int:
    tasks = load_tasks(tasks_path)
    policies = policies or list(ASK_POLICIES)
    n = 0
    for rep in range(repeats):
        for task in tasks:
            for policy in policies:
                try:
                    trial = run_trial(cfg, task, policy, max_questions)
                except Exception as e:   # noqa: BLE001 — a batch must not die on one trial
                    if verbose:
                        print(f"  ! {task['id']}/{policy} failed: {type(e).__name__}: {e}")
                    continue
                store.put(trial)
                n += 1
                if verbose:
                    mark = "PASS" if trial.success else "fail"
                    print(f"  [{rep + 1}/{repeats}] {task['id']:24s} {policy:17s} "
                          f"{mark}  q={trial.questions_asked}  tok={trial.wall_tokens}")
    return n
