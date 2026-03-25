import json
import logging
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from app.config import settings


class LocalTracer:
    """
    Lightweight local tracing — timestamped JSONL + council_core.log + tier1 transcripts.
    No LangSmith; logs live under logs/.
    """

    def __init__(self, log_dir: Path | None = None) -> None:
        self.log_dir = log_dir or settings.logs_dir
        self.log_dir.mkdir(parents=True, exist_ok=True)
        self._tier1_usage: list[dict[str, Any]] = []
        self._logger = logging.getLogger("architect.council.tracer")
        if not self._logger.handlers:
            fh = logging.FileHandler(self.log_dir / "council.log", encoding="utf-8")
            fh.setFormatter(
                logging.Formatter("%(asctime)s | %(levelname)s | %(message)s")
            )
            self._logger.addHandler(fh)
            self._logger.setLevel(logging.INFO)

        self._core = logging.getLogger("architect.council.core")
        self._core.propagate = False
        if not self._core.handlers:
            core_fh = logging.FileHandler(
                self.log_dir / "council_core.log", encoding="utf-8"
            )
            core_fh.setFormatter(
                logging.Formatter(
                    "%(asctime)s | %(levelname)s | %(name)s | %(message)s"
                )
            )
            self._core.addHandler(core_fh)
            self._core.setLevel(logging.INFO)

    def _day_jsonl(self) -> Path:
        return self.log_dir / f"tracer_{datetime.now(UTC).date().isoformat()}.jsonl"

    def event(
        self,
        name: str,
        payload: dict[str, Any] | None = None,
        *,
        level: str = "INFO",
    ) -> None:
        ts = datetime.now(UTC).isoformat()
        record = {"ts": ts, "level": level, "event": name, "payload": payload or {}}
        line = json.dumps(record, ensure_ascii=False, default=str)
        path = self._day_jsonl()
        with path.open("a", encoding="utf-8") as f:
            f.write(line + "\n")
        self._logger.log(
            getattr(logging, level, logging.INFO), f"{name} | {payload or {}}"
        )

    def council_core(
        self,
        message: str,
        *,
        extra: dict[str, Any] | None = None,
        level: str = "INFO",
    ) -> None:
        """Errors, LLM usage, and tier1 internals → logs/council_core.log"""
        payload = f"{message}"
        if extra:
            payload = (
                f"{message} | {json.dumps(extra, ensure_ascii=False, default=str)}"
            )
        self._core.log(getattr(logging, level, logging.INFO), payload)

        if extra and "prompt_tokens" in extra:
            self._tier1_usage.append(extra)

    def append_tier1_transcript(self, session_id: str, line: str) -> None:
        """Per-session log + aggregate `tier1_debate.log` (all Dreamer runs)."""
        safe = "".join(c if c.isalnum() or c in "-_" else "_" for c in session_id)[:120]
        path = self.log_dir / f"tier1_debate_{safe}.log"
        ts = datetime.now(UTC).isoformat()
        row = f"[{ts}] {line}\n"
        with path.open("a", encoding="utf-8") as f:
            f.write(row)
        agg = self.log_dir / "tier1_debate.log"
        with agg.open("a", encoding="utf-8") as f:
            f.write(f"[{ts}] [session={safe}] {line}\n")

    def append_tier2_scaling(self, line: str) -> None:
        """Tier 2 agent outputs, director overrides, CEO steps → logs/tier2_scaling.log"""
        path = self.log_dir / "tier2_scaling.log"
        ts = datetime.now(UTC).isoformat()
        with path.open("a", encoding="utf-8") as f:
            f.write(f"[{ts}] {line}\n")

    def evolution_error(
        self, message: str, extra: dict[str, Any] | None = None
    ) -> None:
        """SCOPE drift rejections and evolution failures → logs/evolution_errors.log"""
        path = self.log_dir / "evolution_errors.log"
        ts = datetime.now(UTC).isoformat()
        line = f"[{ts}] {message}"
        if extra:
            line += f" | {json.dumps(extra, ensure_ascii=False, default=str)}"
        with path.open("a", encoding="utf-8") as f:
            f.write(line + "\n")

    def append_token_accounting(self, session_id: str, line: str) -> None:
        """Token Accountant outputs → logs/token_accountant_{session_id}.log"""
        safe = "".join(c if c.isalnum() or c in "-_" else "_" for c in session_id)[:120]
        path = self.log_dir / f"token_accountant_{safe}.log"
        ts = datetime.now(UTC).isoformat()
        with path.open("a", encoding="utf-8") as f:
            f.write(f"[{ts}] {line}\n")

    def append_langgraph_state(
        self, session_id: str, phase: str, state_snapshot: dict[str, Any]
    ) -> None:
        """LangGraph state transitions → logs/langgraph_{session_id}.log"""
        safe = "".join(c if c.isalnum() or c in "-_" else "_" for c in session_id)[:120]
        path = self.log_dir / f"langgraph_{safe}.log"
        ts = datetime.now(UTC).isoformat()
        record = {"ts": ts, "phase": phase, "state": state_snapshot}
        with path.open("a", encoding="utf-8") as f:
            f.write(json.dumps(record, ensure_ascii=False, default=str) + "\n")
