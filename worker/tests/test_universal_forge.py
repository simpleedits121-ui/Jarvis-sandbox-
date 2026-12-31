import json
import struct
from pathlib import Path

import pytest

from jarvis_worker.agent import build_spatial_scene
from jarvis_worker.spatial import SpatialEngine


def _glb_document(path: Path) -> dict:
    data = path.read_bytes()
    assert data[:4] == b"glTF"
    json_length = struct.unpack_from("<I", data, 12)[0]
    return json.loads(data[20:20 + json_length].decode("utf-8").strip())


def test_new_build_exports_only_its_own_objects_and_keeps_legacy_scene(tmp_path):
    engine = SpatialEngine(tmp_path)
    legacy = engine.operation({
        "operation": "create_primitive", "type": "cube", "name": "LegacyTower",
        "parameters": {"size": [1, 1, 1]}, "region": "studio",
    })
    first = build_spatial_scene(tmp_path, "FirstScene", "A studio", engine)
    second = build_spatial_scene(tmp_path, "SecondScene", "A studio", engine)

    assert first["filename"] != second["filename"]
    assert first["glb_path"] != second["glb_path"]
    first_doc = _glb_document(tmp_path / first["glb_path"])
    second_doc = _glb_document(tmp_path / second["glb_path"])
    assert len(first_doc["nodes"]) == first["created_objects"] == first["exported_objects"]
    assert len(second_doc["nodes"]) == second["created_objects"] == second["exported_objects"]
    assert all(node["name"].startswith("FirstScene_") for node in first_doc["nodes"])
    assert all(node["name"].startswith("SecondScene_") for node in second_doc["nodes"])
    assert not any(node["name"] == "LegacyTower" for node in second_doc["nodes"])
    first_ids = {node["extras"]["id"] for node in first_doc["nodes"]}
    second_ids = {node["extras"]["id"] for node in second_doc["nodes"]}
    assert first_ids.isdisjoint(second_ids)
    # Existing scene-editing compatibility: both builds remain editable in the
    # shared Spatial Forge scene alongside the legacy object.
    objects = engine.snapshot()["scene"]["objects"]
    assert legacy["id"] in {obj["id"] for obj in objects}
    assert first_ids | second_ids <= {obj["id"] for obj in objects}


def test_custom_objects_build_is_isolated_between_projects(tmp_path):
    engine = SpatialEngine(tmp_path)
    old = engine.operation({
        "operation": "create_primitive", "type": "cylinder", "name": "OldProjectPipe",
        "parameters": {"size": [0.2, 1, 0.2]},
    })
    result = build_spatial_scene(
        tmp_path, "Compact", "compact", engine,
        objects=[{"name": "Crate", "type": "cube", "position": [0, 0.5, 0],
                  "size": [0.5, 0.5, 0.5], "color": [0.5, 0.4, 0.3, 1]}],
    )
    doc = _glb_document(tmp_path / result["glb_path"])
    assert len(doc["nodes"]) == 1
    assert doc["nodes"][0]["name"] == "Compact_Crate"
    assert doc["nodes"][0]["extras"]["id"] != old["id"]
    assert result["export"]["meshes"] == 1


def test_failed_build_rolls_back_scene_log_and_artifact(tmp_path, monkeypatch):
    import jarvis_worker.agent as agent_module

    engine = SpatialEngine(tmp_path)
    engine.operation({
        "operation": "create_primitive", "type": "cube", "name": "Existing",
        "parameters": {"size": [1, 1, 1]},
    })
    before = engine.snapshot()
    outputs = tmp_path / "outputs"
    outputs.mkdir()
    before_files = sorted(path.name for path in outputs.iterdir())

    def fail_export(_scene, _destination):
        raise ValueError("simulated export failure")

    monkeypatch.setattr(agent_module, "export_scene", fail_export)
    with pytest.raises(ValueError, match="simulated export failure"):
        build_spatial_scene(tmp_path, "Broken", "A studio", engine)

    after = engine.snapshot()
    assert after["scene"] == before["scene"]
    assert after["recent_events"] == before["recent_events"]
    assert sorted(path.name for path in outputs.iterdir()) == before_files
    reopened = SpatialEngine(tmp_path)
    assert reopened.snapshot()["scene"] == before["scene"]

    # A failed export does not poison the next build.
    monkeypatch.undo()
    recovered = build_spatial_scene(tmp_path, "Recovered", "A studio", engine)
    doc = _glb_document(tmp_path / recovered["glb_path"])
    assert len(doc["nodes"]) == recovered["created_objects"]
    assert all(node["name"].startswith("Recovered_") for node in doc["nodes"])


def test_failed_validation_after_export_removes_staged_artifact(tmp_path, monkeypatch):
    import jarvis_worker.agent as agent_module

    engine = SpatialEngine(tmp_path)
    before = engine.snapshot()
    real_export_scene = agent_module.export_scene

    def export_then_return_bad_report(scene, destination):
        report = real_export_scene(scene, destination)
        return {**report, "objects": 0}

    monkeypatch.setattr(agent_module, "export_scene", export_then_return_bad_report)
    with pytest.raises(ValueError, match="structural validation"):
        build_spatial_scene(tmp_path, "BadReport", "A studio", engine)
    assert engine.snapshot()["scene"] == before["scene"]
    outputs = tmp_path / "outputs"
    assert not outputs.exists() or list(outputs.glob("*.glb")) == []
    assert not outputs.exists() or list(outputs.glob("*.tmp")) == []


def test_failed_demo_build_rolls_back_partial_scene(tmp_path, monkeypatch):
    engine = SpatialEngine(tmp_path)
    engine.operation({"operation": "create_primitive", "type": "cube", "name": "Keep"})
    before = engine.snapshot()
    original = engine.operation
    calls = {"count": 0}

    def failing_operation(op):
        calls["count"] += 1
        if calls["count"] == 3:
            raise ValueError("worker crashed mid-build")
        return original(op)

    monkeypatch.setattr(engine, "operation", failing_operation)
    with pytest.raises(ValueError, match="worker crashed mid-build"):
        engine.build_demo("Build")
    assert engine.snapshot()["scene"] == before["scene"]
    assert engine.snapshot()["recent_events"] == before["recent_events"]
