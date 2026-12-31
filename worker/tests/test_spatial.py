from pathlib import Path
import pytest
from jarvis_worker.spatial import SpatialEngine

def test_create_and_transform_scene(tmp_path):
    engine=SpatialEngine(tmp_path)
    obj=engine.operation({"operation":"create_primitive","type":"sphere","name":"Head",
        "parameters":{"radius":[1,2,1]},"transform":{"position":[0,1,0]}})
    assert obj["name"]=="Head"
    updated=engine.operation({"operation":"transform","object_id":obj["id"],
        "transform":{"position":[1,2,3]}})
    assert updated["transform"]["position"]==[1,2,3]

def test_reject_unknown_primitive(tmp_path):
    engine=SpatialEngine(tmp_path)
    with pytest.raises(ValueError):
        engine.operation({"operation":"create_primitive","type":"arbitrary_code"})

def test_nano_build_records_workers_and_components(tmp_path):
    engine=SpatialEngine(tmp_path)
    result=engine.build_demo("Build a humanoid blockout")
    assert result["created"]==9
    snap=engine.snapshot()
    assert len(snap["scene"]["objects"])==9
    assert {e["worker"] for e in snap["recent_events"]} >= {"surveyor","structural_builder","skin_workers","detail_workers","inspector"}

def test_scene_persists(tmp_path):
    engine=SpatialEngine(tmp_path)
    engine.build_demo("Build")
    reopened=SpatialEngine(tmp_path)
    assert len(reopened.snapshot()["scene"]["objects"])==9


def test_spatial_revisions_and_exported_provenance_survive_restart(tmp_path):
    import json
    import struct
    from jarvis_worker.spatial.export import export_scene

    engine = SpatialEngine(tmp_path)
    created = engine.operation({
        "operation": "create_primitive", "type": "cube", "name": "VersionedPart",
        "parameters": {"size": [0.5, 0.5, 0.5]},
        "transform": {"position": [1, 2, 3]}, "region": "world/0/0/0", "worker": "geometry",
    })
    assert created["revision"] == 1
    assert created["owner"] == "geometry"
    first_version = engine.snapshot()["scene"]["version"]
    updated = engine.operation({
        "operation": "transform", "object_id": created["id"],
        "transform": {"position": [2, 2, 3]}, "worker": "spatial_editor",
    })
    assert updated["revision"] == 2
    assert updated["updated_by"] == "spatial_editor"
    assert engine.snapshot()["scene"]["version"] == first_version + 1

    reopened = SpatialEngine(tmp_path)
    obj = reopened.snapshot()["scene"]["objects"][0]
    assert obj["id"] == created["id"]
    assert obj["revision"] == 2
    target = tmp_path / "versioned.glb"
    export_scene(reopened.snapshot()["scene"], target)
    assert list(tmp_path.glob(".*.tmp")) == []
    data = target.read_bytes()
    json_length = struct.unpack_from("<I", data, 12)[0]
    document = json.loads(data[20:20 + json_length].decode().strip())
    assert document["extras"]["scene_id"] == "main"
    assert document["extras"]["scene_version"] == reopened.snapshot()["scene"]["version"]
    assert document["nodes"][0]["extras"]["id"] == created["id"]
    assert document["nodes"][0]["extras"]["region"] == "world/0/0/0"
    assert document["nodes"][0]["extras"]["revision"] == 2
    assert document["nodes"][0]["extras"]["owner"] == "geometry"

def test_concurrent_scene_writes_are_serialized_and_persisted(tmp_path):
    from concurrent.futures import ThreadPoolExecutor
    engine = SpatialEngine(tmp_path)

    def add(index):
        return engine.operation({
            "operation": "create_primitive",
            "type": "cube",
            "name": f"Part-{index}",
            "parameters": {"size": [0.2, 0.2, 0.2]},
        })

    with ThreadPoolExecutor(max_workers=8) as pool:
        list(pool.map(add, range(40)))

    snapshot = engine.snapshot()
    assert len(snapshot["scene"]["objects"]) == 40
    reopened = SpatialEngine(tmp_path)
    assert len(reopened.snapshot()["scene"]["objects"]) == 40


