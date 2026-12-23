"""Gated real-model integration tests. Run with JARVIS_TEST_GGUF=/path/to/model.gguf.

These tests exercise the actual llama.cpp shared library and a real GGUF model; they are skipped
by default so the normal unit suite stays fast and model-free. Real model weights are never
committed to the repository.
"""
from __future__ import annotations

import os
import threading
import time
from pathlib import Path

import pytest

from jarvis_worker.inference import InferenceManager, ModelValidationError, NoModelLoadedError
from jarvis_worker.inference.native import NativeLibraryError
from jarvis_worker.memory import MemoryStore
from jarvis_worker.security import AuditLog
from jarvis_worker.skills import SkillRegistry, register_builtin_skills
from jarvis_worker.spatial.engine import SpatialEngine
from jarvis_worker.swarm.registry import AgentRegistry
from jarvis_worker.swarm.runtime import SwarmRuntime
from jarvis_worker.intelligence import Planner, PlannerError

GGUF = os.environ.get("JARVIS_TEST_GGUF", "")
pytestmark = pytest.mark.skipif(
    not GGUF or not Path(GGUF).is_file(),
    reason="Set JARVIS_TEST_GGUF to a local GGUF file to run real-model integration tests",
)

GOAL = "Build a cube and inspect it."


@pytest.fixture(scope="module")
def loaded(tmp_path_factory):
    if not os.environ.get("JARVIS_MODEL_DIRS"):
        pytest.fail("Set JARVIS_MODEL_DIRS to the directory containing the test GGUF model")
    workspace = tmp_path_factory.mktemp("jarvis-real-model")
    manager = InferenceManager(workspace, default_ctx=1536)
    try:
        backend = manager.status()["backend"]
    except NativeLibraryError as exc:  # pragma: no cover - environment dependent
        pytest.skip(f"native llama library unavailable: {exc}")
    if not backend["available"]:
        pytest.skip(f"llama.cpp backend unavailable: {backend.get('detail')}")
    manager.scan_models(include_external=True)
    record = manager._find_by_path(Path(GGUF))
    if record is None:
        pytest.fail("JARVIS_TEST_GGUF was not discovered under JARVIS_MODEL_DIRS")
    model_id = record["model_id"]
    try:
        manager.load_model(model_id, n_ctx=1536, n_threads=6)
    except Exception as exc:  # pragma: no cover - environment dependent
        pytest.fail(f"real model failed to load: {type(exc).__name__}: {exc}")
    yield manager, model_id, workspace
    try:
        manager.unload_model()
    except Exception:
        pass


def test_real_model_load_generate_stream_cancel_unload_reload(loaded):
    manager, model_id, _workspace = loaded
    status = manager.status()
    backend = status["backend"]
    assert backend["name"] == "llama.cpp" and backend["available"] is True
    loaded_info = status["loaded"]
    assert loaded_info["model_id"] == model_id and loaded_info["n_ctx"] <= 1536
    assert loaded_info["load_seconds"] >= 0 and loaded_info["llama_cpp_info"]["n_ctx_train"] > 0
    assert loaded_info["estimate"]["total_bytes"] > 0
    public = manager.get_model(model_id)
    assert public["metadata"]["context_length"] and public["validation"]["valid"] is True

    # Non-streaming generation
    result = manager.generate(
        messages=[{"role": "system", "content": "Answer briefly."},
                  {"role": "user", "content": "Name three primary colors."}],
        max_tokens=24, temperature=0.0, seed=1, timeout_seconds=120,
    )
    assert result["text"].strip() and result["generated_tokens"] >= 1
    assert result["tokens_per_second"] > 0 and result["cancelled"] is False
    assert result["prompt_source"] in ("model_template", "chatml_fallback")
    assert manager.status()["last_generation"]["generated_tokens"] == result["generated_tokens"]

    # Streaming callback receives the same text pieces
    pieces: list[str] = []
    streamed = manager.generate(
        messages=[{"role": "user", "content": "List two colors."}],
        max_tokens=12, temperature=0.0, seed=2, on_token=pieces.append, timeout_seconds=120,
    )
    assert pieces and "".join(pieces) == streamed["text"]

    # Cancellation via event stops generation early
    cancel = threading.Event()
    seen: list[str] = []

    def on_token(piece: str) -> None:
        seen.append(piece)
        if len(seen) >= 2:
            cancel.set()

    cancelled = manager.generate(
        messages=[{"role": "user", "content": "Count from 1 to 100."}],
        max_tokens=60, temperature=0.0, seed=3, cancel_event=cancel, on_token=on_token, timeout_seconds=120,
    )
    assert cancelled["cancelled"] is True and cancelled["finish_reason"] == "cancelled"
    assert cancelled["generated_tokens"] <= 5 and len(seen) >= 2

    # Unload releases the model; generation then fails cleanly; reload works.
    assert manager.unload_model()["unloaded"] is True
    assert manager.loaded_model_id() is None
    with pytest.raises(NoModelLoadedError):
        manager.generate(messages=[{"role": "user", "content": "hi"}], max_tokens=4)
    reloaded = manager.load_model(model_id, n_ctx=1024, n_threads=6)
    assert reloaded["already_loaded"] is False and reloaded["loaded"]["n_ctx"] <= 1024
    assert manager.load_model(model_id)["already_loaded"] is True

    # Invalid GGUF import is rejected by validation before reaching llama.cpp.
    bad = _workspace / "models" / "corrupt.gguf"
    bad.parent.mkdir(parents=True, exist_ok=True)
    bad.write_bytes(b"NOTGGUF" + b"\x00" * 4096)
    try:
        with pytest.raises(ModelValidationError):
            manager.import_model(bad, copy=False)
    finally:
        manager.unload_model()
        manager.load_model(model_id, n_ctx=1536, n_threads=6)


