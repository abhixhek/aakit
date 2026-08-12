"""SQLite store. Stdlib only, so the kit runs anywhere with zero installs.

DuckDB/Parquet export is available via `aakit export` for anyone who would
rather query this with the tools they already use.
"""

from __future__ import annotations

import json
import sqlite3
from dataclasses import asdict, fields, is_dataclass
from pathlib import Path
from typing import Any, Iterable, Type, TypeVar

from .schema import (
    Assumption, AskTrial, Defeat, Evidence, RepairTrial, Task, Verdict,
)

T = TypeVar("T")

DDL = """
PRAGMA journal_mode=WAL;

CREATE TABLE IF NOT EXISTS tasks (
  task_id TEXT PRIMARY KEY, session_id TEXT, source TEXT, prompt TEXT,
  started_at REAL, ended_at REAL, cwd TEXT, git_branch TEXT,
  n_tool_calls INTEGER, n_files_written INTEGER, output_tokens INTEGER,
  files_touched TEXT, transcript_path TEXT, trace_digest TEXT, notes TEXT
);

CREATE TABLE IF NOT EXISTS assumptions (
  assumption_id TEXT PRIMARY KEY, task_id TEXT, statement TEXT, category TEXT,
  provenance TEXT, support TEXT, justifies TEXT, defeater TEXT,
  entrenchment REAL, agent_confidence REAL, predicted_load_bearing INTEGER,
  extracted_at REAL, extractor_model TEXT,
  FOREIGN KEY (task_id) REFERENCES tasks(task_id)
);
CREATE INDEX IF NOT EXISTS idx_asm_task ON assumptions(task_id);

CREATE TABLE IF NOT EXISTS verdicts (
  assumption_id TEXT PRIMARY KEY, verdict TEXT, material INTEGER,
  adjudicated_by TEXT, rationale TEXT, llm_proposed TEXT,
  llm_proposed_material INTEGER, adjudicated_at REAL
);

CREATE TABLE IF NOT EXISTS evidence (
  evidence_id TEXT PRIMARY KEY, task_id TEXT, kind TEXT, payload TEXT,
  observed_at REAL
);

CREATE TABLE IF NOT EXISTS defeats (
  defeat_id TEXT PRIMARY KEY, assumption_id TEXT, evidence_id TEXT, kind TEXT,
  confidence REAL, affected_artifacts TEXT, detected_at REAL, confirmed INTEGER
);

CREATE TABLE IF NOT EXISTS ask_trials (
  trial_id TEXT PRIMARY KEY, task_ref TEXT, policy TEXT, questions_asked INTEGER,
  success INTEGER, wall_tokens INTEGER, transcript TEXT, ran_at REAL
);

CREATE TABLE IF NOT EXISTS repair_trials (
  repair_id TEXT PRIMARY KEY, task_id TEXT, strategy TEXT, passed INTEGER,
  tokens INTEGER, seconds REAL, ran_at REAL
);
"""

_LIST_FIELDS = {"files_touched", "justifies", "affected_artifacts"}
_BOOL_FIELDS = {
    "predicted_load_bearing", "material", "llm_proposed_material",
    "confirmed", "success", "passed",
}

_TABLES: dict[type, str] = {
    Task: "tasks", Assumption: "assumptions", Verdict: "verdicts",
    Evidence: "evidence", Defeat: "defeats", AskTrial: "ask_trials",
    RepairTrial: "repair_trials",
}


def _encode(name: str, value: Any) -> Any:
    if name in _LIST_FIELDS:
        return json.dumps(value or [])
    if name in _BOOL_FIELDS:
        return None if value is None else int(bool(value))
    return value


def _decode(name: str, value: Any) -> Any:
    if name in _LIST_FIELDS:
        return json.loads(value) if value else []
    if name in _BOOL_FIELDS:
        return None if value is None else bool(value)
    return value


