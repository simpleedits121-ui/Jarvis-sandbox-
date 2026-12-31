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


def test_house_preset_builds_meaningful_house_with_swarm_region_and_snapshot(tmp_path):
    from jarvis_worker.swarm.runtime import SwarmRuntime

    engine = SpatialEngine(tmp_path)
    swarm = SwarmRuntime(tmp_path)
    task = swarm.create_task("Build a family house")
    result = build_spatial_scene(
        tmp_path, "House", "Build a family house with pitched roof",
        engine, swarm_runtime=swarm, task_id=task["task_id"],
    )
    assert result["preset"] == "house"
    assert result["created_objects"] >= 20
    snapshot = result["scene_snapshot"]
    assert len(snapshot["objects"]) == result["created_objects"]
    names = {obj["name"] for obj in snapshot["objects"]}
    for expected in ("Foundation", "LeftWall", "RightWall", "FrontWallLeft", "FrontWallRight",
                     "RoofLeft", "RoofRight", "FrontDoor", "WindowFrontLeft", "Chimney"):
        assert any(expected in name for name in names), f"missing house part {expected}"
    for humanoid in ("Torso", "Head", "Pelvis", "LeftArm", "RightArm", "LeftLeg", "RightLeg",
                     "EyeGuideL", "EyeGuideR"):
        assert all(not name.endswith(humanoid) for name in names)
    doc = _glb_document(tmp_path / result["glb_path"])
    assert len(doc["nodes"]) == result["created_objects"]
    assert any(node["name"].endswith("_RoofLeft") for node in doc["nodes"])
    region = next(item for item in swarm.list_region_work() if item["region_id"] == result["region_id"])
    assert region["status"] == "complete" and region["progress"] == 100
    assert not any(item["region_id"] == result["region_id"] for item in swarm.region_leases())


def test_house_with_room_terms_prefers_house_and_routing_is_shared():
    from jarvis_worker.agent import is_scene_creation_request

    for message in ("build house", "Build a home with a bedroom", "Create a small building",
                    "make a cottage scene"):
        assert is_scene_creation_request(message)
    assert not is_scene_creation_request("Hello JARVIS, explain my files")
    assert not is_scene_creation_request("Delete old notes")


def test_house_build_failure_rolls_back_scene_log_and_artifact(tmp_path, monkeypatch):
    import jarvis_worker.agent as agent_module

    engine = SpatialEngine(tmp_path)
    engine.operation({
        "operation": "create_primitive", "type": "cube", "name": "Existing",
        "parameters": {"size": [1, 1, 1]},
    })
    before = engine.snapshot()
    monkeypatch.setattr(agent_module, "export_scene",
                        lambda _scene, _destination: (_ for _ in ()).throw(ValueError("house export failed")))
    with pytest.raises(ValueError, match="house export failed"):
        build_spatial_scene(tmp_path, "BrokenHouse", "build house", engine)
    assert engine.snapshot()["scene"] == before["scene"]
    assert engine.snapshot()["recent_events"] == before["recent_events"]
    outputs = tmp_path / "outputs"
    assert not outputs.exists() or list(outputs.glob("*.glb")) == []


def test_project_catalog_scene_snapshots_persist_isolate_and_validate(tmp_path):
    from jarvis_worker.projects import ProjectCatalog

    catalog = ProjectCatalog(tmp_path)
    scene_a = {"scene_id": "a", "version": 3, "objects": [{"id": "1", "name": "A"}]}
    scene_b = {"scene_id": "b", "version": 1, "objects": [{"id": "2", "name": "B"}]}
    meta_a = catalog.save_scene("project-a", scene_a)
    catalog.save_scene("project-b", scene_b)
    assert meta_a["object_count"] == 1
    reopened = ProjectCatalog(tmp_path)
    assert reopened.get_scene("project-a") == scene_a
    assert reopened.get_scene("project-b") == scene_b
    scene_a["objects"][0]["name"] = "Mutated"
    assert reopened.get_scene("project-a")["objects"][0]["name"] == "A"
    with pytest.raises(ValueError, match="Invalid project ID"):
        reopened.save_scene("../escape", scene_a)
    with pytest.raises(ValueError, match="objects list"):
        reopened.save_scene("bad-scene", {"objects": "nope"})
    assert reopened.delete_scene("project-a") is True
    assert reopened.get_scene("project-a") is None


