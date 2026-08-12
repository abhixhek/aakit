"""Metrics.

Only human-adjudicated verdicts count toward headline numbers. LLM pre-pass
verdicts are reported separately as `provisional`, and the agreement rate
between the two is reported so you can decide whether automation is safe.

Wilson score intervals throughout, because n is going to be ~50 and the normal
approximation is wrong at that size for rates near 0 — which is exactly where
the kill criterion sits.
"""

from __future__ import annotations

import math
import statistics
from collections import Counter, defaultdict
from typing import Any

from .store import Store

KILL_THRESHOLD = 0.05  # load-bearing-wrong rate below this ⇒ thesis is a lab artifact


def wilson(k: int, n: int, z: float = 1.96) -> tuple[float, float]:
    """Wilson score interval. Handles k=0 and k=n without going out of [0,1]."""
    if n == 0:
        return (0.0, 0.0)
    p = k / n
    d = 1 + z * z / n
    centre = (p + z * z / (2 * n)) / d
    half = z * math.sqrt(p * (1 - p) / n + z * z / (4 * n * n)) / d
    return (max(0.0, centre - half), min(1.0, centre + half))


def _rate(k: int, n: int) -> dict[str, Any]:
    lo, hi = wilson(k, n)
    return {"k": k, "n": n, "rate": (k / n) if n else 0.0, "ci95": [lo, hi]}