def test_real_model_backed_planner_and_swarm_delegation(loaded):
    manager, _model_id, workspace = loaded
    root = workspace / "swarm-real"
    root.mkdir(parents=True, exist_ok=True)
    spatial = SpatialEngine(root)
    memory = MemoryStore(root)
    audit = AuditLog(root)
    agents = AgentRegistry(root)
    skills = SkillRegistry(root, agent_lookup=agents.get, audit=audit)
    register_builtin_skills(skills, spatial=spatial, memory=memory)
    planner = Planner(manager, agents, skills)
    assert planner.available() is True

    started = time.perf_counter()
    try:
        proposal = planner.propose(GOAL)
    except PlannerError as exc:
        # A tiny quantised model may not follow JSON constraints; the worker then honestly
        # falls back to offline template coordination (covered by unit tests). Record failure.
        pytest.fail(f"real model planner failed to produce a valid plan: {exc}")
    elapsed = time.perf_counter() - started
    plan = proposal["plan"]
    assert 1 <= len(plan["subtasks"]) <= 12 and proposal["provider"] == "local_gguf"
    for sub in plan["subtasks"]:
        assert agents.get(sub["agent_id"]) is not None
        for call in sub["skill_calls"]:
            assert skills.agent_can_execute(agents.get(sub["agent_id"]), call["skill_id"])
    assert elapsed < 300

    runtime = SwarmRuntime(root, inference=manager, memory=memory, agents=agents, skills=skills, audit=audit)
    assert runtime.mode() == "model_directed_swarm"
    task = runtime.create_task(GOAL)
    assert task["execution_mode"] == "model_directed_swarm" and task["reasoning_available"] is True
    assert task["plan_source"] == "local_gguf_planner" and task["model_id"]
    done = runtime.run_task(task["task_id"])
    assert done["execution_mode"] == "model_directed_swarm"
    assert all(sub["status"] == "completed" for sub in done["subtasks"])
    assert any(str(sub.get("result") or "").strip() for sub in done["subtasks"])
    assert done["review"]["status"] in ("passed", "needs_corrective_review", "needs_local_model_review")
    if done["review"]["status"] == "passed":
        assert done["status"] == "completed" and done["review"]["reviewed_by"] == "local_gguf_model"
    events = [row["event"] for row in runtime.checkpoints(task["task_id"])]
    assert events[0] == "created" and "review_ready" in events or "review_passed" in events
    assert events.count("subtask_completed") >= len(plan["subtasks"])
    # Shared memory persisted the plan and results.
    assert memory.search("cube", scopes=["project", "task", "agent"], limit=10)
