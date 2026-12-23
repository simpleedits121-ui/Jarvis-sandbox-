"""Skill registry: discovery, schema validation, capability/permission enforcement and history."""
from __future__ import annotations

import copy
import json
import re
import threading
import time
import uuid
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Callable

from ..security import (
    ALL_PERMISSIONS, ApprovalRequired, AuditLog, PermissionDenied, PermissionPolicy, SENSITIVE_PERMISSIONS,
)
from .schema import validate_schema

_SKILL_ID_RE = re.compile(r"^[a-z][a-z0-9_.-]{2,60}$")
_VERSION_RE = re.compile(r"^[0-9]+\.[0-9]+(\.[0-9]+)?([a-zA-Z0-9.+-]*)$")


class SkillError(RuntimeError):
    pass


class SkillNotFoundError(SkillError):
    pass


class SkillInputError(SkillError):
    def __init__(self, message: str, errors: list[str] | None = None):
        super().__init__(message)
        self.errors = errors or []
        self.retryable = False


class SkillOutputError(SkillError):
    def __init__(self, message: str, errors: list[str] | None = None):
        super().__init__(message)
        self.errors = errors or []
        self.retryable = False


class SkillExecutionError(SkillError):
    def __init__(self, message: str, *, retryable: bool = True, error_type: str = "SkillExecutionError"):
        super().__init__(message)
        self.retryable = retryable
        self.error_type = error_type


@dataclass(frozen=True)
class SkillSpec:
    skill_id: str
    name: str
    description: str
    version: str
    capabilities: tuple[str, ...]
    permissions: tuple[str, ...]
    input_schema: dict[str, Any]
    output_schema: dict[str, Any]
    handler: Callable[[dict[str, Any], "SkillContext"], dict[str, Any]] = field(repr=False, compare=False)

    @property
    def sensitive(self) -> bool:
        return any(p in SENSITIVE_PERMISSIONS for p in self.permissions)


@dataclass
class SkillContext:
    actor: str
    task_id: str | None = None
    subtask_id: str | None = None
    execution_id: str | None = None
    workspace: Path | None = None
    services: dict[str, Any] = field(default_factory=dict)


