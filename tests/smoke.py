#!/usr/bin/env python3
"""End-to-end smoke test with synthetic data. No LLM calls, no network.

    python3 tests/smoke.py

Seeds a store with known values, checks the metrics math (including the Wilson
intervals and every kill-criterion branch), and renders the HTML report.
"""

from __future__ import annotations

import sys
import tempfile
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from aakit import metrics, report  # noqa: E402
from aakit.schema import (  # noqa: E402
    Assumption, AskTrial, Defeat, Evidence, RepairTrial, Task, Verdict,
)
from aakit.store import Store  # noqa: E402

FAIL = 0


def check(name: str, cond: bool, detail: str = "") -> None:
    global FAIL
    if cond:
        print(f"  ok   {name}")
    else:
        FAIL += 1
        print(f"  FAIL {name} {detail}")


def approx(a: float, b: float, tol: float = 1e-6) -> bool:
    return abs(a - b) < tol


# --------------------------------------------------------------------------


def test_wilson() -> None:
    print("\nwilson interval")
    lo, hi = metrics.wilson(0, 50)
    check("k=0 gives lower bound 0", approx(lo, 0.0))
    check("k=0 upper bound is nonzero and < 10%", 0 < hi < 0.10, f"hi={hi:.4f}")
    lo, hi = metrics.wilson(2, 50)
    check("4% point estimate has upper bound > 10%", hi > 0.10, f"hi={hi:.4f}")
    check("  (this is why the kill criterion uses the bound)", True)
    lo, hi = metrics.wilson(50, 50)
    check("k=n upper bound capped at 1.0", approx(hi, 1.0))
    lo, hi = metrics.wilson(0, 0)
    check("n=0 does not explode", (lo, hi) == (0.0, 0.0))


def seed(store: Store, n_tasks: int, per_task: int,
         wrong_material: int, wrong_immaterial: int, unknowable: int) -> None:
    """Seed n_tasks tasks with per_task assumptions each, then adjudicate."""
    asms: list[Assumption] = []
    provs = ["invented", "from_context", "from_evidence", "from_convention"]
    for i in range(n_tasks):
        t = Task.new(session_id="s1", prompt=f"task number {i} with enough characters")
        store.put(t)
        for j in range(per_task):
            a = Assumption.new(
                task_id=t.task_id,
                statement=f"assumption {i}.{j}",
                category="data_shape",
                provenance=provs[(i + j) % len(provs)],
                support="",
                justifies=[f"src/mod{j}.py"],
                defeater="check the schema",
                entrenchment=0.5,
                agent_confidence=0.7,
                predicted_load_bearing=(j % 2 == 0),
            )
            store.put(a)
            asms.append(a)

    for idx, a in enumerate(asms):
        if idx < wrong_material:
            v, m = "wrong", True
        elif idx < wrong_material + wrong_immaterial:
            v, m = "wrong", False
        elif idx < wrong_material + wrong_immaterial + unknowable:
            v, m = "unknowable", False
        else:
            v, m = "correct", False
        store.put(
            Verdict(
                assumption_id=a.assumption_id, verdict=v, material=m,
                adjudicated_by="human",
                llm_proposed=v,                      # perfect agreement, for the check below
                llm_proposed_material=m,
            )
        )


