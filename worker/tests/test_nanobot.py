from jarvis_worker.spatial.nanobot import GeometryNanobotRuntime
import pytest


TRIANGLE = {"vertices": [[0, 0, 0], [1, 0, 0], [0, 1, 0]], "faces": [[0, 1, 2]]}
BOUNDS = {"min": [-1, -1, -1], "max": [2, 2, 2]}


def test_bot001_inspects_edits_and_persists_real_mesh_geometry(tmp_path):
    runtime = GeometryNanobotRuntime(tmp_path)
    imported = runtime.import_mesh("Triangle", TRIANGLE["vertices"], TRIANGLE["faces"])
    assert imported["inspection"]["vertex_count"] == 3
    assert imported["inspection"]["face_count"] == 1
    assert imported["inspection"]["boundary_edge_count"] == 3
    before = imported["geometry"]

    result = runtime.execute_split_face(
        imported["mesh_id"], face_index=0, expected_revision=1,
        position=[0, 0, 0], rotation=[0, 0, 0], bounds=BOUNDS,
    )

    assert result["revision"] == 2
    assert result["operation"]["bot_id"] == "BOT-001"
    assert result["operation"]["change"] == {
        "vertices_added": 1, "faces_replaced": 1, "faces_added": 3,
    }
    assert result["operation"]["before_sha256"] != result["operation"]["after_sha256"]
    assert result["inspection"]["vertex_count"] == 4
    assert result["inspection"]["face_count"] == 3
    assert result["inspection"]["valid_geometry"] is True
    assert before != runtime.get_mesh(imported["mesh_id"])["geometry"]

    reopened = GeometryNanobotRuntime(tmp_path).get_mesh(imported["mesh_id"])
    assert reopened["revision"] == 2
    assert reopened["geometry"]["vertices"][-1] == [1 / 3, 1 / 3, 0.0]
    assert reopened["operations"][-1]["status"] == "committed"


def test_bot001_failed_or_out_of_region_edit_leaves_mesh_unchanged(tmp_path):
    runtime = GeometryNanobotRuntime(tmp_path)
    imported = runtime.import_mesh("Triangle", TRIANGLE["vertices"], TRIANGLE["faces"])
    before = runtime.get_mesh(imported["mesh_id"])

    try:
        runtime.execute_split_face(
            imported["mesh_id"], face_index=0, expected_revision=1,
            position=[100, 0, 0], rotation=[0, 0, 0], bounds=BOUNDS,
        )
    except ValueError as exc:
        assert "outside" in str(exc)
    else:
        raise AssertionError("out-of-region edit unexpectedly succeeded")

    after = runtime.get_mesh(imported["mesh_id"])
    assert after == before


def test_bot001_rejects_stale_revision_without_mutation(tmp_path):
    runtime = GeometryNanobotRuntime(tmp_path)
    imported = runtime.import_mesh("Triangle", TRIANGLE["vertices"], TRIANGLE["faces"])
    try:
        runtime.execute_split_face(
            imported["mesh_id"], face_index=0, expected_revision=2,
            position=[0, 0, 0], rotation=[0, 0, 0], bounds=BOUNDS,
        )
    except ValueError as exc:
        assert "Revision conflict" in str(exc)
    else:
        raise AssertionError("stale revision unexpectedly succeeded")
    assert runtime.get_mesh(imported["mesh_id"])["revision"] == 1


def test_bot001_respects_rotated_world_work_bounds(tmp_path):
    runtime = GeometryNanobotRuntime(tmp_path)
    imported = runtime.import_mesh("Triangle", TRIANGLE["vertices"], TRIANGLE["faces"])
    # The local triangle is inside a box centered at x=0.5; a quarter-turn
    # around Z and translation move the target out of this world-space lease.
    try:
        runtime.execute_split_face(
            imported["mesh_id"], face_index=0, expected_revision=1,
            position=[10, 0, 0], rotation=[0, 0, 90],
            bounds={"min": [-1, -1, -1], "max": [2, 2, 2]},
        )
    except ValueError as exc:
        assert "outside" in str(exc)
    else:
        raise AssertionError("out-of-world-region edit unexpectedly succeeded")


