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


def test_planner_house_precedence_and_multi_storey_partitions(tmp_path):
    from jarvis_worker.agent import plan_spatial_scene

    house = plan_spatial_scene("Build a house with a garage and 3 bedrooms")
    assert house["preset"] == "house"
    assert house["floors"] == 1 and house["rooms"] == 3
    names = [spec["name"] for spec in house["specs"]]
    assert len(names) == 36
    assert any(name.startswith("Garage") for name in names)
    assert "GarageDoor" in names and "Workbench" not in names
    assert "RoomPartition1Back" in names
    assert "RoomPartition2Front" in names

    for floors, preset in ((3, "house_3_storey"), (6, "house_6_storey")):
        planned = plan_spatial_scene(f"Build a {floors}-storey house with 4 bedrooms")
        assert planned["preset"] == preset
        assert planned["floors"] == floors and planned["rooms"] == 4
        labels = [spec["name"] for spec in planned["specs"]]
        for level in range(1, floors - 1):
            assert any(label.startswith(f"Level{level}") for label in labels)
        assert any(label.startswith("Upper") for label in labels)
        assert "RoofLeft" in labels
        assert any(label == "RoomPartition1Back" for label in labels)
        assert any(label.startswith("UpperRoomPartition1") for label in labels)

    with pytest.raises(ValueError, match="1 to 8 rooms"):
        plan_spatial_scene("Build a house with 9 bedrooms")
    with pytest.raises(ValueError, match="1 to 6 floors"):
        plan_spatial_scene("Build a 7-storey house")

    # Three storeys round-trips through geometry validation and GLB export.
    engine = SpatialEngine(tmp_path)
    result = build_spatial_scene(tmp_path, "TallHouse", "Build a 3-storey house with 4 bedrooms", engine)
    assert result["preset"] == "house_3_storey"
    labels = [obj["name"] for obj in result["scene_snapshot"]["objects"]]
    assert len(labels) == result["created_objects"]
    assert any("Level1" in label for label in labels) and any("Upper" in label for label in labels)

    garage = build_spatial_scene(
        tmp_path / "garage", "GarageHouse", "Build a house with a garage", SpatialEngine(tmp_path / "garage")
    )
    assert garage["preset"] == "house"
    garage_names = [obj["name"] for obj in garage["scene_snapshot"]["objects"]]
    assert len(garage_names) == garage["created_objects"] == 32
    assert any(name.endswith("_GarageDoor") for name in garage_names)
    assert len(_glb_document(tmp_path / "garage" / garage["glb_path"])["nodes"]) == 32
    assert max(obj["transform"]["position"][1] for obj in result["scene_snapshot"]["objects"]) > 8.0
    doc = _glb_document(tmp_path / result["glb_path"])
    assert len(doc["nodes"]) == result["created_objects"]


def test_planner_variants_room_phrases_many_objects_and_unsupported_customizations():
    from jarvis_worker.agent import plan_spatial_scene

    small = plan_spatial_scene("small house")
    normal = plan_spatial_scene("house")
    large = plan_spatial_scene("large house")
    assert small["preset"] == normal["preset"] == large["preset"] == "house"
    def foundation_size(planned):
        return next(spec["size"] for spec in planned["specs"] if spec["name"] == "Foundation")
    assert foundation_size(small)[0] < foundation_size(normal)[0] < foundation_size(large)[0]
    assert foundation_size(small)[2] < foundation_size(normal)[2] < foundation_size(large)[2]

    for phrase in ("house with multiple rooms", "house with several bedrooms"):
        planned = plan_spatial_scene(phrase)
        assert planned["preset"] == "house" and planned["rooms"] == 3

    many = plan_spatial_scene("scene containing many objects")
    assert many["preset"] == "many_objects"
    assert len(many["specs"]) == 48
    assert len({spec["name"] for spec in many["specs"]}) == 48

    for shape in ("Build an irregular building", "L-shaped house"):
        with pytest.raises(ValueError, match="Unsupported building shape"):
            plan_spatial_scene(shape)
    with pytest.raises(ValueError, match="custom equipment"):
        plan_spatial_scene("laboratory with custom equipment")


