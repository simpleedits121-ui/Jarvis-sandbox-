from __future__ import annotations

import asyncio
import json
import os
import threading
import time
import uuid
from contextlib import contextmanager
from pathlib import Path
from typing import Any, Awaitable, Callable, Iterator

from .registry import AGENTS, get_agent, public_agents
from .store import SwarmStore

MAX_PERSISTED_TASKS = 1000


class SwarmRuntime:
    """Bounded parallel worker runtime with an optional single-slot local-model supervisor."""

    def __init__(self, workspace: Path,
                 model_review: Callable[[str, list[dict[str, str]]], Awaitable[str]] | None = None,
                 agent_executor: Callable[[str, str, dict[str, Any]], str | None] | None = None):
        self.store = SwarmStore(workspace)
        self.model_review = model_review
        self.agent_executor = agent_executor
        self._task_locks_guard = threading.Lock()
        self._task_create_lock = threading.Lock()
        # Reference-count callers before they wait on a task lock. This lets us
        # discard idle locks without racing a second caller that is queued.
        self._task_locks: dict[str, tuple[threading.Lock, int]] = {}
        # Shared budget across simultaneous tasks keeps future model-backed agents
        # from multiplying CPU/memory pressure on the phone.
        self._agent_budget_condition = threading.Condition()
        self._active_agent_slots = 0
        # Only one local model inference at a time to avoid multiplying GGUF RAM use.
        self._model_slots = threading.BoundedSemaphore(1)
        self._agent_lifecycle_lock = threading.RLock()
        persisted_states = self.store.get_agent_states().get("agents", {})
        self._agent_states = {
            agent.agent_id: (
                persisted_states.get(agent.agent_id, {}).get("status")
                if isinstance(persisted_states.get(agent.agent_id), dict)
                and persisted_states.get(agent.agent_id, {}).get("status") in {"paused", "retired"}
                else "idle"
            )
            for agent in AGENTS
        }
        self._agent_active_runs = {agent.agent_id: 0 for agent in AGENTS}

        # A process restart must never leave an in-flight task permanently running.
        self._recover_interrupted_tasks()

    def _recover_interrupted_tasks(self) -> None:
        """Convert checkpoints interrupted by a worker restart into retryable work."""
        for offset in range(0, MAX_PERSISTED_TASKS, 100):
            page = self.store.list_tasks(limit=100, offset=offset)
            for task in page:
                if not isinstance(task, dict):
                    continue
                subtasks = task.get("subtasks", [])
                if not isinstance(subtasks, list):
                    continue
                interrupted = [
                    item for item in subtasks
                    if isinstance(item, dict) and item.get("status") == "running"
                ]
                if task.get("status") != "running" and not interrupted:
                    continue

                now = int(time.time())
                for item in interrupted:
                    item["status"] = "blocked"
                    item["result"] = (
                        "Execution interrupted by worker restart; safe to resume from this checkpoint."
                    )
                    item["interrupted_at"] = now
                task["status"] = "blocked"
                task["recovery_state"] = "interrupted"
                task["updated_at"] = now
                self.store.save_task(task)
                self.store.add_message(
                    str(task.get("task_id", "")), "orchestrator", "team",
                    f"Worker restart recovered task; {len(interrupted)} in-flight agent(s) "
                    "were marked retryable. Completed agent checkpoints were preserved."
                )
            if len(page) < 100:
                break

    def _read_cpu_load_1m(self) -> float | None:
        try:
            with open("/proc/loadavg", "r", encoding="utf-8") as loadavg:
                return float(loadavg.read().split()[0])
        except (OSError, ValueError, IndexError):
            return None

    def _read_thermal_celsius(self) -> float | None:
        temperatures = []
        thermal_root = Path("/sys/class/thermal")
        try:
            zones = list(thermal_root.glob("thermal_zone*"))
        except OSError:
            return None
        relevant = ("cpu", "gpu", "soc", "package", "skin", "battery")
        for zone in zones:
            try:
                zone_type = (zone / "type").read_text(encoding="utf-8").strip().lower()
                if not any(token in zone_type for token in relevant):
                    continue
                raw = float((zone / "temp").read_text(encoding="utf-8").strip())
                value = raw / 1000.0 if abs(raw) >= 1000 else raw
                if 0 < value < 150:
                    temperatures.append(value)
            except (OSError, ValueError):
                continue
        return max(temperatures) if temperatures else None

    def _resource_snapshot(self) -> dict[str, Any]:
        cpu_count = max(1, os.cpu_count() or 1)
        available_memory_mb = None
        total_memory_mb = None
        try:
            with open("/proc/meminfo", "r", encoding="utf-8") as meminfo:
                for line in meminfo:
                    if line.startswith("MemAvailable:"):
                        available_memory_mb = int(line.split()[1]) // 1024
                    elif line.startswith("MemTotal:"):
                        total_memory_mb = int(line.split()[1]) // 1024
        except (OSError, ValueError, IndexError):
            try:
                available_memory_mb = (
                    os.sysconf("SC_PAGE_SIZE") * os.sysconf("SC_AVPHYS_PAGES")
                ) // (1024 * 1024)
            except (OSError, ValueError, AttributeError):
                available_memory_mb = None

        memory_threshold_mb = (
            max(1200, min(2200, int(total_memory_mb * 0.22)))
            if total_memory_mb else 1800
        )
        memory_pressure = (
            available_memory_mb is not None
            and available_memory_mb < memory_threshold_mb
        )
        cpu_load_1m = self._read_cpu_load_1m()
        cpu_load_per_core = cpu_load_1m / cpu_count if cpu_load_1m is not None else None
        load_pressure = cpu_load_per_core is not None and cpu_load_per_core >= 0.9
        thermal_celsius = self._read_thermal_celsius()
        thermal_pressure = thermal_celsius is not None and thermal_celsius >= 75.0

        pressure_reasons = []
        if memory_pressure:
            pressure_reasons.append("low_available_memory")
        if load_pressure:
            pressure_reasons.append("high_cpu_load")
        if thermal_pressure:
            pressure_reasons.append("high_device_temperature")
        if cpu_count < 2:
            pressure_reasons.append("single_cpu_core")

        pressured = bool(pressure_reasons)
        agent_limit = 1 if pressured else 2
        return {
            "cpu_count": cpu_count,
            "available_memory_mb": available_memory_mb,
            "memory_threshold_mb": memory_threshold_mb,
            "memory_pressure": memory_pressure,
            "cpu_load_1m": cpu_load_1m,
            "cpu_load_per_core": round(cpu_load_per_core, 3) if cpu_load_per_core is not None else None,
            "load_pressure": load_pressure,
            "thermal_celsius": round(thermal_celsius, 1) if thermal_celsius is not None else None,
            "thermal_pressure": thermal_pressure,
            "pressure_reasons": pressure_reasons,
            "max_agent_concurrency": agent_limit,
            "max_task_concurrency": agent_limit,
        }

    @contextmanager
    def _agent_slot(self) -> Iterator[None]:
        deadline = time.monotonic() + 60.0
        with self._agent_budget_condition:
            while self._active_agent_slots >= self._resource_snapshot()["max_agent_concurrency"]:
                remaining = deadline - time.monotonic()
                if remaining <= 0:
                    raise TimeoutError("Timed out waiting for an agent execution slot")
                self._agent_budget_condition.wait(timeout=min(0.25, remaining))
            self._active_agent_slots += 1
        try:
            yield
        finally:
            with self._agent_budget_condition:
                self._active_agent_slots = max(0, self._active_agent_slots - 1)
                self._agent_budget_condition.notify_all()

    @contextmanager
    def _task_guard(self, task_id: str) -> Iterator[None]:
        # Count both active and waiting callers before acquiring the lock. A
        # completed task can then release its lock without allowing a queued
        # caller and a newly-created caller to enter through different locks.
        with self._task_locks_guard:
            entry = self._task_locks.get(task_id)
            lock = entry[0] if entry else threading.Lock()
            users = entry[1] if entry else 0
            self._task_locks[task_id] = (lock, users + 1)

        lock.acquire()
        try:
            yield
        finally:
            lock.release()
            with self._task_locks_guard:
                current = self._task_locks.get(task_id)
                if current is not None and current[0] is lock:
                    if current[1] <= 1:
                        self._task_locks.pop(task_id, None)
                    else:
                        self._task_locks[task_id] = (lock, current[1] - 1)

    def _begin_agent_work(self, agent_id: str) -> None:
        with self._agent_lifecycle_lock:
            status = self._agent_states.get(agent_id)
            if status is None:
                raise KeyError("Agent not found")
            if status in {"paused", "retired"}:
                raise RuntimeError(f"Agent is {status}")
            self._agent_active_runs[agent_id] += 1

    def _end_agent_work(self, agent_id: str) -> None:
        with self._agent_lifecycle_lock:
            self._agent_active_runs[agent_id] = max(0, self._agent_active_runs[agent_id] - 1)

    def _execute_agent_work(self, agent_id: str, goal: str, task: dict[str, Any]) -> str:
        self._begin_agent_work(agent_id)
        try:
            with self._agent_slot():
                if self.agent_executor is not None and agent_id != "supervisor":
                    delegated_result = self.agent_executor(agent_id, goal, task)
                    if isinstance(delegated_result, str) and delegated_result.strip():
                        return delegated_result.strip()[:4000]
                if agent_id == "supervisor" and self.model_review is not None:
                    reports = [
                        {"agent_id": str(item.get("agent_id", "")),
                         "objective": str(item.get("objective", ""))[:300],
                         "status": str(item.get("status", "")),
                         "result": str(item.get("result") or "")[:1000]}
                        for item in task.get("subtasks", [])
                        if isinstance(item, dict) and item.get("agent_id") != "supervisor"
                    ]
                    try:
                        with self._model_slots:
                            review = asyncio.run(self.model_review(goal, reports))
                        if isinstance(review, str) and review.strip():
                            return ("Local model review:\\n" + review.strip()[:4000]
                                    + "\\n\\nVisual quality is not verified: no rendered scene or Blender telemetry was supplied.")
                    except Exception as exc:
                        fallback = self._offline_work(agent_id, goal, task)
                        return fallback + f" Local model review unavailable ({type(exc).__name__}); deterministic coordination was used."
                return self._offline_work(agent_id, goal, task)
        finally:
            self._end_agent_work(agent_id)

    def agents(self) -> list[dict[str, object]]:
        with self._agent_lifecycle_lock:
            rows = public_agents()
            for row in rows:
                agent_id = str(row["agent_id"])
                active = self._agent_active_runs[agent_id]
                row["status"] = "running" if active else self._agent_states[agent_id]
                row["active_runs"] = active
            return rows

    def agent_lifecycle(self, agent_id: str) -> dict[str, Any]:
        if not get_agent(agent_id):
            raise KeyError("Agent not found")
        with self._agent_lifecycle_lock:
            active = self._agent_active_runs[agent_id]
            return {"agent_id": agent_id,
                    "status": "running" if active else self._agent_states[agent_id],
                    "active_runs": active}

    def set_agent_lifecycle(self, agent_id: str, action: str) -> dict[str, Any]:
        if not get_agent(agent_id):
            raise KeyError("Agent not found")
        if action not in {"pause", "resume", "retire", "activate"}:
            raise ValueError("Unsupported agent lifecycle action")
        with self._agent_lifecycle_lock:
            current = self._agent_states[agent_id]
            active = self._agent_active_runs[agent_id]
            if active:
                raise ValueError("Agent has active work; wait for it to finish before changing lifecycle")
            transitions = {
                "pause": (("idle",), "paused"),
                "resume": (("paused",), "idle"),
                "retire": (("idle", "paused"), "retired"),
                "activate": (("retired",), "idle"),
            }
            allowed, target = transitions[action]
            if current not in allowed:
                raise ValueError(f"Cannot {action} an agent in {current} state")
            self._agent_states[agent_id] = target
            self.store.set_agent_state(agent_id, target)
        return self.agent_lifecycle(agent_id)

    def create_task(self, goal: str, task_id: str | None = None) -> dict[str, Any]:
        goal = goal.strip()
        if not 3 <= len(goal) <= 4000:
            raise ValueError("Task must contain 3 to 4000 characters")
        if task_id is None:
            task_id = str(uuid.uuid4())
        else:
            try:
                task_id = str(uuid.UUID(task_id))
            except (ValueError, TypeError, AttributeError):
                raise ValueError("Task ID must be a UUID")
        with self._task_create_lock:
            if self.store.get_task(task_id) is not None:
                raise ValueError("Task ID already exists")
            try:
                count = sum(1 for _ in self.store.tasks_dir.glob("*.json"))
            except OSError:
                raise RuntimeError("Task storage is unavailable")
            if count >= MAX_PERSISTED_TASKS:
                raise RuntimeError("Task storage is full; remove archived task records before creating more")
            return self._create_task_locked(goal, task_id)

    def _create_task_locked(self, goal: str, task_id: str) -> dict[str, Any]:
        lower = goal.lower()
        assigned = ["design", "geometry", "appearance", "supervisor", "quality"]
        if any(word in lower for word in ("reference", "image", "photo", "picture")):
            assigned.insert(0, "vision")
        if any(word in lower for word in ("rig", "skeleton", "animation", "deform")):
            assigned.insert(-2, "rigging")
        assigned_set = set(assigned)
        dependencies = {
            "vision": [],
            "design": ["vision"] if "vision" in assigned_set else [],
            "geometry": ["design"],
            "appearance": ["design"],
            "rigging": ["geometry"],
            "quality": [agent_id for agent_id in ("geometry", "appearance", "rigging")
                        if agent_id in assigned_set],
            "supervisor": ["quality"],
        }
        subtasks = []
        for agent_id in assigned:
            agent = get_agent(agent_id)
            subtasks.append({"subtask_id": str(uuid.uuid4()), "agent_id": agent_id,
                             "agent_name": agent.name if agent else agent_id,
                             "objective": agent.objective if agent else "Complete assigned work",
                             "depends_on": dependencies.get(agent_id, []),
                             "context_fact_ids": [],
                             "status": "pending", "result": None})
        task = {"task_id": task_id, "goal": goal, "status": "queued",
                "execution_mode": "offline_coordination", "reasoning_available": False,
                "created_at": int(time.time()), "updated_at": int(time.time()),
                "subtasks": subtasks, "review": None}
        self.store.save_task(task)
        self.store.add_message(task_id, "orchestrator", "team", f"New task received: {goal}")
        return task

    def run_task(self, task_id: str) -> dict[str, Any]:
        with self._task_guard(task_id):
            return self._run_task_locked(task_id)

    def retry_task(self, task_id: str) -> dict[str, Any]:
        with self._task_guard(task_id):
            task = self.store.get_task(task_id)
            if not task:
                raise KeyError("Task not found")
            if task.get("status") != "blocked":
                raise ValueError("Only blocked tasks can be retried")
            retry_count = task.get("retry_count", 0)
            if isinstance(retry_count, bool) or not isinstance(retry_count, int) or retry_count < 0:
                raise ValueError("Invalid task retry counter")
            if retry_count >= 3:
                raise ValueError("Task retry limit reached (3)")
            task["retry_count"] = retry_count + 1
            task["status"] = "queued"
            for item in task.get("subtasks", []):
                if item.get("status") == "blocked":
                    item["status"] = "pending"
                    item["result"] = None
            task["updated_at"] = int(time.time())
            self.store.save_task(task)
            self.store.add_message(
                task_id, "orchestrator", "team",
                f"Retry {task['retry_count']} of 3 started; completed agents will be preserved."
            )
            return self._run_task_locked(task_id)

    def _run_task_locked(self, task_id: str) -> dict[str, Any]:
        task = self.store.get_task(task_id)
        if not task:
            raise KeyError("Task not found")
        # Review is a terminal state too: repeated Run taps must not duplicate
        # agent messages, memory entries, or task side effects.
        if task.get("status") in ("completed", "review"):
            return task
        resume_notice = None
        if task.get("status") == "blocked":
            retry_count = task.get("retry_count", 0)
            if isinstance(retry_count, bool) or not isinstance(retry_count, int) or retry_count < 0:
                raise ValueError("Invalid task retry counter")
            if retry_count >= 3:
                raise ValueError("Task retry limit reached (3)")
            task["retry_count"] = retry_count + 1
            resume_notice = f"Resume {task['retry_count']} of 3 started; completed agent checkpoints will be preserved."
        task["status"] = "running"
        task["updated_at"] = int(time.time())
        self.store.save_task(task)
        if resume_notice is not None:
            self.store.add_message(task_id, "orchestrator", "team", resume_notice)
        # Execute the dependency graph in bounded waves. A downstream agent only
        # starts after every declared prerequisite has completed successfully.
        subtasks = task.get("subtasks", [])
        by_agent = {item.get("agent_id"): item for item in subtasks}
        # Preserve successful work when a blocked task is resumed or retried.
        pending = [item for item in subtasks if item.get("status") != "completed"]
        from concurrent.futures import ThreadPoolExecutor, as_completed
        while pending:
            ready = [
                item for item in pending
                if all(by_agent.get(dep, {}).get("status") == "completed"
                       for dep in item.get("depends_on", []))
            ]
            if not ready:
                for item in pending:
                    item["status"] = "blocked"
                    item["result"] = "Blocked because one or more prerequisite agents did not complete."
                    self.store.add_message(task_id, item.get("agent_id", "unknown"),
                                            "orchestrator", item["result"])
                break

            world_snapshot = self.store.get_world_state()
            context_facts = [
                fact for fact in world_snapshot.get("facts", [])
                if isinstance(fact, dict) and fact.get("task_id") in (None, task_id)
            ][-40:]
            for item in ready:
                item["status"] = "running"
                item["context_fact_ids"] = [fact.get("fact_id") for fact in context_facts]
            task["updated_at"] = int(time.time())
            self.store.save_task(task)

            worker_count = min(self._resource_snapshot()["max_agent_concurrency"], len(ready))
            with ThreadPoolExecutor(max_workers=worker_count, thread_name_prefix="jarvis-agent") as pool:
                futures = {}
                for item in ready:
                    agent_task = dict(task)
                    agent_task["subtasks"] = [dict(row) for row in subtasks]
                    agent_task["shared_world_context"] = list(context_facts)
                    futures[pool.submit(
                        self._execute_agent_work, item["agent_id"], task["goal"], agent_task
                    )] = item

                for future in as_completed(futures):
                    subtask = futures[future]
                    agent_id = subtask["agent_id"]
                    try:
                        result = future.result()
                    except Exception as exc:
                        subtask["status"] = "blocked"
                        detail = str(exc).strip()[:300]
                        subtask["result"] = (f"Agent execution failed: {type(exc).__name__}"
                                             + (f": {detail}" if detail else ""))
                        task["updated_at"] = int(time.time())
                        self.store.save_task(task)
                        self.store.add_message(task_id, agent_id, "orchestrator", subtask["result"])
                        self.record_world_fact(
                            agent_id, "issue", subtask["result"], task_id=task_id
                        )
                        continue

                    subtask["result"] = result
                    subtask["status"] = "completed"
                    # Commit the successful subtask before writing secondary ledgers.
                    # A crash can then resume downstream work without re-running it.
                    task["updated_at"] = int(time.time())
                    self.store.save_task(task)
                    self.store.save_memory(agent_id, {
                        "task_id": task_id, "at": int(time.time()),
                        "goal": task["goal"][:500], "result_summary": result[:700]
                    })
                    self.store.add_message(task_id, agent_id, "orchestrator", result)
                    self.record_world_fact(
                        agent_id, "progress",
                        f"{agent_id} completed its assigned coordination step: {result[:850]}",
                        task_id=task_id
                    )
            pending = [item for item in pending if item not in ready]

        task["updated_at"] = int(time.time())
        self.store.save_task(task)
        completed = all(item.get("status") == "completed" for item in task.get("subtasks", []))
        task["status"] = "review" if completed else "blocked"
        local_reviewed = any(
            item.get("agent_id") == "supervisor"
            and item.get("status") == "completed"
            and str(item.get("result", "")).startswith("Local model review:")
            for item in task.get("subtasks", [])
        )
        task["reasoning_available"] = local_reviewed
        task["execution_mode"] = "local_model_supervised" if local_reviewed else "offline_coordination"
        task["review"] = {
            "agent_id": "supervisor",
            "status": "local_model_review_completed" if local_reviewed else "needs_local_model_review",
            "note": ("A configured local model reviewed specialist reports. Visual quality remains unverified without rendered scene or Blender telemetry."
                     if local_reviewed else
                     "Offline coordination completed. Configure a local reasoning model for substantive report review; visual inspection still requires rendered scene or Blender telemetry."),
        }
        task["updated_at"] = int(time.time())
        self.store.save_task(task)
        return task

    def run_tasks(self, task_ids: list[str]) -> dict[str, Any]:
        """Run up to five independent tasks concurrently under one shared agent budget."""
        if not isinstance(task_ids, list) or not 1 <= len(task_ids) <= 5:
            raise ValueError("Provide between 1 and 5 task IDs")
        if any(not isinstance(task_id, str) or not task_id.strip() for task_id in task_ids):
            raise ValueError("Task IDs must be non-empty strings")
        if len(set(task_ids)) != len(task_ids):
            raise ValueError("Duplicate task IDs are not allowed")

        results: dict[str, dict[str, Any]] = {}
        resource_limits = self._resource_snapshot()
        task_limit = resource_limits["max_task_concurrency"]
        from concurrent.futures import ThreadPoolExecutor, as_completed
        with ThreadPoolExecutor(max_workers=min(task_limit, len(task_ids)), thread_name_prefix="jarvis-task") as pool:
            futures = {pool.submit(self.run_task, task_id): task_id for task_id in task_ids}
            for future in as_completed(futures):
                task_id = futures[future]
                try:
                    results[task_id] = future.result()
                except KeyError:
                    results[task_id] = {"task_id": task_id, "status": "not_found", "error": "Task not found"}
                except Exception as exc:
                    results[task_id] = {"task_id": task_id, "status": "error",
                                        "error": f"Task execution failed: {type(exc).__name__}"}

        ordered = [results[task_id] for task_id in task_ids]
        completed = sum(item.get("status") in ("review", "completed") for item in ordered)
        return {"requested": len(task_ids), "completed": completed,
                "failed": len(task_ids) - completed, "results": ordered,
                "agent_concurrency_limit": self._resource_snapshot()["max_agent_concurrency"],
                "task_concurrency_limit": self._resource_snapshot()["max_task_concurrency"]}

    def recover_tasks(self, task_ids: list[str]) -> dict[str, Any]:
        """Retry selected blocked tasks while preserving completed agent checkpoints."""
        if not isinstance(task_ids, list) or not 1 <= len(task_ids) <= 5:
            raise ValueError("Provide between 1 and 5 task IDs for recovery")
        if any(not isinstance(task_id, str) or not task_id.strip() for task_id in task_ids):
            raise ValueError("Task IDs must be non-empty strings")
        if len(set(task_ids)) != len(task_ids):
            raise ValueError("Duplicate task IDs are not allowed")

        results: dict[str, dict[str, Any]] = {}
        from concurrent.futures import ThreadPoolExecutor, as_completed
        limit = min(self._resource_snapshot()["max_task_concurrency"], len(task_ids))
        with ThreadPoolExecutor(max_workers=limit, thread_name_prefix="jarvis-recovery") as pool:
            futures = {pool.submit(self.retry_task, task_id): task_id for task_id in task_ids}
            for future in as_completed(futures):
                task_id = futures[future]
                try:
                    results[task_id] = future.result()
                except KeyError:
                    results[task_id] = {"task_id": task_id, "status": "not_found", "error": "Task not found"}
                except ValueError as exc:
                    results[task_id] = {"task_id": task_id, "status": "not_recoverable", "error": str(exc)}
                except Exception as exc:
                    results[task_id] = {"task_id": task_id, "status": "error",
                                        "error": f"Recovery failed: {type(exc).__name__}"}

        ordered = [results[task_id] for task_id in task_ids]
        recovered = sum(item.get("status") in ("review", "completed") for item in ordered)
        return {"requested": len(task_ids), "recovered": recovered,
                "failed": len(task_ids) - recovered, "results": ordered,
                "task_concurrency_limit": self._resource_snapshot()["max_task_concurrency"]}

    def _offline_work(self, agent_id: str, goal: str, task: dict[str, Any]) -> str:
        agent = get_agent(agent_id)
        if agent_id == "supervisor":
            done = [item["agent_id"] for item in task.get("subtasks", []) if item.get("status") == "completed"]
            return "Coordination check: completed agent reports from " + ", ".join(done) + ". Visual quality is not verified because no Blender telemetry or local vision model is connected."
        if agent_id == "quality":
            return "Acceptance checklist prepared: reference fidelity, anatomy, topology, materials, UVs, rigging/deformation, multi-angle consistency and export validation. No item is marked visually passed without evidence."
        if agent_id == "vision":
            return "Reference-analysis task registered. Offline mode cannot infer image contents yet; provide reference images to the future local vision pipeline. Record front, side, back and detail views when available."
        if agent_id == "design":
            return f"Design brief prepared for: {goal}. Define silhouette, proportions, face, hair, clothing, palette and reference-specific details before geometry approval."
        if agent_id == "geometry":
            return "Geometry work plan prepared: establish proportion blockout, connected primary forms, clean topology, hands/face detail, clothing thickness and multi-angle checks. No mesh was generated by this coordination step."
        if agent_id == "appearance":
            return "Appearance plan prepared: define material palette, UV strategy, skin/eye/hair shaders, clothing materials, texture resolution and seam checks. No textures were generated by this coordination step."
        if agent_id == "rigging":
            return "Rigging plan prepared: define skeleton hierarchy, deformation zones, weight-paint checks, facial controls and pose tests. No rig was generated by this coordination step."
        return f"{agent.name if agent else agent_id} received the task and recorded an offline work plan."

    def get_task(self, task_id: str) -> dict[str, Any] | None:
        return self.store.get_task(task_id)

    def list_tasks(self, limit: int = 50) -> list[dict[str, Any]]:
        return self.store.list_tasks(limit)

    def messages(self, task_id: str) -> list[dict[str, Any]]:
        return self.store.list_messages(task_id)

    def world_state(self, task_id: str | None = None, entity_id: str | None = None,
                    agent_id: str | None = None, kind: str | None = None,
                    limit: int = 200) -> dict[str, Any]:
        if isinstance(limit, bool) or not isinstance(limit, int) or not 1 <= limit <= 200:
            raise ValueError("World memory limit must be between 1 and 200")
        filters = {
            "task_id": task_id, "entity_id": entity_id,
            "agent_id": agent_id, "kind": kind,
        }
        for name, value in filters.items():
            if value is not None and (
                not isinstance(value, str) or not value.strip()
                or len(value) > (24 if name == "kind" else 128)
            ):
                raise ValueError(f"Invalid {name} filter")
        if kind is not None and kind not in {
            "observation", "decision", "constraint", "artifact", "issue", "progress"
        }:
            raise ValueError("Unsupported world fact kind filter")

        state = self.store.get_world_state()
        facts = [
            fact for fact in state.get("facts", [])
            if all(value is None or fact.get(name) == value
                   for name, value in filters.items())
        ]
        state["total_facts"] = len(facts)
        state["facts"] = facts[-limit:]
        return state

    def record_world_fact(self, agent_id: str, kind: str, content: str,
                          task_id: str | None = None, entity_id: str | None = None,
                          confidence: float = 1.0) -> dict[str, Any]:
        if not get_agent(agent_id):
            raise KeyError("Agent not found")
        allowed_kinds = {"observation", "decision", "constraint", "artifact", "issue", "progress"}
        if kind not in allowed_kinds:
            raise ValueError("Unsupported world fact kind")
        if not isinstance(content, str) or not 1 <= len(content.strip()) <= 1000:
            raise ValueError("World fact content must contain 1 to 1000 characters")
        if task_id is not None and (not isinstance(task_id, str) or not task_id.strip() or len(task_id) > 64):
            raise ValueError("Invalid task id")
        if entity_id is not None and (not isinstance(entity_id, str) or not entity_id.strip() or len(entity_id) > 128):
            raise ValueError("Invalid entity id")
        if isinstance(confidence, bool) or not isinstance(confidence, (int, float)) or not 0.0 <= confidence <= 1.0:
            raise ValueError("Confidence must be between 0 and 1")
        fact = {
            "fact_id": str(uuid.uuid4()), "agent_id": agent_id, "kind": kind,
            "content": content.strip(), "task_id": task_id, "entity_id": entity_id,
            "confidence": float(confidence), "created_at": int(time.time())
        }
        return self.store.add_world_fact(fact)

    def acquire_entity_lease(self, agent_id: str, entity_id: str,
                             task_id: str | None = None, ttl_seconds: int = 30) -> dict[str, Any]:
        if not get_agent(agent_id):
            raise KeyError("Agent not found")
        if not isinstance(entity_id, str) or not entity_id.strip() or len(entity_id) > 128:
            raise ValueError("Entity id must contain 1 to 128 characters")
        if task_id is not None and (not isinstance(task_id, str) or not task_id.strip() or len(task_id) > 64):
            raise ValueError("Invalid task id")
        if isinstance(ttl_seconds, bool) or not isinstance(ttl_seconds, int) or not 5 <= ttl_seconds <= 300:
            raise ValueError("Lease duration must be between 5 and 300 seconds")
        return self.store.acquire_entity_lease(entity_id.strip(), agent_id, task_id,
                                               ttl_seconds, int(time.time()))

    def release_entity_lease(self, agent_id: str, entity_id: str, lease_id: str) -> dict[str, Any]:
        if not get_agent(agent_id):
            raise KeyError("Agent not found")
        if not isinstance(entity_id, str) or not entity_id.strip() or len(entity_id) > 128:
            raise ValueError("Invalid entity id")
        if not isinstance(lease_id, str) or not lease_id.strip() or len(lease_id) > 64:
            raise ValueError("Invalid lease id")
        released = self.store.release_entity_lease(entity_id.strip(), agent_id, lease_id, int(time.time()))
        return {"released": released, "entity_id": entity_id.strip()}

    def entity_leases(self) -> list[dict[str, Any]]:
        return self.store.list_entity_leases(int(time.time()))


    @staticmethod
    def _validate_region_bounds(bounds: dict[str, Any]) -> dict[str, list[float]]:
        if not isinstance(bounds, dict) or set(bounds) != {"min", "max"}:
            raise ValueError("Region bounds must contain min and max 3D coordinates")
        normalized: dict[str, list[float]] = {}
        for key in ("min", "max"):
            values = bounds[key]
            if not isinstance(values, (list, tuple)) or len(values) != 3:
                raise ValueError("Region bounds must use three coordinates per corner")
            if any(isinstance(v, bool) or not isinstance(v, (int, float))
                   or not float("-inf") < float(v) < float("inf") for v in values):
                raise ValueError("Region coordinates must be finite numbers")
            normalized[key] = [float(v) for v in values]
        if any(normalized["min"][i] >= normalized["max"][i] for i in range(3)):
            raise ValueError("Each region minimum must be less than its maximum")
        if any(abs(v) > 1_000_000_000 for corner in normalized.values() for v in corner):
            raise ValueError("Region coordinates exceed the supported world range")
        return normalized

    def acquire_region_lease(self, agent_id: str, region_id: str,
                             bounds: dict[str, Any], task_id: str | None = None,
                             ttl_seconds: int = 30) -> dict[str, Any]:
        if not get_agent(agent_id):
            raise KeyError("Agent not found")
        if not isinstance(region_id, str) or not region_id.strip() or len(region_id) > 128:
            raise ValueError("Region id must contain 1 to 128 characters")
        if task_id is not None and (not isinstance(task_id, str) or not task_id.strip() or len(task_id) > 64):
            raise ValueError("Invalid task id")
        if isinstance(ttl_seconds, bool) or not isinstance(ttl_seconds, int) or not 5 <= ttl_seconds <= 300:
            raise ValueError("Lease duration must be between 5 and 300 seconds")
        normalized = self._validate_region_bounds(bounds)
        return self.store.acquire_region_lease(region_id.strip(), normalized, agent_id,
                                               task_id, ttl_seconds, int(time.time()))


    def acquire_region_batch(self, claims: list[dict[str, Any]]) -> dict[str, Any]:
        if not isinstance(claims, list) or not 1 <= len(claims) <= 64:
            raise ValueError("A region batch must contain between 1 and 64 claims")
        normalized_claims = []
        seen_ids = set()
        for claim in claims:
            if not isinstance(claim, dict):
                raise ValueError("Each region claim must be an object")
            agent_id = claim.get("agent_id")
            if not isinstance(agent_id, str) or not get_agent(agent_id):
                raise KeyError("Swarm agent not found")
            region_id = claim.get("region_id")
            if not isinstance(region_id, str) or not region_id.strip() or len(region_id) > 128:
                raise ValueError("Invalid region id")
            region_id = region_id.strip()
            if region_id in seen_ids:
                raise ValueError("Duplicate region ids are not allowed in a batch")
            seen_ids.add(region_id)
            task_id = claim.get("task_id")
            if task_id is not None and (not isinstance(task_id, str) or not task_id.strip() or len(task_id) > 64):
                raise ValueError("Invalid task id")
            task_id = task_id.strip() if task_id is not None else None
            ttl_seconds = claim.get("ttl_seconds", 30)
            if isinstance(ttl_seconds, bool) or not isinstance(ttl_seconds, int) or not 5 <= ttl_seconds <= 300:
                raise ValueError("Lease duration must be between 5 and 300 seconds")
            normalized_claims.append({
                "agent_id": agent_id, "region_id": region_id.strip(),
                "bounds": self._validate_region_bounds(claim.get("bounds")),
                "task_id": task_id, "ttl_seconds": ttl_seconds,
            })
        return self.store.acquire_region_batch(normalized_claims, int(time.time()))

    def release_region_lease(self, agent_id: str, region_id: str,
                             lease_id: str) -> dict[str, Any]:
        if not get_agent(agent_id):
            raise KeyError("Agent not found")
        if not isinstance(region_id, str) or not region_id.strip() or len(region_id) > 128:
            raise ValueError("Invalid region id")
        if not isinstance(lease_id, str) or not lease_id.strip() or len(lease_id) > 64:
            raise ValueError("Invalid lease id")
        released = self.store.release_region_lease(region_id.strip(), agent_id,
                                                   lease_id, int(time.time()))
        return {"released": released, "region_id": region_id.strip()}

    def region_leases(self) -> list[dict[str, Any]]:
        return self.store.list_region_leases(int(time.time()))


    def schedule_regions(self, region_id: str, bounds: dict[str, Any],
                         divisions: list[int], task_id: str | None = None,
                         ttl_seconds: int = 60) -> dict[str, Any]:
        """Partition and atomically assign regions to available capable geometry agents."""
        if task_id is not None and self.get_task(task_id) is None:
            raise ValueError("Scheduled region task was not found")
        if isinstance(ttl_seconds, bool) or not isinstance(ttl_seconds, int) or not 5 <= ttl_seconds <= 300:
            raise ValueError("Lease duration must be between 5 and 300 seconds")
        partition = self.partition_region(region_id, bounds, divisions)
        if partition["region_count"] > 64:
            raise ValueError("A scheduling batch may contain at most 64 regions")
        limits = self._resource_snapshot()
        available = [row for row in self.agents()
                     if "region_construction" in row.get("capabilities", [])
                     and row.get("status") not in {"paused", "retired"}
                     and int(row.get("active_runs", 0)) < limits["max_agent_concurrency"]]
        if not available:
            return {"acquired": False, "reason": "no_available_region_construction_agent",
                    "regions": partition["regions"], "assignments": []}
        loads = {str(row["agent_id"]): int(row.get("active_runs", 0)) for row in available}
        claims = []
        assignments = []
        for cell in partition["regions"]:
            agent_id = min(loads, key=lambda candidate: (loads[candidate], candidate))
            loads[agent_id] += 1
            claims.append({"agent_id": agent_id, "region_id": cell["region_id"],
                           "bounds": cell["bounds"], "task_id": task_id,
                           "ttl_seconds": ttl_seconds})
            assignments.append({"region_id": cell["region_id"], "agent_id": agent_id,
                                "bounds": cell["bounds"]})
        acquired = self.acquire_region_batch(claims)
        return {**acquired, "scheduler": "capability_load_balanced",
                "region_count": partition["region_count"], "assignments": assignments,
                "resource_limits": limits}



    def partition_region(self, region_id: str, bounds: dict[str, Any],
                         divisions: list[int]) -> dict[str, Any]:
        """Deterministically split a world AABB into non-overlapping half-open cells."""
        if not isinstance(region_id, str) or not region_id.strip() or len(region_id) > 96:
            raise ValueError("Region id must contain 1 to 96 characters")
        normalized = self._validate_region_bounds(bounds)
        if not isinstance(divisions, list) or len(divisions) != 3 or any(
            isinstance(v, bool) or not isinstance(v, int) or not 1 <= v <= 16
            for v in divisions
        ):
            raise ValueError("Divisions must contain three integers between 1 and 16")
        total = divisions[0] * divisions[1] * divisions[2]
        if total > 512:
            raise ValueError("A partition may contain at most 512 regions")
        steps = [
            (normalized["max"][axis] - normalized["min"][axis]) / divisions[axis]
            for axis in range(3)
        ]
        cells = []
        for ix in range(divisions[0]):
            for iy in range(divisions[1]):
                for iz in range(divisions[2]):
                    indices = [ix, iy, iz]
                    cell_min = [
                        normalized["min"][axis] + indices[axis] * steps[axis]
                        for axis in range(3)
                    ]
                    cell_max = [
                        normalized["max"][axis] if indices[axis] == divisions[axis] - 1
                        else normalized["min"][axis] + (indices[axis] + 1) * steps[axis]
                        for axis in range(3)
                    ]
                    cells.append({
                        "region_id": f"{region_id.strip()}/{ix}/{iy}/{iz}",
                        "grid_index": indices,
                        "bounds": {"min": cell_min, "max": cell_max},
                    })
        return {"region_id": region_id.strip(), "divisions": divisions,
                "region_count": total, "regions": cells}


    def update_region_progress(self, agent_id: str, region_id: str, lease_id: str,
                               status: str, progress: int,
                               note: str | None = None) -> dict[str, Any]:
        if not get_agent(agent_id):
            raise KeyError("Swarm agent not found")
        if not isinstance(region_id, str) or not region_id.strip() or len(region_id) > 128:
            raise ValueError("Invalid region id")
        if not isinstance(lease_id, str) or not lease_id.strip() or len(lease_id) > 64:
            raise ValueError("Invalid lease id")
        if status not in {"claimed", "building", "blocked", "ready", "complete"}:
            raise ValueError("Unsupported region work status")
        if isinstance(progress, bool) or not isinstance(progress, int) or not 0 <= progress <= 100:
            raise ValueError("Progress must be an integer between 0 and 100")
        if note is not None and (not isinstance(note, str) or len(note) > 500):
            raise ValueError("Progress note must be 500 characters or fewer")
        return self.store.update_region_progress(
            region_id.strip(), agent_id, lease_id, status, progress, note, int(time.time())
        )

    def list_region_work(self, status: str | None = None,
                         agent_id: str | None = None) -> list[dict[str, Any]]:
        if agent_id is not None and not get_agent(agent_id):
            raise KeyError("Swarm agent not found")
        if status is not None and status not in {
            "claimed", "building", "blocked", "ready", "complete"
        }:
            raise ValueError("Unsupported region work status")
        return self.store.list_region_work(status, agent_id)

    def publish_boundary(self, agent_id: str, recipient_agent_id: str,
                         region_id: str, lease_id: str, boundary_id: str,
                         axis: str, side: str, coordinate: float,
                         span: list[list[float]], data: dict[str, Any],
                         task_id: str | None = None) -> dict[str, Any]:
        if not get_agent(agent_id) or not get_agent(recipient_agent_id):
            raise KeyError("Swarm agent not found")
        if agent_id == recipient_agent_id:
            raise ValueError("Boundary recipient must be a different agent")
        for name, value, limit in (("region id", region_id, 128),
                                   ("lease id", lease_id, 64),
                                   ("boundary id", boundary_id, 128)):
            if not isinstance(value, str) or not value.strip() or len(value) > limit:
                raise ValueError(f"Invalid {name}")
        if task_id is not None and (not isinstance(task_id, str) or not task_id.strip() or len(task_id) > 64):
            raise ValueError("Invalid task id")
        if axis not in {"x", "y", "z"} or side not in {"min", "max"}:
            raise ValueError("Boundary axis or side is invalid")
        if isinstance(coordinate, bool) or not isinstance(coordinate, (int, float)) or not float("-inf") < float(coordinate) < float("inf"):
            raise ValueError("Boundary coordinate must be finite")
        if not isinstance(span, list) or len(span) != 2 or any(
            not isinstance(pair, list) or len(pair) != 2
            or any(isinstance(v, bool) or not isinstance(v, (int, float))
                   or not float("-inf") < float(v) < float("inf") for v in pair)
            or pair[0] >= pair[1] for pair in span
        ):
            raise ValueError("Boundary span must contain two increasing finite coordinate pairs")
        if not isinstance(data, dict) or len(data) > 16 or len(json.dumps(data, allow_nan=False)) > 8192:
            raise ValueError("Boundary data must be a small JSON object (maximum 8 KB)")
        boundary = {
            "boundary_id": boundary_id.strip(), "agent_id": agent_id,
            "recipient_agent_id": recipient_agent_id, "region_id": region_id.strip(),
            "lease_id": lease_id, "task_id": task_id, "axis": axis, "side": side,
            "coordinate": float(coordinate), "span": [[float(v) for v in pair] for pair in span],
            "data": data,
        }
        return self.store.publish_boundary(boundary, int(time.time()))

    def acknowledge_boundary(self, boundary_id: str, agent_id: str,
                             decision: str, note: str | None = None) -> dict[str, Any]:
        if not get_agent(agent_id):
            raise KeyError("Swarm agent not found")
        if not isinstance(boundary_id, str) or not boundary_id.strip() or len(boundary_id) > 128:
            raise ValueError("Invalid boundary id")
        if decision not in {"accepted", "rejected"}:
            raise ValueError("Decision must be accepted or rejected")
        if note is not None and (not isinstance(note, str) or len(note) > 500):
            raise ValueError("Acknowledgement note must be 500 characters or fewer")
        return self.store.acknowledge_boundary(boundary_id.strip(), agent_id,
                                               decision, note, int(time.time()))

    def list_boundaries(self, agent_id: str | None = None,
                        status: str | None = None) -> list[dict[str, Any]]:
        if agent_id is not None and not get_agent(agent_id):
            raise KeyError("Swarm agent not found")
        if status is not None and status not in {"pending", "accepted", "rejected"}:
            raise ValueError("Unsupported boundary status")
        return self.store.list_boundaries(agent_id, status)

    def memory(self, agent_id: str) -> dict[str, Any]:
        if not get_agent(agent_id):
            raise KeyError("Agent not found")
        return self.store.get_memory(agent_id)
