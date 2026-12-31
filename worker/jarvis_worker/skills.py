from __future__ import annotations

import json
import threading
import time
import uuid
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Callable


_REGISTRY_LOCK = threading.RLock()


@dataclass(frozen=True)
class Skill:
    skill_id: str
    name: str
    description: str
    version: str
    input_schema: dict[str, Any]
    output_schema: dict[str, Any]
    required_permissions: tuple[str, ...]
    timeout_seconds: int
    documentation: str
    handler: Callable[[dict[str, Any]], dict[str, Any]]


class SkillRegistry:
    """Registry for trusted in-process skills; model text never supplies code."""

    def __init__(self, workspace: Path):
        self.workspace = workspace.resolve()
        self.state_path = self.workspace / "skill-state.json"
        self.audit_path = self.workspace / "skill-audit.json"
        self._lock = _REGISTRY_LOCK
        self._skills: dict[str, Skill] = {}

    def register(self, skill: Skill) -> None:
        if not skill.skill_id or skill.skill_id in self._skills:
            raise ValueError("Skill IDs must be unique and non-empty")
        if not 1 <= skill.timeout_seconds <= 300:
            raise ValueError("Skill timeout must be between 1 and 300 seconds")
        self._skills[skill.skill_id] = skill

    def _state(self) -> dict[str, bool]:
        try:
            value = json.loads(self.state_path.read_text(encoding="utf-8"))
            skills = value.get("skills", {}) if isinstance(value, dict) else {}
            return {key: bool(enabled) for key, enabled in skills.items()
                    if isinstance(key, str)} if isinstance(skills, dict) else {}
        except (OSError, ValueError, TypeError):
            return {}

    def _enabled(self, skill_id: str) -> bool:
        return self._state().get(skill_id, True)

    def set_enabled(self, skill_id: str, enabled: bool) -> dict[str, Any]:
        if skill_id not in self._skills:
            raise KeyError("Skill not found")
        if not isinstance(enabled, bool):
            raise ValueError("enabled must be a boolean")
        with self._lock:
            state = self._state()
            state[skill_id] = enabled
            self._atomic_write(self.state_path, {"version": 1, "skills": state})
        return self.describe(self._skills[skill_id])

    def list(self) -> list[dict[str, Any]]:
        return [self.describe(skill) for skill in self._skills.values()]

    def describe(self, skill: Skill) -> dict[str, Any]:
        return {
            "skill_id": skill.skill_id, "name": skill.name,
            "description": skill.description, "version": skill.version,
            "input_schema": skill.input_schema, "output_schema": skill.output_schema,
            "required_permissions": list(skill.required_permissions),
            "timeout_seconds": skill.timeout_seconds, "documentation": skill.documentation,
            "enabled": self._enabled(skill.skill_id),
        }

    @staticmethod
    def _validate(schema: dict[str, Any], value: dict[str, Any]) -> str | None:
        if not isinstance(value, dict):
            return "Arguments must be an object"
        properties = schema.get("properties", {})
        required = schema.get("required", [])
        if any(key not in value for key in required):
            return "Missing required skill arguments"
        if schema.get("additionalProperties") is False and any(key not in properties for key in value):
            return "Unknown skill argument"
        if len(value) > schema.get("maxProperties", 16):
            return "Too many skill arguments"
        for key, item in value.items():
            spec = properties.get(key)
            if not isinstance(spec, dict):
                continue
            expected = spec.get("type")
            valid = {
                "string": lambda x: isinstance(x, str),
                "array": lambda x: isinstance(x, list),
                "object": lambda x: isinstance(x, dict),
                "boolean": lambda x: isinstance(x, bool),
            }.get(expected)
            if valid and not valid(item):
                return f"Invalid type for {key}"
            if isinstance(item, str) and len(item) > spec.get("maxLength", 100_000):
                return f"Value for {key} is too long"
            if isinstance(item, list) and len(item) > spec.get("maxItems", 64):
                return f"Too many items for {key}"
            if "enum" in spec and item not in spec["enum"]:
                return f"Unsupported value for {key}"
        return None

    def _audit(self, skill_id: str, status: str, started_at: float, error: str | None = None) -> None:
        with self._lock:
            try:
                rows = json.loads(self.audit_path.read_text(encoding="utf-8"))
                if not isinstance(rows, list):
                    rows = []
            except (OSError, ValueError, TypeError):
                rows = []
            rows.append({
                "skill_id": skill_id, "status": status,
                "duration_ms": max(0, round((time.monotonic() - started_at) * 1000)),
                "at": int(time.time()), "error": error,
            })
            self._atomic_write(self.audit_path, rows[-500:])

    @staticmethod
    def _atomic_write(path: Path, value: Any) -> None:
        path.parent.mkdir(parents=True, exist_ok=True)
        temporary = path.with_name(f".{path.name}.{uuid.uuid4().hex}.tmp")
        temporary.write_text(json.dumps(value, indent=2, ensure_ascii=False), encoding="utf-8")
        temporary.replace(path)

    def execute(self, skill_id: str, arguments: dict[str, Any],
                granted_permissions: set[str]) -> dict[str, Any]:
        started = time.monotonic()
        skill = self._skills.get(skill_id)
        if skill is None:
            self._audit(skill_id, "denied", started, "skill_not_registered")
            return {"ok": False, "error": "Skill is not registered"}
        if not self._enabled(skill_id):
            self._audit(skill_id, "denied", started, "skill_disabled")
            return {"ok": False, "error": "Skill is disabled"}
        if not set(skill.required_permissions).issubset(granted_permissions):
            self._audit(skill_id, "denied", started, "permission_denied")
            return {"ok": False, "error": "Skill permission denied"}
        validation_error = self._validate(skill.input_schema, arguments)
        if validation_error:
            self._audit(skill_id, "invalid", started, validation_error)
            return {"ok": False, "error": validation_error}
        try:
            result = skill.handler(arguments)
            if not isinstance(result, dict):
                self._audit(skill_id, "failed", started, "output_not_object")
                return {"ok": False, "error": "Skill returned an invalid result"}
            output_error = self._validate(skill.output_schema, result)
            if output_error:
                self._audit(skill_id, "failed", started, "output_schema_invalid")
                return {"ok": False, "error": "Skill returned an invalid result"}
            self._audit(skill_id, "completed" if result.get("ok") else "failed", started)
            return result
        except Exception as exc:
            self._audit(skill_id, "failed", started, type(exc).__name__)
            detail = str(exc).strip()[:240]
            message = f"Skill failed: {type(exc).__name__}" + (f": {detail}" if detail else "")
            return {"ok": False, "error": message}
