"""LLM backends.

Three of them, in order of preference:

  cli        shells out to `claude -p --output-format json`. No API key needed,
             uses whatever auth Claude Code already has. Slowest, most convenient.
  api        anthropic SDK. Needs ANTHROPIC_API_KEY. Fastest, best for batch.
  heuristic  no model at all. Deterministic, obviously worse, but lets the whole
             pipeline run end-to-end offline so you can debug plumbing without
             burning tokens — and gives you a floor to compare the model against.

Every call goes through `complete_json`, which is responsible for getting valid
JSON back or raising. Models drift; the retry-with-repair loop is not optional.
"""

from __future__ import annotations

import json
import os
import re
import shutil
import subprocess
from pathlib import Path
from dataclasses import dataclass
from typing import Any


class LLMError(RuntimeError):
    pass


@dataclass
class Usage:
    input_tokens: int = 0
    output_tokens: int = 0


LAST_USAGE = Usage()

# Marker prefixed to every aakit-issued prompt so the ingester can recognise
# and drop the kit's own LLM calls. See complete_json().
SENTINEL = "[AAKIT_INTERNAL_CALL — measurement tooling, not a user task]"


# --------------------------------------------------------------------------
# JSON coaxing
# --------------------------------------------------------------------------

_FENCE = re.compile(r"```(?:json)?\s*([\s\S]*?)```", re.MULTILINE)


def _extract_json(text: str) -> dict[str, Any]:
    text = text.strip()
    if not text:
        raise LLMError("empty response")
    m = _FENCE.search(text)
    if m:
        text = m.group(1).strip()
    # Trim to the outermost braces — models like to editorialise.
    start, end = text.find("{"), text.rfind("}")
    if start == -1 or end == -1 or end < start:
        raise LLMError(f"no JSON object found in response: {text[:200]!r}")
    return json.loads(text[start : end + 1])


def _schema_prompt(schema: dict[str, Any]) -> str:
    return (
        "Respond with a single JSON object and nothing else — no prose, no code "
        "fence, no preamble. It must validate against this JSON Schema:\n"
        + json.dumps(schema, indent=2)
    )


# --------------------------------------------------------------------------
# Backends
# --------------------------------------------------------------------------


def _call_cli(system: str, prompt: str, model: str, timeout: int) -> str:
    exe = shutil.which("claude")
    if not exe:
        raise LLMError("`claude` not found on PATH; use AAKIT_BACKEND=api or =heuristic")
    cmd = [
        exe, "-p", prompt,
        "--output-format", "json",
        "--model", model,
        "--append-system-prompt", system,
        # Read-only: the extractor must never touch the repo it is measuring.
        "--allowed-tools", "",
    ]
    try:
        proc = subprocess.run(cmd, capture_output=True, text=True, timeout=timeout)
    except subprocess.TimeoutExpired as e:
        # Must become an LLMError so the retry loop handles it. Left as a raw
        # TimeoutExpired it escapes complete_json, kills the whole run, and
        # takes every downstream trial with it — one slow call should cost one
        # trial, not the batch.
        raise LLMError(f"claude cli timed out after {timeout}s") from e
    if proc.returncode != 0:
        raise LLMError(f"claude cli failed ({proc.returncode}): {proc.stderr[:400]}")
    try:
        env = json.loads(proc.stdout)
    except json.JSONDecodeError:
        return proc.stdout
    usage = env.get("usage") or {}
    LAST_USAGE.input_tokens += int(usage.get("input_tokens") or 0)
    LAST_USAGE.output_tokens += int(usage.get("output_tokens") or 0)
    _record_self_session(env.get("session_id"))
    return env.get("result") or ""


def _record_self_session(session_id: str | None) -> None:
    """Remember sessions aakit itself created, so ingest can exclude them.

    Without this the kit measures itself: every `claude -p` call writes a
    transcript into the same root the ingester reads, so the extractor's own
    invocations get scored as agent tasks and the base rate drifts upward with
    every run. A measurement instrument must not appear in its own sample.
    """
    if not session_id:
        return
    try:
        home = Path(os.environ.get("AAKIT_HOME", Path.home() / ".aakit"))
        home.mkdir(parents=True, exist_ok=True)
        f = home / "self_sessions.txt"
        known = set(f.read_text().split()) if f.exists() else set()
        if session_id not in known:
            with f.open("a", encoding="utf-8") as fh:
                fh.write(session_id + "\n")
    except OSError:
        pass


