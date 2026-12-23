"""Capability-based security helpers: permissions, workspace boundaries and audit logging."""
from __future__ import annotations

import json
import re
import threading
import time
import uuid
from pathlib import Path
from typing import Any

SAFE_GRANTABLE_PERMISSIONS: tuple[str, ...] = (
    "memory.read", "memory.write", "workspace.read", "workspace.write", "spatial.write",
)
# Permissions that can never be self-granted to an agent; they always require explicit user approval.
SENSITIVE_PERMISSIONS: tuple[str, ...] = (
    "workspace.delete", "blender.execute", "shell.execute", "model.manage", "network.external",
)
ALL_PERMISSIONS: tuple[str, ...] = SAFE_GRANTABLE_PERMISSIONS + SENSITIVE_PERMISSIONS

_ID_RE = re.compile(r"^[a-z][a-z0-9_-]{1,40}$")


class PermissionDenied(PermissionError):
    """The actor lacks a capability/permission or workspace boundary for this operation."""


class ApprovalRequired(PermissionError):
    """The operation needs an explicit user approval before it can run."""

    def __init__(self, message: str, approval: dict[str, Any] | None = None):
        super().__init__(message)
        self.approval = approval or {}


def validate_identifier(value: str, *, kind: str = "id") -> str:
    if not isinstance(value, str) or not _ID_RE.match(value):
        raise ValueError(f"Invalid {kind}: use lowercase letters, digits, '_' or '-' (2-41 chars, starting with a letter)")
    return value


class WorkspaceGuard:
    """Constrains tool/skill file access to a workspace directory."""

    def __init__(self, root: Path):
        self.root = Path(root).resolve()

    def resolve(self, relative: str, *, must_exist: bool = False, must_be_file: bool = False) -> Path:
        if not isinstance(relative, str) or not relative.strip() or "\x00" in relative:
            raise PermissionDenied("Invalid workspace path")
        if Path(relative).is_absolute() or relative.startswith("~"):
            raise PermissionDenied("Absolute paths are not allowed in the workspace")
        candidate = (self.root / relative).resolve()
        if candidate != self.root and self.root not in candidate.parents:
            raise PermissionDenied("Path escapes the JARVIS workspace")
        parts = set(candidate.relative_to(self.root).parts)
        if "agent-settings.json" in parts or ".ssh" in parts or ".git" in parts:
            raise PermissionDenied("Access to private files is not allowed")
        if must_exist and not candidate.exists():
            raise FileNotFoundError(relative)
        if must_be_file and not candidate.is_file():
            raise PermissionDenied("Target is not a regular file")
        return candidate

    def child(self, directory: str, file_name: str) -> Path:
        safe_dir = self.resolve(directory)
        if Path(file_name).name != file_name or "/" in file_name or "\\" in file_name:
            raise PermissionDenied("Invalid file name")
        target = (safe_dir / file_name).resolve()
        if safe_dir not in target.parents:
            raise PermissionDenied("Path escapes its directory")
        return target


class AuditLog:
    """Append-only JSONL audit trail in the workspace."""

    def __init__(self, workspace: Path):
        self.path = Path(workspace).resolve() / "audit" / "audit.jsonl"
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self._lock = threading.Lock()

    def write(self, actor: str, action: str, *, outcome: str, target: str = "", detail: Any = None, task_id: str | None = None) -> dict[str, Any]:
        entry = {
            "id": str(uuid.uuid4()), "at": int(time.time()), "actor": str(actor)[:80],
            "action": str(action)[:120], "outcome": str(outcome)[:40], "target": str(target)[:300],
            "task_id": task_id, "detail": _short(detail),
        }
        line = json.dumps(entry, ensure_ascii=False)
        with self._lock:
            with self.path.open("a", encoding="utf-8") as fh:
                fh.write(line + "\n")
        return entry

    def tail(self, limit: int = 50) -> list[dict[str, Any]]:
        limit = max(1, min(int(limit), 500))
        if not self.path.is_file():
            return []
        try:
            with self._lock:
                lines = self.path.read_text(encoding="utf-8", errors="replace").splitlines()[-limit:]
        except OSError:
            return []
        rows: list[dict[str, Any]] = []
        for line in reversed(lines):
            try:
                value = json.loads(line)
                if isinstance(value, dict):
                    rows.append(value)
            except ValueError:
                continue
        return rows


def _short(value: Any, limit: int = 600) -> Any:
    if value is None:
        return None
    if isinstance(value, (int, float, bool)):
        return value
    text = value if isinstance(value, str) else json.dumps(value, ensure_ascii=False, default=str)
    return text[:limit]


class PermissionPolicy:
    """Capability-based permission decisions for agents."""

    def __init__(self, audit: AuditLog | None = None):
        self.audit = audit

    def check(self, agent: dict[str, Any] | Any, skill: Any) -> None:
        """Raise PermissionDenied unless *agent* may execute *skill*."""
        def get(name: str) -> Any:
            return agent.get(name) if isinstance(agent, dict) else getattr(agent, name, None)

        agent_id = str(get("agent_id") or "unknown")
        allowed_skills = tuple(get("skills") or ())
        permissions = set(get("permissions") or ())
        capabilities = set(get("capabilities") or ())

        if not get("agent_id"):
            self._deny(agent_id, skill.skill_id, "unknown agent")
        if allowed_skills and skill.skill_id not in allowed_skills:
            self._deny(agent_id, skill.skill_id, "skill is not in the agent's allowed skill list")
        required_caps = set(skill.capabilities or ())
        if required_caps and not (required_caps & capabilities):
            self._deny(agent_id, skill.skill_id, f"missing capability (needs one of: {', '.join(sorted(required_caps))})")
        missing = [p for p in skill.permissions if p not in permissions]
        if missing:
            self._deny(agent_id, skill.skill_id, f"missing permission(s): {', '.join(missing)}")
        for permission in skill.permissions:
            if permission not in ALL_PERMISSIONS:
                self._deny(agent_id, skill.skill_id, f"unknown permission declared: {permission}")

    def _deny(self, agent_id: str, skill_id: str, reason: str) -> None:
        if self.audit is not None:
            self.audit.write(agent_id, f"skill.execute:{skill_id}", outcome="denied", detail=reason)
        raise PermissionDenied(f"Agent {agent_id} cannot execute {skill_id}: {reason}")