def test_bot001_mesh_import_rejects_invalid_indices_and_nonfinite_vertices(tmp_path):
    runtime = GeometryNanobotRuntime(tmp_path)
    for vertices, faces in (
        (TRIANGLE["vertices"], [[0, 1, 9]]),
        ([[0, 0, 0], [1, 0, 0], [float("nan"), 1, 0]], [[0, 1, 2]]),
    ):
        try:
            runtime.import_mesh("bad", vertices, faces)
        except ValueError:
            pass
        else:
            raise AssertionError("invalid mesh unexpectedly imported")
    assert list(runtime.root.glob("*.json")) == []


def test_bot001_authenticated_worker_api_exposes_import_inspect_and_edit(tmp_path, monkeypatch):
    from fastapi.testclient import TestClient
    from jarvis_worker import main

    monkeypatch.setattr(main, "BOT001", GeometryNanobotRuntime(tmp_path))
    client = TestClient(main.app)
    imported = client.post("/api/v1/spatial/meshes", json={"name": "API triangle", **TRIANGLE})
    assert imported.status_code == 200
    mesh_id = imported.json()["mesh"]["mesh_id"]
    inspection = client.get(f"/api/v1/spatial/meshes/{mesh_id}/inspect")
    assert inspection.status_code == 200
    assert inspection.json()["bot_id"] == "BOT-001"
    edited = client.post(f"/api/v1/spatial/meshes/{mesh_id}/bot-001/split-face", json={
        "face_index": 0, "expected_revision": 1,
        "position": [0, 0, 0], "rotation": [0, 0, 0], "bounds": BOUNDS,
    })
    assert edited.status_code == 200
    assert edited.json()["revision"] == 2
    persisted = client.get(f"/api/v1/spatial/meshes/{mesh_id}")
    assert persisted.status_code == 200
    assert len(persisted.json()["mesh"]["geometry"]["vertices"]) == 4
    assert len(persisted.json()["mesh"]["geometry"]["faces"]) == 3


def test_bot001_obj_import_triangulates_faces_and_supports_negative_indices(tmp_path):
    runtime = GeometryNanobotRuntime(tmp_path)
    obj = """# quad, using relative OBJ indices
v 0 0 0
v 1 0 0
v 1 1 0
v 0 1 0
f -4 -3 -2 -1
"""
    mesh = runtime.import_obj("Quad", obj)
    assert mesh["inspection"]["vertex_count"] == 4
    assert mesh["inspection"]["face_count"] == 2
    assert mesh["geometry"]["faces"] == [[0, 1, 2], [0, 2, 3]]
    assert mesh["inspection"]["boundary_edge_count"] == 4


def test_bot001_obj_import_rejects_bad_indices_and_oversized_input(tmp_path):
    from jarvis_worker.spatial.nanobot import MAX_OBJ_BYTES

    runtime = GeometryNanobotRuntime(tmp_path)
    invalid = "v 0 0 0\nv 1 0 0\nv 0 1 0\nf 1 2 0\n"
    for source in (invalid, "x" * (MAX_OBJ_BYTES + 1)):
        try:
            runtime.import_obj("bad", source)
        except ValueError:
            pass
        else:
            raise AssertionError("invalid or oversized OBJ unexpectedly imported")
    assert runtime.snapshot()["mesh_count"] == 0


def test_bot001_exports_edited_geometry_as_obj_with_revision_hash(tmp_path):
    runtime = GeometryNanobotRuntime(tmp_path)
    mesh = runtime.import_obj("Triangle", "v 0 0 0\nv 1 0 0\nv 0 1 0\nf 1 2 3\n")
    runtime.execute_split_face(mesh["mesh_id"], face_index=0, expected_revision=1,
                               position=[0, 0, 0], rotation=[0, 0, 0], bounds=BOUNDS)
    source, report = runtime.export_obj(mesh["mesh_id"])
    assert report["revision"] == 2
    assert report["vertex_count"] == 4
    assert report["face_count"] == 3
    assert report["sha256"]
    assert source.count("\nv ") == 4
    assert source.count("\nf ") == 3