def test_planner_natural_language_arrangements_round_trip(tmp_path):
    from jarvis_worker.agent import plan_spatial_scene

    grid = plan_spatial_scene("Arrange 6 cubes in a grid")
    assert grid["preset"] == "custom_arrangement"
    assert len(grid["specs"]) == 6
    assert {spec["type"] for spec in grid["specs"]} == {"cube"}
    assert len({spec["position"][0] for spec in grid["specs"]}) == 3
    assert len({spec["position"][2] for spec in grid["specs"]}) == 2
    assert len({tuple(spec["color"]) for spec in grid["specs"]}) > 1

    stack = plan_spatial_scene("Create 4 spheres and stack them as a tower")
    heights = [spec["position"][1] for spec in stack["specs"]]
    assert heights == sorted(heights) and len(set(heights)) == 4
    assert {spec["type"] for spec in stack["specs"]} == {"sphere"}

    row = plan_spatial_scene("Place 5 cylinders in a row")
    xs = [spec["position"][0] for spec in row["specs"]]
    assert len(xs) == 5 and xs == sorted(xs) and len(set(xs)) == 5
    assert {spec["type"] for spec in row["specs"]} == {"cylinder"}
    assert all(spec["rotation"] == [0, 0, 0] and spec["roughness"] == pytest.approx(0.58)
               for spec in row["specs"])

    with pytest.raises(ValueError, match="1 to 32"):
        plan_spatial_scene("Arrange 33 cubes")

    engine = SpatialEngine(tmp_path)
    result = build_spatial_scene(tmp_path, "Grid", "Arrange 6 boxes in a grid", engine)
    assert result["created_objects"] == 6
    assert len(engine.snapshot()["scene"]["objects"]) == 6
    assert len(_glb_document(tmp_path / result["glb_path"])["nodes"]) == 6


def test_custom_objects_rotation_roughness_and_parent_hierarchy_round_trip(tmp_path):
    from jarvis_worker.agent import plan_spatial_scene, validate_scene_geometry
    from jarvis_worker.spatial.export import validate_glb

    engine = SpatialEngine(tmp_path)
    objects = [
        {"name": "Door", "type": "cube", "position": [2, 1, 0], "size": [0.6, 1.2, 0.1],
         "rotation": [0, 90, 0], "roughness": 0.25, "parent": "Frame"},
        {"name": "Frame", "type": "cube", "position": [1, 1, 0], "size": [1.0, 1.4, 0.2],
         "rotation": [0, 45, 0], "roughness": 0.9},
        {"name": "Handle", "type": "sphere", "position": [2, 1, 0.2], "size": [0.1, 0.1, 0.1],
         "parent": "Door"},
    ]
    planned = plan_spatial_scene("A custom doorway", objects)
    assert [spec["name"] for spec in planned["specs"]] == ["Frame", "Door", "Handle"]
    assert "parent" not in planned["specs"][0]
    assert planned["specs"][1]["parent"] == "Frame"
    assert planned["specs"][2]["parent"] == "Door"
    assert planned["specs"][1]["rotation"] == [0, 90, 0]
    assert planned["specs"][1]["roughness"] == pytest.approx(0.25)

    result = build_spatial_scene(tmp_path, "Entry", "A custom doorway", engine, objects)
    snapshot = result["scene_snapshot"]
    assert validate_scene_geometry(snapshot, "custom_local_model_layout")["objects"] == 3
    by_name = {obj["name"]: obj for obj in snapshot["objects"]}
    assert by_name["Entry_Door"]["parent"] == by_name["Entry_Frame"]["id"]
    assert by_name["Entry_Handle"]["parent"] == by_name["Entry_Door"]["id"]
    assert by_name["Entry_Frame"].get("parent") is None
    assert by_name["Entry_Frame"]["material"]["roughness"] == pytest.approx(0.9)
    assert by_name["Entry_Door"]["material"]["roughness"] == pytest.approx(0.25)
    assert by_name["Entry_Door"]["transform"]["rotation"] == [0, 90, 0]

    report = validate_glb(tmp_path / result["glb_path"], expected_objects=3)
    assert report["objects"] == 3
    doc = _glb_document(tmp_path / result["glb_path"])
    assert doc["scenes"][0]["nodes"] == [0]
    frame, door, handle = doc["nodes"]
    assert frame["name"] == "Entry_Frame" and frame["children"] == [1]
    assert door["name"] == "Entry_Door" and door["children"] == [2]
    assert "children" not in handle
    assert frame["translation"] == pytest.approx([1.0, 1.0, 0.0], abs=1e-5)
    assert door["translation"] == pytest.approx([0.70710678, 0.0, 0.70710678], abs=1e-5)
    assert door["scale"] == pytest.approx([0.6, 1.2 / 1.4, 0.5], abs=1e-5)
    assert door["rotation"] == pytest.approx([0.0, 0.38268343, 0.0, 0.92387953], abs=1e-5)
    assert handle["translation"] == pytest.approx([-2.0, 0.0, 0.0], abs=1e-5)
    assert handle["scale"] == pytest.approx([0.1 / 0.6, 0.1 / 1.2, 1.0], abs=1e-5)
    assert handle["rotation"] == pytest.approx([0.0, -0.70710678, 0.0, 0.70710678], abs=1e-5)

    # Corrupt hierarchies are rejected by planning, scene validation and export.
    for bad, message in (
        ([{"name": "A", "parent": "Missing"}], "parent not found"),
        ([{"name": "A", "parent": "A"}], "own parent"),
        ([{"name": "A", "parent": "B"}, {"name": "B", "parent": "A"}], "cycle"),
        ([{"name": "A", "parent": 7}], "Invalid custom object parent"),
        ([{"name": "A", "parent": "  "}], "Invalid custom object parent"),
        ([{"name": "Dup", "type": "cube"}, {"name": "Dup", "type": "cube"},
          {"name": "C", "parent": "Dup"}], "Ambiguous custom object parent"),
    ):
        with pytest.raises(ValueError, match=message):
            plan_spatial_scene("custom", bad)

    corrupt = json.loads(json.dumps(snapshot))
    corrupt["objects"][1]["parent"] = "missing-parent-id"
    with pytest.raises(ValueError, match="missing parent"):
        validate_scene_geometry(corrupt, "custom_local_model_layout")
    from jarvis_worker.spatial.export import export_scene
    with pytest.raises(ValueError, match="missing parent"):
        export_scene(corrupt, tmp_path / "bad_parent.glb")

    restart = SpatialEngine(tmp_path)
    restored = restart.snapshot()["scene"]
    assert restored["objects"][1]["parent"] == restored["objects"][0]["id"]


