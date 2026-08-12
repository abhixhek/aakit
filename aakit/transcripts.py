"""Parse Claude Code session transcripts into Tasks.

Claude Code writes one JSONL per session under
`~/.claude/projects/<slugified-cwd>/<session-uuid>.jsonl`.

Relevant line types:
  user        {"message": {"role":"user","content": str | [blocks]}, ...}
  assistant   {"message": {"role":"assistant","content":[blocks],"usage":{...}}}
  attachment  file attachments
  system      hook/system events

A *task* is one top-level user prompt plus every assistant turn and tool call
until the next top-level user prompt. Sidechain turns (`isSidechain: true`,
i.e. subagents) are folded into the parent task rather than counted separately —
a subagent's assumptions are still the parent task's assumptions.

Tool results are truncated head+tail, never head-only. The evidence an
assumption rests on is very often at the END of a file read or command output;
head-only truncation deletes it and makes the extractor score a well-supported
inference as a blind guess.
"""

from __future__ import annotations

import json
import re
from pathlib import Path
from typing import Any, Iterator

from .config import Config
from .schema import Task, digest

# Tools whose input names a file we should track as a touched artifact.
_WRITE_TOOLS = {"Write", "Edit", "NotebookEdit", "MultiEdit"}
_READ_TOOLS = {"Read", "Glob", "Grep", "NotebookRead"}
_PATH_KEYS = ("file_path", "path", "notebook_path")

_TOOL_RESULT_CAP = 4000
_TOOL_INPUT_CAP = 1200


def redact(text: str, patterns: list[str]) -> str:
    for pat in patterns:
        text = re.sub(pat, "[REDACTED]", text)
    return text


def _blocks(msg: Any) -> list[dict]:
    content = (msg or {}).get("content")
    if isinstance(content, str):
        return [{"type": "text", "text": content}]
    if isinstance(content, list):
        return [b for b in content if isinstance(b, dict)]
    return []


def _text_of(msg: Any) -> str:
    out = []
    for b in _blocks(msg):
        if b.get("type") == "text":
            out.append(b.get("text") or "")
    return "\n".join(out).strip()


# Prompts aakit itself issues. Belt-and-braces alongside the sentinel, for
# transcripts recorded before the sentinel existed.
_AAKIT_PROMPT_PREFIXES = (
    "Audit the following trace.", "TASK PROMPT\n", "REQUEST:\n", "QUESTIONS:\n",
    "RUBRIC:\n", "ASSUMPTION\n", "CORRECTED FACT:\n", "ORIGINAL TASK:\n",
)


def _is_system_noise(text: str) -> bool:
    t = text.strip()
    if not t:
        return True
    if "AAKIT_INTERNAL_CALL" in t:
        return True
    if any(t.startswith(pfx) for pfx in _AAKIT_PROMPT_PREFIXES):
        return True
    if t.startswith("<system-reminder>") or t.startswith("<command-name>"):
        return True
    if t.startswith("Caveat:") or t.startswith("<local-command"):
        return True
    return False


def iter_session_files(root: Path) -> Iterator[Path]:
    if not root.exists():
        return
    for p in sorted(root.rglob("*.jsonl"), key=lambda x: x.stat().st_mtime):
        yield p


def _load_lines(path: Path) -> list[dict]:
    out = []
    with path.open(encoding="utf-8", errors="replace") as fh:
        for line in fh:
            line = line.strip()
            if not line:
                continue
            try:
                out.append(json.loads(line))
            except json.JSONDecodeError:
                continue
    return out


def _short(obj: Any, cap: int, tail_frac: float = 0.0) -> str:
    """Truncate to `cap`, optionally keeping a slice of the tail.

    Head-only truncation is wrong for tool results. A file read, a log, a
    command's output — the informative part is very often at the END (recent
    entries, the error, the conclusion, the last-appended fact). Truncating
    head-only silently deletes the evidence an assumption rested on, which
    makes the extractor label it `invented` and inflates the very number this
    kit exists to measure. Found the hard way; see PROTOCOL.md threat #5.
    """
    s = obj if isinstance(obj, str) else json.dumps(obj, ensure_ascii=False, default=str)
    if len(s) <= cap:
        return s
    if tail_frac <= 0:
        return s[:cap] + f"… [+{len(s) - cap} chars]"
    tail = int(cap * tail_frac)
    head = cap - tail
    return s[:head] + f"\n… [{len(s) - cap} chars elided] …\n" + s[-tail:]


def self_sessions(cfg: Config) -> set[str]:
    """Session ids created by aakit's own LLM calls — never ingest these."""
    f = cfg.home / "self_sessions.txt"
    if not f.exists():
        return set()
    return {x.strip() for x in f.read_text().split() if x.strip()}