def test_bot001_rollback_restores_mesh_and_advances_revision(tmp_path):
    runtime = GeometryNanobotRuntime(tmp_path)
    mesh = runtime.import_obj("Triangle", "v 0 0 0\nv 1 0 0\nv 0 1 0\nf 1 2 3\n")
    original_geometry = mesh["geometry"]
    runtime.execute_split_face(mesh["mesh_id"], face_index=0, expected_revision=1,
                               position=[0, 0, 0], rotation=[0, 0, 0], bounds=BOUNDS)
    assert runtime.snapshot()["meshes"][0]["can_rollback"] is True

    result = runtime.rollback_latest(mesh["mesh_id"], expected_revision=2)
    restored = runtime.get_mesh(mesh["mesh_id"])
    assert result["revision"] == 3
    assert result["operation"]["type"] == "rollback"
    assert restored["geometry"] == original_geometry
    assert restored["revision"] == 3
    assert runtime.snapshot()["meshes"][0]["can_rollback"] is False


def test_bot001_rollback_rejects_stale_revision_and_second_rollback(tmp_path):
    runtime = GeometryNanobotRuntime(tmp_path)
    mesh = runtime.import_obj("Triangle", "v 0 0 0\nv 1 0 0\nv 0 1 0\nf 1 2 3\n")
    runtime.execute_split_face(mesh["mesh_id"], face_index=0, expected_revision=1,
                               position=[0, 0, 0], rotation=[0, 0, 0], bounds=BOUNDS)
    try:
        runtime.rollback_latest(mesh["mesh_id"], expected_revision=3)
    except ValueError as exc:
        assert "Revision conflict" in str(exc)
    else:
        raise AssertionError("stale rollback unexpectedly succeeded")
    runtime.rollback_latest(mesh["mesh_id"], expected_revision=2)
    try:
        runtime.rollback_latest(mesh["mesh_id"], expected_revision=3)
    except ValueError as exc:
        assert "No successful" in str(exc)
    else:
        raise AssertionError("second rollback unexpectedly succeeded")


def test_bot001_obj_export_and_rollback_routes_are_real_worker_operations(tmp_path, monkeypatch):
    from fastapi.testclient import TestClient
    from jarvis_worker import main

    monkeypatch.setattr(main, "BOT001", GeometryNanobotRuntime(tmp_path))
    client = TestClient(main.app)
    imported = client.post("/api/v1/spatial/meshes/obj", json={
        "name": "Route triangle", "obj": "v 0 0 0\nv 1 0 0\nv 0 1 0\nf 1 2 3\n",
    })
    assert imported.status_code == 200
    mesh = imported.json()["mesh"]
    edit = client.post(f"/api/v1/spatial/meshes/{mesh['mesh_id']}/bot-001/split-face", json={
        "face_index": 0, "expected_revision": 1,
        "position": [0, 0, 0], "rotation": [0, 0, 0], "bounds": BOUNDS,
    })
    assert edit.status_code == 200
    exported = client.get(f"/api/v1/spatial/meshes/{mesh['mesh_id']}/export.obj")
    assert exported.status_code == 200
    assert exported.headers["x-jarvis-mesh-revision"] == "2"
    assert exported.headers["x-jarvis-mesh-sha256"]
    assert exported.text.count("\nf ") == 3
    rollback = client.post(f"/api/v1/spatial/meshes/{mesh['mesh_id']}/bot-001/rollback", json={
        "expected_revision": 2,
    })
    assert rollback.status_code == 200
    assert rollback.json()["revision"] == 3


def test_transaction_rollback_never_erases_another_bots_committed_region(tmp_path):
    runtime = GeometryNanobotRuntime(tmp_path)
    mesh = runtime.import_mesh("Two regions", [
        [0, 0, 0], [1, 0, 0], [0, 1, 0],
        [5, 0, 0], [6, 0, 0], [5, 1, 0],
    ], [[0, 1, 2], [3, 4, 5]])
    bot_a = runtime.execute_split_face(mesh["mesh_id"], face_index=0, expected_revision=1,
        position=[0, 0, 0], rotation=[0, 0, 0], bounds={"min": [-1, -1, -1], "max": [2, 2, 2]})
    bot_b = runtime.execute_split_face(mesh["mesh_id"], face_index=3, expected_revision=2,
        position=[0, 0, 0], rotation=[0, 0, 0], bounds={"min": [4, -1, -1], "max": [7, 2, 2]})
    rolled = runtime.rollback_operation(mesh["mesh_id"], operation_id=bot_b["operation"]["operation_id"],
                                        expected_revision=3)
    mesh_after = runtime.get_mesh(mesh["mesh_id"])
    assert rolled["revision"] == 4
    assert mesh_after["geometry"]["faces"][:3] == [[0, 1, 6], [1, 2, 6], [2, 0, 6]]
    assert [3, 4, 5] in mesh_after["geometry"]["faces"]
    assert bot_a["operation"]["operation_id"] != bot_b["operation"]["operation_id"]


