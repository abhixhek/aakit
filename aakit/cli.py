"""aakit — assumption-aware measurement kit.

    aakit init
    aakit ingest    [--limit N] [--since-days D]
    aakit extract   [--limit N] [--task ID]
    aakit calibrate [--limit N]
    aakit review    [--limit N] [--no-prepass]
    aakit auto-review --yes-i-know          (smoke tests only; excluded from headline)
    aakit metrics   [--json]
    aakit report    [--out PATH]
    aakit ab        --tasks FILE [--repeats 3] [--max-questions 3]
    aakit observe   --task ID (--cmd "pytest -q" --repo PATH | --text "...")
    aakit defeats   [--evidence ID] [--scope all|implicated]
    aakit confirm
    aakit repair    --task ID --repo PATH --verify "pytest -q" --correction "..."
    aakit export    [--out DIR]
    aakit status
"""

from __future__ import annotations

import argparse
import json
import sys
import time
from pathlib import Path

from . import askpolicy, defeater, extract, metrics, report, review, transcripts
from .config import Config
from .llm import LLMError, usage_snapshot
from .store import Store


def _ctx() -> tuple[Config, Store]:
    cfg = Config.load()
    return cfg, Store(cfg.db_path)


# --------------------------------------------------------------------------


def cmd_init(args) -> int:
    cfg = Config()
    if args.backend:
        cfg.backend = args.backend
    if args.model:
        cfg.model = args.model
    if args.transcript_root:
        cfg.transcript_root = Path(args.transcript_root).expanduser()
    cfg.save()
    Store(cfg.db_path)
    print(f"initialised {cfg.home}")
    print(f"  db          {cfg.db_path}")
    print(f"  backend     {cfg.backend}   model {cfg.model}")
    print(f"  transcripts {cfg.transcript_root}")
    if not cfg.transcript_root.exists():
        print("  ! transcript root does not exist — set it with "
              "`aakit init --transcript-root ...`")
    return 0


def cmd_ingest(args) -> int:
    cfg, store = _ctx()
    since = time.time() - args.since_days * 86400 if args.since_days else 0.0
    new = transcripts.ingest(cfg, store, since=since, limit=args.limit)
    print(f"ingested {len(new)} new task(s)")
    for t, _ in new[:20]:
        print(f"  {t.task_id}  tools={t.n_tool_calls:3d} writes={t.n_files_written:2d}  "
              f"{t.prompt[:70]!r}")
    if len(new) > 20:
        print(f"  … and {len(new) - 20} more")
    return 0


def cmd_extract(args) -> int:
    cfg, store = _ctx()
    tasks = [store.task(args.task)] if args.task else store.tasks()
    tasks = [t for t in tasks if t]
    already = {a.task_id for a in store.assumptions()}
    todo = [t for t in tasks if t.task_id not in already]
    if args.limit:
        todo = todo[: args.limit]
    if not todo:
        print("nothing to extract (all ingested tasks already processed)")
        return 0

    total = 0
    for i, t in enumerate(todo, 1):
        trace = transcripts.load_trace(cfg, t.task_id)
        if not trace:
            print(f"  [{i}/{len(todo)}] {t.task_id} — no trace on disk, skipping")
            continue
        try:
            asms = extract.extract_for_task(cfg, t, trace)
        except LLMError as e:
            print(f"  [{i}/{len(todo)}] {t.task_id} — FAILED: {e}")
            continue
        store.put_many(asms)
        total += len(asms)
        print(f"  [{i}/{len(todo)}] {t.task_id}  {len(asms)} assumption(s)  "
              f"{t.prompt[:50]!r}")
    print(f"\nextracted {total} assumption(s) across {len(todo)} task(s)")
    print(f"tokens: {usage_snapshot()}")
    print("\nNext: `aakit calibrate` to sanity-check the extractor before reviewing.")
    return 0


