"""Model-backed structured planning and evaluation for the JARVIS swarm.

The model is asked for a strict JSON plan which is validated locally (agents, skills, unique
ids, dependency DAG without cycles). One bounded repair attempt is made; no invalid plan is
ever executed. When no local model is loaded, callers must use the clearly-labelled
deterministic coordination fallback instead of pretending the plan came from a model.
"""
from __future__ import annotations

import json
import re
from typing import Any

from ..skills.registry import SkillRegistry
from ..skills.schema import validate_schema
from ..swarm.registry import AgentRegistry

_ID_RE = re.compile(r"^[a-z][a-z0-9_-]{1,39}$")
MAX_SUBTASKS = 12


class PlannerError(RuntimeError):
    def __init__(self, message: str, *, errors: list[str] | None = None, attempts: int = 0, raw: str = ""):
        super().__init__(message)
        self.errors = errors or []
        self.attempts = attempts
        self.raw = raw[:2000]


class PlannerUnavailableError(PlannerError):
    pass


class PlanValidationError(PlannerError):
    pass


class EvaluatorUnavailableError(PlannerError):
    pass


def extract_json_object(text: str) -> dict[str, Any]:
    """Extract the first JSON object from model output (tolerates code fences/prose)."""
    if not isinstance(text, str) or not text.strip():
        raise ValueError("Model returned empty output")
    stripped = re.sub(r"^```(?:json)?\s*|\s*```$", "", text.strip(), flags=re.IGNORECASE)
    decoder = json.JSONDecoder()
    for candidate in (stripped, text):
        try:
            value = json.loads(candidate)
            if isinstance(value, dict):
                return value
        except (ValueError, TypeError):
            pass
        for match in re.finditer(r"\{", candidate):
            try:
                value, _end = decoder.raw_decode(candidate[match.start():])
            except ValueError:
                continue
            if isinstance(value, dict):
                return value
    raise ValueError("No JSON object found in model output")


def _iter_json_values(text: str):
    """Yield complete JSON values found in model text, left to right, ignoring prose."""
    stripped = re.sub(r"^```(?:json)?\s*|\s*```$", "", text.strip(), flags=re.IGNORECASE)
    decoder = json.JSONDecoder()
    index = 0
    while index < len(stripped):
        if stripped[index] not in "[{":
            index += 1
            continue
        try:
            value, end = decoder.raw_decode(stripped, index)
        except ValueError:
            index += 1
            continue
        yield value
        index = max(end, index + 1)


def _looks_like_subtask(value: Any) -> bool:
    return isinstance(value, dict) and (
        "subtask_id" in value or ("agent_id" in value and "objective" in value)
    )


def extract_plan_candidate(text: str) -> dict[str, Any]:
    """Parse a model plan candidate, tolerating missing outer wrapper or bare subtask objects.

    Small quantised models sometimes emit the subtask objects as separate top-level JSON values
    (``{subtask...},{subtask...}``) or a bare JSON array instead of ``{"subtasks":[...]}``. This only
    re-wraps model-provided JSON objects; all content still goes through strict ``validate_plan``.
    """
    if not isinstance(text, str) or not text.strip():
        raise ValueError("Model returned empty output")
    bare: list[dict[str, Any]] = []
    first: dict[str, Any] | None = None
    for value in _iter_json_values(text):
        if isinstance(value, dict):
            if first is None:
                first = value
            if isinstance(value.get("subtasks"), list) and value["subtasks"]:
                return value
            if _looks_like_subtask(value):
                bare.append(value)
        elif isinstance(value, list) and value and all(_looks_like_subtask(item) for item in value):
            return {"subtasks": value}
    if bare:
        return {"subtasks": bare}
    if first is not None:
        return first
    raise ValueError("No JSON object found in model output")


def _topological_order(nodes: dict[str, list[str]]) -> list[str] | None:
    """Kahn's algorithm; returns None when a cycle exists."""
    indegree = {key: 0 for key in nodes}
    children: dict[str, list[str]] = {key: [] for key in nodes}
    for key, deps in nodes.items():
        for dep in deps:
            indegree[key] += 1
            children[dep].append(key)
    ready = sorted(k for k, d in indegree.items() if d == 0)
    order: list[str] = []
    while ready:
        current = ready.pop(0)
        order.append(current)
        for child in sorted(children[current]):
            indegree[child] -= 1
            if indegree[child] == 0:
                ready.append(child)
        ready.sort()
    return order if len(order) == len(nodes) else None


