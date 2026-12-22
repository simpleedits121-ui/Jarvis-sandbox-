from __future__ import annotations

import json
import threading
from pathlib import Path
from typing import Any


_PROJECT_LOCK = threading.RLock()


class ProjectCatalog:
    """Small versioned project index; artifacts remain ordinary workspace files."""

    def __init__(self, workspace: Path):
        self.root = workspace.resolve() / "projects"
        self.path = self.root / "catalog.json"
        self._lock = _PROJECT_LOCK

    def _read(self) -> dict[str, Any]:
        try:
            value = json.loads(self.path.read_text(encoding="utf-8"))
            if isinstance(value, dict) and isinstance(value.get("projects"), list):
                return value
        except (OSError, ValueError, TypeError):
            pass
        return {"version": 1, "projects": []}

    def save(self, project: dict[str, Any]) -> dict[str, Any]:
        project_id = project.get("project_id")
        if not isinstance(project_id, str) or not project_id or Path(project_id).name != project_id:
            raise ValueError("Invalid project ID")
        with self._lock:
            current = self._read()
            rows = [row for row in current["projects"] if isinstance(row, dict)]
            previous = next((row for row in rows if row.get("project_id") == project_id), None)
            try:
                previous_version = int(previous.get("version", 0)) if previous else 0
            except (TypeError, ValueError, OverflowError):
                previous_version = 0
            saved = {**project, "version": max(0, previous_version) + 1}
            rows = [row for row in rows if row.get("project_id") != project_id]
            rows.append(saved)
            self.root.mkdir(parents=True, exist_ok=True)
            temporary = self.path.with_name(f".catalog.{threading.get_ident()}.tmp")
            temporary.write_text(json.dumps({"version": 1, "projects": rows[-100:]},
                                            indent=2, ensure_ascii=False), encoding="utf-8")
            temporary.replace(self.path)
            return saved

    def get(self, project_id: str) -> dict[str, Any] | None:
        if not isinstance(project_id, str) or not project_id or Path(project_id).name != project_id:
            return None
        with self._lock:
            return next((row for row in self._read()["projects"]
                         if isinstance(row, dict) and row.get("project_id") == project_id), None)

    def list(self, limit: int = 50) -> list[dict[str, Any]]:
        if isinstance(limit, bool) or not isinstance(limit, int) or not 1 <= limit <= 100:
            raise ValueError("Project limit must be between 1 and 100")
        with self._lock:
            rows = [row for row in self._read()["projects"] if isinstance(row, dict)]
            return list(reversed(rows[-limit:]))