def test_ten_logical_bots_execute_real_operations_with_bounded_workers_and_restart(tmp_path):
    from jarvis_worker.swarm.nanobots import NanobotCoordinator, MAX_ACTIVE_WORKERS

    vertices = []
    faces = []
    for i in range(10):
        base = len(vertices)
        x = i * 3
        vertices.extend([[x, 0, 0], [x + 1, 0, 0], [x, 1, 0]])
        faces.append([base, base + 1, base + 2])
    geometry = GeometryNanobotRuntime(tmp_path)
    imported = geometry.import_mesh("Ten regions", vertices, faces)
    coordinator = NanobotCoordinator(tmp_path, geometry)
    run = coordinator.construct(imported["mesh_id"], face_ids=imported["geometry"]["face_ids"],
                                bot_count=10, bounds={"min": [-1, -1, -1], "max": [30, 2, 2]})
    assert run["status"] == "completed"
    assert len({task["bot_id"] for task in run["tasks"]}) == 10
    assert all(task["status"] == "completed" for task in run["tasks"])
    assert 1 <= run["peak_active_workers"] <= 4
    assert len(geometry.get_mesh(imported["mesh_id"])["geometry"]["faces"]) == 30
    state = NanobotCoordinator(tmp_path, GeometryNanobotRuntime(tmp_path)).snapshot()
    assert state["logical_bot_count"] == 10
    assert state["completed_tasks"] == 10
    assert state["max_active_workers"] == MAX_ACTIVE_WORKERS


def test_two_bots_can_prepare_disjoint_face_edits_concurrently(tmp_path):
    from concurrent.futures import ThreadPoolExecutor

    runtime = GeometryNanobotRuntime(tmp_path)
    mesh = runtime.import_mesh("Parallel faces", [
        [0, 0, 0], [1, 0, 0], [0, 1, 0], [3, 0, 0], [4, 0, 0], [3, 1, 0],
    ], [[0, 1, 2], [3, 4, 5]])
    with ThreadPoolExecutor(max_workers=2) as pool:
        futures = [pool.submit(runtime.execute_split_face, mesh["mesh_id"], face_index=0,
                    face_id=face_id, expected_revision=None, position=[0, 0, 0], rotation=[0, 0, 0],
                    bounds={"min": [-1, -1, -1], "max": [5, 2, 2]}, bot_id=f"BOT-{index:03d}")
                   for index, face_id in enumerate(mesh["geometry"]["face_ids"], 1)]
        results = [future.result() for future in futures]
    assert {result["revision"] for result in results} == {2, 3}
    final = runtime.get_mesh(mesh["mesh_id"])
    assert final["revision"] == 3
    assert len(final["geometry"]["faces"]) == 6
    assert {row["bot_id"] for row in final["operations"]} == {"BOT-001", "BOT-002"}


def test_two_bots_targeting_same_stable_face_conflict_without_corruption(tmp_path):
    from concurrent.futures import ThreadPoolExecutor

    runtime = GeometryNanobotRuntime(tmp_path)
    mesh = runtime.import_mesh("One face", TRIANGLE["vertices"], TRIANGLE["faces"])
    face_id = mesh["geometry"]["face_ids"][0]
    def split(bot_id):
        try:
            return runtime.execute_split_face(mesh["mesh_id"], face_index=0, face_id=face_id,
                expected_revision=None, position=[0, 0, 0], rotation=[0, 0, 0], bounds=BOUNDS,
                bot_id=bot_id)
        except ValueError as exc:
            return exc
    with ThreadPoolExecutor(max_workers=2) as pool:
        results = list(pool.map(split, ("BOT-001", "BOT-002")))
    assert sum(isinstance(result, ValueError) for result in results) == 1
    final = runtime.get_mesh(mesh["mesh_id"])
    assert final["revision"] == 2
    assert len(final["geometry"]["faces"]) == 3