def validate_plan(
    raw: Any, *, agents: AgentRegistry, skills: SkillRegistry, goal: str | None = None,
) -> dict[str, Any]:
    """Validate a candidate plan and return a normalised copy. Raises PlanValidationError."""
    errors: list[str] = []
    if not isinstance(raw, dict):
        raise PlanValidationError("Plan must be a JSON object", errors=["plan: expected object"])
    raw_subtasks = raw.get("subtasks")
    if not isinstance(raw_subtasks, list) or not raw_subtasks:
        raise PlanValidationError("Plan must include a non-empty subtasks list", errors=["subtasks: required non-empty array"])
    if len(raw_subtasks) > MAX_SUBTASKS:
        raise PlanValidationError(f"Plan has too many subtasks (max {MAX_SUBTASKS})", errors=[f"subtasks: max {MAX_SUBTASKS} items"])

    subtasks: list[dict[str, Any]] = []
    ids: list[str] = []
    seen: set[str] = set()
    for index, item in enumerate(raw_subtasks):
        prefix = f"subtasks[{index}]"
        if not isinstance(item, dict):
            errors.append(f"{prefix}: expected object")
            continue
        subtask_id = item.get("subtask_id")
        if not isinstance(subtask_id, str) or not _ID_RE.match(subtask_id):
            errors.append(f"{prefix}.subtask_id: must match {_ID_RE.pattern}")
            subtask_id = None
        elif subtask_id in seen:
            errors.append(f"{prefix}.subtask_id: duplicate id '{subtask_id}'")
        else:
            seen.add(subtask_id)
            ids.append(subtask_id)
        agent_id = item.get("agent_id")
        agent = agents.get(agent_id) if isinstance(agent_id, str) else None
        if agent is None:
            errors.append(f"{prefix}.agent_id: unknown agent {agent_id!r}")
        objective = item.get("objective")
        if not isinstance(objective, str) or not 3 <= len(objective.strip()) <= 1000:
            errors.append(f"{prefix}.objective: must be 3-1000 characters")
            objective = ""
        depends_on = item.get("depends_on", [])
        if not isinstance(depends_on, list) or any(not isinstance(d, str) for d in depends_on):
            errors.append(f"{prefix}.depends_on: must be an array of subtask ids")
            depends_on = []
        if len(set(depends_on)) != len(depends_on):
            errors.append(f"{prefix}.depends_on: duplicate dependency ids")
        raw_calls = item.get("skill_calls") if "skill_calls" in item else item.get("skills", [])
        if raw_calls is None:
            raw_calls = []
        if not isinstance(raw_calls, list):
            errors.append(f"{prefix}.skills: must be an array of skill calls")
            raw_calls = []
        if len(raw_calls) > 3:
            errors.append(f"{prefix}.skills: at most 3 skills per subtask")
            raw_calls = raw_calls[:3]
        clean_skills: list[str] = []
        skill_calls: list[dict[str, Any]] = []
        for entry in raw_calls:
            if isinstance(entry, str):
                skill_id, arguments = entry, {}
            elif isinstance(entry, dict):
                skill_id = entry.get("skill_id")
                arguments = entry.get("arguments", {})
            else:
                errors.append(f"{prefix}.skills: each entry must be a skill id or {{skill_id, arguments}}")
                continue
            if not isinstance(skill_id, str) or skill_id not in skills.skill_ids():
                errors.append(f"{prefix}.skills: unknown skill {skill_id!r}")
                continue
            if agent is not None and not skills.agent_can_execute(agent, skill_id):
                errors.append(f"{prefix}.skills: agent '{agent.agent_id}' is not allowed to use skill {skill_id!r}")
                continue
            if arguments is None:
                arguments = {}
            if not isinstance(arguments, dict):
                errors.append(f"{prefix}.skills: arguments for {skill_id} must be an object")
                continue
            spec = skills.get(skill_id)
            arg_errors = validate_schema(arguments, spec.input_schema)
            if arg_errors:
                errors.append(f"{prefix}.skills: invalid arguments for {skill_id}: " + "; ".join(arg_errors[:3]))
                continue
            if skill_id not in clean_skills:
                clean_skills.append(skill_id)
            skill_calls.append({"skill_id": skill_id, "arguments": arguments})
        subtasks.append({
            "subtask_id": subtask_id, "agent_id": agent_id,
            "objective": objective.strip() if isinstance(objective, str) else "",
            "depends_on": list(dict.fromkeys(depends_on)), "skills": clean_skills,
            "skill_calls": skill_calls,
        })

    # Dependency references must exist and the graph must be acyclic.
    known = {s["subtask_id"] for s in subtasks if s["subtask_id"]}
    graph: dict[str, list[str]] = {}
    for index, sub in enumerate(subtasks):
        sid = sub["subtask_id"] or f"__invalid_{index}"
        deps = []
        for dep in sub["depends_on"]:
            if dep == sub["subtask_id"]:
                errors.append(f"subtask '{sid}' cannot depend on itself")
            elif dep not in known:
                errors.append(f"subtask '{sid}' depends on unknown subtask '{dep}'")
            else:
                deps.append(dep)
        graph[sid] = deps
    order = _topological_order(graph)
    if order is None:
        errors.append("subtask dependencies contain a cycle")

    if errors:
        raise PlanValidationError("Invalid plan: " + "; ".join(errors[:8]), errors=errors[:20])

    order = order or []
    position = {sid: i for i, sid in enumerate(order)}
    for sub in subtasks:
        sub["depends_on"] = sorted(sub["depends_on"], key=lambda d: position.get(d, 0))
    subtasks.sort(key=lambda s: position[s["subtask_id"]])
    final_goal = str(raw.get("goal") or goal or "").strip()[:1000]
    return {"goal": final_goal, "subtasks": subtasks, "order": order}


