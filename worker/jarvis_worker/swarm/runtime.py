from __future__ import annotations

import threading
import time
import uuid
from concurrent.futures import FIRST_COMPLETED, ThreadPoolExecutor, wait
from pathlib import Path
from typing import Any

from ..intelligence.planner import Planner
from ..memory import MemoryStore
from ..security import ApprovalRequired, AuditLog, PermissionDenied
from ..skills.registry import SkillExecutionError, SkillRegistry
from .registry import AGENTS, AgentRegistry, get_agent


class SwarmRuntime:
    """Multi-agent coordination runtime.

    With a loaded local GGUF model it plans tasks with the model (``model_directed_swarm``) and
    evaluates results; without one it falls back to clearly-labelled deterministic coordination
    (``offline_coordination``) and never claims neural reasoning.
    """

    MAX_ATTEMPTS = 3
    MAX_WORKERS = 4
    MAX_CORRECTIVE_ROUNDS = 1

    def __init__(
        self,
        workspace: Path,
        *,
        inference: Any = None,
        memory: MemoryStore | None = None,
        agents: AgentRegistry | None = None,
        skills: SkillRegistry | None = None,
        audit: AuditLog | None = None,
    ):
        self.workspace = Path(workspace).resolve()
        self.store = self._store()
        self.inference = inference
        self.memory_store = memory or MemoryStore(self.workspace)
        self.audit = audit or AuditLog(self.workspace)
        self.agents_registry = agents or AgentRegistry(self.workspace)
        self.skills = skills
        self.planner = Planner(inference, self.agents_registry, skills) if inference is not None and skills is not None else None
        self._locks_guard = threading.Lock()
        self._task_locks: dict[str, threading.RLock] = {}

    def _store(self):
        from .store import SwarmStore
        return SwarmStore(self.workspace)

    # ------------------------------------------------------------------ introspection
    def mode(self) -> str:
        return "model_directed_swarm" if (self.planner and self.planner.available()) else "offline_coordination"

    def agents(self) -> list[dict[str, object]]:
        return self.agents_registry.agents()

    def _task_lock(self, task_id: str) -> threading.RLock:
        with self._locks_guard:
            lock = self._task_locks.get(task_id)
            if lock is None:
                lock = threading.RLock()
                self._task_locks[task_id] = lock
            return lock

    # ------------------------------------------------------------------ task creation
    def _offline_subtasks(self, goal: str) -> list[dict[str, Any]]:
        lower = goal.lower()
        assigned = ["design", "geometry", "appearance", "supervisor", "quality"]
        if any(word in lower for word in ("reference", "image", "photo", "picture")):
            assigned.insert(0, "vision")
        if any(word in lower for word in ("rig", "skeleton", "animation", "deform")):
            assigned.insert(-2, "rigging")
        subtasks: list[dict[str, Any]] = []
        previous: str | None = None
        for agent_id in assigned:
            agent = get_agent(agent_id)
            subtask_id = str(uuid.uuid4())
            subtasks.append({
                "subtask_id": subtask_id, "agent_id": agent_id,
                "agent_name": agent.name if agent else agent_id,
                "objective": agent.objective if agent else "Complete assigned work",
                "depends_on": [previous] if previous else [], "skills": [], "skill_calls": [],
                "status": "pending", "result": None, "attempts": 0, "attempts_log": [],
            })
            previous = subtask_id
        return subtasks

    def _sync_memory(self, scope: str, scope_id: str, content: str, *, kind: str, tags: list[str] | None = None,
                     importance: float = 0.5, task_id: str | None = None) -> None:
        try:
            self.memory_store.remember(scope, scope_id, content, kind=kind, tags=tags or [], importance=importance,
                                 source_task_id=task_id)
        except Exception:
            pass

    def create_task(self, goal: str, *, use_model: bool = True) -> dict[str, Any]:
        goal = goal.strip()
        if not 3 <= len(goal) <= 4000:
            raise ValueError("Task must contain 3 to 4000 characters")
        task_id = str(uuid.uuid4())
        now = int(time.time())
        task: dict[str, Any] = {
            "task_id": task_id, "goal": goal, "status": "queued",
            "execution_mode": "offline_coordination", "reasoning_available": False,
            "plan_source": "deterministic_offline_template", "created_at": now, "updated_at": now,
            "subtasks": [], "review": None, "max_attempts": self.MAX_ATTEMPTS,
            "max_workers": self.MAX_WORKERS, "checkpoint_seq": 0, "recovery_count": 0,
            "corrective_rounds": 0, "run_count": 0,
        }
        planned = False
        if use_model and self.planner is not None and self.planner.available():
            memory_context = ""
            try:
                context = self.memory_store.build_context(goal, project_id="default", task_id=task_id,
                                                    agent_id="orchestrator", limit=5)
                memory_context = context.get("compressed_summary", "")
            except Exception:
                memory_context = ""
            try:
                proposed = self.planner.propose(goal, memory_context=memory_context)
                plan = proposed["plan"]
                task["execution_mode"] = "model_directed_swarm"
                task["reasoning_available"] = True
                task["reasoning_provider"] = "local_gguf"
                task["plan_source"] = "local_gguf_planner"
                task["model_id"] = proposed.get("model_id")
                task["planner_meta"] = {
                    "attempts": proposed["attempts"], "repaired": proposed["repaired"],
                    "generation": proposed.get("generation"), "errors": proposed.get("errors", []),
                }
                task["subtasks"] = [{
                    "subtask_id": item["subtask_id"], "agent_id": item["agent_id"],
                    "agent_name": (self.agents_registry.get(item["agent_id"]).name
                                   if self.agents_registry.get(item["agent_id"]) else item["agent_id"]),
                    "objective": item["objective"], "depends_on": list(item.get("depends_on", [])),
                    "skills": [c["skill_id"] for c in item.get("skill_calls", [])],
                    "skill_calls": list(item.get("skill_calls", [])),
                    "status": "pending", "result": None, "attempts": 0, "attempts_log": [],
                } for item in plan["subtasks"]]
                task["plan"] = {"order": plan["order"], "subtask_count": len(plan["subtasks"])}
                planned = True
                self._sync_memory(
                    "project", "default", f"Planned task: {goal[:700]} -> "
                    + ", ".join(f"{s['subtask_id']}:{s['agent_id']}" for s in task["subtasks"]),
                    kind="plan", tags=["plan", "swarm"], task_id=task_id,
                )
            except Exception as exc:
                task["planner_error"] = str(exc)[:600]
                task["plan_failure"] = "local_planner_failed"
        if not planned:
            task["subtasks"] = self._offline_subtasks(goal)
            if task.get("planner_error"):
                task["offline_reason"] = "Local planner failed; deterministic offline template used."
        self.store.save_task(task)
        self._checkpoint(task, "created", {"execution_mode": task["execution_mode"],
                                           "subtasks": len(task["subtasks"])})
        self.store.add_message(task_id, "orchestrator", "team",
                               f"New task received ({task['execution_mode']}): {goal}")
        return task

    # ------------------------------------------------------------------ checkpoints
    def _checkpoint(self, task: dict[str, Any], event: str, detail: dict[str, Any] | None = None) -> int:
        seq = int(task.get("checkpoint_seq") or 0) + 1
        task["checkpoint_seq"] = seq
        task["updated_at"] = int(time.time())
        self.store.save_task(task)
        self.store.append_checkpoint(task["task_id"], event, {"seq": seq, **(detail or {})})
        return seq

    def checkpoints(self, task_id: str, limit: int = 200) -> list[dict[str, Any]]:
        return self.store.list_checkpoints(task_id, limit)

    # ------------------------------------------------------------------ execution
    def _record_success(self, task: dict[str, Any], subtask: dict[str, Any], outcome: dict[str, Any]) -> None:
        task_id = task["task_id"]
        agent_id = subtask["agent_id"]
        result_text = str(outcome["result"])
        entry = {"task_id": task_id, "subtask_id": subtask["subtask_id"], "at": int(time.time()),
                 "goal": task["goal"][:500], "objective": subtask["objective"][:300],
                 "result_summary": result_text[:700], "mode": task["execution_mode"]}
        self.store.save_memory(agent_id, entry)
        self._sync_memory(
            "agent", agent_id,
            f"Task goal: {task['goal'][:400]}\nSubtask: {subtask['objective'][:300]}\nResult: {result_text[:900]}",
            kind="result", tags=[task["execution_mode"], agent_id], task_id=task_id, importance=0.6,
        )
        if subtask.get("skill_results"):
            self._sync_memory(
                "task", task_id,
                f"[{subtask['subtask_id']}] {agent_id}: {result_text[:700]}",
                kind="result", tags=["skill"], task_id=task_id,
            )
        self.store.add_message(task_id, agent_id, "orchestrator", result_text[:2000])

    def _offline_work(self, agent_id: str, goal: str, task: dict[str, Any]) -> str:
        agent = self.agents_registry.get(agent_id) or get_agent(agent_id)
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

    def _execute_subtask(
        self, task_id: str, subtask: dict[str, Any], task_snapshot: dict[str, Any], attempt: int,
    ) -> dict[str, Any]:
        agent_id = subtask["agent_id"]
        agent = self.agents_registry.get(agent_id)
        if agent is None:
            return {"ok": False, "error": "Unknown agent", "error_type": "UnknownAgent", "retryable": False}
        calls = subtask.get("skill_calls") or []
        if calls:
            if self.skills is None:
                return {"ok": False, "error": "Skill registry unavailable", "error_type": "SkillUnavailable", "retryable": False}
            summaries: list[str] = []
            results: list[dict[str, Any]] = []
            for index, call in enumerate(calls):
                skill_id = call["skill_id"]
                execution_id = f"{task_id}:{subtask['subtask_id']}:{index}:{skill_id}:{attempt}"
                try:
                    outcome = self.skills.execute(
                        skill_id, call.get("arguments", {}), actor=agent_id, task_id=task_id,
                        subtask_id=subtask["subtask_id"], execution_id=execution_id,
                    )
                except ApprovalRequired as exc:
                    return {"ok": False, "error": str(exc), "error_type": "ApprovalRequired",
                            "retryable": False, "approval": exc.approval}
                except PermissionDenied as exc:
                    return {"ok": False, "error": str(exc), "error_type": "PermissionDenied", "retryable": False}
                except SkillExecutionError as exc:
                    return {"ok": False, "error": str(exc), "error_type": exc.error_type, "retryable": exc.retryable}
                except Exception as exc:
                    return {"ok": False, "error": f"{type(exc).__name__}: {exc}", "error_type": type(exc).__name__,
                            "retryable": False}
                results.append({"skill_id": skill_id, "summary": outcome.get("summary", ""),
                                "output": outcome.get("output", {}), "artifacts": outcome.get("artifacts", [])})
                summaries.append(outcome.get("summary") or f"{skill_id} completed")
            return {"ok": True, "result": "; ".join(summaries)[:1500], "skill_results": results}
        if task_snapshot.get("execution_mode") == "model_directed_swarm":
            if not (self.planner and self.planner.available()):
                return {"ok": False, "error": "Local model is no longer loaded", "error_type": "ModelUnavailable",
                        "retryable": False}
            dep_lines = []
            for sub in task_snapshot.get("subtasks", []):
                if sub.get("status") == "completed" and sub.get("result"):
                    if sub["subtask_id"] in (subtask.get("depends_on") or []):
                        dep_lines.append(f"[{sub['subtask_id']}] {sub['agent_id']}: {str(sub['result'])[:500]}")
            try:
                memory_line = self.memory_store.build_context(
                    task_snapshot["goal"] + " " + subtask["objective"], project_id="default",
                    task_id=task_id, agent_id=agent_id, limit=3, budget_chars=1200,
                ).get("compressed_summary", "")
            except Exception:
                memory_line = ""
            user = (
                f"Task goal: {task_snapshot['goal'][:700]}\n"
                f"Your role: {agent.name} ({agent.role}) - {agent.objective}\n"
                f"Assigned subtask: {subtask['objective'][:700]}\n"
            )
            if dep_lines:
                user += "Completed dependency reports:\n" + "\n".join(dep_lines)[:1200] + "\n"
            if memory_line:
                user += "Relevant memory:\n" + memory_line[:700] + "\n"
            user += "Return a concise, concrete work result (max 110 words). Do not output shell commands or code."
            try:
                generated = self.inference.generate(
                    messages=[
                        {"role": "system", "content": f"You are {agent.name}, the {agent.role} agent in the local JARVIS swarm. "
                                                      "Produce a practical, honest work result for your subtask. If you cannot verify "
                                                      "something, say so. Never claim to execute tools or Blender."},
                        {"role": "user", "content": user},
                    ],
                    max_tokens=220, temperature=0.2, top_p=0.9, seed=100 + attempt, timeout_seconds=240,
                )
                text = str(generated.get("text") or "").strip()
                if not text:
                    return {"ok": False, "error": "Model returned an empty result", "error_type": "EmptyGeneration",
                            "retryable": True}
                return {"ok": True, "result": text[:2000],
                        "generation": {k: generated.get(k) for k in ("generated_tokens", "tokens_per_second")}}
            except Exception as exc:
                return {"ok": False, "error": f"Local model generation failed: {exc}",
                        "error_type": type(exc).__name__, "retryable": True}
        result = self._offline_work(agent_id, task_snapshot["goal"], task_snapshot)
        return {"ok": True, "result": result}

    def _execute_graph(self, task: dict[str, Any], max_attempts: int, max_workers: int) -> None:
        task_id = task["task_id"]
        futures: dict[Any, dict[str, Any]] = {}
        guard = 0
        with ThreadPoolExecutor(max_workers=max_workers, thread_name_prefix="jarvis-subtask") as pool:
            while True:
                guard += 1
                if guard > 500:
                    for sub in task["subtasks"]:
                        if sub["status"] == "pending":
                            sub["status"] = "blocked"
                            sub["error"] = "Scheduler safety limit reached"
                    self._checkpoint(task, "scheduler_aborted", {})
                    break
                by_id = {s["subtask_id"]: s for s in task["subtasks"]}
                # Resolve dependencies that can never complete.
                changed = False
                for sub in task["subtasks"]:
                    if sub["status"] != "pending":
                        continue
                    dep_statuses = [by_id[d]["status"] if d in by_id else "missing" for d in (sub.get("depends_on") or [])]
                    if any(st in ("failed", "blocked", "awaiting_approval", "missing") for st in dep_statuses):
                        sub["status"] = "blocked"
                        sub["error"] = "Dependency did not complete"
                        sub["finished_at"] = int(time.time())
                        self._checkpoint(task, "subtask_blocked", {"subtask_id": sub["subtask_id"],
                                                                  "reason": "dependency"})
                        changed = True
                if changed:
                    self.store.save_task(task)

                if not futures:
                    ready = []
                    for sub in task["subtasks"]:
                        if sub["status"] != "pending":
                            continue
                        deps = sub.get("depends_on") or []
                        if all(by_id.get(d, {}).get("status") == "completed" for d in deps):
                            ready.append(sub)
                    if not ready:
                        leftover = [s for s in task["subtasks"] if s["status"] == "pending"]
                        for sub in leftover:
                            sub["status"] = "blocked"
                            sub["error"] = "Unresolved dependencies or dependency cycle"
                            sub["finished_at"] = int(time.time())
                            self._checkpoint(task, "subtask_blocked", {"subtask_id": sub["subtask_id"],
                                                                      "reason": "unresolved"})
                        if leftover:
                            self.store.save_task(task)
                            continue
                        break
                    for sub in ready:
                        if self.agents_registry.get(sub["agent_id"]) is None:
                            sub["status"] = "blocked"
                            sub["error"] = "Unknown agent"
                            sub["finished_at"] = int(time.time())
                            self._checkpoint(task, "subtask_blocked", {"subtask_id": sub["subtask_id"],
                                                                      "reason": "unknown_agent"})
                            continue
                        attempts = int(sub.get("attempts") or 0)
                        if attempts >= max_attempts:
                            sub["status"] = "failed"
                            sub["error"] = "Retry limit reached"
                            sub["finished_at"] = int(time.time())
                            self._checkpoint(task, "subtask_failed", {"subtask_id": sub["subtask_id"],
                                                                     "error": sub["error"]})
                            continue
                        attempts += 1
                        sub["attempts"] = attempts
                        sub["status"] = "running"
                        sub["started_at"] = int(time.time())
                        sub["error"] = None
                        self._checkpoint(task, "subtask_started", {
                            "subtask_id": sub["subtask_id"], "agent_id": sub["agent_id"], "attempt": attempts,
                            "depends_on": list(sub.get("depends_on") or []),
                        })
                        snapshot = {
                            "task_id": task_id, "goal": task["goal"],
                            "execution_mode": task.get("execution_mode", "offline_coordination"),
                            "subtasks": [dict(row) for row in task["subtasks"]],
                        }
                        futures[pool.submit(self._execute_subtask, task_id, dict(sub), snapshot, attempts)] = sub
                    if not futures:
                        continue
                if not futures:
                    break
                done, _ = wait(list(futures), return_when=FIRST_COMPLETED)
                for future in done:
                    sub = futures.pop(future)
                    try:
                        outcome = future.result()
                    except BaseException as exc:  # defensive: worker crashed
                        outcome = {"ok": False, "error": f"Worker crashed: {type(exc).__name__}: {exc}",
                                   "error_type": type(exc).__name__, "retryable": True}
                    sub["finished_at"] = int(time.time())
                    if outcome.get("ok"):
                        sub["status"] = "completed"
                        sub["result"] = str(outcome.get("result", ""))[:4000]
                        sub["skill_results"] = outcome.get("skill_results", [])
                        sub["error"] = None
                        if outcome.get("generation"):
                            sub["generation"] = outcome["generation"]
                        self._record_success(task, sub, outcome)
                        self._checkpoint(task, "subtask_completed", {
                            "subtask_id": sub["subtask_id"], "agent_id": sub["agent_id"], "attempt": sub["attempts"],
                        })
                    else:
                        error = str(outcome.get("error", "Subtask failed"))[:600]
                        error_type = str(outcome.get("error_type") or "SubtaskError")
                        sub["error"] = error
                        sub["error_type"] = error_type
                        log = list(sub.get("attempts_log") or [])
                        log.append({"attempt": sub["attempts"], "at": int(time.time()), "error": error,
                                    "error_type": error_type})
                        sub["attempts_log"] = log
                        if error_type == "ApprovalRequired":
                            sub["status"] = "awaiting_approval"
                            sub["approval"] = outcome.get("approval") or {}
                            self._checkpoint(task, "subtask_awaiting_approval", {
                                "subtask_id": sub["subtask_id"], "attempt": sub["attempts"], "error": error})
                        elif outcome.get("retryable") and int(sub["attempts"]) < max_attempts:
                            sub["status"] = "pending"
                            self._checkpoint(task, "subtask_retry", {
                                "subtask_id": sub["subtask_id"], "attempt": sub["attempts"], "error": error})
                            time.sleep(min(0.25, 0.05 * int(sub["attempts"])))
                        else:
                            sub["status"] = "failed"
                            self._checkpoint(task, "subtask_failed", {
                                "subtask_id": sub["subtask_id"], "attempt": sub["attempts"], "error": error})
                        self.store.add_message(task_id, "orchestrator", sub["agent_id"],
                                               f"Subtask {sub['status']}: {error}"[:2000])

    def _recover(self, task: dict[str, Any]) -> bool:
        """Roll back an interrupted run (status 'running' after a crash) to resumable state."""
        if task.get("status") != "running":
            return False
        recovered: list[str] = []
        for sub in task.get("subtasks", []):
            if sub.get("status") == "running":
                sub["status"] = "pending"
                sub["interrupted"] = True
                log = list(sub.get("attempts_log") or [])
                log.append({"attempt": sub.get("attempts", 0), "at": int(time.time()),
                            "error": "Interrupted by worker restart", "error_type": "Interrupted"})
                sub["attempts_log"] = log
                # Give the interrupted attempt back so recovery does not consume the retry budget.
                sub["attempts"] = max(0, int(sub.get("attempts") or 0) - 1)
                recovered.append(sub["subtask_id"])
        task["recovery_count"] = int(task.get("recovery_count") or 0) + 1
        self._checkpoint(task, "recovered", {"subtasks": recovered, "recovery_count": task["recovery_count"]})
        self.store.add_message(task["task_id"], "orchestrator", "team",
                               "Recovered interrupted task from checkpoint; resuming unfinished subtasks.")
        return True

    def run_task(self, task_id: str) -> dict[str, Any]:
        lock = self._task_lock(task_id)
        with lock:
            task = self.store.get_task(task_id)
            if not task:
                raise KeyError("Task not found")
            if task.get("status") == "completed":
                return task
            self._recover(task)
            task["status"] = "running"
            task["run_count"] = int(task.get("run_count") or 0) + 1
            self._checkpoint(task, "run_started", {"run_count": task["run_count"]})
            max_attempts = max(1, min(int(task.get("max_attempts") or self.MAX_ATTEMPTS), 6))
            max_workers = max(1, min(int(task.get("max_workers") or self.MAX_WORKERS), 8))

            while True:
                self._execute_graph(task, max_attempts, max_workers)
                completed = bool(task.get("subtasks")) and all(
                    item.get("status") == "completed" for item in task.get("subtasks", []))
                if not completed:
                    pending = [s["subtask_id"] for s in task["subtasks"] if s.get("status") != "completed"]
                    task["status"] = "blocked"
                    task["review"] = {
                        "agent_id": "supervisor", "status": "blocked",
                        "summary": "One or more subtasks did not complete.",
                        "incomplete_subtasks": pending[:20],
                    }
                    self._checkpoint(task, "blocked", {"incomplete": pending[:20]})
                    self._sync_final_memory(task)
                    return task

                if task.get("execution_mode") != "model_directed_swarm":
                    task["status"] = "review"
                    task["review"] = {
                        "agent_id": "supervisor",
                        "status": "needs_local_model_review",
                        "note": "Offline coordination completed. A local reasoning model and Blender scene telemetry are required for substantive visual inspection and corrective geometry work.",
                    }
                    self._checkpoint(task, "review_ready", {"status": "needs_local_model_review"})
                    self._sync_final_memory(task)
                    return task

                if not (self.planner and self.planner.available()):
                    task["status"] = "review"
                    task["review"] = {
                        "agent_id": "supervisor", "status": "needs_local_model_review",
                        "note": "Model-directed subtasks completed, but the local model was unloaded before evaluation.",
                    }
                    self._checkpoint(task, "review_ready", {"status": "needs_local_model_review"})
                    self._sync_final_memory(task)
                    return task

                try:
                    evaluation = self.planner.evaluate(task["goal"], task)
                except Exception as exc:
                    task["status"] = "review"
                    task["review"] = {
                        "agent_id": "supervisor", "status": "needs_local_model_review",
                        "note": "Local model evaluation was unavailable or invalid; manual review is required.",
                        "error": str(exc)[:500],
                    }
                    self._checkpoint(task, "review_ready", {"status": "needs_local_model_review"})
                    self._sync_final_memory(task)
                    return task

                if evaluation["verdict"] == "pass":
                    task["status"] = "completed"
                    task["review"] = {
                        "agent_id": "supervisor", "status": "passed",
                        "summary": evaluation["summary"], "issues": evaluation["issues"],
                        "model_id": self.planner.model_id(), "reviewed_by": "local_gguf_model",
                    }
                    self._checkpoint(task, "review_passed", {"summary": evaluation["summary"][:300]})
                    self._sync_final_memory(task)
                    return task

                rounds = int(task.get("corrective_rounds") or 0)
                if evaluation["corrective_subtasks"] and rounds < self.MAX_CORRECTIVE_ROUNDS:
                    task["corrective_rounds"] = rounds + 1
                    for index, item in enumerate(evaluation["corrective_subtasks"]):
                        agent = self.agents_registry.get(item["agent_id"])
                        task["subtasks"].append({
                            "subtask_id": f"corr{rounds + 1}_{index + 1}", "agent_id": item["agent_id"],
                            "agent_name": agent.name if agent else item["agent_id"],
                            "objective": item["objective"], "depends_on": [], "skills": [], "skill_calls": [],
                            "status": "pending", "result": None, "attempts": 0, "attempts_log": [],
                            "corrective": True, "source_review_issues": evaluation["issues"],
                        })
                    task["last_review"] = evaluation
                    task["status"] = "running"
                    self._checkpoint(task, "corrective_round_added", {
                        "round": rounds + 1, "subtasks": [s["subtask_id"] for s in task["subtasks"] if s.get("corrective") and s["status"] == "pending"],
                        "issues": evaluation["issues"][:5],
                    })
                    self.store.add_message(task_id, "supervisor", "team",
                                           f"Corrective round {rounds + 1} requested: {evaluation['summary']}"[:2000])
                    continue

                task["status"] = "review"
                task["review"] = {
                    "agent_id": "supervisor", "status": "needs_corrective_review",
                    "summary": evaluation["summary"], "issues": evaluation["issues"],
                    "model_id": self.planner.model_id(), "reviewed_by": "local_gguf_model",
                    "note": "Model requested corrective work but none was scheduled or the corrective round limit was reached.",
                }
                self._checkpoint(task, "review_ready", {"status": "needs_corrective_review"})
                self._sync_final_memory(task)
                return task

    def _sync_final_memory(self, task: dict[str, Any]) -> None:
        review = task.get("review") or {}
        summary = review.get("summary") or review.get("note") or task.get("status")
        self._sync_memory(
            "task", task["task_id"],
            f"Task '{task['goal'][:500]}' finished as {task['status']} ({task.get('execution_mode')}). Review: {str(summary)[:700]}",
            kind="summary", tags=["summary", task["status"]], task_id=task["task_id"], importance=0.7,
        )
        self._sync_memory(
            "project", "default",
            f"Task: {task['goal'][:500]} -> {task['status']}. Review: {str(summary)[:500]}",
            kind="task_summary", tags=["swarm", task["status"]], task_id=task["task_id"], importance=0.6,
        )

    # ------------------------------------------------------------------ queries
    def get_task(self, task_id: str) -> dict[str, Any] | None:
        return self.store.get_task(task_id)

    def list_tasks(self, limit: int = 50) -> list[dict[str, Any]]:
        return self.store.list_tasks(limit)

    def messages(self, task_id: str) -> list[dict[str, Any]]:
        return self.store.list_messages(task_id)

    def memory(self, agent_id: str) -> dict[str, Any]:
        if not self.agents_registry.get(agent_id):
            raise KeyError("Agent not found")
        return self.store.get_memory(agent_id)