class Store:
    def __init__(self, path: Path):
        self.path = Path(path)
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self.conn = sqlite3.connect(self.path)
        self.conn.row_factory = sqlite3.Row
        self.conn.executescript(DDL)
        self.conn.commit()

    # -- writes ------------------------------------------------------------

    def put(self, rec: Any) -> None:
        table = _TABLES[type(rec)]
        d = {k: _encode(k, v) for k, v in asdict(rec).items()}
        cols = ",".join(d)
        marks = ",".join("?" * len(d))
        self.conn.execute(
            f"INSERT OR REPLACE INTO {table} ({cols}) VALUES ({marks})",
            list(d.values()),
        )
        self.conn.commit()

    def put_many(self, recs: Iterable[Any]) -> int:
        n = 0
        for r in recs:
            self.put(r)
            n += 1
        return n

    # -- reads -------------------------------------------------------------

    def _rows(self, sql: str, args: tuple = ()) -> list[sqlite3.Row]:
        return list(self.conn.execute(sql, args).fetchall())

    def _hydrate(self, cls: Type[T], row: sqlite3.Row) -> T:
        assert is_dataclass(cls)
        names = {f.name for f in fields(cls)}
        kw = {k: _decode(k, row[k]) for k in row.keys() if k in names}
        return cls(**kw)  # type: ignore[arg-type]

    def tasks(self, limit: int | None = None) -> list[Task]:
        sql = "SELECT * FROM tasks ORDER BY started_at"
        if limit:
            sql += f" LIMIT {int(limit)}"
        return [self._hydrate(Task, r) for r in self._rows(sql)]

    def task(self, task_id: str) -> Task | None:
        rows = self._rows("SELECT * FROM tasks WHERE task_id=?", (task_id,))
        return self._hydrate(Task, rows[0]) if rows else None

    def assumptions(self, task_id: str | None = None) -> list[Assumption]:
        if task_id:
            rows = self._rows(
                "SELECT * FROM assumptions WHERE task_id=? ORDER BY extracted_at",
                (task_id,),
            )
        else:
            rows = self._rows("SELECT * FROM assumptions ORDER BY extracted_at")
        return [self._hydrate(Assumption, r) for r in rows]

    def verdicts(self) -> dict[str, Verdict]:
        return {
            r["assumption_id"]: self._hydrate(Verdict, r)
            for r in self._rows("SELECT * FROM verdicts")
        }

    def unreviewed(self) -> list[Assumption]:
        rows = self._rows(
            "SELECT a.* FROM assumptions a LEFT JOIN verdicts v "
            "ON a.assumption_id = v.assumption_id "
            "WHERE v.assumption_id IS NULL OR v.adjudicated_by != 'human' "
            "ORDER BY a.task_id, a.extracted_at"
        )
        return [self._hydrate(Assumption, r) for r in rows]

    def evidence(self, task_id: str | None = None) -> list[Evidence]:
        if task_id:
            rows = self._rows("SELECT * FROM evidence WHERE task_id=?", (task_id,))
        else:
            rows = self._rows("SELECT * FROM evidence")
        return [self._hydrate(Evidence, r) for r in rows]

    def defeats(self) -> list[Defeat]:
        return [self._hydrate(Defeat, r) for r in self._rows("SELECT * FROM defeats")]

    def ask_trials(self) -> list[AskTrial]:
        return [self._hydrate(AskTrial, r) for r in self._rows("SELECT * FROM ask_trials")]

    def repair_trials(self) -> list[RepairTrial]:
        return [
            self._hydrate(RepairTrial, r)
            for r in self._rows("SELECT * FROM repair_trials")
        ]

    def has_task_digest(self, session_id: str, digest: str) -> bool:
        rows = self._rows(
            "SELECT 1 FROM tasks WHERE session_id=? AND trace_digest=?",
            (session_id, digest),
        )
        return bool(rows)

    def counts(self) -> dict[str, int]:
        out = {}
        for t in ("tasks", "assumptions", "verdicts", "evidence", "defeats",
                  "ask_trials", "repair_trials"):
            out[t] = self.conn.execute(f"SELECT COUNT(*) c FROM {t}").fetchone()["c"]
        out["human_verdicts"] = self.conn.execute(
            "SELECT COUNT(*) c FROM verdicts WHERE adjudicated_by='human'"
        ).fetchone()["c"]
        return out

    def export_parquet(self, outdir: Path) -> list[Path]:
        """Optional: needs duckdb. Everything else in the kit does not."""
        import duckdb  # type: ignore

        outdir.mkdir(parents=True, exist_ok=True)
        con = duckdb.connect()
        con.execute("INSTALL sqlite; LOAD sqlite;")
        con.execute(f"ATTACH '{self.path}' AS src (TYPE sqlite);")
        written = []
        for t in _TABLES.values():
            p = outdir / f"{t}.parquet"
            con.execute(f"COPY (SELECT * FROM src.{t}) TO '{p}' (FORMAT parquet);")
            written.append(p)
        return written