def compute(store: Store) -> dict[str, Any]:
    tasks = store.tasks()
    asms = store.assumptions()
    verdicts = store.verdicts()

    by_task: dict[str, list] = defaultdict(list)
    for a in asms:
        by_task[a.task_id].append(a)

    human = {k: v for k, v in verdicts.items() if v.adjudicated_by == "human"}
    provisional = {k: v for k, v in verdicts.items() if v.adjudicated_by != "human"}

    # ---- Experiment 1: the base rate ------------------------------------
    counts = [len(by_task.get(t.task_id, [])) for t in tasks]
    judged = [a for a in asms if a.assumption_id in human]
    n_judged = len(judged)

    wrong = [a for a in judged if human[a.assumption_id].verdict == "wrong"]
    lbw = [a for a in wrong if human[a.assumption_id].material]
    unknowable = [a for a in judged if human[a.assumption_id].verdict == "unknowable"]

    # Provenance split — the counter-argument lives here. An assumption that was
    # extrapolated from real evidence is a different animal from a pure guess.
    prov_counts = Counter(a.provenance for a in asms)
    prov_lbw = Counter(a.provenance for a in lbw)
    prov_judged = Counter(a.provenance for a in judged)

    exp1 = {
        "tasks": len(tasks),
        "assumptions_total": len(asms),
        "assumptions_per_task_mean": (statistics.fmean(counts) if counts else 0.0),
        "assumptions_per_task_median": (statistics.median(counts) if counts else 0.0),
        "tasks_with_zero_assumptions": sum(1 for c in counts if c == 0),
        "adjudicated_human": n_judged,
        "adjudicated_provisional": len(provisional),
        "wrong_rate": _rate(len(wrong), n_judged),
        "load_bearing_wrong_rate": _rate(len(lbw), n_judged),
        "unknowable_rate": _rate(len(unknowable), n_judged),
        "load_bearing_wrong_per_task": (len(lbw) / len(tasks)) if tasks else 0.0,
        "by_provenance": {
            p: {
                "extracted": prov_counts.get(p, 0),
                "adjudicated": prov_judged.get(p, 0),
                "load_bearing_wrong": prov_lbw.get(p, 0),
                "lbw_rate_of_adjudicated": (
                    prov_lbw.get(p, 0) / prov_judged[p] if prov_judged.get(p) else 0.0
                ),
            }
            for p in set(list(prov_counts) + list(prov_judged))
        },
        "by_category": dict(Counter(a.category for a in lbw)),
    }

    # Kill criterion is evaluated on the CI upper bound, not the point estimate.
    # With n≈50 a point estimate of 4% has an upper bound near 14%; calling that
    # "below 5%" would be the exact overconfidence this project is about.
    hi = exp1["load_bearing_wrong_rate"]["ci95"][1]
    lo = exp1["load_bearing_wrong_rate"]["ci95"][0]
    if n_judged < 30:
        exp1["kill_verdict"] = "insufficient_n"
    elif hi < KILL_THRESHOLD:
        exp1["kill_verdict"] = "KILL — upper bound below 5%; thesis is a lab artifact"
    elif lo > KILL_THRESHOLD:
        exp1["kill_verdict"] = "SURVIVES — lower bound above 5%"
    else:
        exp1["kill_verdict"] = "INCONCLUSIVE — CI straddles 5%; collect more tasks"

    # ---- Pre-pass agreement ---------------------------------------------
    both = [v for v in human.values() if v.llm_proposed]
    agree_v = sum(1 for v in both if v.llm_proposed == v.verdict)
    agree_m = sum(
        1 for v in both
        if v.llm_proposed == v.verdict and bool(v.llm_proposed_material) == v.material
    )
    agreement = {
        "n": len(both),
        "verdict_agreement": _rate(agree_v, len(both)),
        "verdict_and_material_agreement": _rate(agree_m, len(both)),
        "automatable": len(both) >= 25 and (agree_m / len(both) if both else 0) >= 0.85,
    }

    # ---- Experiment 2: ask policy ---------------------------------------
    trials = store.ask_trials()
    exp2: dict[str, Any] = {"n_trials": len(trials), "policies": {}}
    for policy in sorted({t.policy for t in trials}):
        ts = [t for t in trials if t.policy == policy]
        succ = sum(1 for t in ts if t.success)
        qs = [t.questions_asked for t in ts]
        exp2["policies"][policy] = {
            "n": len(ts),
            "success": _rate(succ, len(ts)),
            "questions_per_task_mean": statistics.fmean(qs) if qs else 0.0,
            "tokens_mean": statistics.fmean([t.wall_tokens for t in ts]) if ts else 0.0,
        }
    pol = exp2["policies"]
    if {"never", "always", "divergence_gated"} <= set(pol):
        dg, nv, al = pol["divergence_gated"], pol["never"], pol["always"]
        beats_success = (
            dg["success"]["rate"] >= nv["success"]["rate"]
            and dg["success"]["rate"] >= al["success"]["rate"] - 1e-9
        )
        beats_cost = dg["questions_per_task_mean"] <= al["questions_per_task_mean"]
        overlap = not (
            dg["success"]["ci95"][0] > nv["success"]["ci95"][1]
            or nv["success"]["ci95"][0] > dg["success"]["ci95"][1]
        )
        exp2["verdict"] = (
            "GATING WINS — better than never-ask and cheaper than always-ask"
            if beats_success and beats_cost and not overlap
            else "NO WIN — assume-first default is not beaten (CIs overlap or cost is worse)"
        )

    # ---- Experiment 3: defeater loop ------------------------------------
    defeats = store.defeats()
    confirmed = [d for d in defeats if d.confirmed is True]
    checked = [d for d in defeats if d.confirmed is not None]
    reps = store.repair_trials()
    exp3: dict[str, Any] = {
        "evidence_events": len(store.evidence()),
        "defeats_fired": len(defeats),
        "defeat_precision": _rate(len(confirmed), len(checked)),
        "mean_blast_radius": (
            statistics.fmean([len(d.affected_artifacts) for d in defeats]) if defeats else 0.0
        ),
    }
    for strat in ("targeted", "full_rerun"):
        rs = [r for r in reps if r.strategy == strat]
        if rs:
            exp3[strat] = {
                "n": len(rs),
                "pass": _rate(sum(1 for r in rs if r.passed), len(rs)),
                "tokens_mean": statistics.fmean([r.tokens for r in rs]),
                "seconds_mean": statistics.fmean([r.seconds for r in rs]),
            }
    if "targeted" in exp3 and "full_rerun" in exp3:
        t, f = exp3["targeted"], exp3["full_rerun"]
        cheaper = t["tokens_mean"] < f["tokens_mean"]
        as_good = t["pass"]["rate"] >= f["pass"]["rate"] - 1e-9
        exp3["verdict"] = (
            f"TARGETED WINS — {(1 - t['tokens_mean'] / max(f['tokens_mean'], 1)) * 100:.0f}% "
            "fewer tokens at equal or better pass rate"
            if cheaper and as_good
            else "NO WIN — targeted repair is not cheaper-and-as-good than a full rerun"
        )

    return {
        "counts": store.counts(),
        "experiment_1_base_rate": exp1,
        "prepass_agreement": agreement,
        "experiment_2_ask_policy": exp2,
        "experiment_3_defeater_loop": exp3,
    }


