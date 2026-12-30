from __future__ import annotations

import copy

import pytest

from jarvis_worker.spatial import (
    GeometryGraphError,
    SpatialEngine,
    execute_geometry_graph,
    geometry_graph_hash,
    validate_geometry_graph,
)


def sample_graph():
    return {
        "version": 1,
        "nodes": [
            {"id": "paint_frame", "op": "assign_material", "target": "move_frame",
             "material": {"base_color": [0.2, 0.6, 0.8, 1.0], "roughness": 0.35}},
            {"id": "move_frame", "op": "transform", "target": "frame",
             "transform": {"position": [1, 2, 3], "rotation": [0, 45, 0]}},
            {"id": "frame", "op": "primitive", "type": "cube", "name": "Frame",
             "parameters": {"size": [2, 1, 0.5]}},
            {"id": "rename_frame", "op": "rename", "target": "paint_frame", "name": "MainFrame"},
            {"id": "handle", "op": "primitive", "type": "sphere", "name": "Handle",
             "parameters": {"radius": [0.2, 0.2, 0.2]},
             "transform": {"position": [0, 0.8, 0]}},
        ],
    }


def test_graph_executes_dependencies_and_persists_scene(tmp_path):
    engine = SpatialEngine(tmp_path)
    result = execute_geometry_graph(engine, sample_graph())

    assert result["executed_nodes"] == 5
    assert result["object_count"] == 2
    objects = engine.snapshot()["scene"]["objects"]
    frame = next(obj for obj in objects if obj["name"] == "MainFrame")
    assert frame["transform"]["position"] == [1.0, 2.0, 3.0]
    assert frame["material"] == {"base_color": [0.2, 0.6, 0.8, 1.0], "roughness": 0.35}

    reopened = SpatialEngine(tmp_path)
    assert len(reopened.snapshot()["scene"]["objects"]) == 2
    assert result["graph_hash"] == geometry_graph_hash(sample_graph())


def test_graph_hash_is_independent_of_input_node_order():
    graph = sample_graph()
    reordered = copy.deepcopy(graph)
    reordered["nodes"] = list(reversed(reordered["nodes"]))
    assert geometry_graph_hash(graph) == geometry_graph_hash(reordered)
    assert [node["id"] for node in validate_geometry_graph(graph)] == [
        "frame", "handle", "move_frame", "paint_frame", "rename_frame"
    ]


def test_graph_rejects_cycles_and_bad_dimensions_before_mutation(tmp_path):
    engine = SpatialEngine(tmp_path)
    cycle = {"version": 1, "nodes": [
        {"id": "move_a", "op": "transform", "target": "move_b", "transform": {"position": [1, 0, 0]}},
        {"id": "move_b", "op": "transform", "target": "move_a", "transform": {"position": [0, 1, 0]}},
    ]}
    with pytest.raises(GeometryGraphError, match="cycle"):
        execute_geometry_graph(engine, cycle)

    invalid = {"version": 1, "nodes": [
        {"id": "cube", "op": "primitive", "type": "cube", "name": "Bad",
         "parameters": {"size": [1, float("nan"), 1]}}
    ]}
    with pytest.raises(GeometryGraphError, match="finite"):
        execute_geometry_graph(engine, invalid)
    assert engine.snapshot()["scene"]["objects"] == []


def test_graph_rolls_back_scene_and_events_when_execution_fails(tmp_path):
    engine = SpatialEngine(tmp_path)
    original_operation = engine.operation
    calls = 0

    def fail_second(op):
        nonlocal calls
        calls += 1
        if calls == 2:
            raise RuntimeError("simulated construction failure")
        return original_operation(op)

    engine.operation = fail_second
    graph = {"version": 1, "nodes": [
        {"id": "first", "op": "primitive", "type": "cube", "name": "First"},
        {"id": "second", "op": "primitive", "type": "sphere", "name": "Second"},
    ]}
    with pytest.raises(RuntimeError, match="simulated"):
        execute_geometry_graph(engine, graph)
    engine.operation = original_operation

    assert engine.snapshot()["scene"]["objects"] == []
    assert engine.snapshot()["recent_events"] == []
    assert SpatialEngine(tmp_path).snapshot()["scene"]["objects"] == []


def test_geometry_graph_is_available_as_permissioned_swarm_skill(tmp_path):
    from jarvis_worker.memory import MemoryStore
    from jarvis_worker.security import AuditLog
    from jarvis_worker.skills import SkillRegistry, register_builtin_skills
    from jarvis_worker.swarm.registry import AgentRegistry

    agents = AgentRegistry(tmp_path)
    spatial = SpatialEngine(tmp_path)
    memory = MemoryStore(tmp_path)
    audit = AuditLog(tmp_path)
    skills = SkillRegistry(tmp_path, agent_lookup=agents.get, audit=audit)
    register_builtin_skills(skills, spatial=spatial, memory=memory)

    result = skills.execute("spatial.execute_graph", {"graph": {
        "version": 1,
        "nodes": [{"id": "seat", "op": "primitive", "type": "cube", "name": "BenchSeat",
                   "parameters": {"size": [1.6, 0.2, 0.6]},
                   "transform": {"position": [0, 0.5, 0]}}],
    }}, actor="geometry", execution_id="graph-test-1")

    assert result["ok"] is True
    assert result["output"]["executed_nodes"] == 1
    assert result["output"]["object_count"] == 1
    assert spatial.snapshot()["scene"]["objects"][0]["name"] == "BenchSeat"
