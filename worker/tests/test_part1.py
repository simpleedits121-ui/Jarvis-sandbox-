"""Part 1 tests: model manager validation, planner safety, skills/permissions, memory,
swarm checkpoints/recovery/retries/idempotency, and HTTP API integration. No real model needed."""
from __future__ import annotations

import json
import os
import struct
import tempfile
import threading
import time
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest

if not os.environ.get("JARVIS_WORKSPACE"):
    _tmp_root = tempfile.mkdtemp(prefix="jarvis-part1-test-")
    os.environ["JARVIS_WORKSPACE"] = _tmp_root
    os.environ["JARVIS_CONFIG_HOME"] = os.path.join(_tmp_root, "private-config")
    os.environ["JARVIS_HOST"] = "127.0.0.1"

from fastapi.testclient import TestClient

import jarvis_worker.main as main_mod
from jarvis_worker.inference.gguf import (
    GgufFormatError, read_gguf_metadata, summarize_gguf, validate_gguf_file,
)
from jarvis_worker.inference.manager import (
    InferenceManager, ModelImportError, ModelNotFoundError, ModelValidationError,
)
from jarvis_worker.inference.resources import MemoryEstimator
from jarvis_worker.intelligence.planner import (
    PlannerError, PlannerUnavailableError, PlanValidationError, extract_json_object,
    extract_plan_candidate, validate_plan,
)
from jarvis_worker.intelligence.planner import Planner
from jarvis_worker.memory import MemoryStore
from jarvis_worker.security import (
    ApprovalRequired, AuditLog, PermissionDenied, PermissionPolicy, WorkspaceGuard,
)
from jarvis_worker.skills import (
    SkillExecutionError, SkillInputError, SkillRegistry, SkillSpec, register_builtin_skills,
)
from jarvis_worker.spatial.engine import SpatialEngine
from jarvis_worker.swarm.registry import AgentRegistry
from jarvis_worker.swarm.runtime import SwarmRuntime

client = TestClient(main_mod.app)


# ---------------------------------------------------------------------------- helpers
def _s(text: str) -> bytes:
    raw = text.encode("utf-8")
    return struct.pack("<Q", len(raw)) + raw


def make_gguf(path: Path, *, version: int = 3, valid: bool = True, pad: int = 1_200_000) -> Path:
    kvs: list[bytes] = []
    if valid:
        kvs.append(_s("general.architecture") + struct.pack("<I", 8) + _s("llama"))
        kvs.append(_s("general.name") + struct.pack("<I", 8) + _s("Tiny Test Model"))
        kvs.append(_s("general.file_type") + struct.pack("<I", 4) + struct.pack("<I", 15))
        kvs.append(_s("llama.context_length") + struct.pack("<I", 4) + struct.pack("<I", 256))
        kvs.append(_s("llama.block_count") + struct.pack("<I", 4) + struct.pack("<I", 2))
        kvs.append(_s("llama.embedding_length") + struct.pack("<I", 4) + struct.pack("<I", 64))
        kvs.append(_s("llama.attention.head_count") + struct.pack("<I", 4) + struct.pack("<I", 2))
        kvs.append(_s("llama.attention.head_count_kv") + struct.pack("<I", 4) + struct.pack("<I", 2))
        tokens = _s("a") + _s("b") + _s("c")
        kvs.append(_s("tokenizer.ggml.tokens") + struct.pack("<I", 9) + struct.pack("<I", 8)
                   + struct.pack("<Q", 3) + tokens)
    tensor_count = 1 if valid else 0
    header = b"GGUF" + struct.pack("<I", version) + struct.pack("<Q", tensor_count) + struct.pack("<Q", len(kvs))
    body = header + b"".join(kvs)
    if valid:
        body += _s("blk.0.weight") + struct.pack("<I", 1) + struct.pack("<Q", 4) + struct.pack("<I", 0) + struct.pack("<Q", 0)
    data = body + b"\x00" * max(0, pad - len(body))
    path.write_bytes(data)
    return path


def make_env(tmp_path: Path) -> SimpleNamespace:
    spatial = SpatialEngine(tmp_path)
    memory = MemoryStore(tmp_path)
    audit = AuditLog(tmp_path)
    agents = AgentRegistry(tmp_path)
    skills = SkillRegistry(tmp_path, agent_lookup=agents.get, audit=audit)
    register_builtin_skills(skills, spatial=spatial, memory=memory)
    return SimpleNamespace(spatial=spatial, memory=memory, audit=audit, agents=agents, skills=skills)


class FakeInference:
    """Deterministic stand-in for InferenceManager; classifies prompts by system message."""

    def __init__(self, plan: Any = None, evaluations: list[Any] | None = None, loaded: bool = True):
        self.plan = plan
        self.evaluations = list(evaluations or [])
        self.loaded = loaded
        self.calls = {"plan": 0, "eval": 0, "work": 0, "total": 0}

    def is_available(self) -> bool:
        return self.loaded

    def loaded_model_id(self) -> str | None:
        return "fake-gguf" if self.loaded else None

    def status(self) -> dict[str, Any]:
        return {"backend": {"available": self.loaded}, "loaded": {"model_id": self.loaded_model_id()} if self.loaded else None}

    def generate(self, *, messages: list[dict[str, str]] | None = None, prompt: str | None = None,
                 max_tokens: int = 256, **kwargs: Any) -> dict[str, Any]:
        self.calls["total"] += 1
        system = messages[0]["content"] if messages else ""
        user = messages[-1]["content"] if messages else (prompt or "")
        if "JARVIS planner" in system or "task planner" in system:
            self.calls["plan"] += 1
            value = self.plan(self.calls["plan"], user) if callable(self.plan) else self.plan
            text = value if isinstance(value, str) else json.dumps(value)
        elif "quality supervisor" in system:
            self.calls["eval"] += 1
            index = min(self.calls["eval"] - 1, len(self.evaluations) - 1) if self.evaluations else 0
            value = self.evaluations[index] if self.evaluations else {"verdict": "pass", "summary": "ok", "issues": []}
            text = value if isinstance(value, str) else json.dumps(value)
        else:
            self.calls["work"] += 1
            text = f"work result {self.calls['work']}: concise deliverable"
        return {"text": text, "prompt_tokens": 12, "generated_tokens": 10, "tokens_per_second": 6.0,
                "elapsed_ms": 90, "model_id": "fake-gguf", "cancelled": False, "finish_reason": "stop"}


