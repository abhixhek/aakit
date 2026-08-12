#!/usr/bin/env python3
"""Claude Code hook — ingest + extract at the end of each session.

Install: copy hooks/settings.snippet.json into ~/.claude/settings.json (merge
the "hooks" key), then make this file executable:

    chmod +x ~/path/to/aakit/hooks/aakit_hook.py

The hook is deliberately fire-and-forget and never blocks or fails a session.
It reads the hook payload on stdin, ingests any new tasks, and — unless
AAKIT_HOOK_EXTRACT=0 — runs extraction so the review queue is warm.

Set AAKIT_HOOK_EXTRACT=0 if you would rather batch extraction manually and not
spend tokens at session end.
"""

from __future__ import annotations

import json
import os
import sys
from pathlib import Path

# Make the package importable when this file is run directly from the repo.
sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

LOG = Path(os.environ.get("AAKIT_HOME", Path.home() / ".aakit")) / "hook.log"


def log(msg: str) -> None:
    try:
        LOG.parent.mkdir(parents=True, exist_ok=True)
        with LOG.open("a", encoding="utf-8") as fh:
            fh.write(msg.rstrip() + "\n")
    except OSError:
        pass


def main() -> int:
    try:
        payload = json.load(sys.stdin)
    except Exception:
        payload = {}
    log(f"--- hook fired: {payload.get('hook_event_name', '?')} "
        f"session={payload.get('session_id', '?')}")

    try:
        from aakit.config import Config
        from aakit.store import Store
        from aakit import extract, transcripts

        cfg = Config.load()
        store = Store(cfg.db_path)
        new = transcripts.ingest(cfg, store)
        log(f"ingested {len(new)} task(s)")

        if os.environ.get("AAKIT_HOOK_EXTRACT", "1") != "0":
            for task, trace in new:
                try:
                    asms = extract.extract_for_task(cfg, task, trace)
                    store.put_many(asms)
                    log(f"  {task.task_id}: {len(asms)} assumption(s)")
                except Exception as e:  # never break the session
                    log(f"  {task.task_id}: extract failed: {e}")
    except Exception as e:
        log(f"hook error: {e}")

    # Always succeed. A measurement tool must never interfere with the work
    # it is measuring — that would contaminate the very thing being measured.
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
