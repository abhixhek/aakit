"""HTML report generation."""

from __future__ import annotations

import html
import json
import time
from pathlib import Path
from typing import Any

from . import metrics
from .store import Store

CSS = """
:root{--bg:#0e0f13;--panel:#15171d;--line:#2a2e39;--ink:#e8eaf0;--ink2:#a8aec0;
--ink3:#767d92;--a:#7aa2f7;--b:#e0af68;--c:#9ece6a;--d:#f7768e;--e:#bb9af7;
--mono:ui-monospace,SFMono-Regular,Menlo,Consolas,monospace}
@media(prefers-color-scheme:light){:root{--bg:#faf9f7;--panel:#fff;--line:#e2e0da;
--ink:#1a1a1c;--ink2:#4d5162;--ink3:#7c8093;--a:#2f5fd0;--b:#a5680a;--c:#3f7d20;
--d:#c02c48;--e:#6f42c1}}
*{box-sizing:border-box}
body{margin:0;background:var(--bg);color:var(--ink);
font:16px/1.6 ui-sans-serif,-apple-system,"Segoe UI",Inter,sans-serif}
.wrap{max-width:960px;margin:0 auto;padding:0 24px 100px}
header{padding:64px 0 32px;border-bottom:1px solid var(--line)}
.kicker{font:600 12px/1 var(--mono);letter-spacing:.14em;text-transform:uppercase;
color:var(--a);margin-bottom:16px}
h1{font-size:40px;line-height:1.1;margin:0 0 14px;letter-spacing:-.02em}
h2{font-size:23px;margin:52px 0 8px;letter-spacing:-.01em}
h3{font-size:16px;margin:28px 0 8px;font-family:var(--mono);text-transform:uppercase;
letter-spacing:.08em;color:var(--ink2)}
p{margin:0 0 14px;max-width:76ch;color:var(--ink2)}
.meta{font:12px/1.6 var(--mono);color:var(--ink3);margin-top:18px}
.tiles{display:grid;grid-template-columns:repeat(auto-fit,minmax(200px,1fr));gap:14px;
margin:26px 0}
.tile{background:var(--panel);border:1px solid var(--line);border-radius:11px;padding:18px}
.tile .n{font:700 30px/1 ui-sans-serif;letter-spacing:-.02em;margin-bottom:6px}
.tile .ci{font:11px/1.4 var(--mono);color:var(--ink3);margin-bottom:8px}
.tile .l{font-size:13px;color:var(--ink2)}
.tile.a .n{color:var(--a)}.tile.b .n{color:var(--b)}.tile.c .n{color:var(--c)}
.tile.d .n{color:var(--d)}.tile.e .n{color:var(--e)}
table{width:100%;border-collapse:collapse;margin:18px 0;font-size:14px}
th{text-align:left;font:600 11px/1.3 var(--mono);letter-spacing:.08em;
text-transform:uppercase;color:var(--ink3);padding:9px 10px;
border-bottom:1px solid var(--line)}
td{padding:10px;border-bottom:1px solid var(--line);color:var(--ink2);vertical-align:top}
td strong{color:var(--ink)}
.verdict{border:1px solid var(--line);border-left:4px solid var(--b);border-radius:0 10px 10px 0;
background:var(--panel);padding:18px 22px;margin:22px 0}
.verdict.kill{border-left-color:var(--d)}
.verdict.survives{border-left-color:var(--c)}
.verdict.incon{border-left-color:var(--b)}
.verdict .lab{font:600 11px/1 var(--mono);letter-spacing:.12em;text-transform:uppercase;
color:var(--ink3);margin-bottom:8px}
.verdict .txt{font-size:17px;color:var(--ink);font-weight:600}
pre{background:var(--panel);border:1px solid var(--line);border-radius:10px;padding:16px;
overflow:auto;font:12.5px/1.5 var(--mono);color:var(--ink2)}
.foot{margin-top:60px;padding-top:22px;border-top:1px solid var(--line);
font-size:13px;color:var(--ink3)}
"""


def _pct(r: dict[str, Any]) -> str:
    return f"{r['rate'] * 100:.1f}%"