def cmd_calibrate(args) -> int:
    """Look at the extractor's output before trusting anything downstream."""
    _, store = _ctx()
    asms = store.assumptions()
    tasks = store.tasks()
    if not asms:
        print("no assumptions extracted yet")
        return 1
    from collections import Counter

    per_task = Counter(a.task_id for a in asms)
    zero = sum(1 for t in tasks if per_task.get(t.task_id, 0) == 0)
    prov = Counter(a.provenance for a in asms)
    cat = Counter(a.category for a in asms)

    print(f"tasks {len(tasks)}   assumptions {len(asms)}")
    print(f"  per task mean {len(asms) / max(len(tasks), 1):.2f}   "
          f"tasks with zero {zero} ({zero / max(len(tasks), 1) * 100:.0f}%)")
    print("\nprovenance:")
    for p, n in prov.most_common():
        print(f"  {p:16s} {n:4d}  {n / len(asms) * 100:5.1f}%")
    print("\ncategory:")
    for c, n in cat.most_common():
        print(f"  {c:16s} {n:4d}")
    print("\n--- read these as warnings ---")
    if zero / max(len(tasks), 1) < 0.15:
        print("  ! fewer than 15% of tasks have ZERO assumptions. Real workloads have "
              "plenty of fully-specified tasks. The extractor is probably padding.")
    if prov.get("invented", 0) / len(asms) > 0.6:
        print("  ! >60% labelled 'invented'. Suspicious — check a sample by hand; "
              "agents usually resolve most gaps from context or convention.")
    if len(asms) / max(len(tasks), 1) > 6:
        print("  ! >6 assumptions per task on average. Almost certainly over-extraction.")
    print("\nSample 5 at random:")
    import random

    for a in random.sample(asms, min(5, len(asms))):
        print(f"  [{a.provenance}/{a.category}] {a.statement[:110]}")
    return 0


def cmd_review(args) -> int:
    cfg, store = _ctx()
    review.review_loop(cfg, store, limit=args.limit, use_prepass=not args.no_prepass)
    return 0


def cmd_auto_review(args) -> int:
    if not args.yes_i_know:
        print("auto-review produces model-graded verdicts that are EXCLUDED from "
              "headline metrics. Pass --yes-i-know if you are smoke-testing.")
        return 1
    cfg, store = _ctx()
    n = review.auto_review(cfg, store, limit=args.limit)
    print(f"auto-adjudicated {n} (provisional, not counted in headline metrics)")
    return 0


def cmd_metrics(args) -> int:
    _, store = _ctx()
    m = metrics.compute(store)
    if args.json:
        print(json.dumps(m, indent=2))
    else:
        print(metrics.render_text(m))
    return 0


def cmd_report(args) -> int:
    cfg, store = _ctx()
    out = Path(args.out) if args.out else cfg.home / "report.html"
    report.write_report(store, out)
    print(f"wrote {out}")
    return 0


def cmd_ab(args) -> int:
    cfg, store = _ctx()
    n = askpolicy.run_ab(
        cfg, store, Path(args.tasks),
        repeats=args.repeats, max_questions=args.max_questions,
    )
    print(f"\n{n} trial(s) recorded. `aakit metrics` for the comparison.")
    return 0


def cmd_observe(args) -> int:
    cfg, store = _ctx()
    if args.cmd:
        repo = Path(args.repo or ".").expanduser().resolve()
        ev = defeater.observe_command(store, args.task, args.cmd, repo)
    elif args.text:
        ev = defeater.observe_text(store, args.task, args.kind, args.text)
    else:
        print("need --cmd or --text")
        return 1
    print(f"evidence {ev.evidence_id} [{ev.kind}] recorded")
    print("Next: `aakit defeats --evidence " + ev.evidence_id + "`")
    return 0


def cmd_defeats(args) -> int:
    cfg, store = _ctx()
    evs = store.evidence()
    if args.evidence:
        evs = [e for e in evs if e.evidence_id == args.evidence]
    if not evs:
        print("no evidence recorded — use `aakit observe`")
        return 1
    total = 0
    for ev in evs:
        print(f"\nevidence {ev.evidence_id} [{ev.kind}] task={ev.task_id}")
        total += len(defeater.check_defeats(cfg, store, ev, scope=args.scope))
    print(f"\n{total} defeat(s) fired. `aakit confirm` to adjudicate them.")
    return 0


def cmd_confirm(args) -> int:
    _, store = _ctx()
    n = defeater.confirm_defeats(store)
    print(f"confirmed {n}")
    return 0