class SkillRegistry:
    def __init__(
        self,
        workspace: Path,
        *,
        agent_lookup: Callable[[str], Any],
        audit: AuditLog | None = None,
        approval_queue: Callable[[str, dict[str, Any], str], dict[str, Any]] | None = None,
        policy: PermissionPolicy | None = None,
    ) -> None:
        self.workspace = Path(workspace).resolve()
        self.skills_dir = self.workspace / "skills"
        self.skills_dir.mkdir(parents=True, exist_ok=True)
        self.history_path = self.skills_dir / "history.jsonl"
        self._agent_lookup = agent_lookup
        self.audit = audit or AuditLog(self.workspace)
        self.policy = policy or PermissionPolicy(self.audit)
        self.approval_queue = approval_queue
        self._skills: dict[str, SkillSpec] = {}
        self._lock = threading.RLock()
        self._history: list[dict[str, Any]] = []
        self._completed_by_execution: dict[str, dict[str, Any]] = {}
        self._load_history()

    # ------------------------------------------------------------------ history persistence
    def _load_history(self) -> None:
        if not self.history_path.is_file():
            return
        try:
            lines = self.history_path.read_text(encoding="utf-8", errors="replace").splitlines()[-2000:]
        except OSError:
            return
        for line in lines:
            try:
                row = json.loads(line)
            except ValueError:
                continue
            if not isinstance(row, dict):
                continue
            self._history.append(row)
            if row.get("status") == "completed" and row.get("execution_id"):
                self._completed_by_execution[row["execution_id"]] = row

    def _append_history(self, row: dict[str, Any]) -> None:
        self._history.append(row)
        if len(self._history) > 2000:
            self._history = self._history[-1000:]
        try:
            with self.history_path.open("a", encoding="utf-8") as fh:
                fh.write(json.dumps(row, ensure_ascii=False, default=str) + "\n")
        except OSError:
            pass

    # ------------------------------------------------------------------ registration / discovery
    def register(self, spec: SkillSpec) -> None:
        if not _SKILL_ID_RE.match(spec.skill_id):
            raise ValueError(f"Invalid skill id: {spec.skill_id!r}")
        if not _VERSION_RE.match(spec.version):
            raise ValueError(f"Invalid skill version: {spec.version!r}")
        if not callable(spec.handler):
            raise ValueError("Skill handler must be callable")
        for perm in spec.permissions:
            if perm not in ALL_PERMISSIONS:
                raise ValueError(f"Skill {spec.skill_id} declares unknown permission {perm!r}")
        for cap in spec.capabilities:
            if not isinstance(cap, str) or not cap.strip():
                raise ValueError("Skill capabilities must be non-empty strings")
        if not isinstance(spec.input_schema, dict) or not isinstance(spec.output_schema, dict):
            raise ValueError("Skill input/output schemas must be JSON Schema objects")
        with self._lock:
            if spec.skill_id in self._skills:
                raise ValueError(f"Skill already registered: {spec.skill_id}")
            self._skills[spec.skill_id] = spec

    def public_skill(self, spec: SkillSpec) -> dict[str, Any]:
        return {
            "skill_id": spec.skill_id, "name": spec.name, "description": spec.description,
            "version": spec.version, "capabilities": list(spec.capabilities),
            "permissions": list(spec.permissions), "sensitive": spec.sensitive,
            "input_schema": copy.deepcopy(spec.input_schema), "output_schema": copy.deepcopy(spec.output_schema),
        }

    def get(self, skill_id: str) -> SkillSpec:
        with self._lock:
            spec = self._skills.get(skill_id)
        if not spec:
            raise SkillNotFoundError(f"Skill not found: {skill_id}")
        return spec

    def list_skills(self, *, capability: str | None = None, actor: str | None = None) -> list[dict[str, Any]]:
        agent = self._agent_lookup(actor) if actor else None
        with self._lock:
            specs = list(self._skills.values())
        rows = []
        for spec in sorted(specs, key=lambda s: s.skill_id):
            if capability and capability not in spec.capabilities:
                continue
            row = self.public_skill(spec)
            if actor is not None:
                try:
                    if agent is None:
                        raise PermissionDenied("Unknown agent")
                    self.policy.check(agent, spec)
                    row["allowed_for_actor"] = True
                except PermissionDenied:
                    row["allowed_for_actor"] = False
            rows.append(row)
        return rows

    def skill_ids(self) -> list[str]:
        with self._lock:
            return sorted(self._skills)

    def skills_for_agent(self, agent: Any) -> list[str]:
        result = []
        for skill_id in self.skill_ids():
            try:
                self.policy.check(agent, self._skills[skill_id])
                result.append(skill_id)
            except PermissionDenied:
                continue
        return result

    def agent_can_execute(self, agent: Any, skill_id: str) -> bool:
        spec = self._skills.get(skill_id)
        if not spec:
            return False
        try:
            self.policy.check(agent, spec)
            return True
        except PermissionDenied:
            return False

    def history(self, limit: int = 50, skill_id: str | None = None, task_id: str | None = None) -> list[dict[str, Any]]:
        limit = max(1, min(int(limit), 500))
        with self._lock:
            rows = list(reversed(self._history))
        out = []
        for row in rows:
            if skill_id and row.get("skill_id") != skill_id:
                continue
            if task_id and row.get("task_id") != task_id:
                continue
            out.append(row)
            if len(out) >= limit:
                break
        return out

    # ------------------------------------------------------------------ execution
    def execute(
        self,
        skill_id: str,
        arguments: dict[str, Any] | None,
        *,
        actor: str,
        task_id: str | None = None,
        subtask_id: str | None = None,
        execution_id: str | None = None,
        approved: bool = False,
        services: dict[str, Any] | None = None,
    ) -> dict[str, Any]:
        spec = self.get(skill_id)
        arguments = arguments if isinstance(arguments, dict) else None
        agent = self._agent_lookup(actor)
        try:
            self.policy.check(agent, spec)
        except PermissionDenied as exc:
            self.audit.write(actor, f"skill.execute:{skill_id}", outcome="denied", detail=str(exc), task_id=task_id)
            raise

        if spec.sensitive and not approved:
            approval: dict[str, Any] | None = None
            reason = f"Skill {skill_id} requires sensitive permission(s): {', '.join(p for p in spec.permissions if p in SENSITIVE_PERMISSIONS)}"
            if self.approval_queue is not None:
                meta = {"actor": actor, "task_id": task_id, "subtask_id": subtask_id}
                try:
                    approval = self.approval_queue(f"skill:{skill_id}", arguments or {}, reason, meta)
                except TypeError:
                    approval = self.approval_queue(f"skill:{skill_id}", arguments or {}, reason)
            self.audit.write(actor, f"skill.execute:{skill_id}", outcome="approval_required", detail=reason, task_id=task_id)
            raise ApprovalRequired(reason, approval)

        if arguments is None:
            raise SkillInputError("Skill arguments must be a JSON object")
        input_errors = validate_schema(arguments, spec.input_schema)
        if input_errors:
            message = "Invalid arguments for " + skill_id + ": " + "; ".join(input_errors[:6])
            with self._lock:
                self._append_history({
                    "skill_id": skill_id, "skill_version": spec.version, "actor": actor, "task_id": task_id,
                    "subtask_id": subtask_id, "execution_id": execution_id, "status": "failed",
                    "duration_ms": 0, "error": message[:800], "error_type": "SkillInputError", "retryable": False,
                    "started_at": int(time.time()),
                })
            self.audit.write(actor, f"skill.execute:{skill_id}", outcome="invalid_input", detail=input_errors, task_id=task_id)
            raise SkillInputError(message, input_errors)

        if execution_id:
            with self._lock:
                previous = self._completed_by_execution.get(execution_id)
            if previous and previous.get("skill_id") == skill_id:
                self.audit.write(actor, f"skill.execute:{skill_id}", outcome="idempotent_replay", detail=execution_id, task_id=task_id)
                return {
                    "skill_id": skill_id, "ok": True, "output": copy.deepcopy(previous.get("output", {})),
                    "summary": previous.get("summary", ""), "artifacts": previous.get("artifacts", []),
                    "execution_id": execution_id, "duration_ms": 0, "idempotent_replay": True,
                }

        started = time.perf_counter()
        started_at = int(time.time())
        attempt_id = execution_id or ("exec-" + uuid.uuid4().hex[:16])
        base_record = {
            "skill_id": skill_id, "skill_version": spec.version, "actor": actor, "task_id": task_id,
            "subtask_id": subtask_id, "execution_id": execution_id, "attempt_id": attempt_id,
            "permissions": list(spec.permissions), "started_at": started_at,
        }
        with self._lock:
            self._append_history({**base_record, "status": "running"})
        context = SkillContext(
            actor=actor, task_id=task_id, subtask_id=subtask_id, execution_id=execution_id,
            workspace=self.workspace, services=services or {},
        )
        try:
            raw = spec.handler(copy.deepcopy(arguments), context)
            if not isinstance(raw, dict) or not isinstance(raw.get("output"), dict):
                raise SkillOutputError(f"Skill {skill_id} returned a malformed result")
            output_errors = validate_schema(raw["output"], spec.output_schema)
            if output_errors:
                raise SkillOutputError(f"Skill {skill_id} output failed validation: " + "; ".join(output_errors[:5]), output_errors)
        except (PermissionDenied, ApprovalRequired):
            raise
        except SkillError as exc:
            duration_ms = int((time.perf_counter() - started) * 1000)
            self._append_history({
                **base_record, "status": "failed", "duration_ms": duration_ms,
                "error": str(exc)[:800], "error_type": type(exc).__name__, "retryable": bool(getattr(exc, "retryable", False)),
            })
            self.audit.write(actor, f"skill.execute:{skill_id}", outcome="failed", detail=str(exc), task_id=task_id)
            if isinstance(exc, SkillExecutionError):
                raise
            raise SkillExecutionError(str(exc), retryable=bool(getattr(exc, "retryable", False)), error_type=type(exc).__name__) from exc
        except ValueError as exc:
            duration_ms = int((time.perf_counter() - started) * 1000)
            message = f"{skill_id} rejected its input: {exc}"
            self._append_history({**base_record, "status": "failed", "duration_ms": duration_ms, "error": message[:800],
                                  "error_type": type(exc).__name__, "retryable": False})
            self.audit.write(actor, f"skill.execute:{skill_id}", outcome="failed", detail=message, task_id=task_id)
            raise SkillExecutionError(message, retryable=False, error_type=type(exc).__name__) from exc
        except Exception as exc:
            duration_ms = int((time.perf_counter() - started) * 1000)
            message = f"{skill_id} failed: {type(exc).__name__}: {exc}"
            self._append_history({**base_record, "status": "failed", "duration_ms": duration_ms, "error": message[:800],
                                  "error_type": type(exc).__name__, "retryable": True})
            self.audit.write(actor, f"skill.execute:{skill_id}", outcome="failed", detail=message, task_id=task_id)
            raise SkillExecutionError(message, retryable=True, error_type=type(exc).__name__) from exc

        duration_ms = int((time.perf_counter() - started) * 1000)
        result = {
            "skill_id": skill_id, "ok": True, "output": raw["output"],
            "summary": str(raw.get("summary") or f"{spec.name} completed")[:600],
            "artifacts": raw.get("artifacts", []) if isinstance(raw.get("artifacts"), list) else [],
            "execution_id": execution_id, "attempt_id": attempt_id, "duration_ms": duration_ms,
            "idempotent_replay": False,
        }
        completed_record = {
            **base_record, "status": "completed", "duration_ms": duration_ms, "completed_at": int(time.time()),
            "output": raw["output"], "summary": result["summary"], "artifacts": result["artifacts"],
        }
        with self._lock:
            self._append_history(completed_record)
            if execution_id:
                self._completed_by_execution[execution_id] = completed_record
        self.audit.write(actor, f"skill.execute:{skill_id}", outcome="completed", detail=result["summary"], task_id=task_id)
        return result