def test_activate_project_scene_replaces_active_scene_and_rejects_invalid_snapshot(tmp_path):
    engine = SpatialEngine(tmp_path)
    global_obj = engine.operation({"operation": "create_primitive", "type": "cube", "name": "Global"})
    snapshot = {
        "version": 4,
        "objects": [{
            "id": "part-1", "name": "Wall", "type": "cube",
            "transform": {"position": [1, 2, 3], "rotation": [0, 0, 0]},
            "scale": [2, 1, 0.1], "material": {"base_color": [0.8, 0.7, 0.6, 1], "roughness": 0.5},
            "region": "house",
        }],
    }
    scene = engine.activate_project_scene("project-1", snapshot)
    assert scene["scene_id"] == "project-1" and scene["project_id"] == "project-1"
    assert [obj["id"] for obj in scene["objects"]] == ["part-1"]
    assert global_obj["id"] not in {obj["id"] for obj in engine.snapshot()["scene"]["objects"]}
    before = engine.snapshot()
    with pytest.raises(ValueError, match="duplicate object id"):
        engine.activate_project_scene("project-2", {"objects": [snapshot["objects"][0], snapshot["objects"][0]]})
    with pytest.raises(ValueError, match="Unsupported object type"):
        engine.activate_project_scene("project-2", {"objects": [{"id": "x", "type": "mesh"}]})
    assert engine.snapshot() == before
    reopened = SpatialEngine(tmp_path)
    assert reopened.snapshot()["scene"]["scene_id"] == "project-1"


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


def test_two_storey_house_produces_distinct_multi_level_geometry(tmp_path):
    from jarvis_worker.swarm.runtime import SwarmRuntime

    engine = SpatialEngine(tmp_path)
    swarm = SwarmRuntime(tmp_path)
    task = swarm.create_task("Build a two-storey house")
    result = build_spatial_scene(
        tmp_path, "Townhouse", "Build a two-storey house", engine, None, swarm, task["task_id"],
    )
    assert result["preset"] == "house_two_storey"
    names = {obj["name"] for obj in result["scene_snapshot"]["objects"]}
    assert any(name.endswith("_UpperFloorSlab") for name in names)
    assert any(name.endswith("_BalconyDeck") for name in names)
    assert any(name.endswith("_RoofLeft") for name in names)
    heights = [obj["transform"]["position"][1] for obj in result["scene_snapshot"]["objects"]]
    assert max(heights) > 6.0
    doc = _glb_document(tmp_path / result["glb_path"])
    assert len(doc["nodes"]) == result["created_objects"] == len(result["scene_snapshot"]["objects"])


def test_scene_build_succeeds_while_unrelated_region_lease_occupies_origin(tmp_path):
    from jarvis_worker.swarm.runtime import SwarmRuntime

    engine = SpatialEngine(tmp_path)
    swarm = SwarmRuntime(tmp_path)
    task = swarm.create_task("Build a house")
    foreign = swarm.acquire_region_lease(
        "geometry", "api-region", {"min": [0, 0, 0], "max": [8, 8, 8]}, "api-task", 30,
    )
    assert foreign["acquired"] is True
    result = build_spatial_scene(
        tmp_path, "House", "build house", engine, None, swarm, task["task_id"],
    )
    assert result["created_objects"] >= 20
    assert result["region_status"] == "complete"
    region = next(item for item in swarm.list_region_work() if item["region_id"] == result["region_id"])
    assert region["status"] == "complete" and region["progress"] == 100
    assert not any(row["region_id"] == result["region_id"] for row in swarm.region_leases())
    # The unrelated in-flight lease is preserved untouched.
    assert any(row["region_id"] == "api-region" for row in swarm.region_leases())


def test_house_interpretation_applies_dimensions_materials_and_rejects_unsupported(tmp_path):
    engine = SpatialEngine(tmp_path)
    result = build_spatial_scene(tmp_path, "BrickHouse", "Build a 10x8 brick house", engine)
    objects = {obj["name"]: obj for obj in result["scene_snapshot"]["objects"]}
    foundation = objects["BrickHouse_Foundation"]
    assert foundation["scale"][0] == pytest.approx(5.25, abs=0.01)
    assert foundation["scale"][2] == pytest.approx(4.2667, abs=0.01)
    back_wall = objects["BrickHouse_BackWall"]
    assert back_wall["material"]["base_color"][0] > back_wall["material"]["base_color"][1]
    with pytest.raises(ValueError, match="Unsupported construction request"):
        build_spatial_scene(tmp_path, "Ship", "Build a spaceship", engine)
    with pytest.raises(ValueError, match="Ambiguous construction request"):
        build_spatial_scene(tmp_path, "Thing", "Build something", engine)
    with pytest.raises(ValueError, match="between 2 and 20 meters"):
        build_spatial_scene(tmp_path, "Huge", "Build a 40x40 house", engine)
    assert len(engine.snapshot()["scene"]["objects"]) == result["created_objects"]