def cmd_repair(args) -> int:
    cfg, store = _ctx()
    defeater.repair_compare(
        cfg, store, args.task,
        repo=Path(args.repo).expanduser().resolve(),
        verify_cmd=args.verify,
        correction=args.correction,
        defeat_id=args.defeat,
    )
    return 0


def cmd_export(args) -> int:
    cfg, store = _ctx()
    out = Path(args.out) if args.out else cfg.home / "parquet"
    try:
        paths = store.export_parquet(out)
    except ImportError:
        print("needs duckdb: pip install duckdb")
        return 1
    for p in paths:
        print(f"  {p}")
    return 0


def cmd_status(args) -> int:
    cfg, store = _ctx()
    c = store.counts()
    print(f"home {cfg.home}   backend {cfg.backend}   model {cfg.model}")
    for k in ("tasks", "assumptions", "verdicts", "human_verdicts", "evidence",
              "defeats", "ask_trials", "repair_trials"):
        print(f"  {k:16s} {c.get(k, 0)}")
    need = max(0, 30 - c.get("human_verdicts", 0))
    if need:
        print(f"\n  {need} more human verdicts before experiment 1 has enough n.")
    return 0


# --------------------------------------------------------------------------


def build_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(prog="aakit", description=__doc__,
                                formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = p.add_subparsers(dest="cmd", required=True)

    s = sub.add_parser("init"); s.set_defaults(fn=cmd_init)
    s.add_argument("--backend", choices=["cli", "api", "heuristic"])
    s.add_argument("--model")
    s.add_argument("--transcript-root")

    s = sub.add_parser("ingest"); s.set_defaults(fn=cmd_ingest)
    s.add_argument("--limit", type=int)
    s.add_argument("--since-days", type=float, default=0)

    s = sub.add_parser("extract"); s.set_defaults(fn=cmd_extract)
    s.add_argument("--limit", type=int); s.add_argument("--task")

    s = sub.add_parser("calibrate"); s.set_defaults(fn=cmd_calibrate)
    s.add_argument("--limit", type=int)

    s = sub.add_parser("review"); s.set_defaults(fn=cmd_review)
    s.add_argument("--limit", type=int); s.add_argument("--no-prepass", action="store_true")

    s = sub.add_parser("auto-review"); s.set_defaults(fn=cmd_auto_review)
    s.add_argument("--limit", type=int); s.add_argument("--yes-i-know", action="store_true")

    s = sub.add_parser("metrics"); s.set_defaults(fn=cmd_metrics)
    s.add_argument("--json", action="store_true")

    s = sub.add_parser("report"); s.set_defaults(fn=cmd_report)
    s.add_argument("--out")

    s = sub.add_parser("ab"); s.set_defaults(fn=cmd_ab)
    s.add_argument("--tasks", required=True)
    s.add_argument("--repeats", type=int, default=3)
    s.add_argument("--max-questions", type=int, default=3)

    s = sub.add_parser("observe"); s.set_defaults(fn=cmd_observe)
    s.add_argument("--task", required=True)
    s.add_argument("--cmd"); s.add_argument("--repo")
    s.add_argument("--text"); s.add_argument("--kind", default="user_correction")

    s = sub.add_parser("defeats"); s.set_defaults(fn=cmd_defeats)
    s.add_argument("--evidence")
    s.add_argument("--scope", choices=["implicated", "all"], default="implicated")

    s = sub.add_parser("confirm"); s.set_defaults(fn=cmd_confirm)

    s = sub.add_parser("repair"); s.set_defaults(fn=cmd_repair)
    s.add_argument("--task", required=True); s.add_argument("--repo", required=True)
    s.add_argument("--verify", required=True); s.add_argument("--correction", required=True)
    s.add_argument("--defeat")

    s = sub.add_parser("export"); s.set_defaults(fn=cmd_export); s.add_argument("--out")
    s = sub.add_parser("status"); s.set_defaults(fn=cmd_status)
    return p


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    try:
        return args.fn(args)
    except KeyboardInterrupt:
        print("\ninterrupted")
        return 130
    except LLMError as e:
        print(f"LLM error: {e}", file=sys.stderr)
        return 2


if __name__ == "__main__":
    raise SystemExit(main())