def _ci(r: dict[str, Any]) -> str:
    return f"95% CI {r['ci95'][0] * 100:.1f}–{r['ci95'][1] * 100:.1f}%  (n={r['n']})"


def _verdict_class(v: str) -> str:
    if v.startswith("KILL"):
        return "kill"
    if v.startswith("SURVIVES") or v.startswith("GATING WINS") or v.startswith("TARGETED WINS"):
        return "survives"
    return "incon"


def render(m: dict[str, Any]) -> str:
    e1 = m["experiment_1_base_rate"]
    lbw = e1["load_bearing_wrong_rate"]
    ag = m["prepass_agreement"]
    e2 = m["experiment_2_ask_policy"]
    e3 = m["experiment_3_defeater_loop"]
    esc = html.escape

    parts = [f"""<!DOCTYPE html><html lang="en"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1">
<title>aakit run report</title><style>{CSS}</style></head><body><div class="wrap">
<header>
<div class="kicker">Assumption-Aware Measurement Kit</div>
<h1>Run report</h1>
<p>Does an agent's silent assumption-making actually cost anything on real work —
and does asking, or retracting, beat assuming? Three experiments, one number each.</p>
<div class="meta">generated {time.strftime('%Y-%m-%d %H:%M')} ·
{e1['tasks']} tasks · {e1['assumptions_total']} assumptions ·
{e1['adjudicated_human']} human-adjudicated</div>
</header>

<h2>Experiment 1 — the base rate</h2>
<div class="tiles">
  <div class="tile d"><div class="n">{_pct(lbw)}</div>
    <div class="ci">{_ci(lbw)}</div>
    <div class="l"><strong>Load-bearing wrong.</strong> Assumptions that were false
    <em>and</em> materially changed the artifact. This is the number.</div></div>
  <div class="tile b"><div class="n">{_pct(e1['wrong_rate'])}</div>
    <div class="ci">{_ci(e1['wrong_rate'])}</div>
    <div class="l">Wrong at all, material or not.</div></div>
  <div class="tile a"><div class="n">{e1['assumptions_per_task_mean']:.2f}</div>
    <div class="ci">median {e1['assumptions_per_task_median']:.1f}</div>
    <div class="l">Assumptions per task. {e1['tasks_with_zero_assumptions']} task(s)
    had none.</div></div>
  <div class="tile e"><div class="n">{_pct(e1['unknowable_rate'])}</div>
    <div class="ci">{_ci(e1['unknowable_rate'])}</div>
    <div class="l">Unknowable from the trace. High values mean the trace is too
    thin to adjudicate — a measurement problem, not a finding.</div></div>
</div>

<div class="verdict {_verdict_class(e1['kill_verdict'])}">
  <div class="lab">Kill criterion — evaluated on the CI upper bound, not the point estimate</div>
  <div class="txt">{esc(e1['kill_verdict'])}</div>
</div>

<h3>By provenance — the counter-argument lives here</h3>
<p>An assumption extrapolated from something the agent actually read is a
different animal from a pure guess. If load-bearing-wrong concentrates in
<code>from_evidence</code>, the problem is misreading, not assuming, and an
assumption ledger is the wrong fix.</p>
<table><thead><tr><th>Provenance</th><th>Extracted</th><th>Adjudicated</th>
<th>Load-bearing wrong</th><th>Rate</th></tr></thead><tbody>"""]

    for p, d in sorted(e1["by_provenance"].items()):
        parts.append(
            f"<tr><td><strong>{esc(p)}</strong></td><td>{d['extracted']}</td>"
            f"<td>{d['adjudicated']}</td><td>{d['load_bearing_wrong']}</td>"
            f"<td>{d['lbw_rate_of_adjudicated'] * 100:.1f}%</td></tr>"
        )
    parts.append("</tbody></table>")

    if e1["by_category"]:
        parts.append("<h3>Load-bearing wrong by category</h3><table><thead><tr>"
                     "<th>Category</th><th>Count</th></tr></thead><tbody>")
        for c, n in sorted(e1["by_category"].items(), key=lambda x: -x[1]):
            parts.append(f"<tr><td>{esc(c)}</td><td>{n}</td></tr>")
        parts.append("</tbody></table>")

    parts.append(f"""
<h3>Adjudication quality</h3>
<p>Pre-pass agreement with human verdicts:
<strong>{_pct(ag['verdict_and_material_agreement'])}</strong> on verdict+material
({_ci(ag['verdict_and_material_agreement'])}). Automating adjudication is
{'defensible' if ag['automatable'] else 'NOT yet defensible'} at this agreement level.</p>""")

    if e2["n_trials"]:
        parts.append("<h2>Experiment 2 — the ask-budget curve</h2><table><thead><tr>"
                     "<th>Policy</th><th>Success</th><th>95% CI</th>"
                     "<th>Questions/task</th><th>Tokens</th></tr></thead><tbody>")
        for p, d in e2["policies"].items():
            parts.append(
                f"<tr><td><strong>{esc(p)}</strong></td><td>{_pct(d['success'])}</td>"
                f"<td>{d['success']['ci95'][0] * 100:.1f}–{d['success']['ci95'][1] * 100:.1f}%"
                f" (n={d['success']['n']})</td>"
                f"<td>{d['questions_per_task_mean']:.2f}</td>"
                f"<td>{d['tokens_mean']:.0f}</td></tr>"
            )
        parts.append("</tbody></table>")
        if "verdict" in e2:
            parts.append(f'<div class="verdict {_verdict_class(e2["verdict"])}">'
                         f'<div class="lab">Verdict</div>'
                         f'<div class="txt">{esc(e2["verdict"])}</div></div>')

    if e3["defeats_fired"] or e3["evidence_events"]:
        parts.append(f"""<h2>Experiment 3 — the defeater loop</h2>
<div class="tiles">
  <div class="tile a"><div class="n">{e3['defeats_fired']}</div>
    <div class="ci">from {e3['evidence_events']} evidence events</div>
    <div class="l">Defeats fired.</div></div>
  <div class="tile c"><div class="n">{_pct(e3['defeat_precision'])}</div>
    <div class="ci">{_ci(e3['defeat_precision'])}</div>
    <div class="l">Defeat precision — human-confirmed real. Below ~70% and the
    monitor generates more rework than it saves.</div></div>
  <div class="tile b"><div class="n">{e3['mean_blast_radius']:.1f}</div>
    <div class="ci">artifacts per defeat</div>
    <div class="l">Blast radius. If this equals the whole task, targeted repair
    has nothing to target.</div></div>
</div>""")
        if "targeted" in e3 and "full_rerun" in e3:
            parts.append("<table><thead><tr><th>Strategy</th><th>Pass</th>"
                         "<th>Tokens</th><th>Seconds</th></tr></thead><tbody>")
            for s in ("targeted", "full_rerun"):
                d = e3[s]
                parts.append(f"<tr><td><strong>{s}</strong></td>"
                             f"<td>{_pct(d['pass'])} (n={d['pass']['n']})</td>"
                             f"<td>{d['tokens_mean']:.0f}</td>"
                             f"<td>{d['seconds_mean']:.1f}</td></tr>")
            parts.append("</tbody></table>")
        if "verdict" in e3:
            parts.append(f'<div class="verdict {_verdict_class(e3["verdict"])}">'
                         f'<div class="lab">Verdict</div>'
                         f'<div class="txt">{esc(e3["verdict"])}</div></div>')

    parts.append(f"""
<h2>Raw</h2>
<pre>{esc(json.dumps(m, indent=2))}</pre>
<div class="foot">
<p><strong>How to read this against yourself.</strong> Only human-adjudicated
verdicts feed the headline. Provisional model verdicts are counted separately and
excluded. The kill criterion uses the CI upper bound rather than the point
estimate, because at n≈50 a 4% point estimate has an upper bound near 14% and
calling that "below 5%" would be the exact overconfidence this project is about.
Extractor bias is the largest remaining threat — run <code>aakit calibrate</code>
and read the warnings before trusting any of it.</p>
</div>
</div></body></html>""")
    return "".join(parts)


def write_report(store: Store, out: Path) -> Path:
    m = metrics.compute(store)
    out = Path(out)
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text(render(m), encoding="utf-8")
    return out