def _work_plan(depends: list[str] | None = None) -> dict[str, Any]:
    return {
        "goal": "Build a stylized bench", "subtasks": [
            {"subtask_id": "brief", "agent_id": "design", "objective": "Write a short design brief",
             "depends_on": depends or [], "skills": []},
            {"subtask_id": "cube", "agent_id": "geometry", "objective": "Place the bench seat cube",
             "depends_on": ["brief"], "skills": [{"skill_id": "spatial.create_primitive", "arguments": {
                 "type": "cube", "name": "BenchSeat", "size": [1.6, 0.2, 0.6], "position": [0, 0.5, 0]}}]},
            {"subtask_id": "inspect", "agent_id": "quality", "objective": "Inspect the scene",
             "depends_on": ["cube"], "skills": [{"skill_id": "spatial.inspect_scene", "arguments": {}}]},
        ],
    }


def make_runtime(tmp_path: Path, inference: Any = None, env: SimpleNamespace | None = None) -> tuple[SwarmRuntime, SimpleNamespace]:
    env = env or make_env(tmp_path)
    runtime = SwarmRuntime(tmp_path, inference=inference, memory=env.memory, agents=env.agents,
                           skills=env.skills, audit=env.audit)
    return runtime, env


# ---------------------------------------------------------------------------- GGUF parsing / validation
def test_gguf_parser_reads_metadata_and_skips_token_arrays(tmp_path):
    path = make_gguf(tmp_path / "tiny.gguf")
    parsed = read_gguf_metadata(path)
    assert parsed["gguf_version"] == 3 and parsed["tensor_count"] == 1
    assert parsed["metadata"]["tokenizer.ggml.tokens"] == {"__array_len__": 3}
    summary = summarize_gguf(parsed)
    assert summary["architecture"] == "llama"
    assert summary["context_length"] == 256 and summary["block_count"] == 2
    assert summary["quantization"] == "Q4_K_M" and summary["vocab_size"] == 3
    report = validate_gguf_file(path)
    assert report["valid"] is True and report["errors"] == []


def test_gguf_validation_rejects_bad_magic_truncation_and_missing_metadata(tmp_path):
    bad = tmp_path / "bad.gguf"
    bad.write_bytes(b"NOT_GGUF" + b"\x00" * 2048)
    report = validate_gguf_file(bad)
    assert report["valid"] is False and "magic" in report["errors"][0].lower()
    truncated = tmp_path / "truncated.gguf"
    truncated.write_bytes(b"GGUF" + struct.pack("<I", 3) + struct.pack("<Q", 0) + struct.pack("<Q", 3))
    report = validate_gguf_file(truncated)
    assert report["valid"] is False
    empty_meta = make_gguf(tmp_path / "nometa.gguf", valid=False)
    report = validate_gguf_file(empty_meta)
    assert report["valid"] is False
    assert any("tensors" in e.lower() or "architecture" in e.lower() for e in report["errors"])
    with pytest.raises(GgufFormatError):
        read_gguf_metadata(bad)


def test_memory_estimator_and_fit_reduces_context_when_tight():
    estimator = MemoryEstimator(reserve_ratio=0.2)
    fit = estimator.fit(500_000_000, dims={"n_layer": 24, "n_embd": 896, "n_head": 14, "n_head_kv": 2},
                        requested_ctx=4096, n_batch=128, available_bytes=4_000_000_000, total_bytes=8_000_000_000,
                        model_max_ctx=32768)
    assert fit["fits"] is True and fit["n_ctx"] == 4096
    tight = estimator.fit(900_000_000, dims={"n_layer": 24, "n_embd": 896, "n_head": 14, "n_head_kv": 2},
                          requested_ctx=4096, n_batch=128, available_bytes=1_050_000_000, total_bytes=8_000_000_000,
                          model_max_ctx=32768)
    assert tight["n_ctx"] < 4096 and tight["notes"]
    impossible = estimator.fit(5_000_000_000, dims={"n_layer": 24, "n_embd": 896, "n_head": 14, "n_head_kv": 2},
                               requested_ctx=512, n_batch=64, available_bytes=1_000_000_000, total_bytes=8_000_000_000,
                               model_max_ctx=4096, min_ctx=256)
    assert impossible["fits"] is False


def test_inference_manager_rejects_invalid_imports_and_unknown_models(tmp_path, monkeypatch):
    monkeypatch.delenv("JARVIS_MODEL_DIRS", raising=False)
    manager = InferenceManager(tmp_path, search_dirs=[tmp_path / "external"])
    bad = tmp_path / "external" / "bad.gguf"
    bad.parent.mkdir(parents=True)
    bad.write_bytes(b"junk" * 1000)
    assert manager.list_models() == []
    report = validate_gguf_file(bad)
    assert report["valid"] is False
    with pytest.raises(ModelValidationError):
        manager.import_model(bad)  # invalid GGUF is rejected by validation
    outside = tmp_path / "outside.gguf"
    make_gguf(outside)
    with pytest.raises(ModelImportError, match="allowed model directories"):
        manager.import_model(outside)
    with pytest.raises(ModelNotFoundError):
        manager.get_model("m-does-not-exist")
    assert manager.status()["loaded"] is None
    with pytest.raises(Exception):
        manager.generate(messages=[{"role": "user", "content": "hi"}])


def test_inference_manager_imports_and_dedupes_valid_gguf(tmp_path, monkeypatch):
    monkeypatch.delenv("JARVIS_MODEL_DIRS", raising=False)
    external = tmp_path / "external"
    external.mkdir()
    src = make_gguf(external / "tiny.gguf")
    manager = InferenceManager(tmp_path / "ws", search_dirs=[external])
    record = manager.import_model(src, copy=True)
    assert record["source"] == "imported" and Path(record["path"]).is_file()
    assert Path(record["path"]).parent == (tmp_path / "ws" / "models" / "imported").resolve()
    again = manager.import_model(src, copy=True)
    assert again["model_id"] == record["model_id"]
    assert len(manager.list_models()) == 1
    public = manager.get_model(record["model_id"])
    assert public["validation"]["valid"] is True and public["metadata"]["quantization"] == "Q4_K_M"
    assert manager.validate_model(record["model_id"])["valid"] is True
    # A fresh manager reloads the persisted registry.
    reloaded = InferenceManager(tmp_path / "ws", search_dirs=[external])
    assert [m["model_id"] for m in reloaded.list_models()] == [record["model_id"]]