def test_scene_engine_parent_operations_maintain_hierarchy_consistency(tmp_path):
    engine = SpatialEngine(tmp_path)
    first = engine.operation({"operation": "create_primitive", "type": "cube", "name": "Post",
                              "parameters": {"size": [0.2, 1, 0.2]}})
    second = engine.operation({"operation": "create_primitive", "type": "cube", "name": "Sign",
                               "parameters": {"size": [0.6, 0.4, 0.1]}})
    with pytest.raises(ValueError, match="own parent"):
        engine.operation({"operation": "set_parent", "object_id": first["id"], "parent": first["id"]})
    with pytest.raises(ValueError, match="not found"):
        engine.operation({"operation": "set_parent", "object_id": first["id"], "parent": "missing"})
    with pytest.raises(ValueError, match="Invalid parent reference"):
        engine.operation({"operation": "set_parent", "object_id": first["id"], "parent": 5})
    linked = engine.operation({"operation": "set_parent", "object_id": second["id"],
                               "parent": first["id"], "worker": "geometry"})
    assert linked["parent"] == first["id"]
    assert linked["updated_by"] == "geometry"
    with pytest.raises(ValueError, match="cycle"):
        engine.operation({"operation": "set_parent", "object_id": first["id"], "parent": second["id"]})
    assert engine.snapshot()["scene"]["objects"][0]["parent"] is None
    engine.operation({"operation": "delete", "object_id": first["id"]})
    remaining = engine.snapshot()["scene"]["objects"]
    assert len(remaining) == 1 and remaining[0]["id"] == second["id"]
    assert remaining[0]["parent"] is None

    # Project snapshots reject self, missing and cyclic parent references.
    base = engine.snapshot()["scene"]["objects"][0]
    for parent, message in (("child-id", "own parent"), ("ghost", "missing parent")):
        corrupt = {"scene_id": "main", "version": 1,
                   "objects": [{**base, "id": "child-id", "parent": parent}]}
        with pytest.raises(ValueError, match=message):
            engine.activate_project_scene("project-x", corrupt)
    cyclic = {"scene_id": "main", "version": 1, "objects": [
        {**base, "id": "a-id", "parent": "b-id"},
        {**base, "id": "b-id", "parent": "a-id"},
    ]}
    with pytest.raises(ValueError, match="cycle"):
        engine.activate_project_scene("project-x", cyclic)
    assert engine.snapshot()["scene"]["objects"][0]["id"] == second["id"]