def test_swarm_run_task_is_idempotent(tmp_path):
    from jarvis_worker.swarm.runtime import SwarmRuntime

    runtime = SwarmRuntime(tmp_path)
    task = runtime.create_task("Build a small character")
    first = runtime.run_task(task["task_id"])
    message_count = len(runtime.messages(task["task_id"]))
    memory_counts = {
        agent["agent_id"]: len(runtime.memory(agent["agent_id"])["entries"])
        for agent in runtime.agents()
    }

    second = runtime.run_task(task["task_id"])

    assert first["status"] == "review"
    assert second["status"] == "review"
    assert len(runtime.messages(task["task_id"])) == message_count
    assert {
        agent["agent_id"]: len(runtime.memory(agent["agent_id"])["entries"])
        for agent in runtime.agents()
    } == memory_counts


def test_concurrent_swarm_run_executes_task_once(tmp_path):
    from concurrent.futures import ThreadPoolExecutor
    from jarvis_worker.swarm.runtime import SwarmRuntime

    runtime = SwarmRuntime(tmp_path)
    task = runtime.create_task("Build a small character")

    with ThreadPoolExecutor(max_workers=6) as pool:
        results = list(pool.map(lambda _: runtime.run_task(task["task_id"]), range(6)))

    assert all(result["status"] == "review" for result in results)
    assert len(runtime.messages(task["task_id"])) == len(task["subtasks"]) + 1
    assert len(runtime.memory("design")["entries"]) == 1


def test_scene_object_limit_prevents_unbounded_growth(tmp_path):
    from jarvis_worker.spatial.engine import MAX_SCENE_OBJECTS

    engine = SpatialEngine(tmp_path)
    engine.scene["objects"] = [{} for _ in range(MAX_SCENE_OBJECTS)]
    with pytest.raises(ValueError, match="Scene object limit reached"):
        engine.operation({
            "operation": "create_primitive",
            "type": "cube",
            "name": "Overflow",
            "parameters": {"size": [1, 1, 1]},
        })
    assert len(engine.scene["objects"]) == MAX_SCENE_OBJECTS


def test_loaded_scene_is_trimmed_to_object_limit(tmp_path):
    import json
    from jarvis_worker.spatial.engine import MAX_SCENE_OBJECTS

    spatial_dir = tmp_path / "spatial"
    spatial_dir.mkdir()
    (spatial_dir / "scene.json").write_text(json.dumps({
        "scene_id": "main",
        "version": 1,
        "objects": [{"name": f"Part-{i}"} for i in range(MAX_SCENE_OBJECTS + 20)],
    }))
    engine = SpatialEngine(tmp_path)
    scene = engine.snapshot()["scene"]["objects"]
    assert len(scene) == MAX_SCENE_OBJECTS
    assert scene[-1]["name"] == f"Part-{MAX_SCENE_OBJECTS + 19}"


@pytest.mark.parametrize("bad_scale", [[float("nan"), 1, 1], [1, float("inf"), 1], [1, 1, float("-inf")]])
def test_create_primitive_rejects_non_finite_scale(tmp_path, bad_scale):
    engine = SpatialEngine(tmp_path)
    with pytest.raises(ValueError, match="finite numbers"):
        engine.operation({
            "operation": "create_primitive",
            "type": "cube",
            "parameters": {"size": bad_scale},
        })
    assert engine.snapshot()["scene"]["objects"] == []


@pytest.mark.parametrize("bad_position", [[float("nan"), 0, 0], [0, float("inf"), 0]])
def test_create_primitive_rejects_non_finite_position(tmp_path, bad_position):
    engine = SpatialEngine(tmp_path)
    with pytest.raises(ValueError, match="finite numbers"):
        engine.operation({
            "operation": "create_primitive",
            "type": "cube",
            "transform": {"position": bad_position},
        })
    assert engine.snapshot()["scene"]["objects"] == []


def test_transform_rejects_non_finite_rotation_without_mutating_scene(tmp_path):
    engine = SpatialEngine(tmp_path)
    obj = engine.operation({"operation": "create_primitive", "type": "cube"})
    with pytest.raises(ValueError, match="finite numbers"):
        engine.operation({
            "operation": "transform",
            "object_id": obj["id"],
            "transform": {"rotation": [0, float("nan"), 0]},
        })
    current = engine.snapshot()["scene"]["objects"][0]
    assert current["transform"]["rotation"] == [0, 0, 0]