# ---------------------------------------------------------------------------- memory
def test_memory_persists_searches_and_compresses_context(tmp_path):
    store = MemoryStore(tmp_path)
    first = store.remember("project", "default", "Bench palette: teal enamel with brass trim", kind="decision",
                           tags=["bench", "palette"], importance=0.9)
    store.remember("agent", "geometry", "Bench seat mesh is 1.6m wide and 0.2m thick", tags=["bench"])
    store.remember("knowledge", "global", "Teal looks brighter under warm key lighting", tags=["bench", "lighting"])
    for i in range(6):
        store.remember("project", "default", f"Bench filler note {i} " + "detail " * 60, kind="note")
    hits = store.search("bench palette", scopes=["project", "knowledge"], limit=5)
    assert hits and hits[0]["id"] == first["id"]
    assert all("bench" in (h["content"] + " " + " ".join(h["tags"])).lower() for h in hits)
    assert len(store.search("", limit=3)) == 3
    assert store.search("nonexistent-keyword-zzz") == []

    ctx = store.build_context("bench seat palette", project_id="default", task_id="t1", agent_id="geometry",
                              limit=5, budget_chars=520)
    assert ctx["count"] >= 1 and ctx["estimated_chars"] <= 520
    assert ctx["truncated_from"] >= 1
    assert any("Bench palette" in item["content"] for item in ctx["items"])
    assert "compressed_summary" in ctx and "scope" not in ctx["items"][0]["scope_id"]

    store.close()
    reopened = MemoryStore(tmp_path)
    assert reopened.get(first["id"])["content"].startswith("Bench palette")
    assert reopened.stats()["total"] >= 9
    assert reopened.update(first["id"], importance=0.4, tags=["bench"])["importance"] == 0.4
    assert reopened.forget(first["id"]) is True and reopened.get(first["id"]) is None


# ---------------------------------------------------------------------------- agents / permissions
def test_agent_registry_persists_dynamic_agents_and_blocks_sensitive_self_grant(tmp_path):
    registry = AgentRegistry(tmp_path)
    assert len(registry.agents()) >= 8
    created = registry.create("researcher", "Researcher", "research", "Gather local notes about scenes",
                              capabilities=["memory_read"], permissions=["memory.read"],
                              skills=["memory.search"])
    assert created.dynamic is True and registry.get("researcher").skills == ("memory.search",)
    reloaded = AgentRegistry(tmp_path)
    assert reloaded.get("researcher") is not None and reloaded.get("researcher").permissions == ("memory.read",)
    with pytest.raises(ValueError, match="already exists"):
        registry.create("researcher", "Dup", "dup", "Duplicate agent id", capabilities=["x"])
    with pytest.raises(ValueError, match="cannot be self-granted"):
        registry.create("danger", "Danger", "cleanup", "Delete workspace files", capabilities=["workspace_delete"],
                        permissions=["workspace.delete"])
    with pytest.raises(ValueError, match="Built-in"):
        registry.delete("quality")
    with pytest.raises(ValueError):
        registry.create("Bad Id!", "X", "role", "objective", capabilities=["x"])
    assert reloaded.delete("researcher") is True
    assert AgentRegistry(tmp_path).get("researcher") is None


def test_workspace_guard_and_permission_policy(tmp_path):
    guard = WorkspaceGuard(tmp_path)
    with pytest.raises(PermissionDenied):
        guard.resolve("../escape.txt")
    with pytest.raises(PermissionDenied):
        guard.resolve("/etc/passwd")
    with pytest.raises(PermissionDenied):
        guard.resolve("agent-settings.json")
    assert guard.resolve("notes/ok.txt") == (tmp_path / "notes" / "ok.txt").resolve()
    audit = AuditLog(tmp_path)
    policy = PermissionPolicy(audit)
    env = make_env(tmp_path)
    spec = env.skills.get("spatial.create_primitive")
    with pytest.raises(PermissionDenied):
        policy.check(env.agents.get("rigging"), spec)
    policy.check(env.agents.get("geometry"), spec)
    audit.write("tester", "policy.check", outcome="ok", detail="fine")
    assert audit.tail(5)[0]["actor"] == "tester"


# ---------------------------------------------------------------------------- skills
def test_builtin_skills_execute_validate_and_record_history(tmp_path):
    env = make_env(tmp_path)
    created = env.skills.execute("spatial.create_primitive", {
        "type": "cube", "name": "Crate", "size": [1, 2, 1], "position": [0, 1, 0]}, actor="geometry")
    assert created["ok"] and created["output"]["name"] == "Crate"
    object_id = created["output"]["object_id"]
    moved = env.skills.execute("spatial.transform", {"object_id": object_id, "position": [1, 2, 3]}, actor="geometry")
    assert moved["output"]["transform"]["position"] == [1, 2, 3]
    painted = env.skills.execute("spatial.assign_material", {
        "object_id": object_id, "base_color": [0.1, 0.2, 0.3, 1.0], "roughness": 0.4}, actor="appearance")
    assert painted["output"]["material"]["roughness"] == 0.4
    exported = env.skills.execute("spatial.export_obj", {"name": "scene.obj"}, actor="geometry")
    assert exported["output"]["bytes"] > 50 and (tmp_path / "outputs" / "scene.obj").is_file()
    inspected = env.skills.execute("spatial.inspect_scene", {}, actor="quality")
    assert inspected["output"]["object_count"] == 1
    remembered = env.skills.execute("memory.remember", {
        "scope": "project", "scope_id": "default", "content": "Crate is teal"}, actor="design")
    assert remembered["output"]["id"].startswith("mem-")
    found = env.skills.execute("memory.search", {"query": "crate teal"}, actor="design")
    assert found["output"]["count"] == 1
    note = env.skills.execute("workspace.write_note", {"name": "status.md", "content": "blocked"}, actor="design")
    assert note["output"]["path"] == "notes/status.md"
    assert env.skills.execute("workspace.read_note", {"name": "status.md"}, actor="design")["output"]["content"] == "blocked"

    with pytest.raises(SkillInputError):
        env.skills.execute("spatial.create_primitive", {"type": "pyramid", "name": "Bad"}, actor="geometry")
    with pytest.raises(SkillInputError):
        env.skills.execute("spatial.create_primitive", {"type": "cube", "name": "X", "extra": 1}, actor="geometry")
    with pytest.raises(PermissionDenied):
        env.skills.execute("workspace.write_note", {"name": "x.txt", "content": "nope"}, actor="rigging")
    with pytest.raises(PermissionDenied):
        env.skills.execute("spatial.create_primitive", {"type": "cube", "name": "X"}, actor="unknown-agent")
    history = env.skills.history(limit=50)
    assert any(row["status"] == "completed" and row["skill_id"] == "spatial.create_primitive" for row in history)
    assert any(row["status"] == "failed" and row.get("error_type") == "SkillInputError" for row in history)
    denied = [row for row in env.audit.tail(20) if row["outcome"] == "denied"]
    assert denied