def test_bot001_translates_selected_vertices_validates_and_rolls_back_only_that_operation(tmp_path):
    runtime = GeometryNanobotRuntime(tmp_path)
    mesh = runtime.import_mesh("Translate triangle", TRIANGLE["vertices"], TRIANGLE["faces"])
    result = runtime.transform_vertices(mesh["mesh_id"], expected_revision=1,
        translation=[2, 0, 0], rotation=[0, 0, 0], vertex_indices=[0, 1, 2],
        bounds={"min": [1, -1, -1], "max": [4, 2, 2]}, bot_id="BOT-001")
    moved = runtime.get_mesh(mesh["mesh_id"])
    assert moved["geometry"]["vertices"] == [[2, 0, 0], [3, 0, 0], [2, 1, 0]]
    assert moved["inspection"]["valid_geometry"] is True
    rolled = runtime.rollback_operation(mesh["mesh_id"], operation_id=result["operation"]["operation_id"],
                                        expected_revision=2)
    assert rolled["revision"] == 3
    assert runtime.get_mesh(mesh["mesh_id"])["geometry"]["vertices"] == TRIANGLE["vertices"]


def test_transform_worker_route_changes_persisted_vertices(tmp_path, monkeypatch):
    from fastapi.testclient import TestClient
    from jarvis_worker import main

    runtime = GeometryNanobotRuntime(tmp_path)
    mesh = runtime.import_mesh("Route transform", TRIANGLE["vertices"], TRIANGLE["faces"])
    monkeypatch.setattr(main, "BOT001", runtime)
    response = TestClient(main.app).post(f"/api/v1/spatial/meshes/{mesh['mesh_id']}/bot-001/transform", json={
        "expected_revision": 1, "translation": [1, 0, 0],
        "bounds": {"min": [0, -1, -1], "max": [2, 2, 2]},
    })
    assert response.status_code == 200
    assert response.json()["revision"] == 2
    assert runtime.get_mesh(mesh["mesh_id"])["geometry"]["vertices"][0] == [1, 0, 0]


def test_bot001_transform_rejects_bounds_and_degenerate_geometry_atomically(tmp_path):
    runtime = GeometryNanobotRuntime(tmp_path)
    mesh = runtime.import_mesh("Triangle", TRIANGLE["vertices"], TRIANGLE["faces"])
    for kwargs, phrase in (
        ({"translation": [5, 0, 0], "rotation": [0, 0, 0], "bounds": BOUNDS}, "outside"),
        ({"translation": [0, 0, 0], "rotation": [0, 0, 180],
          "bounds": {"min": [0, 0, -1], "max": [1, 1, 1]}}, "outside"),
    ):
        try:
            runtime.transform_vertices(mesh["mesh_id"], expected_revision=1,
                vertex_indices=[0, 1], **kwargs)
        except ValueError as exc:
            assert phrase in str(exc)
        else:
            raise AssertionError("invalid transform unexpectedly committed")
    assert runtime.get_mesh(mesh["mesh_id"])["revision"] == 1


def test_dependency_wave_blocks_downstream_task_then_recovery_reassigns_both(tmp_path):
    from jarvis_worker.swarm.nanobots import NanobotCoordinator

    geometry = GeometryNanobotRuntime(tmp_path)
    mesh = geometry.import_mesh("Dependency mesh", [
        [0, 0, 0], [1, 0, 0], [0, 1, 0], [5, 0, 0], [6, 0, 0], [5, 1, 0],
    ], [[0, 1, 2], [3, 4, 5]])
    face_a, face_b = mesh["geometry"]["face_ids"]
    coordinator = NanobotCoordinator(tmp_path, geometry)
    run = coordinator.construct(mesh["mesh_id"], face_ids=[face_b, face_a], bot_count=2,
        bounds={"min": [-1, -1, -1], "max": [2, 2, 2]}, dependencies={face_a: [face_b]})
    assert [task["status"] for task in run["tasks"]] == ["failed", "blocked"]
    recovered = coordinator.recover(run["run_id"], bounds={"min": [-1, -1, -1], "max": [7, 2, 2]})
    assert all(task["status"] == "completed" for task in recovered["tasks"])
    assert recovered["dependencies"][face_a] == [face_b]
    assert len(geometry.get_mesh(mesh["mesh_id"])["geometry"]["faces"]) == 6


