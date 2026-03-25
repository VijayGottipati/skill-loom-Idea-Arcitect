import json
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import numpy as np

from app.config import settings
from app.services.embeddings import embed_text_sync


class ReasoningBank:
    """
    Local memory system mimicking Mem0 functionality.
    Stores reasoning traces, build history, and "vibes" with vector similarity.
    """

    def __init__(self, storage_path: Path | None = None):
        self.storage_path = storage_path or (settings.data_dir / "reasoning_bank.json")
        self.storage_path.parent.mkdir(parents=True, exist_ok=True)
        self._load()

    def _load(self) -> None:
        if self.storage_path.is_file():
            try:
                data = json.loads(self.storage_path.read_text(encoding="utf-8"))
                self.entries = data.get("entries", [])
                self.vibes = data.get("vibes", {})
            except (json.JSONDecodeError, KeyError):
                self.entries = []
                self.vibes = {}
        else:
            self.entries = []
            self.vibes = {}

    def _save(self) -> None:
        data = {"entries": self.entries, "vibes": self.vibes}
        self.storage_path.write_text(
            json.dumps(data, indent=2, ensure_ascii=False, default=str),
            encoding="utf-8",
        )

    def add_reasoning(
        self,
        session_id: str,
        agent_id: str,
        reasoning: str,
        phase: str,
        metadata: dict | None = None,
    ) -> None:
        entry = {
            "id": f"{session_id}_{agent_id}_{phase}",
            "session_id": session_id,
            "agent_id": agent_id,
            "reasoning": reasoning,
            "phase": phase,
            "metadata": metadata or {},
            "created_at": datetime.now(UTC).isoformat(),
        }
        self.entries.append(entry)
        self._save()

    def get_build_history(self, limit: int = 10) -> list[dict]:
        """Retrieve recent build sessions."""
        sorted_entries = sorted(
            self.entries,
            key=lambda x: x.get("created_at", ""),
            reverse=True,
        )
        seen_sessions = set()
        result = []
        for e in sorted_entries:
            sid = e.get("session_id")
            if sid and sid not in seen_sessions:
                seen_sessions.add(sid)
                result.append(
                    {
                        "session_id": sid,
                        "phase": e.get("phase"),
                        "created_at": e.get("created_at"),
                    }
                )
                if len(result) >= limit:
                    break
        return result

    def get_agent_vibes(self, agent_id: str) -> dict:
        """Get stored "vibes" for an agent (personality, preferences, style)."""
        return self.vibes.get(agent_id, {})

    def set_agent_vibes(self, agent_id: str, vibes: dict) -> None:
        self.vibes[agent_id] = vibes
        self._save()

    def retrieve_similar(
        self,
        query: str,
        agent_id: str | None = None,
        phase: str | None = None,
        top_k: int = 5,
    ) -> list[dict]:
        """Vector-style retrieval using embedding similarity."""
        try:
            query_vec = np.array(embed_text_sync(query))
        except Exception:
            return []

        candidates = [
            e
            for e in self.entries
            if (agent_id is None or e.get("agent_id") == agent_id)
            and (phase is None or e.get("phase") == phase)
        ]

        scored = []
        for c in candidates:
            try:
                cand_vec = np.array(embed_text_sync(c.get("reasoning", "")))
                similarity = np.dot(query_vec, cand_vec) / (
                    np.linalg.norm(query_vec) * np.linalg.norm(cand_vec) + 1e-8
                )
                scored.append((similarity, c))
            except Exception:
                continue

        scored.sort(key=lambda x: x[0], reverse=True)
        return [{"entry": c, "similarity": float(s)} for s, c in scored[:top_k]]


_reasoning_bank_instance: ReasoningBank | None = None


def get_reasoning_bank() -> ReasoningBank:
    global _reasoning_bank_instance
    if _reasoning_bank_instance is None:
        _reasoning_bank_instance = ReasoningBank()
    return _reasoning_bank_instance