def test_sensitive_skill_requires_explicit_approval_and_idempotent_replay(tmp_path):
    env = make_env(tmp_path)
    approvals: list[dict[str, Any]] = []

    def queue(action: str, arguments: dict[str, Any], reason: str, meta: dict[str, Any] | None = None) -> dict[str, Any]:
        row = {"approval_id": "ap-1", "action": action, "arguments": arguments, "reason": reason,
               "status": "pending", **(meta or {})}
        approvals.append(row)
        return row

    env.skills.approval_queue = queue
    env.agents.create("janitor", "Janitor", "cleanup", "Delete approved sandbox notes", capabilities=["workspace_delete"],
                      permissions=["workspace.read", "workspace.write", "workspace.delete"], allow_sensitive=True)
    env.skills.execute("workspace.write_note", {"name": "scratch.txt", "content": "temporary"}, actor="design")
    note = tmp_path / "notes" / "scratch.txt"
    with pytest.raises(ApprovalRequired) as exc:
        env.skills.execute("workspace.delete_note", {"name": "scratch.txt"}, actor="janitor",
                           task_id="task-1", subtask_id="sub-1")
    assert note.exists() and approvals and approvals[0]["action"] == "skill:workspace.delete_note"
    assert approvals[0]["actor"] == "janitor" and exc.value.approval["approval_id"] == "ap-1"
    deleted = env.skills.execute("workspace.delete_note", {"name": "scratch.txt"}, actor="janitor", approved=True)
    assert not note.exists() and deleted["output"]["deleted"] == "notes/scratch.txt"

    calls = {"n": 0}

    def once(args: dict[str, Any], ctx: Any) -> dict[str, Any]:
        calls["n"] += 1
        return {"output": {"done": True}, "summary": "ran once"}

    env.skills.register(SkillSpec("test.once", "Once", "Idempotency test skill", "1.0.0", ("memory_read",),
                                  ("memory.read",), {"type": "object", "properties": {}, "additionalProperties": False},
                                  {"type": "object", "properties": {"done": {"type": "boolean"}},
                                   "required": ["done"], "additionalProperties": False}, once))
    first = env.skills.execute("test.once", {}, actor="design", execution_id="exec-dup-1")
    second = env.skills.execute("test.once", {}, actor="design", execution_id="exec-dup-1")
    assert first["idempotent_replay"] is False and second["idempotent_replay"] is True
    assert calls["n"] == 1


# ---------------------------------------------------------------------------- planner validation
def _valid_plan() -> dict[str, Any]:
    return {
        "goal": "Build a bench",
        "subtasks": [
            {"subtask_id": "place", "agent_id": "geometry", "objective": "Place a cube",
             "depends_on": [], "skills": [{"skill_id": "spatial.create_primitive",
                                           "arguments": {"type": "cube", "name": "Seat"}}]},
            {"subtask_id": "check", "agent_id": "quality", "objective": "Inspect the result",
             "depends_on": ["place"], "skills": [{"skill_id": "spatial.inspect_scene", "arguments": {}}]},
        ],
    }


@pytest.mark.parametrize("mutate, expected", [
    (lambda p: p["subtasks"][1].update(subtask_id="place"), "duplicate"),
    (lambda p: p["subtasks"][0].update(agent_id="ghost"), "unknown agent"),
    (lambda p: p["subtasks"][0].update(skills=[{"skill_id": "spatial.does_not_exist", "arguments": {}}]), "unknown skill"),
    (lambda p: p["subtasks"][0].update(agent_id="design"), "not allowed"),
    (lambda p: p["subtasks"][0].update(skills=[{"skill_id": "spatial.create_primitive", "arguments": {"type": "cube"}}]), "arguments"),
    (lambda p: p["subtasks"][0].update(depends_on=["place"]), "itself"),
    (lambda p: (p["subtasks"][0].update(depends_on=["check"]), p["subtasks"][1].update(depends_on=["place"])), "cycle"),
    (lambda p: p["subtasks"][1].update(depends_on=["missing"]), "unknown subtask"),
    (lambda p: p.update(subtasks=[]), "non-empty"),
    (lambda p: p["subtasks"][0].update(skills="spatial.inspect_scene"), "array"),
])
def test_validate_plan_rejects_invalid_plans(tmp_path, mutate, expected):
    env = make_env(tmp_path)
    plan = _valid_plan()
    mutate(plan)
    with pytest.raises(PlanValidationError) as exc:
        validate_plan(plan, agents=env.agents, skills=env.skills)
    assert expected.lower() in str(exc.value).lower() or expected.lower() in " ".join(exc.value.errors).lower()


def test_validate_plan_orders_dag_and_extract_json_tolerates_fences():
    env = make_env(Path(tempfile.mkdtemp(prefix="jarvis-plan-")))
    plan = _valid_plan()
    plan["subtasks"].reverse()
    normalised = validate_plan(plan, agents=env.agents, skills=env.skills)
    assert [s["subtask_id"] for s in normalised["subtasks"]] == ["place", "check"]
    assert normalised["subtasks"][0]["skill_calls"][0]["arguments"]["name"] == "Seat"
    assert extract_json_object('Here you go:\n```json\n{"a": 1}\n```\nthanks') == {"a": 1}
    with pytest.raises(ValueError):
        extract_json_object("no json here")


