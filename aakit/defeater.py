"""Experiment 3 — the defeater loop.

This is the piece nobody has shipped: a monitor that watches incoming evidence,
decides which recorded assumptions it kills, computes the blast radius, and
regenerates only that.

Structure is a stripped-down ATMS (de Kleer 1986):

  assumption --justifies--> artifact          (the justification network)
  evidence   --defeats---->  assumption        (undermining/undercutting/rebutting)
  blast radius = artifacts justified by defeated assumptions, plus assumptions
                 that share those artifacts (one hop — full transitive closure
                 needs derived-assumption links the extractor does not yet emit)

Then the actual question: is targeted regeneration cheaper than starting over,
at equal or better correctness? If it is not, the ledger buys you nothing
operationally and only has value as an audit artifact.

Everything runs against a COPY of the repo in a temp dir. The kit never writes
to the directory it is measuring.
"""

from __future__ import annotations

import json
import shutil
import subprocess
import tempfile
import time
from collections import defaultdict
from pathlib import Path
from typing import Any

from .config import Config
from .llm import LAST_USAGE, LLMError, complete_json
from .schema import DEFEAT_SCHEMA, Defeat, Evidence, RepairTrial
from .store import Store
from .transcripts import load_trace

DEFEAT_SYSTEM = """\
You decide whether one piece of evidence defeats one recorded assumption.

An assumption is DEFEATED when the evidence makes it false or inapplicable. \
Classify how:
  undermining   the assumption's premise is false
  undercutting  the assumption may hold generally but does not apply here
  rebutting     what the assumption implies is directly contradicted

Be strict. Evidence that is merely *related* to the assumption does not defeat \
it. Evidence that is consistent with it does not defeat it. Most (evidence, \
assumption) pairs are not defeats — `defeated: false` is the common answer, and \
a false positive here is worse than a miss, because it triggers pointless rework.
"""

DEFEAT_USER = """\
ASSUMPTION
  statement: {statement}
  support:   {support}
  its own stated defeater: {defeater}
  justifies: {justifies}

EVIDENCE ({kind})
{payload}
"""

REPAIR_SCHEMA: dict[str, Any] = {
    "type": "object",
    "required": ["files"],
    "properties": {
        "files": {
            "type": "array",
            "items": {
                "type": "object",
                "required": ["path", "content"],
                "properties": {
                    "path": {"type": "string"},
                    "content": {"type": "string"},
                },
            },
        }
    },
}

TARGETED_SYSTEM = """\
An assumption the original work rested on has been proven false. You are given \
ONLY the files that depended on it. Rewrite exactly those files so they are \
correct under the corrected assumption.

Change nothing that does not follow from the correction. Return complete file \
contents, not diffs.
"""

FULL_SYSTEM = """\
Redo this task from scratch, now knowing the corrected fact. Return complete \
file contents for every file the task requires.
"""


# --------------------------------------------------------------------------
# Dependency index
# --------------------------------------------------------------------------


def _norm(artifact: str) -> str:
    """'src/x.py:L10-L40' -> 'src/x.py'."""
    return artifact.split(":", 1)[0].strip()


def build_index(store: Store, task_id: str | None = None) -> dict[str, list[str]]:
    """artifact path -> [assumption_id]"""
    idx: dict[str, list[str]] = defaultdict(list)
    for a in store.assumptions(task_id):
        for art in a.justifies:
            idx[_norm(art)].append(a.assumption_id)
    return dict(idx)


def implicated_paths(payload: str, known: list[str]) -> list[str]:
    """Which known artifact paths does this evidence mention?"""
    hits = []
    for p in known:
        if p and (p in payload or Path(p).name in payload):
            hits.append(p)
    return hits


# --------------------------------------------------------------------------
# Evidence intake
# --------------------------------------------------------------------------


