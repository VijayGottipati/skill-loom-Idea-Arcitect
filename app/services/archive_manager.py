import json
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from app.config import settings


class ArchiveManager:
    """
    Persists final blueprints and chat transcripts under .build_history/
    as paired JSON + Markdown for human review and machine replay.
    """

    def __init__(self, root: Path | None = None) -> None:
        self.root = root or settings.build_history_dir
        self.blueprints_dir = self.root / "blueprints"
        self.chats_dir = self.root / "chats"
        self.blueprints_dir.mkdir(parents=True, exist_ok=True)
        self.chats_dir.mkdir(parents=True, exist_ok=True)

    def _stamp(self) -> str:
        return datetime.now(UTC).strftime("%Y%m%dT%H%M%SZ")

    def save_blueprint(
        self,
        session_id: str,
        blueprint: dict[str, Any],
        meta: dict[str, Any] | None = None,
    ) -> dict[str, str]:
        safe_id = self._safe_segment(session_id)
        stamp = self._stamp()
        base = f"{safe_id}_{stamp}"
        json_path = self.blueprints_dir / f"{base}.json"
        md_path = self.blueprints_dir / f"{base}.md"

        envelope = {
            "session_id": session_id,
            "archived_at": datetime.now(UTC).isoformat(),
            "meta": meta or {},
            "blueprint": blueprint,
        }
        json_path.write_text(json.dumps(envelope, indent=2, ensure_ascii=False, default=str), encoding="utf-8")

        title = blueprint.get("title") or blueprint.get("north_star") or "Blueprint"
        md_lines = [
            f"# Blueprint — {session_id}",
            "",
            f"Archived: `{envelope['archived_at']}`",
            "",
            "## Summary",
            "",
            str(blueprint.get("summary", blueprint.get("executive_summary", "_No summary field._"))),
            "",
            "## Full JSON",
            "",
            "```json",
            json.dumps(blueprint, indent=2, ensure_ascii=False, default=str),
            "```",
        ]
        md_path.write_text("\n".join(md_lines), encoding="utf-8")

        return {"json": str(json_path), "markdown": str(md_path)}

    def save_chat_history(
        self,
        session_id: str,
        messages: list[dict[str, Any]],
    ) -> dict[str, str]:
        safe_id = self._safe_segment(session_id)
        stamp = self._stamp()
        base = f"{safe_id}_{stamp}"
        json_path = self.chats_dir / f"{base}.json"
        md_path = self.chats_dir / f"{base}.md"

        envelope = {
            "session_id": session_id,
            "archived_at": datetime.now(UTC).isoformat(),
            "messages": messages,
        }
        json_path.write_text(json.dumps(envelope, indent=2, ensure_ascii=False, default=str), encoding="utf-8")

        lines = [f"# Chat — {session_id}", "", f"Archived: `{envelope['archived_at']}`", ""]
        for i, m in enumerate(messages, 1):
            role = m.get("role", "unknown")
            content = m.get("content", "")
            lines.append(f"## {i}. {role}")
            lines.append("")
            lines.append(content)
            lines.append("")
        md_path.write_text("\n".join(lines), encoding="utf-8")

        return {"json": str(json_path), "markdown": str(md_path)}

    @staticmethod
    def _safe_segment(session_id: str) -> str:
        return "".join(c if c.isalnum() or c in "-_" else "_" for c in session_id)[:120]