class Planner:
    def __init__(self, inference: Any, agents: AgentRegistry, skills: SkillRegistry):
        self.inference = inference
        self.agents = agents
        self.skills = skills

    def available(self) -> bool:
        try:
            return bool(self.inference.is_available()) and bool(self.inference.status()["backend"]["available"])
        except Exception:
            return False

    def model_id(self) -> str | None:
        return self.inference.loaded_model_id() if self.available() else None

    # ------------------------------------------------------------------ prompts
    def _system_prompt(self) -> str:
        return (
            "You are JARVIS planner. Reply ONLY with JSON object {\"subtasks\":[...]}. Each subtask: "
            '{"subtask_id":"s1","agent_id":"<listed agent>","objective":"...","depends_on":[],"skills":[]}.\n'
            "Rules: 2 to 4 subtasks with unique lowercase ids s1..s4. The first subtask s1 MUST have "
            '"depends_on": []. Never depend on a later subtask. No cycles. agent_id must be a listed agent. '
            'Only add skills as {"skill_id":"<allowed skill>","arguments":{}} using skills listed for that agent; '
            'otherwise "skills": []. Do not invent shell commands or tools.'
        )

    def _agent_lines(self, *, compact: bool = False) -> str:
        lines = []
        for row in self.agents.agents():
            agent = self.agents.get(row["agent_id"])
            if agent is None:
                continue
            allowed = self.skills.skills_for_agent(agent)
            if compact:
                lines.append(f"- {agent.agent_id} ({agent.role}): allowed skills: {', '.join(allowed) or 'none'}")
            else:
                lines.append(
                    f"- {agent.agent_id}: {agent.objective} | capabilities={','.join(agent.capabilities)} "
                    f"| allowed_skills={','.join(allowed) or 'none'}"
                )
        return "\n".join(lines)

    def _planner_messages(self, goal: str, memory_context: str = "") -> list[dict[str, str]]:
        user = (
            'Example for "Build a cube and inspect it": {"subtasks":['
            '{"subtask_id":"s1","agent_id":"geometry","objective":"Place the cube","depends_on":[],"skills":[]},'
            '{"subtask_id":"s2","agent_id":"quality","objective":"Inspect the scene","depends_on":["s1"],'
            '"skills":[{"skill_id":"spatial.inspect_scene","arguments":{}}]}]}.\n'
            f"Goal: {goal[:1000]}\nAgents and allowed skills:\n{self._agent_lines(compact=True)}"
        )
        if memory_context.strip():
            user += "\nRelevant memory:\n" + memory_context.strip()[:600]
        user += "\nReturn only the JSON plan."
        return [{"role": "system", "content": self._system_prompt()}, {"role": "user", "content": user}]

    # ------------------------------------------------------------------ planning
    def propose(self, goal: str, *, memory_context: str = "", max_tokens: int = 360) -> dict[str, Any]:
        if not self.available():
            raise PlannerUnavailableError("No local GGUF model is loaded for planning")
        messages = self._planner_messages(goal, memory_context)
        errors: list[str] = []
        raw_text = ""
        for attempt in range(2):
            try:
                result = self.inference.generate(
                    messages=messages, max_tokens=max_tokens, temperature=0.15 if attempt == 0 else 0.0,
                    top_p=0.9, seed=7 if attempt == 0 else 11, timeout_seconds=240,
                )
                raw_text = result.get("text", "")
                candidate = extract_plan_candidate(raw_text)
                plan = validate_plan(candidate, agents=self.agents, skills=self.skills, goal=goal)
                plan["source"] = "local_gguf_planner"
                return {
                    "plan": plan, "attempts": attempt + 1, "repaired": attempt > 0,
                    "provider": "local_gguf", "model_id": self.model_id(),
                    "errors": errors, "generation": {k: result.get(k) for k in
                                                     ("prompt_tokens", "generated_tokens", "tokens_per_second", "elapsed_ms")},
                }
            except Exception as exc:
                detail = str(exc)
                if isinstance(exc, PlanValidationError):
                    detail = "; ".join(exc.errors[:6]) or detail
                errors.append(detail[:600])
                if attempt == 0:
                    repair = (
                        "Your previous reply was not a valid plan. Errors: " + "; ".join(errors)[:700] +
                        "\nPrevious reply:\n" + raw_text[:1200] +
                        "\nFix every error and reply with ONLY the corrected JSON object."
                    )
                    messages = messages + [{"role": "user", "content": repair}]
        raise PlannerError(
            "Local model did not produce a valid plan: " + "; ".join(errors)[:700],
            errors=errors, attempts=2, raw=raw_text,
        )

    # ------------------------------------------------------------------ evaluation
    def evaluate(self, goal: str, task: dict[str, Any]) -> dict[str, Any]:
        """Ask the local model to review subtask results and optionally propose corrective work."""
        if not self.available():
            raise EvaluatorUnavailableError("No local GGUF model is loaded for evaluation")
        lines = []
        for sub in task.get("subtasks", [])[:12]:
            result = sub.get("result")
            text = result if isinstance(result, str) else json.dumps(result, ensure_ascii=False, default=str)
            lines.append(f"- [{sub['subtask_id']}] {sub['agent_id']}: {sub['objective']}\n  result: {text[:350]}")
        system = (
            "You are the JARVIS quality supervisor. Review the subtask results against the goal. "
            "Reply with ONLY one JSON object:\n"
            '{"verdict":"pass","summary":"short review","issues":[],"corrective_subtasks":[]}\n'
            "Use verdict 'corrective' only when concrete gaps remain. corrective_subtasks may contain up to 2 "
            'objects {"agent_id":"...","objective":"...","skills":[]} using ONLY listed agents and their allowed skills. '
            "If results are only plans/notes and cannot be verified, say so in summary."
        )
        user = (
            f"Goal: {goal[:500]}\nAgents and allowed skills:\n{self._agent_lines(compact=True)}\n"
            f"Subtask results:\n" + "\n".join(lines)[:1800] + "\nReturn the JSON review now."
        )
        messages = [{"role": "system", "content": system}, {"role": "user", "content": user}]
        evaluation = self._generate_evaluation(messages)
        if evaluation is None:
            repair = messages + [{"role": "user", "content": "Invalid review JSON. Reply with ONLY the corrected JSON object."}]
            evaluation = self._generate_evaluation(repair)
        if evaluation is None:
            raise PlannerError("Local model did not produce a valid evaluation")
        return evaluation

    def _generate_evaluation(self, messages: list[dict[str, str]]) -> dict[str, Any] | None:
        try:
            result = self.inference.generate(messages=messages, max_tokens=260, temperature=0.0, top_p=0.9,
                                             seed=13, timeout_seconds=180)
            raw = extract_json_object(result.get("text", ""))
        except Exception:
            return None
        verdict = str(raw.get("verdict") or "").strip().lower()
        if verdict not in ("pass", "corrective"):
            return None
        summary = str(raw.get("summary") or "").strip()[:600]
        issues = raw.get("issues", [])
        if not isinstance(issues, list):
            issues = []
        issues = [str(x).strip()[:300] for x in issues[:8] if str(x).strip()]
        corrective: list[dict[str, Any]] = []
        raw_corr = raw.get("corrective_subtasks", [])
        if not isinstance(raw_corr, list):
            raw_corr = []
        if verdict == "corrective":
            for item in raw_corr[:2]:
                if not isinstance(item, dict):
                    continue
                agent_id = item.get("agent_id")
                agent = self.agents.get(agent_id) if isinstance(agent_id, str) else None
                objective = str(item.get("objective") or "").strip()
                if agent is None or not 3 <= len(objective) <= 500:
                    continue
                skills = []
                if isinstance(item.get("skills"), list):
                    for sid in item["skills"][:2]:
                        if isinstance(sid, str) and sid in self.skills.skill_ids() and self.skills.agent_can_execute(agent, sid):
                            skills.append(sid)
                corrective.append({"agent_id": agent.agent_id, "objective": objective, "skills": skills})
        return {"verdict": verdict, "summary": summary or "Reviewed by local model", "issues": issues,
                "corrective_subtasks": corrective}