def _call_api(system: str, prompt: str, model: str, timeout: int) -> str:
    try:
        import anthropic  # type: ignore
    except ImportError as e:  # pragma: no cover
        raise LLMError("pip install anthropic, or use AAKIT_BACKEND=cli") from e
    if not os.environ.get("ANTHROPIC_API_KEY"):
        raise LLMError("ANTHROPIC_API_KEY unset")
    client = anthropic.Anthropic(timeout=timeout)
    resp = client.messages.create(
        model=model,
        max_tokens=8000,
        system=system,
        messages=[{"role": "user", "content": prompt}],
    )
    LAST_USAGE.input_tokens += resp.usage.input_tokens
    LAST_USAGE.output_tokens += resp.usage.output_tokens
    return "".join(b.text for b in resp.content if getattr(b, "type", "") == "text")


# --------------------------------------------------------------------------
# Heuristic backend — no model
# --------------------------------------------------------------------------

_HEDGES = [
    r"\bassum\w+\b", r"\bI'?ll assume\b", r"\bpresumably\b", r"\blikely\b",
    r"\bshould be\b", r"\bprobably\b", r"\bby default\b", r"\bdefaulting to\b",
    r"\bif not specified\b", r"\btypically\b", r"\bI'?m taking\b", r"\btreating .* as\b",
]
_HEDGE_RE = re.compile("|".join(_HEDGES), re.IGNORECASE)


def _heuristic(prompt: str, schema: dict[str, Any]) -> dict[str, Any]:
    """Keyword-spotting stand-in. Deliberately dumb; it is a floor, not a method."""
    props = set(schema.get("properties", {}))
    if "assumptions" in props:
        out = []
        for line in prompt.splitlines():
            line = line.strip()
            if len(line) < 30 or not _HEDGE_RE.search(line):
                continue
            out.append(
                {
                    "statement": line[:300],
                    "category": "scope",
                    "provenance": "invented",
                    "support": "",
                    "justifies": [],
                    "defeater": "unknown (heuristic backend)",
                    "entrenchment": 0.5,
                    "agent_confidence": 0.5,
                    "predicted_load_bearing": True,
                }
            )
        return {"assumptions": out[:25]}
    if "verdict" in props:
        return {"verdict": "unknowable", "material": False,
                "rationale": "heuristic backend cannot adjudicate"}
    if "defeated" in props:
        return {"defeated": False, "kind": "none", "confidence": 0.0,
                "reason": "heuristic backend"}
    if "interpretations" in props:
        return {"interpretations": [], "diverges": False, "question": ""}
    return {}


# --------------------------------------------------------------------------
# Public entry point
# --------------------------------------------------------------------------


def complete_json(
    system: str,
    prompt: str,
    schema: dict[str, Any],
    *,
    backend: str = "cli",
    model: str = "claude-sonnet-4-5",
    timeout: int = 300,
    retries: int = 2,
) -> dict[str, Any]:
    if backend == "heuristic":
        return _heuristic(prompt, schema)

    # Sentinel goes in the USER prompt, not the system prompt, because that is
    # what lands in the transcript the ingester reads. Session-id exclusion is
    # not sufficient on its own: `claude -p` can inherit the PARENT session id
    # and append to the very transcript being measured, in which case filtering
    # by session id would throw away the real data along with the noise.
    full_system = system.strip() + "\n\n" + _schema_prompt(schema)
    prompt = SENTINEL + "\n\n" + prompt
    call = _call_api if backend == "api" else _call_cli

    last: Exception | None = None
    body = prompt
    for attempt in range(retries + 1):
        try:
            raw = call(full_system, body, model, timeout)
            return _extract_json(raw)
        except (LLMError, json.JSONDecodeError) as e:
            last = e
            body = (
                prompt
                + "\n\nYour previous response was not valid JSON matching the schema "
                f"(error: {e}). Return ONLY the JSON object."
            )
    raise LLMError(f"failed after {retries + 1} attempts: {last}")


def usage_snapshot() -> dict[str, int]:
    return {"input_tokens": LAST_USAGE.input_tokens,
            "output_tokens": LAST_USAGE.output_tokens}