def test_geometry_vectors_are_clamped_to_safe_bounds(tmp_path):
    engine = SpatialEngine(tmp_path)
    obj = engine.operation({
        "operation": "create_primitive",
        "type": "cube",
        "parameters": {"size": [1000000, -200, 0]},
        "transform": {"position": [1e9, -1e9, 5], "rotation": [0, 999999, -999999]},
    })
    assert obj["scale"] == [100, 100, 0.001]
    assert obj["transform"]["position"] == [100000, -100000, 5]
    assert obj["transform"]["rotation"] == [0, 360000, -360000]


@pytest.mark.parametrize("bad_color", [[float("nan"), 0.5, 0.5], [0.5, float("inf"), 0.5], [0.5, 0.5, float("-inf"), 1]])
def test_material_rejects_non_finite_color_without_mutation(tmp_path, bad_color):
    engine = SpatialEngine(tmp_path)
    obj = engine.operation({"operation": "create_primitive", "type": "cube"})
    before = engine.snapshot()["scene"]["objects"][0]["material"]
    with pytest.raises(ValueError, match="finite numbers"):
        engine.operation({
            "operation": "assign_material",
            "object_id": obj["id"],
            "material": {"base_color": bad_color},
        })
    assert engine.snapshot()["scene"]["objects"][0]["material"] == before


@pytest.mark.parametrize("bad_roughness", [float("nan"), float("inf"), float("-inf"), True, "invalid"])
def test_material_rejects_invalid_roughness_without_mutation(tmp_path, bad_roughness):
    engine = SpatialEngine(tmp_path)
    obj = engine.operation({"operation": "create_primitive", "type": "cube"})
    before = engine.snapshot()["scene"]["objects"][0]["material"]
    with pytest.raises(ValueError, match="roughness"):
        engine.operation({
            "operation": "assign_material",
            "object_id": obj["id"],
            "material": {"roughness": bad_roughness},
        })
    assert engine.snapshot()["scene"]["objects"][0]["material"] == before


def test_material_values_are_clamped_to_renderable_range(tmp_path):
    engine = SpatialEngine(tmp_path)
    obj = engine.operation({"operation": "create_primitive", "type": "cube"})
    updated = engine.operation({
        "operation": "assign_material",
        "object_id": obj["id"],
        "material": {"base_color": [-2, 0.5, 3, 1.5], "roughness": 4},
    })
    assert updated["material"] == {"base_color": [0.0, 0.5, 1.0, 1.0], "roughness": 1.0}


def test_material_rejects_non_object_payload(tmp_path):
    engine = SpatialEngine(tmp_path)
    obj = engine.operation({"operation": "create_primitive", "type": "cube"})
    with pytest.raises(ValueError, match="Invalid material"):
        engine.operation({
            "operation": "assign_material",
            "object_id": obj["id"],
            "material": ["not", "an", "object"],
        })



def test_operation_rejects_non_object_payload(tmp_path):
    engine = SpatialEngine(tmp_path)
    with pytest.raises(ValueError, match="Invalid operation"):
        engine.operation(["not", "an", "operation"])


def test_malformed_saved_objects_do_not_crash_object_lookup(tmp_path):
    import json

    spatial_dir = tmp_path / "spatial"
    spatial_dir.mkdir()
    (spatial_dir / "scene.json").write_text(json.dumps({
        "scene_id": "main",
        "version": 1,
        "objects": [None, "invalid", {"name": "LegacyWithoutId"}],
    }))
    engine = SpatialEngine(tmp_path)
    with pytest.raises(ValueError, match="Object not found"):
        engine.operation({"operation": "rename", "object_id": "missing", "name": "Safe"})


def test_invalid_transform_does_not_repair_or_mutate_existing_transform(tmp_path):
    engine = SpatialEngine(tmp_path)
    obj = engine.operation({"operation": "create_primitive", "type": "cube"})
    obj["transform"] = "corrupt"
    before = engine.snapshot()["scene"]["objects"][0]["transform"]
    with pytest.raises(ValueError, match="finite numbers"):
        engine.operation({
            "operation": "transform",
            "object_id": obj["id"],
            "transform": {"position": [0, float("nan"), 0]},
        })
    assert engine.snapshot()["scene"]["objects"][0]["transform"] == before


def test_demo_build_checks_capacity_before_mutating_scene(tmp_path):
    from jarvis_worker.spatial.engine import MAX_SCENE_OBJECTS

    engine = SpatialEngine(tmp_path)
    engine.scene["objects"] = [
        {"id": str(i), "name": f"Existing-{i}"}
        for i in range(MAX_SCENE_OBJECTS - 8)
    ]
    before_objects = engine.snapshot()["scene"]["objects"]
    before_events = engine.snapshot()["recent_events"]
    with pytest.raises(ValueError, match="free object slots"):
        engine.build_demo("Build")
    assert engine.snapshot()["scene"]["objects"] == before_objects
    assert engine.snapshot()["recent_events"] == before_events


