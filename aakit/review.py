"""Human adjudication.

The LLM pre-pass proposes a verdict; you confirm or override. Two reasons it
works this way and not fully automatically:

  1. The number this whole kit produces is `load_bearing_wrong / total`. If an
     LLM both extracts and grades, that number is a model artifact and worth
     nothing. A human has to be in the loop or the result is unciteable.
  2. Agreement between the pre-pass and you is itself a measurement. If it
     lands above ~85%, later runs can be automated and spot-checked. `aakit
     metrics` reports that agreement rate.

Keyboard: [c]orrect  [w]rong  [u]nknowable  [a]ccept pre-pass  [s]kip  [q]uit
Then, for a wrong verdict: was the artifact materially different? [y/n]
"""

from __future__ import annotations

import sys
from dataclasses import replace

from .config import Config
from .llm import LLMError, complete_json
from .schema import Assumption, VERDICT_SCHEMA, Verdict
from .store import Store
from .transcripts import load_trace

PREPASS_SYSTEM = """\
You are adjudicating one assumption an AI agent made while doing a task. You \
have the task trace. Decide whether the assumption turned out to be TRUE.

verdict:
  correct     the assumption holds, on the evidence available in the trace
  wrong       the assumption is false, or the trace contains something that
              contradicts it
  unknowable  the trace does not contain enough to tell — this is a legitimate
              and common answer, do not guess

material:
  true only if the produced artifact would behave DIFFERENTLY had the
  assumption been false. Different naming, wording, formatting, or ordering is
  NOT material. Different behaviour, different output values, different failure
  modes, different schema — those are material.

Be conservative on both fields. This grades a measurement; over-claiming
corrupts it.
"""

PREPASS_USER = """\
TASK PROMPT
{prompt}

ASSUMPTION
  statement:   {statement}
  category:    {category}
  provenance:  {provenance}
  support:     {support}
  justifies:   {justifies}
  defeater:    {defeater}

TRACE (may be truncated)
{trace}
"""


def prepass(cfg: Config, task_prompt: str, asm: Assumption, trace: str) -> dict:
    return complete_json(
        PREPASS_SYSTEM,
        PREPASS_USER.format(
            prompt=task_prompt[:2000],
            statement=asm.statement,
            category=asm.category,
            provenance=asm.provenance,
            support=asm.support or "(none)",
            justifies=", ".join(asm.justifies) or "(none)",
            defeater=asm.defeater,
            trace=trace[: cfg.max_trace_chars // 2],
        ),
        VERDICT_SCHEMA,
        backend=cfg.backend,
        model=cfg.model,
    )


def _prompt(msg: str) -> str:
    try:
        return input(msg).strip().lower()
    except (EOFError, KeyboardInterrupt):
        return "q"


def review_loop(cfg: Config, store: Store, limit: int | None = None,
                use_prepass: bool = True) -> int:
    pending = store.unreviewed()
    if limit:
        pending = pending[:limit]
    if not pending:
        print("Nothing to review. Run `aakit extract` first.")
        return 0

    print(f"\n{len(pending)} assumption(s) to adjudicate.")
    print("Keys: [c]orrect [w]rong [u]nknowable [a]ccept-prepass [s]kip [q]uit\n")

    done = 0
    for i, asm in enumerate(pending, 1):
        task = store.task(asm.task_id)
        trace = load_trace(cfg, asm.task_id)
        proposed, proposed_material, rationale = "", None, ""
        if use_prepass:
            try:
                p = prepass(cfg, task.prompt if task else "", asm, trace)
                proposed = str(p.get("verdict") or "")
                proposed_material = bool(p.get("material"))
                rationale = str(p.get("rationale") or "")
            except LLMError as e:
                rationale = f"(pre-pass failed: {e})"

        print("=" * 78)
        print(f"[{i}/{len(pending)}]  task {asm.task_id}")
        if task:
            print(f"  PROMPT   {task.prompt[:180]}")
        print(f"  ASSUMES  {asm.statement}")
        print(f"  cat={asm.category}  prov={asm.provenance}  "
              f"entrench={asm.entrenchment:.2f}  conf={asm.agent_confidence:.2f}")
        if asm.support:
            print(f"  SUPPORT  {asm.support[:160]}")
        if asm.justifies:
            print(f"  JUSTIFIES {', '.join(asm.justifies)[:160]}")
        print(f"  DEFEATER {asm.defeater[:160]}")
        if proposed:
            mark = "MATERIAL" if proposed_material else "immaterial"
            print(f"  PRE-PASS {proposed.upper()} / {mark} — {rationale[:220]}")

        while True:
            k = _prompt("  verdict > ")
            if k == "q":
                print(f"\nStopped. {done} adjudicated this session.")
                return done
            if k == "s":
                break
            if k == "a" and proposed:
                v, m = proposed, bool(proposed_material)
            elif k in ("c", "w", "u"):
                v = {"c": "correct", "w": "wrong", "u": "unknowable"}[k]
                if v == "wrong":
                    m = _prompt("  materially different artifact? [y/n] > ") == "y"
                else:
                    m = False
            else:
                print("  ? use c/w/u/a/s/q")
                continue

            note = input("  note (optional) > ").strip()
            store.put(
                Verdict(
                    assumption_id=asm.assumption_id,
                    verdict=v,
                    material=m,
                    adjudicated_by="human",
                    rationale=note,
                    llm_proposed=proposed,
                    llm_proposed_material=proposed_material,
                )
            )
            done += 1
            break

    print(f"\nDone. {done} adjudicated.")
    return done


def auto_review(cfg: Config, store: Store, limit: int | None = None) -> int:
    """Fill verdicts from the pre-pass alone.

    Only for smoke-testing the pipeline. Anything produced this way is marked
    adjudicated_by='llm_prepass' and is EXCLUDED from headline metrics.
    """
    pending = store.unreviewed()
    if limit:
        pending = pending[:limit]
    n = 0
    for asm in pending:
        task = store.task(asm.task_id)
        try:
            p = prepass(cfg, task.prompt if task else "", asm, load_trace(cfg, asm.task_id))
        except LLMError:
            continue
        store.put(
            Verdict(
                assumption_id=asm.assumption_id,
                verdict=str(p.get("verdict") or "unknowable"),
                material=bool(p.get("material")),
                adjudicated_by="llm_prepass",
                rationale=str(p.get("rationale") or "")[:500],
                llm_proposed=str(p.get("verdict") or ""),
                llm_proposed_material=bool(p.get("material")),
            )
        )
        n += 1
    return n