@pytest.mark.parametrize("text", [
    '{"subtask_id":"s1","agent_id":"geometry","objective":"Place the cube","depends_on":[],"skills":[]},'
    '{"subtask_id":"s2","agent_id":"quality","objective":"Inspect the scene","depends_on":["s1"],"skills":[]}',
    '```json\n[{"subtask_id":"s1","agent_id":"geometry","objective":"Place the cube","depends_on":[],"skills":[]},'
    '{"subtask_id":"s2","agent_id":"quality","objective":"Inspect the scene","depends_on":["s1"],"skills":[]}]\n```',
])
def test_planner_accepts_model_subtask_objects_without_outer_wrapper(tmp_path, text):
    env = make_env(tmp_path)
    fake = FakeInference(plan=text)
    planner = Planner(fake, env.agents, env.skills)
    result = planner.propose("Build a cube and inspect it")
    assert result["attempts"] == 1 and result["repaired"] is False
    assert [s["subtask_id"] for s in result["plan"]["subtasks"]] == ["s1", "s2"]
    assert fake.calls["plan"] == 1
    # Extraction still refuses fabricated content that fails validation.
    with pytest.raises(PlanValidationError):
        validate_plan(extract_plan_candidate(
            '{"subtask_id":"s1","agent_id":"ghost","objective":"Bad agent","depends_on":[],"skills":[]}'
        ), agents=env.agents, skills=env.skills)


def test_planner_repairs_once_and_rejects_when_repair_fails(tmp_path):
    env = make_env(tmp_path)
    valid = _valid_plan()
    good = Planner(FakeInference(plan=lambda n, _u: "not json" if n == 1 else valid), env.agents, env.skills)
    assert good.available() is True
    result = good.propose("Build a bench")
    assert result["attempts"] == 2 and result["repaired"] is True
    assert result["plan"]["subtasks"][0]["skill_calls"][0]["skill_id"] == "spatial.create_primitive"
    assert result["errors"]
    bad_plan = {"goal": "x", "subtasks": [{"subtask_id": "a", "agent_id": "ghost", "objective": "bad", "depends_on": [], "skills": []}]}
    bad = Planner(FakeInference(plan=bad_plan), env.agents, env.skills)
    with pytest.raises(PlannerError) as exc:
        bad.propose("Build a bench")
    assert exc.value.attempts == 2 and len(exc.value.errors) == 2
    unavailable = Planner(FakeInference(plan=valid, loaded=False), env.agents, env.skills)
    assert unavailable.available() is False
    with pytest.raises(PlannerUnavailableError):
        unavailable.propose("Build a bench")


# ---------------------------------------------------------------------------- swarm model mode
def test_model_directed_swarm_plans_executes_skills_and_passes_review(tmp_path):
    fake = FakeInference(plan=_work_plan(), evaluations=[{"verdict": "pass", "summary": "All subtasks delivered.",
                                                          "issues": []}])
    runtime, env = make_runtime(tmp_path, fake)
    assert runtime.mode() == "model_directed_swarm"
    task = runtime.create_task("Build a stylized bench")
    assert task["execution_mode"] == "model_directed_swarm" and task["reasoning_available"] is True
    assert task["plan_source"] == "local_gguf_planner" and task["model_id"] == "fake-gguf"
    assert [s["subtask_id"] for s in task["subtasks"]] == ["brief", "cube", "inspect"]
    assert fake.calls["plan"] == 1
    done = runtime.run_task(task["task_id"])
    assert done["status"] == "completed" and done["review"]["status"] == "passed"
    assert done["review"]["reviewed_by"] == "local_gguf_model"
    subtasks = {s["subtask_id"]: s for s in done["subtasks"]}
    assert all(s["status"] == "completed" for s in subtasks.values())
    assert subtasks["brief"]["result"].startswith("work result")
    assert subtasks["cube"]["skill_results"][0]["skill_id"] == "spatial.create_primitive"
    assert subtasks["inspect"]["skill_results"][0]["output"]["object_count"] == 1
    snapshot = env.spatial.snapshot()
    assert [obj["name"] for obj in snapshot["scene"]["objects"]] == ["BenchSeat"]
    events = [row["event"] for row in runtime.checkpoints(task["task_id"])]
    assert events[0] == "created" and "review_passed" in events
    assert events.count("subtask_completed") == 3 and events.count("subtask_started") == 3
    assert any(row["status"] == "completed" for row in env.skills.history(limit=10))
    assert env.memory.search("BenchSeat", scopes=["agent", "project", "task"], limit=10)
    messages = runtime.messages(task["task_id"])
    assert {m["sender"] for m in messages} >= {"design", "geometry", "quality", "orchestrator"}
    assert runtime.memory("geometry")["entries"]
    # Re-running a completed task is idempotent.
    before = runtime.memory("geometry")["entries"]
    again = runtime.run_task(task["task_id"])
    assert again["run_count"] == 1 and len(runtime.memory("geometry")["entries"]) == len(before)


def test_swarm_planner_failure_falls_back_to_labelled_offline_template(tmp_path):
    fake = FakeInference(plan="this is not json at all")
    runtime, _env = make_runtime(tmp_path, fake)
    task = runtime.create_task("Design an anime character with a rig")
    assert fake.calls["plan"] == 2
    assert task["execution_mode"] == "offline_coordination" and task["reasoning_available"] is False
    assert task["plan_failure"] == "local_planner_failed" and "planner_error" in task
    assert task["plan_source"] == "deterministic_offline_template"
    assert any(s["agent_id"] == "rigging" for s in task["subtasks"])
    done = runtime.run_task(task["task_id"])
    assert done["status"] == "review" and done["review"]["status"] == "needs_local_model_review"