def test_spatial_glb_export_contains_editable_objects_and_materials(tmp_path):
    import json
    import struct
    from jarvis_worker.spatial import SpatialEngine
    from jarvis_worker.spatial.export import export_scene

    engine = SpatialEngine(tmp_path)
    engine.operation({"operation": "create_primitive", "type": "cube", "name": "Desk",
                      "parameters": {"size": [1.2, 0.2, 0.6]},
                      "transform": {"position": [0, 1, 0], "rotation": [0, 15, 0]}})
    engine.operation({"operation": "create_primitive", "type": "sphere", "name": "Lamp",
                      "parameters": {"radius": [0.2, 0.2, 0.2]},
                      "transform": {"position": [0.4, 1.4, 0]}})
    target = tmp_path / "scene.glb"
    report = export_scene(engine.snapshot()["scene"], target)
    data = target.read_bytes()
    magic, version, total = struct.unpack_from("<III", data, 0)
    json_length, json_type = struct.unpack_from("<II", data, 12)
    document = json.loads(data[20:20 + json_length].decode().strip())
    assert magic == 0x46546C67 and version == 2 and total == len(data)
    assert json_type == 0x4E4F534A
    assert report["objects"] == 2
    assert len(document["nodes"]) == 2
    assert len(document["meshes"]) == 2
    assert len(document["materials"]) == 2
    assert all("POSITION" in mesh["primitives"][0]["attributes"] for mesh in document["meshes"])
    assert all("NORMAL" in mesh["primitives"][0]["attributes"] for mesh in document["meshes"])
    assert all("indices" in mesh["primitives"][0] for mesh in document["meshes"])


def test_transform_supports_scale_and_duplicate_preserves_material(tmp_path):
    engine = SpatialEngine(tmp_path)
    obj = engine.operation({
        "operation": "create_primitive", "type": "sphere", "name": "Lamp",
        "parameters": {"radius": [0.2, 0.3, 0.2]},
        "transform": {"position": [1, 2, 3], "rotation": [0, 0, 0]},
    })
    engine.operation({
        "operation": "assign_material", "object_id": obj["id"],
        "material": {"base_color": [0.8, 0.2, 0.1, 1], "roughness": 0.25},
    })
    scaled = engine.operation({
        "operation": "transform", "object_id": obj["id"],
        "transform": {"scale": [0.4, 0.5, 0.6], "rotation": [0, 45, 0]},
    })
    assert scaled["scale"] == [0.4, 0.5, 0.6]
    assert scaled["transform"]["rotation"] == [0, 45, 0]
    clone = engine.operation({
        "operation": "duplicate", "object_id": obj["id"], "name": "Lamp Copy",
    })
    assert clone["id"] != obj["id"] and clone["name"] == "Lamp Copy"
    assert clone["scale"] == [0.4, 0.5, 0.6]
    assert clone["material"] == {"base_color": [0.8, 0.2, 0.1, 1], "roughness": 0.25}
    assert len(engine.snapshot()["scene"]["objects"]) == 2
    with pytest.raises(ValueError, match="finite numbers"):
        engine.operation({
            "operation": "transform", "object_id": obj["id"],
            "transform": {"scale": [1, float("nan"), 1]},
        })
    with pytest.raises(ValueError, match="Object not found"):
        engine.operation({"operation": "duplicate", "object_id": "missing"})


def test_explicit_null_vectors_and_invalid_duplicate_transform_are_rejected(tmp_path):
    engine = SpatialEngine(tmp_path)
    obj = engine.operation({
        "operation": "create_primitive", "type": "cube", "name": "Root",
        "parameters": {"size": [1, 1, 1]},
    })
    before = engine.snapshot()["scene"]
    with pytest.raises(ValueError, match="Invalid position"):
        engine.operation({
            "operation": "create_primitive", "type": "cube", "name": "BadNull",
            "transform": {"position": None},
        })
    with pytest.raises(ValueError, match="Invalid position"):
        engine.operation({
            "operation": "transform", "object_id": obj["id"],
            "transform": {"position": None},
        })
    with pytest.raises(ValueError, match="Invalid scale"):
        engine.operation({
            "operation": "transform", "object_id": obj["id"],
            "transform": {"scale": None},
        })
    with pytest.raises(ValueError, match="Invalid transform"):
        engine.operation({
            "operation": "duplicate", "object_id": obj["id"], "transform": "corrupt",
        })
    with pytest.raises(ValueError, match="Invalid scale"):
        engine.operation({
            "operation": "duplicate", "object_id": obj["id"], "scale": None,
        })
    assert engine.snapshot()["scene"] == before