def test_coordinator_restart_requeues_and_recovers_interrupted_running_task(tmp_path):
    from jarvis_worker.swarm.nanobots import NanobotCoordinator

    geometry = GeometryNanobotRuntime(tmp_path)
    mesh = geometry.import_mesh("Interrupted", TRIANGLE["vertices"], TRIANGLE["faces"])
    coordinator = NanobotCoordinator(tmp_path, geometry)
    face_id = mesh["geometry"]["face_ids"][0]
    run_id = "a4fcf54d-838b-4a3e-b72c-daed81cc1099"
    coordinator.state["bots"]["BOT-001"] = {"bot_id": "BOT-001", "status": "active"}
    coordinator.state["runs"].append({"run_id": run_id, "task_id": run_id,
        "mesh_id": mesh["mesh_id"], "bot_count": 1, "status": "running",
        "tasks": [{"task_id": "task-1", "face_id": face_id, "bot_id": "BOT-001",
                   "region_id": f"face/{face_id}", "status": "running", "attempts": 1}]})
    coordinator._save()
    restarted = NanobotCoordinator(tmp_path, GeometryNanobotRuntime(tmp_path))
    task = restarted.state["runs"][0]["tasks"][0]
    assert task["status"] == "queued"
    assert task["recovery_count"] == 1
    recovered = restarted.recover(run_id, bounds=BOUNDS)
    assert recovered["status"] == "completed"
    assert GeometryNanobotRuntime(tmp_path).get_mesh(mesh["mesh_id"])["revision"] == 2


@pytest.mark.parametrize("bot_count", [10, 25, 50, 100])
def test_scaled_swarm_recovers_one_failed_task_without_losing_commits(tmp_path, bot_count):
    import time
    from jarvis_worker.swarm.nanobots import NanobotCoordinator

    vertices = []
    faces = []
    for i in range(bot_count):
        base = len(vertices)
        x = i * 3
        vertices.extend([[x, 0, 0], [x + 1, 0, 0], [x, 1, 0]])
        faces.append([base, base + 1, base + 2])
    geometry = GeometryNanobotRuntime(tmp_path)
    mesh = geometry.import_mesh(f"Scale {bot_count}", vertices, faces)
    coordinator = NanobotCoordinator(tmp_path, geometry)
    face_ids = mesh["geometry"]["face_ids"]
    tight_bounds = {"min": [-1, -1, -1], "max": [(bot_count - 1) * 3 - 0.1, 2, 2]}
    start = time.perf_counter()
    failed_run = coordinator.construct(mesh["mesh_id"], face_ids=face_ids,
        bot_count=bot_count, bounds=tight_bounds)
    assert failed_run["status"] == "review"
    assert sum(task["status"] == "completed" for task in failed_run["tasks"]) == bot_count - 1
    assert sum(task["status"] == "failed" for task in failed_run["tasks"]) == 1
    recovered = coordinator.recover(failed_run["run_id"],
        bounds={"min": [-1, -1, -1], "max": [bot_count * 3 + 1, 2, 2]})
    elapsed = time.perf_counter() - start
    assert recovered["status"] == "completed"
    persisted = GeometryNanobotRuntime(tmp_path).get_mesh(mesh["mesh_id"])
    assert persisted["revision"] == bot_count + 1
    assert len(persisted["geometry"]["faces"]) == bot_count * 3
    assert recovered["peak_active_workers"] <= 4
    print(f"recovery_scale bots={bot_count} active_cap=4 completed={bot_count} elapsed_s={elapsed:.3f}")


def test_two_bots_targeting_same_stable_face_conflict_without_corruption(tmp_path):
    from concurrent.futures import ThreadPoolExecutor

    runtime = GeometryNanobotRuntime(tmp_path)
    mesh = runtime.import_mesh("One face", TRIANGLE["vertices"], TRIANGLE["faces"])
    face_id = mesh["geometry"]["face_ids"][0]
    def split(bot_id):
        try:
            return runtime.execute_split_face(mesh["mesh_id"], face_index=0, face_id=face_id,
                expected_revision=None, position=[0, 0, 0], rotation=[0, 0, 0], bounds=BOUNDS,
                bot_id=bot_id)
        except ValueError as exc:
            return exc
    with ThreadPoolExecutor(max_workers=2) as pool:
        results = list(pool.map(split, ("BOT-001", "BOT-002")))
    assert sum(isinstance(result, ValueError) for result in results) == 1
    final = runtime.get_mesh(mesh["mesh_id"])
    assert final["revision"] == 2
    assert len(final["geometry"]["faces"]) == 3