def test_swarm_retries_retryable_skill_then_succeeds(tmp_path):
    env = make_env(tmp_path)
    calls = {"n": 0}

    def flaky(args: dict[str, Any], ctx: Any) -> dict[str, Any]:
        calls["n"] += 1
        if calls["n"] == 1:
            raise RuntimeError("transient glitch")
        return {"output": {"ok": True}, "summary": "flaky recovered"}

    env.skills.register(SkillSpec("test.flaky", "Flaky", "Fails once then succeeds", "1.0.0", ("flaky_cap",),
                                  ("memory.write",), {"type": "object", "properties": {}, "additionalProperties": False},
                                  {"type": "object", "properties": {"ok": {"type": "boolean"}},
                                   "required": ["ok"], "additionalProperties": False}, flaky))
    env.agents.create("tester", "Tester", "tester", "Exercise retry handling", capabilities=["flaky_cap"],
                      permissions=["memory.write"])
    fake = FakeInference(plan={"goal": "Retry", "subtasks": [
        {"subtask_id": "flaky1", "agent_id": "tester", "objective": "Run flaky skill", "depends_on": [],
         "skills": [{"skill_id": "test.flaky", "arguments": {}}]}]},
        evaluations=[{"verdict": "pass", "summary": "Recovered", "issues": []}])
    runtime, _ = make_runtime(tmp_path, fake, env)
    task = runtime.create_task("Test retry")
    done = runtime.run_task(task["task_id"])
    assert done["status"] == "completed"
    sub = done["subtasks"][0]
    assert sub["status"] == "completed" and sub["attempts"] == 2 and calls["n"] == 2
    assert len(sub["attempts_log"]) == 1 and sub["attempts_log"][0]["error_type"] == "RuntimeError"
    events = [row["event"] for row in runtime.checkpoints(task["task_id"])]
    assert "subtask_retry" in events and events.count("subtask_started") == 2


def test_swarm_non_retryable_failure_blocks_dependents(tmp_path):
    env = make_env(tmp_path)

    def failing(args: dict[str, Any], ctx: Any) -> dict[str, Any]:
        raise ValueError("permanent rejection")

    env.skills.register(SkillSpec("test.fail", "Fail", "Always rejects non-retryably", "1.0.0", ("fail_cap",),
                                  ("memory.read",), {"type": "object", "properties": {}, "additionalProperties": False},
                                  {"type": "object", "properties": {}, "additionalProperties": False}, failing))
    env.agents.create("failer", "Failer", "tester", "Exercise failure handling", capabilities=["fail_cap"],
                      permissions=["memory.read"])
    fake = FakeInference(plan={"goal": "Failure", "subtasks": [
        {"subtask_id": "bad", "agent_id": "failer", "objective": "Run failing skill", "depends_on": [],
         "skills": [{"skill_id": "test.fail", "arguments": {}}]},
        {"subtask_id": "after", "agent_id": "design", "objective": "Dependent work", "depends_on": ["bad"], "skills": []}]})
    runtime, _ = make_runtime(tmp_path, fake, env)
    task = runtime.create_task("Test non-retryable failure")
    done = runtime.run_task(task["task_id"])
    assert done["status"] == "blocked"
    by_id = {s["subtask_id"]: s for s in done["subtasks"]}
    assert by_id["bad"]["status"] == "failed" and by_id["bad"]["attempts"] == 1
    assert by_id["after"]["status"] == "blocked" and "after" in done["review"]["incomplete_subtasks"]
    events = [row["event"] for row in runtime.checkpoints(task["task_id"])]
    assert "subtask_failed" in events and "subtask_blocked" in events
    assert fake.calls["eval"] == 0 and fake.calls["work"] == 0


def test_swarm_corrective_round_is_bounded_and_reruns_work(tmp_path):
    fake = FakeInference(
        plan={"goal": "Bench", "subtasks": [
            {"subtask_id": "brief", "agent_id": "design", "objective": "Write a brief", "depends_on": [], "skills": []}]},
        evaluations=[
            {"verdict": "corrective", "summary": "Missing details", "issues": ["no dimensions"],
             "corrective_subtasks": [{"agent_id": "quality", "objective": "Re-check bench dimensions"}]},
            {"verdict": "pass", "summary": "Details verified", "issues": []},
        ],
    )
    runtime, env = make_runtime(tmp_path, fake)
    task = runtime.create_task("Bench with corrective round")
    done = runtime.run_task(task["task_id"])
    assert done["status"] == "completed" and done["review"]["status"] == "passed"
    assert done["corrective_rounds"] == 1 and fake.calls["eval"] == 2 and fake.calls["work"] == 2
    corrective = [s for s in done["subtasks"] if s.get("corrective")]
    assert len(corrective) == 1 and corrective[0]["subtask_id"] == "corr1_1" and corrective[0]["agent_id"] == "quality"
    events = [row["event"] for row in runtime.checkpoints(task["task_id"])]
    assert "corrective_round_added" in events and events[-1] == "review_passed"
    assert env.memory.search("corrective", scopes=["task"], scope_id=task["task_id"], limit=5)


def test_swarm_corrective_that_never_passes_ends_in_review_not_loop(tmp_path):
    corrective_eval = {"verdict": "corrective", "summary": "Still incomplete", "issues": ["missing"],
                       "corrective_subtasks": [{"agent_id": "quality", "objective": "Try again"}]}
    fake = FakeInference(plan={"goal": "Bench", "subtasks": [
        {"subtask_id": "brief", "agent_id": "design", "objective": "Write a brief", "depends_on": [], "skills": []}]},
        evaluations=[corrective_eval, corrective_eval, corrective_eval])
    runtime, _ = make_runtime(tmp_path, fake)
    task = runtime.create_task("Bench endless corrective")
    done = runtime.run_task(task["task_id"])
    assert done["status"] == "review" and done["review"]["status"] == "needs_corrective_review"
    assert done["corrective_rounds"] == 1 and fake.calls["eval"] == 2
    assert [s for s in done["subtasks"] if s.get("corrective")]