def observe_command(store: Store, task_id: str, cmd: str, cwd: Path) -> Evidence:
    """Run a verification command and record its output as evidence."""
    proc = subprocess.run(
        cmd, shell=True, cwd=str(cwd), capture_output=True, text=True, timeout=900
    )
    payload = (
        f"$ {cmd}\nexit={proc.returncode}\n"
        f"--- stdout ---\n{proc.stdout[-6000:]}\n--- stderr ---\n{proc.stderr[-6000:]}"
    )
    ev = Evidence.new(task_id, "test_failure" if proc.returncode else "test_pass", payload)
    store.put(ev)
    return ev


def observe_text(store: Store, task_id: str, kind: str, payload: str) -> Evidence:
    ev = Evidence.new(task_id, kind, payload[:20000])
    store.put(ev)
    return ev


# --------------------------------------------------------------------------
# Defeat detection
# --------------------------------------------------------------------------


def check_defeats(
    cfg: Config,
    store: Store,
    ev: Evidence,
    *,
    min_confidence: float = 0.6,
    scope: str = "implicated",
    verbose: bool = True,
) -> list[Defeat]:
    """Test the evidence against the task's assumptions.

    scope='implicated' only tests assumptions whose artifacts the evidence
    mentions — cheap, and how a real monitor would work. scope='all' tests
    everything in the task, which is the honest way to measure how many
    defeats the cheap filter misses.
    """
    asms = store.assumptions(ev.task_id)
    if not asms:
        return []

    if scope == "implicated":
        idx = build_index(store, ev.task_id)
        paths = implicated_paths(ev.payload, list(idx))
        allowed = {aid for p in paths for aid in idx[p]}
        # User corrections are not scoped to a file — they can hit anything.
        if ev.kind == "user_correction" or not allowed:
            candidates = asms
        else:
            candidates = [a for a in asms if a.assumption_id in allowed]
    else:
        candidates = asms

    idx = build_index(store, ev.task_id)
    out: list[Defeat] = []
    for a in candidates:
        try:
            d = complete_json(
                DEFEAT_SYSTEM,
                DEFEAT_USER.format(
                    statement=a.statement,
                    support=a.support or "(none)",
                    defeater=a.defeater,
                    justifies=", ".join(a.justifies) or "(none)",
                    kind=ev.kind,
                    payload=ev.payload[:8000],
                ),
                DEFEAT_SCHEMA,
                backend=cfg.backend, model=cfg.model,
            )
        except LLMError as e:
            if verbose:
                print(f"  ! defeat check failed for {a.assumption_id}: {e}")
            continue

        if not d.get("defeated") or float(d.get("confidence") or 0) < min_confidence:
            continue

        direct = [_norm(x) for x in a.justifies]
        # One hop: anything else justified by an assumption sharing these files
        # is also suspect, because it was written under the same belief.
        neighbours: set[str] = set()
        for p in direct:
            for aid in idx.get(p, []):
                if aid == a.assumption_id:
                    continue
                sib = next((x for x in asms if x.assumption_id == aid), None)
                if sib:
                    neighbours.update(_norm(x) for x in sib.justifies)

        dft = Defeat.new(
            assumption_id=a.assumption_id,
            evidence_id=ev.evidence_id,
            kind=str(d.get("kind") or "undermining"),
            confidence=float(d.get("confidence") or 0),
            affected_artifacts=sorted(set(direct) | neighbours),
        )
        store.put(dft)
        out.append(dft)
        if verbose:
            print(f"  DEFEAT [{dft.kind}] conf={dft.confidence:.2f}  {a.statement[:90]}")
            print(f"         blast radius: {', '.join(dft.affected_artifacts) or '(none)'}")
            print(f"         reason: {str(d.get('reason'))[:160]}")
    return out


def confirm_defeats(store: Store) -> int:
    """Ask the human whether each fired defeat was real. Feeds defeat precision."""
    pend = [d for d in store.defeats() if d.confirmed is None]
    if not pend:
        print("No unconfirmed defeats.")
        return 0
    asms = {a.assumption_id: a for a in store.assumptions()}
    n = 0
    for d in pend:
        a = asms.get(d.assumption_id)
        print("=" * 70)
        print(f"  ASSUMPTION {a.statement if a else d.assumption_id}")
        print(f"  KIND {d.kind}  CONF {d.confidence:.2f}")
        print(f"  AFFECTS {', '.join(d.affected_artifacts) or '(none)'}")
        k = input("  real defeat? [y/n/s/q] > ").strip().lower()
        if k == "q":
            break
        if k == "s":
            continue
        from dataclasses import replace

        store.put(replace(d, confirmed=(k == "y")))
        n += 1
    return n


