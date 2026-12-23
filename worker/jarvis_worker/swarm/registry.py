from __future__ import annotations

import json
import threading
import time
from dataclasses import asdict, dataclass
from pathlib import Path
from typing import Any, Iterable

from ..security import (
    ALL_PERMISSIONS, SAFE_GRANTABLE_PERMISSIONS, SENSITIVE_PERMISSIONS, validate_identifier,
)

DEFAULT_SAFE_PERMISSIONS: tuple[str, ...] = SAFE_GRANTABLE_PERMISSIONS


@dataclass(frozen=True)
class AgentDefinition:
    agent_id: str
    name: str
    role: str
    objective: str
    capabilities: tuple[str, ...]
    tools: tuple[str, ...] = ()
    permissions: tuple[str, ...] = DEFAULT_SAFE_PERMISSIONS
    skills: tuple[str, ...] = ()
    dynamic: bool = False
    created_at: int | None = None


AGENTS: tuple[AgentDefinition, ...] = (
    AgentDefinition("orchestrator", "JARVIS Orchestrator", "orchestrator", "Decompose goals, delegate work and coordinate agents.",
                    ("task_decomposition", "delegation", "coordination", "scene_inspect", "memory_read", "memory_write")),
    AgentDefinition("vision", "Vision Agent", "vision", "Extract visible design evidence and uncertainty from reference images.",
                    ("reference_analysis", "visual_checklist", "scene_inspect", "memory_read", "memory_write", "workspace_read", "workspace_write")),
    AgentDefinition("design", "Design Agent", "design", "Define character art direction, proportions and design constraints.",
                    ("art_direction", "proportion_specification", "scene_inspect", "memory_read", "memory_write", "workspace_read", "workspace_write")),
    AgentDefinition("geometry", "Geometry Agent", "geometry", "Plan coherent mesh structure, topology and geometry corrections.",
                    ("mesh_planning", "topology_checklist", "scene_inspect", "spatial_edit", "scene_export", "memory_read", "memory_write", "workspace_read", "workspace_write")),
    AgentDefinition("appearance", "Appearance Agent", "appearance", "Plan materials, textures, hair, clothing and surface details.",
                    ("material_planning", "texture_checklist", "scene_inspect", "material_edit", "spatial_edit", "memory_read", "memory_write", "workspace_read", "workspace_write")),
    AgentDefinition("rigging", "Rigging Agent", "rigging", "Plan skeletons, weights and deformation validation.",
                    ("rig_planning", "deformation_checklist", "scene_inspect", "memory_read", "memory_write")),
    AgentDefinition("supervisor", "3D Supervisor", "supervisor", "Review deliverables, identify gaps and assign corrective work.",
                    ("review", "defect_tracking", "reinspection", "scene_inspect", "scene_export", "memory_read", "memory_write", "workspace_read", "workspace_write")),
    AgentDefinition("quality", "Quality Agent", "quality", "Check deliverables against acceptance criteria and report limitations.",
                    ("acceptance_review", "risk_reporting", "scene_inspect", "scene_export", "memory_read", "memory_write", "workspace_read", "workspace_write")),
)


def _public(agent: AgentDefinition) -> dict[str, Any]:
    row = asdict(agent)
    row["capabilities"] = list(agent.capabilities)
    row["tools"] = list(agent.tools)
    row["permissions"] = list(agent.permissions)
    row["skills"] = list(agent.skills)
    return row


def public_agents() -> list[dict[str, object]]:
    return [_public(agent) for agent in AGENTS]


def get_agent(agent_id: str) -> AgentDefinition | None:
    return next((agent for agent in AGENTS if agent.agent_id == agent_id), None)


