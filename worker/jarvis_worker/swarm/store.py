from __future__ import annotations

import json
import threading
import uuid
from pathlib import Path
from typing import Any

MAX_TASK_RECORDS = 1000


class SwarmStore:
    """Small JSON-backed store. Writes are atomic and confined to its own directory."""

    def __init__(self, workspace: Path):
        self.root = (workspace / "swarm").resolve()
        self.tasks_dir = self.root / "tasks"
        self.memory_dir = self.root / "memory"
        self.messages_dir = self.root / "messages"
        for directory in (self.tasks_dir, self.memory_dir, self.messages_dir):
            directory.mkdir(parents=True, exist_ok=True)
        self._lock = threading.RLock()

    def _write(self, path: Path, value: dict[str, Any]) -> None:
        path.parent.mkdir(parents=True, exist_ok=True)
        temp = path.with_suffix(path.suffix + ".tmp")
        temp.write_text(json.dumps(value, indent=2, ensure_ascii=False), encoding="utf-8")
        temp.replace(path)

    def _read(self, path: Path) -> dict[str, Any] | None:
        try:
            value = json.loads(path.read_text(encoding="utf-8"))
            return value if isinstance(value, dict) else None
        except (OSError, ValueError):
            return None

    def save_task(self, task: dict[str, Any]) -> None:
        with self._lock:
            self._write(self.tasks_dir / f"{task['task_id']}.json", task)

    def get_task(self, task_id: str) -> dict[str, Any] | None:
        if not task_id or Path(task_id).name != task_id:
            return None
        return self._read(self.tasks_dir / f"{task_id}.json")

    def list_tasks(self, limit: int = 50, offset: int = 0) -> list[dict[str, Any]]:
        rows = [row for path in self.tasks_dir.glob("*.json") if (row := self._read(path))]
        rows.sort(key=lambda row: row.get("created_at", 0), reverse=True)
        bounded_limit = max(1, min(limit, 100))
        bounded_offset = max(0, min(offset, MAX_TASK_RECORDS))
        return rows[bounded_offset:bounded_offset + bounded_limit]

    def save_memory(self, agent_id: str, entry: dict[str, Any]) -> None:
        if Path(agent_id).name != agent_id:
            raise ValueError("Invalid agent id")
        path = self.memory_dir / f"{agent_id}.json"
        with self._lock:
            current = self._read(path) or {"agent_id": agent_id, "entries": []}
            entries = current.get("entries", [])
            if not isinstance(entries, list):
                entries = []
            entries.append(entry)
            current["entries"] = entries[-100:]
            self._write(path, current)

    def get_memory(self, agent_id: str) -> dict[str, Any]:
        if Path(agent_id).name != agent_id:
            return {"agent_id": agent_id, "entries": []}
        return self._read(self.memory_dir / f"{agent_id}.json") or {"agent_id": agent_id, "entries": []}

    def get_agent_states(self) -> dict[str, Any]:
        with self._lock:
            value = self._read(self.root / "agents.json") or {"agents": {}}
            agents = value.get("agents", {})
            return {"agents": agents if isinstance(agents, dict) else {}}

    def set_agent_state(self, agent_id: str, status: str) -> dict[str, Any]:
        if Path(agent_id).name != agent_id:
            raise ValueError("Invalid agent id")
        if status not in {"idle", "paused", "retired"}:
            raise ValueError("Invalid persisted agent status")
        with self._lock:
            path = self.root / "agents.json"
            current = self._read(path) or {"agents": {}}
            agents = current.get("agents", {})
            if not isinstance(agents, dict):
                agents = {}
            agents[agent_id] = {"status": status}
            current["agents"] = agents
            self._write(path, current)
            return agents[agent_id]

    def get_world_state(self) -> dict[str, Any]:
        """Return the bounded shared world ledger used by every swarm agent."""
        with self._lock:
            value = self._read(self.root / "world.json") or {
                "world_id": "main", "version": 1, "updated_at": 0, "facts": []
            }
            facts = value.get("facts", [])
            if not isinstance(facts, list):
                value["facts"] = []
            else:
                value["facts"] = facts[-200:]
            return value

    def add_world_fact(self, fact: dict[str, Any]) -> dict[str, Any]:
        """Append one shared observation without replacing other agents' knowledge."""
        with self._lock:
            path = self.root / "world.json"
            current = self._read(path) or {
                "world_id": "main", "version": 1, "updated_at": 0, "facts": []
            }
            facts = current.get("facts", [])
            if not isinstance(facts, list):
                facts = []
            if any(isinstance(row, dict) and row.get("fact_id") == fact.get("fact_id") for row in facts):
                return next(row for row in facts if isinstance(row, dict) and row.get("fact_id") == fact.get("fact_id"))
            facts.append(fact)
            current["facts"] = facts[-200:]
            current["version"] = max(1, int(current.get("version", 1))) + 1
            current["updated_at"] = fact["created_at"]
            self._write(path, current)
            return fact

    def acquire_entity_lease(self, entity_id: str, agent_id: str, task_id: str | None,
                             ttl_seconds: int, now: int) -> dict[str, Any]:
        """Atomically claim an entity, pruning expired claims before arbitration."""
        with self._lock:
            path = self.root / "leases.json"
            current = self._read(path) or {"leases": []}
            leases = current.get("leases", [])
            if not isinstance(leases, list):
                leases = []
            leases = [row for row in leases if isinstance(row, dict)
                      and isinstance(row.get("expires_at"), int) and row["expires_at"] > now]
            active = next((row for row in leases if row.get("entity_id") == entity_id), None)
            if active is not None:
                if active.get("agent_id") == agent_id and active.get("task_id") == task_id:
                    active["expires_at"] = now + ttl_seconds
                    current["leases"] = leases
                    self._write(path, current)
                    return {"acquired": True, "lease": active}
                current["leases"] = leases
                self._write(path, current)
                return {"acquired": False, "lease": active}
            lease = {"lease_id": str(uuid.uuid4()), "entity_id": entity_id,
                     "agent_id": agent_id, "task_id": task_id,
                     "created_at": now, "expires_at": now + ttl_seconds}
            leases.append(lease)
            current["leases"] = leases[-200:]
            self._write(path, current)
            return {"acquired": True, "lease": lease}

    def release_entity_lease(self, entity_id: str, agent_id: str,
                             lease_id: str, now: int) -> bool:
        with self._lock:
            path = self.root / "leases.json"
            current = self._read(path) or {"leases": []}
            leases = current.get("leases", [])
            if not isinstance(leases, list):
                leases = []
            kept = [row for row in leases if isinstance(row, dict)
                    and isinstance(row.get("expires_at"), int) and row["expires_at"] > now]
            match = next((row for row in kept if row.get("entity_id") == entity_id
                          and row.get("agent_id") == agent_id and row.get("lease_id") == lease_id), None)
            if match is None:
                current["leases"] = kept
                self._write(path, current)
                return False
            current["leases"] = [row for row in kept if row is not match]
            self._write(path, current)
            return True

    def list_entity_leases(self, now: int) -> list[dict[str, Any]]:
        with self._lock:
            path = self.root / "leases.json"
            current = self._read(path) or {"leases": []}
            leases = current.get("leases", [])
            if not isinstance(leases, list):
                leases = []
            active = [row for row in leases if isinstance(row, dict)
                      and isinstance(row.get("expires_at"), int) and row["expires_at"] > now]
            if len(active) != len(leases):
                current["leases"] = active
                self._write(path, current)
            return active


    @staticmethod
    def _regions_overlap(left: dict[str, Any], right: dict[str, Any]) -> bool:
        # Half-open AABBs: touching faces/edges are adjacent, not overlapping.
        return all(
            left["min"][axis] < right["max"][axis]
            and right["min"][axis] < left["max"][axis]
            for axis in range(3)
        )

    def acquire_region_lease(self, region_id: str, bounds: dict[str, Any],
                             agent_id: str, task_id: str | None,
                             ttl_seconds: int, now: int) -> dict[str, Any]:
        """Atomically reserve a 3D world region; overlapping reservations conflict."""
        with self._lock:
            path = self.root / "regions.json"
            current = self._read(path) or {"leases": []}
            leases = current.get("leases", [])
            if not isinstance(leases, list):
                leases = []
            leases = [row for row in leases if isinstance(row, dict)
                      and isinstance(row.get("expires_at"), int) and row["expires_at"] > now]
            conflict = next((row for row in leases
                             if self._regions_overlap(row["bounds"], bounds)), None)
            if conflict is not None:
                if (conflict.get("region_id") == region_id
                    and conflict.get("agent_id") == agent_id
                    and conflict.get("task_id") == task_id):
                    conflict["expires_at"] = now + ttl_seconds
                    current["leases"] = leases
                    self._write(path, current)
                    return {"acquired": True, "lease": conflict}
                current["leases"] = leases
                self._write(path, current)
                return {"acquired": False, "lease": conflict}
            lease = {
                "lease_id": str(uuid.uuid4()), "region_id": region_id,
                "bounds": bounds, "agent_id": agent_id, "task_id": task_id,
                "created_at": now, "expires_at": now + ttl_seconds,
            }
            leases.append(lease)
            current["leases"] = leases[-200:]
            self._write(path, current)
            return {"acquired": True, "lease": lease}


    def acquire_region_batch(self, claims: list[dict[str, Any]], now: int) -> dict[str, Any]:
        """Atomically reserve a set of regions or leave the active ledger unchanged."""
        with self._lock:
            path = self.root / "regions.json"
            current = self._read(path) or {"leases": []}
            active = [row for row in current.get("leases", [])
                      if isinstance(row, dict) and isinstance(row.get("expires_at"), int)
                      and row["expires_at"] > now]
            for index, claim in enumerate(claims):
                for other in claims[index + 1:]:
                    if self._regions_overlap(claim["bounds"], other["bounds"]):
                        return {"acquired": False, "reason": "batch_regions_overlap",
                                "region_id": other["region_id"]}
            for claim in claims:
                conflict = next((row for row in active
                                 if (row.get("region_id") == claim["region_id"]
                                     or self._regions_overlap(row["bounds"], claim["bounds"]))
                                 and not (row.get("region_id") == claim["region_id"]
                                          and row.get("agent_id") == claim["agent_id"]
                                          and row.get("task_id") == claim["task_id"]
                                          and row.get("bounds") == claim["bounds"])), None)
                if conflict is not None:
                    return {"acquired": False, "reason": "region_already_reserved",
                            "conflict": conflict}
            result = []
            for claim in claims:
                existing = next((row for row in active
                                 if row.get("region_id") == claim["region_id"]
                                 and row.get("agent_id") == claim["agent_id"]
                                 and row.get("task_id") == claim["task_id"]), None)
                if existing is not None:
                    existing["expires_at"] = now + claim["ttl_seconds"]
                    result.append(existing)
                else:
                    lease = {
                        "lease_id": str(uuid.uuid4()), "region_id": claim["region_id"],
                        "bounds": claim["bounds"], "agent_id": claim["agent_id"],
                        "task_id": claim["task_id"], "created_at": now,
                        "expires_at": now + claim["ttl_seconds"],
                    }
                    active.append(lease)
                    result.append(lease)
            current["leases"] = active[-200:]
            self._write(path, current)
            return {"acquired": True, "leases": result}

    def release_region_lease(self, region_id: str, agent_id: str,
                             lease_id: str, now: int) -> bool:
        with self._lock:
            path = self.root / "regions.json"
            current = self._read(path) or {"leases": []}
            leases = current.get("leases", [])
            if not isinstance(leases, list):
                leases = []
            active = [row for row in leases if isinstance(row, dict)
                      and isinstance(row.get("expires_at"), int) and row["expires_at"] > now]
            match = next((row for row in active if row.get("region_id") == region_id
                          and row.get("agent_id") == agent_id and row.get("lease_id") == lease_id), None)
            current["leases"] = [row for row in active if row is not match]
            self._write(path, current)
            return match is not None

    def list_region_leases(self, now: int) -> list[dict[str, Any]]:
        with self._lock:
            path = self.root / "regions.json"
            current = self._read(path) or {"leases": []}
            leases = current.get("leases", [])
            if not isinstance(leases, list):
                leases = []
            active = [row for row in leases if isinstance(row, dict)
                      and isinstance(row.get("expires_at"), int) and row["expires_at"] > now]
            if len(active) != len(leases):
                current["leases"] = active
                self._write(path, current)
            return active



    def update_region_progress(self, region_id: str, agent_id: str, lease_id: str,
                               status: str, progress: int, note: str | None,
                               now: int) -> dict[str, Any]:
        """Persist owner-reported work state only while its region lease is active."""
        with self._lock:
            regions = self._read(self.root / "regions.json") or {"leases": []}
            claims = regions.get("leases", [])
            owner = next((row for row in claims if isinstance(row, dict)
                          and row.get("region_id") == region_id
                          and row.get("agent_id") == agent_id
                          and row.get("lease_id") == lease_id
                          and isinstance(row.get("expires_at"), int)
                          and row["expires_at"] > now), None)
            if owner is None:
                return {"updated": False, "reason": "active_region_lease_required"}
            path = self.root / "region-work.json"
            current = self._read(path) or {"regions": {}}
            rows = current.get("regions", {})
            if not isinstance(rows, dict):
                rows = {}
            previous = rows.get(region_id)
            if not isinstance(previous, dict) or previous.get("lease_id") != lease_id:
                previous = None
            allowed = {
                None: {"claimed", "building"},
                "claimed": {"claimed", "building", "blocked"},
                "building": {"building", "blocked", "ready"},
                "blocked": {"blocked", "building"},
                "ready": {"ready", "complete", "building"},
                "complete": {"complete"},
            }
            previous_status = previous.get("status") if previous else None
            if status not in allowed.get(previous_status, set()):
                return {"updated": False, "reason": "invalid_status_transition",
                        "current_status": previous_status}
            if previous is not None and status != "blocked" and progress < previous.get("progress", 0):
                return {"updated": False, "reason": "progress_cannot_decrease"}
            if status == "claimed" and progress != 0:
                return {"updated": False, "reason": "claimed_progress_must_be_zero"}
            if status == "ready" and progress != 100:
                return {"updated": False, "reason": "ready_requires_100_percent"}
            if status == "complete" and progress != 100:
                return {"updated": False, "reason": "complete_requires_100_percent"}
            row = {
                "region_id": region_id, "agent_id": agent_id, "lease_id": lease_id,
                "task_id": owner.get("task_id"), "bounds": owner.get("bounds"),
                "status": status, "progress": progress,
                "note": note, "updated_at": now,
                "history": (previous.get("history", []) if previous else [])[-49:],
            }
            row["history"].append({"status": status, "progress": progress,
                                   "note": note, "at": now})
            rows[region_id] = row
            current["regions"] = rows
            self._write(path, current)
            return {"updated": True, "region": row}

    def list_region_work(self, status: str | None = None,
                         agent_id: str | None = None) -> list[dict[str, Any]]:
        with self._lock:
            current = self._read(self.root / "region-work.json") or {"regions": {}}
            rows = current.get("regions", {})
            if not isinstance(rows, dict):
                return []
            return [row for row in rows.values() if isinstance(row, dict)
                    and (status is None or row.get("status") == status)
                    and (agent_id is None or row.get("agent_id") == agent_id)]

    def publish_boundary(self, boundary: dict[str, Any], now: int) -> dict[str, Any]:
        """Publish a versioned boundary artifact only while its producer owns a live region."""
        with self._lock:
            regions = self._read(self.root / "regions.json") or {"leases": []}
            claims = regions.get("leases", [])
            owner = next((row for row in claims if isinstance(row, dict)
                          and row.get("lease_id") == boundary["lease_id"]
                          and row.get("region_id") == boundary["region_id"]
                          and row.get("agent_id") == boundary["agent_id"]
                          and (boundary.get("task_id") is None
                               or row.get("task_id") == boundary.get("task_id"))
                          and isinstance(row.get("expires_at"), int)
                          and row["expires_at"] > now), None)
            if owner is None:
                return {"published": False, "reason": "active_region_lease_required"}
            axis_index = {"x": 0, "y": 1, "z": 2}[boundary["axis"]]
            other_axes = [index for index in range(3) if index != axis_index]
            producer_face = owner["bounds"][boundary["side"]][axis_index]
            if boundary["coordinate"] != producer_face:
                return {"published": False, "reason": "boundary_not_on_producer_face"}
            recipient_side = "min" if boundary["side"] == "max" else "max"
            neighbor = next((row for row in claims if isinstance(row, dict)
                             and row.get("agent_id") == boundary["recipient_agent_id"]
                             and (boundary.get("task_id") is None
                                  or row.get("task_id") == boundary.get("task_id"))
                             and isinstance(row.get("expires_at"), int)
                             and row["expires_at"] > now
                             and row.get("bounds", {}).get(recipient_side, [None] * 3)[axis_index]
                                 == boundary["coordinate"]
                             and all(
                                 max(owner["bounds"]["min"][axis], row["bounds"]["min"][axis])
                                 < min(owner["bounds"]["max"][axis], row["bounds"]["max"][axis])
                                 for axis in other_axes
                             )), None)
            if neighbor is None:
                return {"published": False, "reason": "adjacent_recipient_region_lease_required"}
            for span_index, axis in enumerate(other_axes):
                low, high = boundary["span"][span_index]
                shared_low = max(owner["bounds"]["min"][axis], neighbor["bounds"]["min"][axis])
                shared_high = min(owner["bounds"]["max"][axis], neighbor["bounds"]["max"][axis])
                if low < shared_low or high > shared_high:
                    return {"published": False, "reason": "boundary_span_outside_shared_face"}
            path = self.root / "boundaries.json"
            current = self._read(path) or {"boundaries": []}
            rows = current.get("boundaries", [])
            if not isinstance(rows, list):
                rows = []
            existing = next((row for row in rows if isinstance(row, dict)
                             and row.get("boundary_id") == boundary["boundary_id"]), None)
            if existing is not None:
                return {"published": False, "reason": "boundary_id_exists", "boundary": existing}
            record = {**boundary, "recipient_region_id": neighbor.get("region_id"),
                      "status": "pending", "created_at": now,
                      "updated_at": now, "acknowledged_by": None}
            rows.append(record)
            current["boundaries"] = rows[-500:]
            self._write(path, current)
            return {"published": True, "boundary": record}

    def acknowledge_boundary(self, boundary_id: str, agent_id: str,
                             decision: str, note: str | None, now: int) -> dict[str, Any]:
        with self._lock:
            path = self.root / "boundaries.json"
            current = self._read(path) or {"boundaries": []}
            rows = current.get("boundaries", [])
            if not isinstance(rows, list):
                rows = []
            record = next((row for row in rows if isinstance(row, dict)
                           and row.get("boundary_id") == boundary_id), None)
            if record is None:
                return {"found": False}
            if record.get("recipient_agent_id") != agent_id:
                return {"found": True, "acknowledged": False, "reason": "not_the_recipient"}
            if record.get("status") != "pending":
                return {"found": True, "acknowledged": False, "reason": "already_decided",
                        "boundary": record}
            record["status"] = decision
            record["acknowledged_by"] = agent_id
            record["acknowledgement_note"] = note
            record["updated_at"] = now
            self._write(path, current)
            return {"found": True, "acknowledged": True, "boundary": record}

    def list_boundaries(self, agent_id: str | None = None,
                        status: str | None = None) -> list[dict[str, Any]]:
        with self._lock:
            current = self._read(self.root / "boundaries.json") or {"boundaries": []}
            rows = current.get("boundaries", [])
            if not isinstance(rows, list):
                return []
            return [row for row in rows if isinstance(row, dict)
                    and (agent_id is None or agent_id in (
                        row.get("agent_id"), row.get("recipient_agent_id")))
                    and (status is None or row.get("status") == status)]

    def add_message(self, task_id: str, sender: str, recipient: str, content: str) -> dict[str, Any]:
        if Path(task_id).name != task_id:
            raise ValueError("Invalid task id")
        path = self.messages_dir / f"{task_id}.json"
        with self._lock:
            current = self._read(path) or {"task_id": task_id, "messages": []}
            message = {"message_id": str(uuid.uuid4()), "sender": sender,
                       "recipient": recipient, "content": content[:4000]}
            messages = current.get("messages", [])
            if not isinstance(messages, list):
                messages = []
            messages.append(message)
            current["messages"] = messages[-200:]
            self._write(path, current)
            return message

    def list_messages(self, task_id: str) -> list[dict[str, Any]]:
        if Path(task_id).name != task_id:
            return []
        value = self._read(self.messages_dir / f"{task_id}.json") or {}
        messages = value.get("messages", [])
        return messages if isinstance(messages, list) else []