def test_swarm_runs_independent_subtasks_in_parallel_with_bounded_workers(tmp_path):
    env = make_env(tmp_path)
    lock = threading.Lock()
    state = {"active": 0, "max": 0}
    both = threading.Event()

    def slow(args: dict[str, Any], ctx: Any) -> dict[str, Any]:
        with lock:
            state["active"] += 1
            state["max"] = max(state["max"], state["active"])
            if state["active"] >= 2:
                both.set()
        overlapped = both.wait(2.0)
        with lock:
            state["active"] -= 1
        if not overlapped:
            raise RuntimeError("no parallel overlap observed")
        return {"output": {"parallel": True}, "summary": "ran concurrently"}

    env.skills.register(SkillSpec("test.slow", "Slow", "Checks parallel execution", "1.0.0", ("slow_cap",),
                                  ("memory.read",), {"type": "object", "properties": {}, "additionalProperties": False},
                                  {"type": "object", "properties": {"parallel": {"type": "boolean"}},
                                   "required": ["parallel"], "additionalProperties": False}, slow))
    for agent_id in ("slow-one", "slow-two"):
        env.agents.create(agent_id, agent_id.title(), "tester", "Exercise parallel scheduling",
                          capabilities=["slow_cap"], permissions=["memory.read"])
    fake = FakeInference(plan={"goal": "Parallel", "subtasks": [
        {"subtask_id": "one", "agent_id": "slow-one", "objective": "First parallel job", "depends_on": [],
         "skills": [{"skill_id": "test.slow", "arguments": {}}]},
        {"subtask_id": "two", "agent_id": "slow-two", "objective": "Second parallel job", "depends_on": [],
         "skills": [{"skill_id": "test.slow", "arguments": {}}]}]},
        evaluations=[{"verdict": "pass", "summary": "Both parallel jobs finished", "issues": []}])
    runtime, _ = make_runtime(tmp_path, fake, env)
    task = runtime.create_task("Run two independent jobs")
    started = time.perf_counter()
    done = runtime.run_task(task["task_id"])
    elapsed = time.perf_counter() - started
    assert done["status"] == "completed" and state["max"] == 2 and elapsed < 1.5


# ---------------------------------------------------------------------------- recovery / offline
def test_interrupted_task_recovers_from_checkpoint_without_duplicate_work(tmp_path):
    runtime, env = make_runtime(tmp_path, inference=None)
    task = runtime.create_task("Design an anime character with a rig")
    assert task["execution_mode"] == "offline_coordination" and task["reasoning_available"] is False
    stale = runtime.get_task(task["task_id"])
    stale["status"] = "running"
    stale["subtasks"][0]["status"] = "completed"
    stale["subtasks"][0]["result"] = "precomputed result before crash"
    stale["subtasks"][0]["attempts"] = 1
    stale["subtasks"][1]["status"] = "running"
    stale["subtasks"][1]["attempts"] = 1
    runtime.store.save_task(stale)
    messages_before = runtime.messages(task["task_id"])

    done = runtime.run_task(task["task_id"])
    assert done["status"] == "review" and done["review"]["status"] == "needs_local_model_review"
    assert done["recovery_count"] == 1
    assert all(s["status"] == "completed" for s in done["subtasks"])
    assert done["subtasks"][0]["result"] == "precomputed result before crash"
    assert done["subtasks"][0]["attempts"] == 1
    assert done["subtasks"][1]["interrupted"] is True and done["subtasks"][1]["attempts"] == 1
    assert len(runtime.memory("design")["entries"]) == 0  # already completed before restart: not re-executed
    events = [row["event"] for row in runtime.checkpoints(task["task_id"])]
    assert "recovered" in events and events.count("subtask_started") == len(done["subtasks"]) - 1
    assert any(m["sender"] == "orchestrator" and "Recovered" in m["content"]
               for m in runtime.messages(task["task_id"])[len(messages_before):])


def test_offline_task_is_explicitly_labelled_and_review_requires_model(tmp_path):
    runtime, _ = make_runtime(tmp_path, inference=None)
    task = runtime.create_task("Create a reference image scene with rigging")
    assert task["execution_mode"] == "offline_coordination" and task["reasoning_available"] is False
    assert task["plan_source"] == "deterministic_offline_template"
    assert any(s["agent_id"] == "vision" for s in task["subtasks"])
    assert any(s["agent_id"] == "rigging" for s in task["subtasks"])
    done = runtime.run_task(task["task_id"])
    assert done["status"] == "review"
    assert done["review"]["status"] == "needs_local_model_review"
    assert "Offline coordination completed" in done["review"]["note"]


# ---------------------------------------------------------------------------- HTTP API integration
def test_api_inference_endpoints_report_state_and_reject_invalid_requests():
    status = client.get("/api/v1/inference/status")
    assert status.status_code == 200
    data = status.json()
    assert data["backend"]["name"] == "llama.cpp" and "available" in data["backend"]
    assert client.get("/api/v1/inference/models").status_code == 200
    assert client.post("/api/v1/inference/scan", json={"include_external": False}).status_code == 200
    assert client.post("/api/v1/inference/load", json={"model_id": "missing-model"}).status_code == 404
    assert client.post("/api/v1/inference/generate", json={"prompt": "hello"}).status_code == 409
    assert client.post("/api/v1/inference/generate/stream", json={"prompt": "hello"}).status_code == 409
    assert client.post("/api/v1/inference/models/import", json={"source_path": "/etc/passwd"}).status_code == 400
    assert client.get("/api/v1/inference/models/m-missing/memory").status_code == 404
    assert client.post("/api/v1/inference/cancel").json()["cancel_requested"] is False


def test_api_skills_enforce_permissions_and_validation():
    listed = client.get("/api/v1/skills")
    assert listed.status_code == 200
    ids = {row["skill_id"] for row in listed.json()["skills"]}
    assert {"spatial.create_primitive", "workspace.delete_note", "memory.remember"} <= ids
    assert client.get("/api/v1/skills/spatial.unknown").status_code == 404
    ok = client.post("/api/v1/skills/spatial.create_primitive/execute", json={
        "actor": "geometry", "arguments": {"type": "cube", "name": "ApiCube", "size": [1, 1, 1]}})
    assert ok.status_code == 200 and ok.json()["output"]["type"] == "cube"
    denied = client.post("/api/v1/skills/spatial.create_primitive/execute", json={
        "actor": "rigging", "arguments": {"type": "cube", "name": "Nope"}})
    assert denied.status_code == 403
    invalid = client.post("/api/v1/skills/spatial.create_primitive/execute", json={
        "actor": "geometry", "arguments": {"type": "cone", "name": "Bad"}})
    assert invalid.status_code == 422
    scene = client.get("/api/v1/spatial/scene").json()["scene"]["objects"]
    assert any(obj["name"] == "ApiCube" for obj in scene)
    history = client.get("/api/v1/skills/history", params={"skill_id": "spatial.create_primitive"}).json()["history"]
    assert any(row["status"] == "completed" for row in history)
    assert any(row["status"] == "failed" and row.get("error_type") == "SkillInputError" for row in history)