class AgentRegistry:
    """Default JARVIS agents plus user-created dynamic agents persisted in the workspace."""

    def __init__(self, workspace: Path):
        self.root = (Path(workspace).resolve() / "swarm")
        self.root.mkdir(parents=True, exist_ok=True)
        self.path = self.root / "agents.json"
        self._lock = threading.RLock()
        self._defaults: dict[str, AgentDefinition] = {a.agent_id: a for a in AGENTS}
        self._dynamic: dict[str, AgentDefinition] = {}
        self._load()

    def _load(self) -> None:
        if not self.path.is_file():
            return
        try:
            raw = json.loads(self.path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return
        rows = raw.get("agents", []) if isinstance(raw, dict) else raw
        if not isinstance(rows, list):
            return
        for row in rows:
            if not isinstance(row, dict):
                continue
            try:
                agent = self._validate(
                    row.get("agent_id", ""), row.get("name", ""), row.get("role", ""), row.get("objective", ""),
                    row.get("capabilities", []), row.get("permissions", []), row.get("skills", []),
                    created_at=row.get("created_at"), allow_sensitive=True,
                )
            except ValueError:
                continue
            if agent.agent_id not in self._defaults:
                self._dynamic[agent.agent_id] = agent

    def _save(self) -> None:
        payload = {"version": 1, "agents": [_public(a) for a in self._dynamic.values()]}
        tmp = self.path.with_suffix(f".json.tmp-{threading.get_ident()}")
        tmp.write_text(json.dumps(payload, indent=2, ensure_ascii=False), encoding="utf-8")
        tmp.replace(self.path)

    @staticmethod
    def _validate(
        agent_id: str, name: str, role: str, objective: str, capabilities: Iterable[str],
        permissions: Iterable[str], skills: Iterable[str], *, created_at: Any = None, allow_sensitive: bool = False,
    ) -> AgentDefinition:
        agent_id = validate_identifier(str(agent_id).strip(), kind="agent id")
        name = str(name or "").strip()
        role = str(role or "").strip()
        objective = str(objective or "").strip()
        if not 2 <= len(name) <= 80:
            raise ValueError("Agent name must contain 2 to 80 characters")
        if not 2 <= len(role) <= 60:
            raise ValueError("Agent role must contain 2 to 60 characters")
        if not 3 <= len(objective) <= 400:
            raise ValueError("Agent objective must contain 3 to 400 characters")
        caps = tuple(dict.fromkeys(str(c).strip()[:60] for c in capabilities if str(c).strip()))
        if not caps or len(caps) > 24:
            raise ValueError("Agent needs between 1 and 24 non-empty capabilities")
        perms = tuple(dict.fromkeys(str(p).strip() for p in permissions if str(p).strip()))
        unknown = [p for p in perms if p not in ALL_PERMISSIONS]
        if unknown:
            raise ValueError("Unknown permission(s): " + ", ".join(unknown))
        sensitive = [p for p in perms if p in SENSITIVE_PERMISSIONS]
        if sensitive and not allow_sensitive:
            raise ValueError(
                "Sensitive permission(s) cannot be self-granted through the API: " + ", ".join(sensitive)
            )
        if len(perms) > len(ALL_PERMISSIONS):
            raise ValueError("Too many permissions")
        skill_list = tuple(dict.fromkeys(str(s).strip()[:80] for s in skills if str(s).strip()))
        if len(skill_list) > 40:
            raise ValueError("Too many allowed skills")
        return AgentDefinition(
            agent_id=agent_id, name=name, role=role, objective=objective, capabilities=caps,
            tools=(), permissions=perms, skills=skill_list, dynamic=True,
            created_at=int(created_at) if isinstance(created_at, (int, float)) else int(time.time()),
        )

    def create(
        self, agent_id: str, name: str, role: str, objective: str, *, capabilities: Iterable[str],
        permissions: Iterable[str] | None = None, skills: Iterable[str] | None = None,
        allow_sensitive: bool = False,
    ) -> AgentDefinition:
        agent = self._validate(
            agent_id, name, role, objective, capabilities,
            DEFAULT_SAFE_PERMISSIONS if permissions is None else permissions, skills or (),
            allow_sensitive=allow_sensitive,
        )
        with self._lock:
            if agent.agent_id in self._defaults or agent.agent_id in self._dynamic:
                raise ValueError(f"Agent already exists: {agent.agent_id}")
            self._dynamic[agent.agent_id] = agent
            self._save()
        return agent

    def delete(self, agent_id: str) -> bool:
        with self._lock:
            if agent_id in self._defaults:
                raise ValueError("Built-in agents cannot be deleted")
            removed = self._dynamic.pop(agent_id, None)
            if removed is None:
                return False
            self._save()
            return True

    def get(self, agent_id: str) -> AgentDefinition | None:
        with self._lock:
            return self._defaults.get(agent_id) or self._dynamic.get(agent_id)

    def agents(self) -> list[dict[str, Any]]:
        with self._lock:
            rows = [_public(a) for a in self._defaults.values()]
            rows.extend(_public(a) for a in self._dynamic.values())
        return rows

    def is_default(self, agent_id: str) -> bool:
        return agent_id in self._defaults
