"""Bounded persistent coordinator for real shared-mesh construction bots."""
from __future__ import annotations

import copy
import json
import os
import resource
import time
import uuid
from concurrent.futures import ThreadPoolExecutor, as_completed
from pathlib import Path
from threading import RLock
from typing import Any

MAX_LOGICAL_BOTS = 100
MAX_QUEUED_TASKS = 500
MAX_ACTIVE_WORKERS = 4


class NanobotCoordinator:
    def __init__(self, workspace: Path, geometry_runtime):
        self.path = (Path(workspace) / "spatial" / "nanobot_swarm.json").resolve()
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self.geometry = geometry_runtime
        self._lock = RLock()
        self._active_workers = 0
        self._peak_active_workers = 0
        try:
            self.state = json.loads(self.path.read_text(encoding="utf-8"))
            if not isinstance(self.state, dict):
                raise ValueError("bad coordinator state")
        except (OSError, ValueError):
            self.state = {"bots": {}, "runs": []}
        if not isinstance(self.state.get("bots"), dict):
            self.state["bots"] = {}
        if not isinstance(self.state.get("runs"), list):
            self.state["runs"] = []
        # A process restart recovers unfinished work as queued work. A rerun
        # uses the stable face ID and will either commit safely or report why
        # that face is no longer available.
        for run in self.state["runs"]:
            for task in run.get("tasks", []):
                if task.get("status") in {"running", "reassigned_pending"}:
                    task["status"] = "queued"
                    task["recovery_count"] = int(task.get("recovery_count", 0)) + 1
                    run["status"] = "interrupted"
                    run["recovered_at_startup"] = time.time()
        self._save()

    def _save(self) -> None:
        tmp = self.path.with_name(f".{self.path.name}.{uuid.uuid4().hex}.tmp")
        try:
            with tmp.open("x", encoding="utf-8") as stream:
                json.dump(self.state, stream, indent=2, ensure_ascii=False)
                stream.flush()
                os.fsync(stream.fileno())
            tmp.replace(self.path)
        finally:
            tmp.unlink(missing_ok=True)

    def snapshot(self) -> dict[str, Any]:
        with self._lock:
            bots = list(self.state["bots"].values())
            queued = active = completed = failed = blocked = retries = conflicts = 0
            elapsed = []
            for run in self.state["runs"]:
                for task in run.get("tasks", []):
                    status = task.get("status")
                    queued += status == "queued"
                    active += status == "running"
                    completed += status == "completed"
                    failed += status == "failed"
                    blocked += status == "blocked"
                    retries += int(task.get("recovery_count", 0))
                    conflicts += "conflict" in str(task.get("error", "")).lower()
                    if isinstance(task.get("elapsed_seconds"), (int, float)):
                        elapsed.append(float(task["elapsed_seconds"]))
            latest = self.state["runs"][-1] if self.state["runs"] else None
            usage = resource.getrusage(resource.RUSAGE_SELF)
            total = queued + active + completed + failed + blocked
            return {"logical_bot_count": len(bots), "active_workers": self._active_workers,
                    "peak_active_workers": max([self._peak_active_workers] +
                        [int(run.get("peak_active_workers", 0)) for run in self.state["runs"]]),
                    "queued_tasks": queued, "completed_tasks": completed, "failed_tasks": failed,
                    "blocked_tasks": blocked,
                    "retry_count": retries, "max_active_workers": MAX_ACTIVE_WORKERS,
                    "max_logical_bots": MAX_LOGICAL_BOTS, "max_queued_tasks": MAX_QUEUED_TASKS,
                    "total_tasks": total, "conflict_count": conflicts,
                    "conflict_rate": conflicts / total if total else 0.0,
                    "average_task_seconds": sum(elapsed) / len(elapsed) if elapsed else 0.0,
                    "cpu_seconds": round(usage.ru_utime + usage.ru_stime, 6),
                    "max_rss_kib": int(usage.ru_maxrss), "latest_run": copy.deepcopy(latest),
                    "bots": copy.deepcopy(bots)}

    def construct(self, mesh_id: str, *, face_ids: list[str], bot_count: int,
                  bounds: dict[str, Any], task_id: str | None = None,
                  dependencies: dict[str, list[str]] | None = None) -> dict[str, Any]:
        if isinstance(bot_count, bool) or not isinstance(bot_count, int) or not 1 <= bot_count <= MAX_LOGICAL_BOTS:
            raise ValueError(f"bot_count must be 1 to {MAX_LOGICAL_BOTS}")
        if not isinstance(face_ids, list) or not face_ids or len(face_ids) > MAX_QUEUED_TASKS:
            raise ValueError(f"face_ids must contain 1 to {MAX_QUEUED_TASKS} targets")
        if any(not isinstance(face_id, str) or not face_id for face_id in face_ids):
            raise ValueError("Every target must be a stable face ID")
        if len(set(face_ids)) != len(face_ids):
            raise ValueError("A face may only be assigned once in a construction run")
        dependencies = dependencies or {}
        if not isinstance(dependencies, dict) or any(key not in face_ids for key in dependencies):
            raise ValueError("Dependencies must reference assigned face IDs")
        for key, deps in dependencies.items():
            if not isinstance(deps, list) or any(dep not in face_ids or dep == key for dep in deps):
                raise ValueError("Dependencies must reference different assigned face IDs")
        remaining = set(face_ids)
        completed_ids: set[str] = set()
        waves: list[list[str]] = []
        while remaining:
            ready = [face_id for face_id in face_ids if face_id in remaining and
                     set(dependencies.get(face_id, [])) <= completed_ids]
            if not ready:
                raise ValueError("Construction task dependencies contain a cycle")
            waves.append(ready)
            completed_ids.update(ready)
            remaining.difference_update(ready)
        mesh = self.geometry.get_mesh(mesh_id)
        geometry = mesh["geometry"]
        known_faces = set(geometry.get("face_ids", []))
        missing = [face_id for face_id in face_ids if face_id not in known_faces]
        if missing:
            raise ValueError("One or more target face IDs are missing from the current mesh")
        run_id = str(uuid.uuid4())
        now = time.time()
        bots = []
        tasks = []
        for index, face_id in enumerate(face_ids):
            bot_id = f"BOT-{index % bot_count + 1:03d}"
            self.state["bots"].setdefault(bot_id, {"bot_id": bot_id, "status": "idle", "registered_at": now})
            bots.append(bot_id)
            tasks.append({"task_id": str(uuid.uuid5(uuid.UUID(run_id), face_id)), "face_id": face_id,
                          "bot_id": bot_id, "region_id": f"face/{face_id}", "status": "queued",
                          "depends_on": list(dependencies.get(face_id, [])),
                          "attempts": 0, "created_at": now})
        run = {"run_id": run_id, "task_id": task_id or run_id, "mesh_id": mesh_id,
               "objective": f"Split {len(tasks)} assigned real mesh faces", "bot_count": bot_count,
               "dependencies": copy.deepcopy(dependencies),
               "status": "queued", "created_at": now, "tasks": tasks, "conflicts": []}
        with self._lock:
            pending = sum(1 for row in self.state["runs"] for item in row.get("tasks", [])
                          if item.get("status") in {"queued", "running"})
            if pending + len(tasks) > MAX_QUEUED_TASKS:
                raise ValueError("Swarm task queue is full; backpressure limit reached")
            owned_regions = {item.get("region_id") for row in self.state["runs"]
                             for item in row.get("tasks", [])
                             if item.get("status") in {"queued", "running"}}
            overlap = [item["region_id"] for item in tasks if item["region_id"] in owned_regions]
            if overlap:
                raise ValueError("Region conflict: one or more target faces are already leased")
            self.state["runs"].append(run)
            self.state["runs"] = self.state["runs"][-100:]
            self._save()

        # A logical bot is lightweight. The executor count is independently
        # capped, so 100 identities never create 100 CPU threads.
        def execute(task):
            with self._lock:
                task["status"] = "running"
                task["started_at"] = time.time()
                task["attempts"] += 1
                self.state["bots"][task["bot_id"]]["status"] = "active"
                self._save()
            started = time.monotonic()
            with self._lock:
                self._active_workers += 1
                self._peak_active_workers = max(self._peak_active_workers, self._active_workers)
            try:
                result = self.geometry.execute_split_face(
                    mesh_id, face_index=0, face_id=task["face_id"], expected_revision=None,
                    position=[0, 0, 0], rotation=[0, 0, 0], bounds=bounds, bot_id=task["bot_id"],
                )
                row = {"status": "completed", "operation_id": result["operation"]["operation_id"],
                       "revision": result["revision"], "elapsed_seconds": time.monotonic() - started}
            except Exception as exc:
                row = {"status": "failed", "error": str(exc)[:500],
                       "elapsed_seconds": time.monotonic() - started}
            with self._lock:
                self._active_workers = max(0, self._active_workers - 1)
                task.update(row)
                task["finished_at"] = time.time()
                self.state["bots"][task["bot_id"]]["status"] = "idle"
                run["status"] = "running"
                if all(item["status"] in {"completed", "failed", "blocked"} for item in tasks):
                    run["status"] = "completed" if all(item["status"] == "completed" for item in tasks) else "review"
                    run["finished_at"] = time.time()
                self._save()
            return task

        for wave in waves:
            wave_tasks = [task for task in tasks if task["face_id"] in wave]
            ready_tasks = []
            for task in wave_tasks:
                blocked_by = [dep for dep in task["depends_on"]
                              if next(row for row in tasks if row["face_id"] == dep)["status"] != "completed"]
                if blocked_by:
                    task.update({"status": "blocked", "error": "Dependency failed: " + ",".join(blocked_by),
                                 "finished_at": time.time()})
                else:
                    ready_tasks.append(task)
            bot_queues = {bot_id: [task for task in ready_tasks if task["bot_id"] == bot_id]
                          for bot_id in dict.fromkeys(task["bot_id"] for task in ready_tasks)}
            if not bot_queues:
                with self._lock:
                    self._save()
                continue
            with ThreadPoolExecutor(max_workers=min(MAX_ACTIVE_WORKERS, len(bot_queues)),
                                    thread_name_prefix="jarvis-bot") as pool:
                futures = [pool.submit(lambda queue=queue: [execute(task) for task in queue])
                           for queue in bot_queues.values()]
                for future in as_completed(futures):
                    future.result()
        run["peak_active_workers"] = self._peak_active_workers
        run["max_worker_limit"] = MAX_ACTIVE_WORKERS
        with self._lock:
            self._save()
        return copy.deepcopy(run)

    def recover(self, run_id: str, *, bounds: dict[str, Any]) -> dict[str, Any]:
        with self._lock:
            original = next((row for row in self.state["runs"] if row.get("run_id") == run_id), None)
            if original is None:
                raise KeyError("Swarm run not found")
            failed = [item for item in original.get("tasks", [])
                      if item.get("status") in {"failed", "blocked"} or
                      (item.get("status") == "queued" and int(item.get("recovery_count", 0)) > 0)]
            if not failed:
                raise ValueError("Run has no failed tasks to recover")
            if any(int(item.get("recovery_count", 0)) >= 3 for item in failed):
                raise ValueError("One or more failed tasks exhausted the retry limit")
            face_ids = [item["face_id"] for item in failed]
            dependencies = {item["face_id"]: [dep for dep in item.get("depends_on", []) if dep in face_ids]
                            for item in failed}
            mesh_id = original["mesh_id"]
            bot_count = original["bot_count"]
            parent_task_id = original.get("task_id")
            for item in failed:
                item["status"] = "reassigned_pending"
            self._save()
        try:
            replacement = self.construct(mesh_id, face_ids=face_ids, bot_count=bot_count,
                                         bounds=bounds, task_id=parent_task_id,
                                         dependencies=dependencies)
        except Exception:
            with self._lock:
                for item in failed:
                    item["status"] = "failed"
                self._save()
            raise
        with self._lock:
            for item in failed:
                item["status"] = "reassigned"
                item["recovery_count"] = int(item.get("recovery_count", 0)) + 1
                item["reassigned_run_id"] = replacement["run_id"]
            original["recovery_run_ids"] = list(original.get("recovery_run_ids", [])) + [replacement["run_id"]]
            self._save()
        return replacement