def test_glb_validator_rejects_structural_corruption(tmp_path):
    from jarvis_worker.spatial.export import validate_glb

    engine = SpatialEngine(tmp_path)
    result = build_spatial_scene(tmp_path, "Valid", "build a workshop", engine)
    source = tmp_path / result["glb_path"]
    expected = result["created_objects"]
    validated = validate_glb(source, expected_objects=expected)
    assert validated["objects"] == expected and validated["has_uvs"] is True
    with pytest.raises(ValueError, match="does not match expected"):
        validate_glb(source, expected_objects=expected + 1)

    raw = source.read_bytes()
    json_length = struct.unpack_from("<I", raw, 12)[0]
    rest = raw[20 + json_length:]

    def rewrite(mutate, name):
        document = json.loads(raw[20:20 + json_length].decode("utf-8").strip())
        mutate(document)
        chunk = json.dumps(document, separators=(",", ":"), ensure_ascii=False).encode("utf-8")
        while len(chunk) % 4:
            chunk += b" "
        total = 12 + 8 + len(chunk) + len(rest)
        target = tmp_path / name
        target.write_bytes(raw[:4] + struct.pack("<II", 2, total)
                           + struct.pack("<II", len(chunk), 0x4E4F534A) + chunk + rest)
        return target

    bad_magic = tmp_path / "bad_magic.glb"
    bad_magic.write_bytes(b"xxxx" + raw[4:])
    with pytest.raises(ValueError, match="magic"):
        validate_glb(bad_magic)
    truncated = tmp_path / "truncated.glb"
    truncated.write_bytes(raw[:-4])
    with pytest.raises(ValueError, match="length"):
        validate_glb(truncated)

    def bad_uv(doc):
        primitive = doc["meshes"][0]["primitives"][0]
        primitive["attributes"]["TEXCOORD_0"] = primitive["attributes"]["POSITION"]

    def bad_accessor(doc):
        doc["accessors"][0]["byteOffset"] = 3

    def bad_material(doc):
        doc["materials"][0]["pbrMetallicRoughness"]["baseColorFactor"] = [2.0, 0.0, 0.0, 1.0]

    def bad_roughness(doc):
        doc["materials"][0]["pbrMetallicRoughness"]["roughnessFactor"] = -0.5

    def bad_buffer(doc):
        doc["buffers"][0]["byteLength"] += 400

    def bad_mesh(doc):
        doc["meshes"][0]["primitives"][0]["material"] = 999

    def self_child(doc):
        doc["nodes"][0]["children"] = [0]

    def cycle(doc):
        doc["nodes"][0]["children"] = [1]
        doc["nodes"][1]["children"] = [0]
        doc["scenes"][0]["nodes"] = [0]

    def multiple_parents(doc):
        doc["nodes"][0]["children"] = [1]
        doc["nodes"][2]["children"] = [1]
        doc["scenes"][0]["nodes"] = [0, 2]

    def orphan(doc):
        doc["scenes"][0]["nodes"] = [0]

    def non_positive_scale(doc):
        doc["nodes"][0]["scale"] = [0.0, 1.0, 1.0]

    for mutate, name, message in (
        (bad_uv, "bad_uv.glb", "texture coordinates"),
        (bad_accessor, "bad_accessor.glb", "aligned"),
        (bad_material, "bad_material.glb", "base color"),
        (bad_roughness, "bad_roughness.glb", "roughness"),
        (bad_buffer, "bad_buffer.glb", "BIN chunk"),
        (bad_mesh, "bad_mesh.glb", "invalid material"),
        (self_child, "self_child.glb", "invalid children"),
        (cycle, "cycle.glb", "cycle"),
        (multiple_parents, "multiple_parents.glb", "multiple parents"),
        (orphan, "orphan.glb", "orphaned nodes"),
        (non_positive_scale, "non_positive_scale.glb", "non-positive scale"),
    ):
        with pytest.raises(ValueError, match=message):
            validate_glb(rewrite(mutate, name))