def test_api_skill_approval_flow_for_sensitive_delete():
    created = client.post("/api/v1/swarm/agents", json={
        "agent_id": "api-janitor", "name": "API Janitor", "role": "cleanup",
        "objective": "Delete approved sandbox notes through approval", "capabilities": ["workspace_delete"],
        "permissions": ["workspace.read", "workspace.write", "workspace.delete"]})
    # Sensitive permissions are never self-granted through the API.
    assert created.status_code == 400
    main_mod.AGENTS.create("api-janitor", "API Janitor", "cleanup", "Delete approved sandbox notes",
                           capabilities=["workspace_write", "workspace_delete"],
                           permissions=["workspace.read", "workspace.write", "workspace.delete"],
                           allow_sensitive=True)
    try:
        note = client.post("/api/v1/skills/workspace.write_note/execute", json={
            "actor": "api-janitor", "arguments": {"name": "api-scratch.txt", "content": "temp"}})
        assert note.status_code == 200
        pending = client.post("/api/v1/skills/workspace.delete_note/execute", json={
            "actor": "api-janitor", "arguments": {"name": "api-scratch.txt"}})
        assert pending.status_code == 409
        approval = pending.json()["detail"]["approval"]
        assert approval["status"] == "pending" and (main_mod.APP_ROOT / "notes" / "api-scratch.txt").exists()
        rejected = client.post(f"/api/v1/agent/approvals/{approval['approval_id']}", json={"approved": False})
        assert rejected.status_code == 200 and rejected.json()["status"] == "rejected"
        assert (main_mod.APP_ROOT / "notes" / "api-scratch.txt").exists()
        pending_again = client.post("/api/v1/skills/workspace.delete_note/execute", json={
            "actor": "api-janitor", "arguments": {"name": "api-scratch.txt"}})
        approval_id = pending_again.json()["detail"]["approval"]["approval_id"]
        approved = client.post(f"/api/v1/agent/approvals/{approval_id}", json={"approved": True})
        assert approved.status_code == 200 and approved.json()["status"] == "approved"
        assert approved.json()["result"]["output"]["deleted"] == "notes/api-scratch.txt"
        assert not (main_mod.APP_ROOT / "notes" / "api-scratch.txt").exists()
        replay = client.post(f"/api/v1/agent/approvals/{approval_id}", json={"approved": True})
        assert replay.status_code == 409
    finally:
        main_mod.AGENTS.delete("api-janitor")


def test_api_memory_write_search_context_and_delete():
    written = client.post("/api/v1/memory", json={
        "scope": "project", "scope_id": "default", "content": "API bench palette uses teal and brass",
        "kind": "decision", "tags": ["bench", "palette"], "importance": 0.8})
    assert written.status_code == 200
    entry_id = written.json()["id"]
    search = client.get("/api/v1/memory/search", params={"q": "bench palette", "scope": "project"})
    assert search.status_code == 200 and any(r["id"] == entry_id for r in search.json()["items"])
    ctx = client.post("/api/v1/memory/context", json={"goal": "bench palette", "budget_chars": 800})
    assert ctx.status_code == 200 and ctx.json()["count"] >= 1
    assert client.get("/api/v1/memory/stats").json()["total"] >= 1
    assert client.get("/api/v1/memory/search", params={"q": "x", "scope": "bogus"}).status_code == 400
    assert client.post("/api/v1/memory", json={"scope": "bogus", "content": "x"}).status_code == 400
    assert client.delete(f"/api/v1/memory/{entry_id}").status_code == 200
    assert client.delete(f"/api/v1/memory/{entry_id}").status_code == 404


def test_api_dynamic_agents_lifecycle_and_swarm_checkpoints():
    created = client.post("/api/v1/swarm/agents", json={
        "agent_id": "api-helper", "name": "API Helper", "role": "helper",
        "objective": "Inspect scenes for API tests", "capabilities": ["scene_inspect", "testing"],
        "skills": ["spatial.inspect_scene"]})
    assert created.status_code == 200, created.text
    agent = created.json()["agent"]
    assert agent["agent_id"] == "api-helper" and agent["allowed_skills"] == ["spatial.inspect_scene"]
    assert client.post("/api/v1/swarm/agents", json={
        "agent_id": "api-helper", "name": "Dup", "role": "helper", "objective": "Duplicate",
        "capabilities": ["x"]}).status_code == 400
    assert client.post("/api/v1/swarm/agents", json={
        "agent_id": "api-badskill", "name": "Bad", "role": "helper", "objective": "Unknown skill",
        "capabilities": ["x"], "skills": ["nope.skill"]}).status_code == 400
    agents = client.get("/api/v1/swarm/agents").json()
    assert any(a["agent_id"] == "api-helper" for a in agents["agents"])
    assert "mode" in agents and "reasoning_available" in agents
    assert client.post("/api/v1/skills/spatial.inspect_scene/execute", json={
        "actor": "api-helper", "arguments": {}}).status_code == 200
    # Allowed-skill restriction: helper cannot use workspace notes.
    assert client.post("/api/v1/skills/workspace.write_note/execute", json={
        "actor": "api-helper", "arguments": {"name": "x.txt", "content": "no"}}).status_code == 403
    assert client.delete("/api/v1/swarm/agents/quality").status_code == 400
    assert client.delete("/api/v1/swarm/agents/api-helper").status_code == 200
    assert client.delete("/api/v1/swarm/agents/api-helper").status_code == 404

    task = client.post("/api/v1/swarm/tasks", json={"goal": "Plan a small room with a desk"}).json()
    assert task["execution_mode"] == "offline_coordination" and task["reasoning_available"] is False
    ran = client.post(f"/api/v1/swarm/tasks/{task['task_id']}/run")
    assert ran.status_code == 200 and ran.json()["status"] == "review"
    checkpoints = client.get(f"/api/v1/swarm/tasks/{task['task_id']}/checkpoints")
    assert checkpoints.status_code == 200
    events = [row["event"] for row in checkpoints.json()["checkpoints"]]
    assert events[0] == "created" and "review_ready" in events
    assert client.get("/api/v1/swarm/tasks/not-real/checkpoints").status_code == 404
