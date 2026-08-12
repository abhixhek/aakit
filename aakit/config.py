"""Configuration and paths."""

from __future__ import annotations

import json
import os
from dataclasses import asdict, dataclass, field
from pathlib import Path


DEFAULT_HOME = Path(os.environ.get("AAKIT_HOME", Path.home() / ".aakit"))


@dataclass
class Config:
    home: Path = DEFAULT_HOME
    # LLM backend: "api" (anthropic SDK), "cli" (claude -p), "heuristic" (no model)
    backend: str = os.environ.get("AAKIT_BACKEND", "cli")
    model: str = os.environ.get("AAKIT_MODEL", "claude-sonnet-4-5")
    # Where Claude Code keeps session transcripts.
    transcript_root: Path = Path(
        os.environ.get("AAKIT_TRANSCRIPT_ROOT", Path.home() / ".claude" / "projects")
    )
    # Ignore trivially short tasks — they carry no assumptions worth counting.
    min_tool_calls: int = 2
    min_prompt_chars: int = 25
    # Cap trace size sent to the extractor (chars).
    max_trace_chars: int = 60_000
    # Redaction patterns applied before anything leaves the machine.
    redact_patterns: list[str] = field(
        default_factory=lambda: [
            r"(?i)(api[_-]?key|secret|password|token|bearer)\s*[:=]\s*\S+",
            r"sk-[A-Za-z0-9_\-]{16,}",
            r"AKIA[0-9A-Z]{16}",
            r"-----BEGIN [A-Z ]*PRIVATE KEY-----[\s\S]*?-----END [A-Z ]*PRIVATE KEY-----",
            r"[\w.+-]+@[\w-]+\.[\w.]+",
        ]
    )

    @property
    def db_path(self) -> Path:
        return self.home / "aakit.db"

    @property
    def runs_dir(self) -> Path:
        return self.home / "runs"

    @property
    def config_path(self) -> Path:
        return self.home / "config.json"

    def ensure(self) -> "Config":
        self.home.mkdir(parents=True, exist_ok=True)
        self.runs_dir.mkdir(parents=True, exist_ok=True)
        return self

    def save(self) -> None:
        self.ensure()
        d = asdict(self)
        d["home"] = str(self.home)
        d["transcript_root"] = str(self.transcript_root)
        self.config_path.write_text(json.dumps(d, indent=2))

    @staticmethod
    def load() -> "Config":
        p = DEFAULT_HOME / "config.json"
        if not p.exists():
            return Config().ensure()
        d = json.loads(p.read_text())
        d["home"] = Path(d["home"])
        d["transcript_root"] = Path(d["transcript_root"])
        # Env always wins, so you can flip backends per-command.
        d["backend"] = os.environ.get("AAKIT_BACKEND", d.get("backend", "cli"))
        d["model"] = os.environ.get("AAKIT_MODEL", d.get("model", "claude-sonnet-4-5"))
        return Config(**d).ensure()