def test_kill_branches() -> None:
    print("\nkill criterion branches")

    cases = [
        # (n_assumptions, wrong_material, expected substring)
        (20, 1, "insufficient_n"),
        (200, 2, "KILL"),          # 1% of 200 → upper bound well under 5%
        (100, 30, "SURVIVES"),     # 30% → lower bound well above 5%
        (60, 3, "INCONCLUSIVE"),   # 5% of 60 → CI straddles
    ]
    for n_asm, wm, expect in cases:
        with tempfile.TemporaryDirectory() as td:
            st = Store(Path(td) / "t.db")
            seed(st, n_tasks=max(1, n_asm // 4), per_task=4,
                 wrong_material=wm, wrong_immaterial=1, unknowable=1)
            m = metrics.compute(st)
            got = m["experiment_1_base_rate"]["kill_verdict"]
            r = m["experiment_1_base_rate"]["load_bearing_wrong_rate"]
            check(
                f"n≈{n_asm} k={wm} → {expect}",
                got.startswith(expect),
                f"got {got!r} rate={r['rate']:.3f} ci={r['ci95']}",
            )


def test_full_pipeline() -> None:
    print("\nfull pipeline")
    with tempfile.TemporaryDirectory() as td:
        td = Path(td)
        st = Store(td / "t.db")
        seed(st, n_tasks=15, per_task=4, wrong_material=6,
             wrong_immaterial=4, unknowable=5)

        # experiment 2 — gated should win: same success as always, fewer questions
        for rep in range(3):
            for i in range(8):
                st.put(AskTrial.new(f"t{i}", "never", questions_asked=0,
                                    success=(i < 5), wall_tokens=1000))
                st.put(AskTrial.new(f"t{i}", "always", questions_asked=3,
                                    success=(i < 7), wall_tokens=2600))
                st.put(AskTrial.new(f"t{i}", "divergence_gated", questions_asked=(1 if i < 4 else 0),
                                    success=(i < 7), wall_tokens=1500))

        # experiment 3
        task_id = st.tasks()[0].task_id
        ev = Evidence.new(task_id, "test_failure", "AssertionError in src/mod0.py")
        st.put(ev)
        asm_id = st.assumptions(task_id)[0].assumption_id
        for i in range(5):
            d = Defeat.new(assumption_id=asm_id, evidence_id=ev.evidence_id,
                           kind="undermining", confidence=0.8,
                           affected_artifacts=["src/mod0.py", "src/mod1.py"])
            d.confirmed = i < 4          # 4/5 precision
            st.put(d)
        for i in range(4):
            st.put(RepairTrial.new(task_id, "targeted", passed=True,
                                   tokens=4000, seconds=30.0))
            st.put(RepairTrial.new(task_id, "full_rerun", passed=True,
                                   tokens=15000, seconds=95.0))

        m = metrics.compute(st)
        e1 = m["experiment_1_base_rate"]
        e2 = m["experiment_2_ask_policy"]
        e3 = m["experiment_3_defeater_loop"]

        check("60 assumptions across 15 tasks", e1["assumptions_total"] == 60)
        check("per-task mean is 4.0", approx(e1["assumptions_per_task_mean"], 4.0))
        check("load-bearing-wrong is 6/60", e1["load_bearing_wrong_rate"]["k"] == 6
              and e1["load_bearing_wrong_rate"]["n"] == 60)
        check("wrong (any) is 10/60", e1["wrong_rate"]["k"] == 10)
        check("unknowable is 5/60", e1["unknowable_rate"]["k"] == 5)
        check("provenance split is populated", len(e1["by_provenance"]) == 4)
        check("provenance lbw sums to total lbw",
              sum(d["load_bearing_wrong"] for d in e1["by_provenance"].values()) == 6)
        check("prepass agreement is 100%",
              approx(m["prepass_agreement"]["verdict_and_material_agreement"]["rate"], 1.0))
        check("agreement marked automatable", m["prepass_agreement"]["automatable"])

        check("exp2 has 3 policies", len(e2["policies"]) == 3)
        check("gated asks fewer questions than always",
              e2["policies"]["divergence_gated"]["questions_per_task_mean"]
              < e2["policies"]["always"]["questions_per_task_mean"])
        check("exp2 emits a verdict", "verdict" in e2)

        check("defeat precision is 4/5", e3["defeat_precision"]["k"] == 4
              and e3["defeat_precision"]["n"] == 5)
        check("blast radius is 2.0", approx(e3["mean_blast_radius"], 2.0))
        check("exp3 says targeted wins", e3.get("verdict", "").startswith("TARGETED WINS"),
              e3.get("verdict", ""))

        txt = metrics.render_text(m)
        check("text render includes the headline", "LOAD-BEARING WRONG" in txt)

        out = report.write_report(st, td / "r.html")
        html_text = out.read_text()
        check("report renders", out.exists() and len(html_text) > 4000)
        check("report is well-formed", html_text.count("<div") == html_text.count("</div>"),
              f"{html_text.count('<div')} open vs {html_text.count('</div>')} close")
        check("report has no unrendered placeholders", "{" not in html_text.split("<style>")[0])


def test_roundtrip() -> None:
    print("\nstore round-trip")
    with tempfile.TemporaryDirectory() as td:
        st = Store(Path(td) / "t.db")
        t = Task.new(session_id="s", prompt="p" * 40, files_touched=["a.py", "b.py"])
        st.put(t)
        got = st.task(t.task_id)
        check("list field survives round-trip", got.files_touched == ["a.py", "b.py"])
        a = Assumption.new(task_id=t.task_id, statement="s", category="scope",
                           provenance="invented", support="", justifies=["x.py:L1-L5"],
                           defeater="d", entrenchment=0.1, agent_confidence=0.2,
                           predicted_load_bearing=True)
        st.put(a)
        check("bool field survives round-trip",
              st.assumptions(t.task_id)[0].predicted_load_bearing is True)
        d = Defeat.new(assumption_id=a.assumption_id, evidence_id="e", kind="rebutting",
                       confidence=0.9, affected_artifacts=["x.py"])
        st.put(d)
        check("None bool stays None", st.defeats()[0].confirmed is None)
        check("unreviewed finds the new assumption", len(st.unreviewed()) == 1)
        st.put(Verdict(assumption_id=a.assumption_id, verdict="correct", material=False,
                       adjudicated_by="human"))
        check("unreviewed empties after human verdict", len(st.unreviewed()) == 0)


def test_transcript_parsing() -> None:
    print("\ntranscript parsing")
    from aakit.config import Config
    from aakit.transcripts import redact, render_trace

    cfg = Config()
    dirty = "api_key: sk-abcdefghijklmnopqrstuvwx and mail me at bob@example.com"
    clean = redact(dirty, cfg.redact_patterns)
    check("redacts api keys", "sk-abcdefghij" not in clean, clean)
    check("redacts emails", "bob@example.com" not in clean, clean)

    events = [("say", "x" * 500) for _ in range(50)]
    tr = render_trace("prompt", events, cap=3000)
    check("trace respects the cap", len(tr) <= 3200, f"len={len(tr)}")
    check("truncation is middle-out", "elided" in tr)
    check("prompt survives truncation", "prompt" in tr)


def main() -> int:
    print("aakit smoke test")
    test_wilson()
    test_roundtrip()
    test_transcript_parsing()
    test_kill_branches()
    test_full_pipeline()
    print()
    if FAIL:
        print(f"{FAIL} check(s) FAILED")
        return 1
    print("all checks passed")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