def test_object_names_require_explicit_nonempty_values_but_keep_omitted_default(tmp_path):
    engine = SpatialEngine(tmp_path)
    default_named = engine.operation({"operation": "create_primitive", "type": "cube"})
    assert default_named["name"] == "Object"
    for invalid_name in ("", "   ", None, "Bad\x00Name", "Bad\nName"):
        with pytest.raises(ValueError, match="Object name"):
            engine.operation({
                "operation": "create_primitive", "type": "cube", "name": invalid_name,
            })
    for payload in (
        {"operation": "rename", "object_id": default_named["id"], "name": ""},
        {"operation": "rename", "object_id": default_named["id"]},
        {"operation": "rename", "object_id": default_named["id"], "name": "Bad\x00Name"},
    ):
        with pytest.raises(ValueError, match="Object name"):
            engine.operation(payload)
    assert engine.snapshot()["scene"]["objects"][0]["name"] == "Object"


def test_set_parent_requires_explicit_parent_field_and_material_normalizes_alpha(tmp_path):
    engine = SpatialEngine(tmp_path)
    parent = engine.operation({"operation": "create_primitive", "type": "cube", "name": "Parent"})
    child = engine.operation({"operation": "create_primitive", "type": "cube", "name": "Child"})
    with pytest.raises(ValueError, match="required"):
        engine.operation({"operation": "set_parent", "object_id": child["id"]})
    linked = engine.operation({
        "operation": "set_parent", "object_id": child["id"], "parent": parent["id"],
    })
    assert linked["parent"] == parent["id"]
    unlinked = engine.operation({
        "operation": "set_parent", "object_id": child["id"], "parent": None,
    })
    assert unlinked["parent"] is None
    material = engine.operation({
        "operation": "assign_material", "object_id": child["id"],
        "material": {"base_color": [1, 0, 0], "roughness": 0.5},
    })
    assert material["material"]["base_color"] == [1.0, 0.0, 0.0, 1.0]


@pytest.mark.parametrize("mutation,message", [
    ({"type": "mesh"}, "unsupported primitive type"),
    ({"transform": {"position": None, "rotation": [0, 0, 0]}}, "Invalid position"),
    ({"transform": {"position": [0, 0, 0], "rotation": None}}, "Invalid rotation"),
    ({"scale": [-1, 1, 1]}, "Invalid scale"),
    ({"material": {"base_color": [1, 0], "roughness": 0.5}}, "material color"),
    ({"material": {"base_color": [1, 0, 0, 1], "roughness": 2}}, "material roughness"),
])
def test_export_rejects_malformed_objects_instead_of_dropping_or_defaulting(tmp_path, mutation, message):
    from jarvis_worker.spatial.export import export_scene

    obj = {
        "id": "part-1", "name": "Part", "type": "cube", "scale": [1, 1, 1],
        "transform": {"position": [0, 0, 0], "rotation": [0, 0, 0]},
        "material": {"base_color": [1, 0, 0, 1], "roughness": 0.5},
    }
    obj.update(mutation)
    with pytest.raises(ValueError, match=message):
        export_scene({"objects": [obj]}, tmp_path / "bad.glb")
    assert list(tmp_path.glob("*.glb")) == []


def test_transaction_rolls_back_memory_when_final_save_fails(tmp_path, monkeypatch):
    engine = SpatialEngine(tmp_path)
    engine.operation({"operation": "create_primitive", "type": "cube", "name": "Keep"})
    before = engine.snapshot()

    def failing_save():
        raise OSError("simulated disk failure")

    monkeypatch.setattr(engine, "_save", failing_save)
    with pytest.raises(OSError, match="simulated disk failure"):
        engine.transaction(lambda: engine.operation({
            "operation": "create_primitive", "type": "cube", "name": "Lost",
        }))
    assert engine.snapshot()["scene"] == before["scene"]
    assert engine.snapshot()["recent_events"] == before["recent_events"]