# --------------------------------------------------------------------------
# Repair comparison
# --------------------------------------------------------------------------


def _write_files(root: Path, files: list[dict]) -> list[str]:
    written = []
    for f in files:
        rel = str(f.get("path") or "").lstrip("/")
        if not rel or ".." in Path(rel).parts:
            continue
        p = root / rel
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(str(f.get("content") or ""), encoding="utf-8")
        written.append(rel)
    return written


def _read_files(root: Path, paths: list[str], cap: int = 20000) -> str:
    chunks = []
    for rel in paths:
        p = root / rel
        if p.exists() and p.is_file():
            try:
                chunks.append(f"--- {rel} ---\n{p.read_text(encoding='utf-8')[:cap]}")
            except (OSError, UnicodeDecodeError):
                continue
    return "\n\n".join(chunks)


def _tok() -> int:
    return LAST_USAGE.input_tokens + LAST_USAGE.output_tokens


def repair_compare(
    cfg: Config,
    store: Store,
    task_id: str,
    repo: Path,
    verify_cmd: str,
    correction: str,
    *,
    defeat_id: str | None = None,
    verbose: bool = True,
) -> list[RepairTrial]:
    """Targeted regeneration vs full rerun, both in disposable copies of `repo`."""
    task = store.task(task_id)
    if not task:
        raise ValueError(f"unknown task {task_id}")

    defeats = [d for d in store.defeats() if not defeat_id or d.defeat_id == defeat_id]
    affected = sorted({p for d in defeats for p in d.affected_artifacts})
    if not affected:
        affected = [p for p in task.files_touched]
    if verbose:
        print(f"  affected artifacts ({len(affected)}): {', '.join(affected) or '(none)'}")

    trials: list[RepairTrial] = []

    for strategy in ("targeted", "full_rerun"):
        with tempfile.TemporaryDirectory(prefix="aakit_repair_") as tmp:
            work = Path(tmp) / "repo"
            shutil.copytree(repo, work, symlinks=True, ignore=shutil.ignore_patterns(
                ".git", "node_modules", "__pycache__", ".venv", "venv", "*.pyc"
            ))
            t0, s0 = _tok(), time.time()
            try:
                if strategy == "targeted":
                    body = (
                        f"CORRECTED FACT:\n{correction}\n\n"
                        f"FILES THAT DEPENDED ON THE FALSE ASSUMPTION:\n"
                        f"{_read_files(work, affected)}"
                    )
                    out = complete_json(TARGETED_SYSTEM, body, REPAIR_SCHEMA,
                                        backend=cfg.backend, model=cfg.model)
                else:
                    body = (
                        f"ORIGINAL TASK:\n{task.prompt}\n\n"
                        f"CORRECTED FACT:\n{correction}\n\n"
                        f"CURRENT STATE OF THE RELEVANT FILES:\n"
                        f"{_read_files(work, task.files_touched or affected)}"
                    )
                    out = complete_json(FULL_SYSTEM, body, REPAIR_SCHEMA,
                                        backend=cfg.backend, model=cfg.model)
                _write_files(work, out.get("files") or [])
                proc = subprocess.run(verify_cmd, shell=True, cwd=str(work),
                                      capture_output=True, text=True, timeout=900)
                passed = proc.returncode == 0
            except (LLMError, subprocess.TimeoutExpired) as e:
                if verbose:
                    print(f"  ! {strategy} failed: {e}")
                passed = False

            tr = RepairTrial.new(
                task_id=task_id, strategy=strategy, passed=passed,
                tokens=_tok() - t0, seconds=time.time() - s0,
            )
            store.put(tr)
            trials.append(tr)
            if verbose:
                print(f"  {strategy:12s} {'PASS' if passed else 'fail'}  "
                      f"tokens={tr.tokens}  {tr.seconds:.1f}s")
    return trials