def render_text(m: dict[str, Any]) -> str:
    e1 = m["experiment_1_base_rate"]
    lbw = e1["load_bearing_wrong_rate"]
    ag = m["prepass_agreement"]
    L = []
    L.append("=" * 66)
    L.append("EXPERIMENT 1 — BASE RATE")
    L.append("=" * 66)
    L.append(f"  tasks ingested            {e1['tasks']}")
    L.append(f"  assumptions extracted     {e1['assumptions_total']}")
    L.append(f"  per task (mean / median)  {e1['assumptions_per_task_mean']:.2f} / "
             f"{e1['assumptions_per_task_median']:.1f}")
    L.append(f"  tasks with zero           {e1['tasks_with_zero_assumptions']}")
    L.append(f"  human-adjudicated         {e1['adjudicated_human']}")
    L.append("")
    L.append(f"  wrong                     {_fmt(e1['wrong_rate'])}")
    L.append(f"  LOAD-BEARING WRONG        {_fmt(lbw)}   <-- the number")
    L.append(f"  unknowable                {_fmt(e1['unknowable_rate'])}")
    L.append(f"  load-bearing-wrong/task   {e1['load_bearing_wrong_per_task']:.2f}")
    L.append("")
    L.append(f"  VERDICT: {e1['kill_verdict']}")
    L.append("")
    L.append("  by provenance (the counter-argument lives here):")
    for p, d in sorted(e1["by_provenance"].items()):
        L.append(f"    {p:16s} extracted={d['extracted']:4d}  adjudicated={d['adjudicated']:4d}"
                 f"  lbw={d['load_bearing_wrong']:3d}  ({d['lbw_rate_of_adjudicated'] * 100:.1f}%)")
    if e1["by_category"]:
        L.append("  load-bearing-wrong by category:")
        for c, n in sorted(e1["by_category"].items(), key=lambda x: -x[1]):
            L.append(f"    {c:16s} {n}")
    L.append("")
    L.append(f"  pre-pass agreement        {_fmt(ag['verdict_and_material_agreement'])} "
             f"(n={ag['n']}) automatable={ag['automatable']}")

    e2 = m["experiment_2_ask_policy"]
    if e2["n_trials"]:
        L.append("")
        L.append("=" * 66)
        L.append("EXPERIMENT 2 — ASK POLICY")
        L.append("=" * 66)
        for p, d in e2["policies"].items():
            L.append(f"  {p:18s} success={_fmt(d['success'])}  "
                     f"q/task={d['questions_per_task_mean']:.2f}  "
                     f"tokens={d['tokens_mean']:.0f}")
        if "verdict" in e2:
            L.append(f"\n  VERDICT: {e2['verdict']}")

    e3 = m["experiment_3_defeater_loop"]
    if e3["defeats_fired"] or e3["evidence_events"]:
        L.append("")
        L.append("=" * 66)
        L.append("EXPERIMENT 3 — DEFEATER LOOP")
        L.append("=" * 66)
        L.append(f"  evidence events           {e3['evidence_events']}")
        L.append(f"  defeats fired             {e3['defeats_fired']}")
        L.append(f"  defeat precision          {_fmt(e3['defeat_precision'])}")
        L.append(f"  mean blast radius         {e3['mean_blast_radius']:.1f} artifacts")
        for s in ("targeted", "full_rerun"):
            if s in e3:
                d = e3[s]
                L.append(f"  {s:18s} pass={_fmt(d['pass'])}  "
                         f"tokens={d['tokens_mean']:.0f}  secs={d['seconds_mean']:.1f}")
        if "verdict" in e3:
            L.append(f"\n  VERDICT: {e3['verdict']}")
    return "\n".join(L)


def _fmt(r: dict[str, Any]) -> str:
    return (f"{r['rate'] * 100:5.1f}%  [{r['ci95'][0] * 100:.1f}–{r['ci95'][1] * 100:.1f}]"
            f"  ({r['k']}/{r['n']})")