def parse_session(path: Path, cfg: Config,
                  exclude: set[str] | None = None) -> list[tuple[Task, str]]:
    """Return [(Task, trace_text)] for one session file."""
    lines = _load_lines(path)
    if not lines:
        return []

    session_id = next((d.get("sessionId") for d in lines if d.get("sessionId")), path.stem)
    if exclude and session_id in exclude:
        return []
    cwd = next((d.get("cwd") for d in lines if d.get("cwd")), "")
    branch = next((d.get("gitBranch") for d in lines if d.get("gitBranch")), "")

    segments: list[dict[str, Any]] = []
    cur: dict[str, Any] | None = None
    tool_names: dict[str, str] = {}

    for d in lines:
        typ = d.get("type")
        msg = d.get("message") or {}
        ts = d.get("timestamp")

        if typ == "user" and not d.get("isSidechain"):
            text = _text_of(msg)
            # Tool results arrive as user-role messages; they are not new prompts.
            has_tool_result = any(b.get("type") == "tool_result" for b in _blocks(msg))
            if text and not has_tool_result and not _is_system_noise(text):
                cur = {
                    "prompt": text,
                    "started_at": ts,
                    "ended_at": ts,
                    "events": [],
                    "files": set(),
                    "writes": 0,
                    "tools": 0,
                    "out_tokens": 0,
                }
                segments.append(cur)
                continue

        if cur is None:
            continue
        cur["ended_at"] = ts or cur["ended_at"]

        if typ == "assistant":
            usage = msg.get("usage") or {}
            cur["out_tokens"] += int(usage.get("output_tokens") or 0)
            for b in _blocks(msg):
                bt = b.get("type")
                if bt == "text":
                    txt = (b.get("text") or "").strip()
                    if txt:
                        cur["events"].append(("say", _short(txt, 2500)))
                elif bt == "thinking":
                    # Reasoning is where assumptions are most visible; keep more of it.
                    txt = (b.get("thinking") or b.get("text") or "").strip()
                    if txt:
                        cur["events"].append(("think", _short(txt, 3500)))
                elif bt == "tool_use":
                    name = b.get("name") or "?"
                    tool_names[b.get("id") or ""] = name
                    cur["tools"] += 1
                    inp = b.get("input")
                    if isinstance(inp, str):
                        try:
                            inp = json.loads(inp.replace("'", '"'))
                        except Exception:
                            pass
                    if isinstance(inp, dict):
                        for k in _PATH_KEYS:
                            if inp.get(k):
                                cur["files"].add(str(inp[k]))
                    if name in _WRITE_TOOLS:
                        cur["writes"] += 1
                    cur["events"].append((f"call:{name}", _short(inp, _TOOL_INPUT_CAP)))

        elif typ == "user":
            for b in _blocks(msg):
                if b.get("type") == "tool_result":
                    name = tool_names.get(b.get("tool_use_id") or "", "tool")
                    content = b.get("content")
                    if isinstance(content, list):
                        content = " ".join(
                            c.get("text", "") for c in content if isinstance(c, dict)
                        )
                    cur["events"].append(
                        (f"result:{name}", _short(content or "", _TOOL_RESULT_CAP, tail_frac=0.4))
                    )

    out: list[tuple[Task, str]] = []
    for seg in segments:
        if seg["tools"] < cfg.min_tool_calls:
            continue
        if len(seg["prompt"]) < cfg.min_prompt_chars:
            continue
        trace = render_trace(seg["prompt"], seg["events"], cfg.max_trace_chars)
        trace = redact(trace, cfg.redact_patterns)
        t = Task.new(
            session_id=session_id,
            prompt=redact(seg["prompt"][:4000], cfg.redact_patterns),
            source="claude_code",
            cwd=cwd,
            git_branch=branch,
            n_tool_calls=seg["tools"],
            n_files_written=seg["writes"],
            output_tokens=seg["out_tokens"],
            files_touched=sorted(seg["files"]),
            transcript_path=str(path),
            trace_digest=digest(trace),
        )
        t.started_at = _parse_ts(seg["started_at"])
        t.ended_at = _parse_ts(seg["ended_at"])
        out.append((t, trace))
    return out


def _parse_ts(ts: Any) -> float:
    if isinstance(ts, (int, float)):
        return float(ts)
    if isinstance(ts, str):
        from datetime import datetime

        try:
            return datetime.fromisoformat(ts.replace("Z", "+00:00")).timestamp()
        except ValueError:
            return 0.0
    return 0.0


def render_trace(prompt: str, events: list[tuple[str, str]], cap: int) -> str:
    """Render a trace, dropping from the middle if too long.

    Middle-out truncation, not tail truncation: the setup (early tool calls that
    establish context) and the finish (what was actually built) both carry
    assumptions. The long grind in the middle usually does not.
    """
    head = [f"USER PROMPT:\n{prompt}\n", "--- TRACE ---"]
    body = [f"[{kind}] {payload}" for kind, payload in events]
    joined = "\n".join(head + body)
    if len(joined) <= cap:
        return joined
    keep = cap - len("\n".join(head)) - 200
    front = keep * 2 // 3
    back = keep - front
    blob = "\n".join(body)
    return "\n".join(head) + "\n" + blob[:front] + \
        f"\n\n… [{len(blob) - keep} chars of middle elided] …\n\n" + blob[-back:]


def ingest(cfg: Config, store, since: float = 0.0, limit: int | None = None) -> list[tuple[Task, str]]:
    """Parse all sessions, skipping tasks already in the store."""
    new: list[tuple[Task, str]] = []
    exclude = self_sessions(cfg)
    for path in iter_session_files(cfg.transcript_root):
        if since and path.stat().st_mtime < since:
            continue
        for task, trace in parse_session(path, cfg, exclude=exclude):
            if store.has_task_digest(task.session_id, task.trace_digest):
                continue
            store.put(task)
            (cfg.runs_dir / "traces").mkdir(parents=True, exist_ok=True)
            (cfg.runs_dir / "traces" / f"{task.task_id}.txt").write_text(
                trace, encoding="utf-8"
            )
            new.append((task, trace))
            if limit and len(new) >= limit:
                return new
    return new


def load_trace(cfg: Config, task_id: str) -> str:
    p = cfg.runs_dir / "traces" / f"{task_id}.txt"
    return p.read_text(encoding="utf-8") if p.exists() else ""
