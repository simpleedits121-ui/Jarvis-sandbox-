from __future__ import annotations

import copy
import json
import re
import threading
import time
import uuid
from pathlib import Path
from typing import Any


_PROJECT_LOCK = threading.RLock()


_PROJECT_ID_RE = re.compile(r"[A-Za-z0-9][A-Za-z0-9._-]{0,127}")


def _validate_project_id(project_id: Any) -> str:
    if not isinstance(project_id, str) or not _PROJECT_ID_RE.fullmatch(project_id):
        raise ValueError("Invalid project ID")
    return project_id


class ProjectCatalog:
    """Small versioned project index; artifacts remain ordinary workspace files."""

    def __init__(self, workspace: Path):
        self.root = workspace.resolve() / "projects"
        self.path = self.root / "catalog.json"
        self._lock = _PROJECT_LOCK

    def _scene_path(self, project_id: str) -> Path:
        safe_id = _validate_project_id(project_id)
        target = (self.root / f"{safe_id}.scene.json").resolve()
        if target.parent != self.root.resolve():
            raise ValueError("Invalid project ID")
        return target

    def save_scene(self, project_id: str, scene: dict[str, Any]) -> dict[str, Any]:
        """Persist one project's editable scene snapshot atomically."""
        if not isinstance(scene, dict) or not isinstance(scene.get("objects"), list):
            raise ValueError("Scene snapshot must be an object with an objects list")
        if len(scene["objects"]) > 512:
            raise ValueError("Scene snapshot exceeds the 512 object limit")
        safe_id = _validate_project_id(project_id)
        record = {
            "version": 1,
            "project_id": safe_id,
            "updated_at": int(time.time()),
            "scene": copy.deepcopy(scene),
        }
        target = self._scene_path(safe_id)
        with self._lock:
            self.root.mkdir(parents=True, exist_ok=True)
            temporary = self.root / f".{safe_id}.scene.{uuid.uuid4().hex}.tmp"
            try:
                temporary.write_text(json.dumps(record, indent=2, ensure_ascii=False), encoding="utf-8")
                temporary.replace(target)
            finally:
                temporary.unlink(missing_ok=True)
        return {"project_id": safe_id, "filename": target.name, "object_count": len(scene["objects"])}

    def get_scene(self, project_id: str) -> dict[str, Any] | None:
        """Return a saved project's scene snapshot, or None if none exists."""
        try:
            target = self._scene_path(project_id)
        except ValueError:
            return None
        with self._lock:
            try:
                record = json.loads(target.read_text(encoding="utf-8"))
            except (OSError, ValueError, TypeError):
                return None
            scene = record.get("scene") if isinstance(record, dict) else None
            if not isinstance(scene, dict) or not isinstance(scene.get("objects"), list):
                return None
            return copy.deepcopy(scene)

    def delete_scene(self, project_id: str) -> bool:
        try:
            target = self._scene_path(project_id)
        except ValueError:
            return False
        with self._lock:
            if not target.is_file():
                return False
            target.unlink()
            return True

    def _read(self) -> dict[str, Any]:
        try:
            value = json.loads(self.path.read_text(encoding="utf-8"))
            if isinstance(value, dict) and isinstance(value.get("projects"), list):
                return value
        except (OSError, ValueError, TypeError):
            pass
        return {"version": 1, "projects": []}

    def save(self, project: dict[str, Any]) -> dict[str, Any]:
        project_id = _validate_project_id(project.get("project_id"))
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
            retained = rows[-100:]
            dropped_ids = {
                row.get("project_id") for row in rows[:-100]
                if isinstance(row, dict) and isinstance(row.get("project_id"), str)
            }
            self.root.mkdir(parents=True, exist_ok=True)
            temporary = self.path.with_name(f".catalog.{uuid.uuid4().hex}.tmp")
            try:
                temporary.write_text(json.dumps({"version": 1, "projects": retained},
                                                indent=2, ensure_ascii=False), encoding="utf-8")
                temporary.replace(self.path)
            finally:
                temporary.unlink(missing_ok=True)
            for dropped_id in dropped_ids:
                try:
                    self.delete_scene(dropped_id)
                except (OSError, ValueError):
                    pass
            return saved

    def get(self, project_id: str) -> dict[str, Any] | None:
        try:
            _validate_project_id(project_id)
        except ValueError:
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