def test_swarm_failure_is_task_scoped_and_does_not_remove_successful_bot_edit(tmp_path):
    from jarvis_worker.swarm.nanobots import NanobotCoordinator

    geometry = GeometryNanobotRuntime(tmp_path)
    imported = geometry.import_mesh("Two regions", [
        [0, 0, 0], [1, 0, 0], [0, 1, 0], [5, 0, 0], [6, 0, 0], [5, 1, 0],
    ], [[0, 1, 2], [3, 4, 5]])
    coordinator = NanobotCoordinator(tmp_path, geometry)
    run = coordinator.construct(imported["mesh_id"], face_ids=imported["geometry"]["face_ids"],
        bot_count=2, bounds={"min": [-1, -1, -1], "max": [2, 2, 2]})
    assert run["status"] == "review"
    assert sorted(task["status"] for task in run["tasks"]) == ["completed", "failed"]
    final_faces = geometry.get_mesh(imported["mesh_id"])["geometry"]["faces"]
    assert len(final_faces) == 4
    assert [3, 4, 5] in final_faces
    assert coordinator.snapshot()["failed_tasks"] == 1
    recovered = coordinator.recover(run["run_id"], bounds={"min": [-1, -1, -1], "max": [7, 2, 2]})
    assert recovered["status"] == "completed"
    assert recovered["tasks"][0]["status"] == "completed"
    assert len(geometry.get_mesh(imported["mesh_id"])["geometry"]["faces"]) == 6
    assert coordinator.snapshot()["retry_count"] == 1


def test_swarm_rejects_overlapping_face_assignments_and_enforces_bot_cap(tmp_path):
    from jarvis_worker.swarm.nanobots import NanobotCoordinator

    geometry = GeometryNanobotRuntime(tmp_path)
    imported = geometry.import_mesh("Triangle", TRIANGLE["vertices"], TRIANGLE["faces"])
    coordinator = NanobotCoordinator(tmp_path, geometry)
    try:
        coordinator.construct(imported["mesh_id"], face_ids=[imported["geometry"]["face_ids"][0]] * 2,
                              bot_count=2, bounds=BOUNDS)
    except ValueError as exc:
        assert "only be assigned once" in str(exc)
    else:
        raise AssertionError("duplicate region assignment was accepted")
    try:
        coordinator.construct(imported["mesh_id"], face_ids=[imported["geometry"]["face_ids"][0]],
                              bot_count=101, bounds=BOUNDS)
    except ValueError as exc:
        assert "bot_count" in str(exc)
    else:
        raise AssertionError("bot cap was ignored")


def test_nanobot_swarm_api_runs_real_construction_and_reports_metrics(tmp_path, monkeypatch):
    from fastapi.testclient import TestClient
    from jarvis_worker import main
    from jarvis_worker.swarm.nanobots import NanobotCoordinator

    geometry = GeometryNanobotRuntime(tmp_path)
    mesh = geometry.import_mesh("API mesh", [
        [0, 0, 0], [1, 0, 0], [0, 1, 0], [3, 0, 0], [4, 0, 0], [3, 1, 0],
    ], [[0, 1, 2], [3, 4, 5]])
    monkeypatch.setattr(main, "NANOBOT_SWARM", NanobotCoordinator(tmp_path, geometry))
    client = TestClient(main.app)
    response = client.post(f"/api/v1/spatial/meshes/{mesh['mesh_id']}/swarm/construction", json={
        "face_ids": mesh["geometry"]["face_ids"], "bot_count": 2,
        "bounds": {"min": [-1, -1, -1], "max": [5, 2, 2]},
    })
    assert response.status_code == 200
    assert response.json()["run"]["status"] == "completed"
    stats = client.get("/api/v1/spatial/swarm")
    assert stats.status_code == 200
    assert stats.json()["logical_bot_count"] == 2
    assert stats.json()["completed_tasks"] == 2
