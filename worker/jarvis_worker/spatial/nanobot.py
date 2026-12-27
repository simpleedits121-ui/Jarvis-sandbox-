"""BOT-001: bounded, persistent edits to imported triangle meshes.

This deliberately uses a small JSON mesh contract and Python's standard
library. It does not pretend primitive scene descriptions are editable meshes.
"""
from __future__ import annotations

import copy
import hashlib
import json
import math
import os
import time
import uuid
from pathlib import Path
from threading import RLock
from typing import Any

MAX_MESH_VERTICES = 20_000
MAX_MESH_FACES = 40_000
MAX_PERSISTED_MESHES = 128
MAX_COORDINATE = 1_000_000.0
MAX_OBJ_BYTES = 8 * 1024 * 1024


def _vector(value: Any, label: str, *, maximum: float = MAX_COORDINATE) -> list[float]:
    if not isinstance(value, (list, tuple)) or len(value) != 3:
        raise ValueError(f"{label} must contain three finite numbers")
    result = []
    for component in value:
        if isinstance(component, bool):
            raise ValueError(f"{label} must contain three finite numbers")
        try:
            number = float(component)
        except (TypeError, ValueError, OverflowError):
            raise ValueError(f"{label} must contain three finite numbers")
        if not math.isfinite(number) or abs(number) > maximum:
            raise ValueError(f"{label} values must be finite and within bounds")
        result.append(number)
    return result


def _mesh_hash(mesh: dict[str, Any]) -> str:
    body = json.dumps({"vertices": mesh["vertices"], "faces": mesh["faces"]},
                      separators=(",", ":"), sort_keys=True).encode("utf-8")
    return hashlib.sha256(body).hexdigest()


def _local_to_world(point: list[float], position: list[float], rotation: list[float]) -> list[float]:
    x, y, z = point
    rx, ry, rz = (math.radians(value) for value in rotation)
    # Apply local X, then Y, then Z rotations. Mesh storage remains in its own
    # local frame; this conversion is only used to check the bot's world bounds.
    y, z = y * math.cos(rx) - z * math.sin(rx), y * math.sin(rx) + z * math.cos(rx)
    x, z = x * math.cos(ry) + z * math.sin(ry), -x * math.sin(ry) + z * math.cos(ry)
    x, y = x * math.cos(rz) - y * math.sin(rz), x * math.sin(rz) + y * math.cos(rz)
    return [x + position[0], y + position[1], z + position[2]]


def inspect_mesh(mesh: dict[str, Any]) -> dict[str, Any]:
    vertices, faces = mesh["vertices"], mesh["faces"]
    edge_counts: dict[tuple[int, int], int] = {}
    degenerate_faces = []
    for index, face in enumerate(faces):
        a, b, c = face
        va, vb, vc = vertices[a], vertices[b], vertices[c]
        ab = [vb[i] - va[i] for i in range(3)]
        ac = [vc[i] - va[i] for i in range(3)]
        cross = [ab[1]*ac[2] - ab[2]*ac[1], ab[2]*ac[0] - ab[0]*ac[2], ab[0]*ac[1] - ab[1]*ac[0]]
        if sum(component * component for component in cross) <= 1e-24:
            degenerate_faces.append(index)
        for first, second in ((a, b), (b, c), (c, a)):
            edge = (min(first, second), max(first, second))
            edge_counts[edge] = edge_counts.get(edge, 0) + 1
    bounds = None
    if vertices:
        bounds = {"min": [min(v[i] for v in vertices) for i in range(3)],
                  "max": [max(v[i] for v in vertices) for i in range(3)]}
    return {
        "vertex_count": len(vertices), "face_count": len(faces), "bounds_local": bounds,
        "boundary_edge_count": sum(1 for uses in edge_counts.values() if uses == 1),
        "nonmanifold_edge_count": sum(1 for uses in edge_counts.values() if uses > 2),
        "degenerate_face_indices": degenerate_faces,
        "valid_indices": True,
        "valid_geometry": not degenerate_faces,
    }


class GeometryNanobotRuntime:
    """Persistent store and bounded executor for the first geometry nanobot."""

    def __init__(self, workspace: Path):
        self.root = (Path(workspace) / "spatial" / "meshes").resolve()
        self.root.mkdir(parents=True, exist_ok=True)
        self._lock = RLock()

    @staticmethod
    def _validate_mesh(vertices: Any, faces: Any) -> tuple[list[list[float]], list[list[int]]]:
        if not isinstance(vertices, list) or not 3 <= len(vertices) <= MAX_MESH_VERTICES:
            raise ValueError(f"vertices must contain 3 to {MAX_MESH_VERTICES} points")
        if not isinstance(faces, list) or not 1 <= len(faces) <= MAX_MESH_FACES:
            raise ValueError(f"faces must contain 1 to {MAX_MESH_FACES} triangles")
        checked_vertices = [_vector(point, f"vertices[{i}]") for i, point in enumerate(vertices)]
        checked_faces = []
        for i, face in enumerate(faces):
            if not isinstance(face, (list, tuple)) or len(face) != 3:
                raise ValueError(f"faces[{i}] must contain three vertex indices")
            row = []
            for index in face:
                if isinstance(index, bool) or not isinstance(index, int) or not 0 <= index < len(vertices):
                    raise ValueError(f"faces[{i}] contains an invalid vertex index")
                row.append(index)
            checked_faces.append(row)
        return checked_vertices, checked_faces

    def _path(self, mesh_id: str) -> Path:
        if not isinstance(mesh_id, str) or not mesh_id or any(ch not in "0123456789abcdef-" for ch in mesh_id.lower()):
            raise ValueError("Invalid mesh ID")
        path = (self.root / f"{mesh_id}.json").resolve()
        if path.parent != self.root:
            raise ValueError("Invalid mesh ID")
        return path

    def _read(self, mesh_id: str) -> dict[str, Any]:
        path = self._path(mesh_id)
        try:
            data = json.loads(path.read_text(encoding="utf-8"))
        except FileNotFoundError:
            raise KeyError("Mesh not found")
        except (OSError, json.JSONDecodeError):
            raise ValueError("Persisted mesh record is unreadable")
        if not isinstance(data, dict) or data.get("mesh_id") != mesh_id:
            raise ValueError("Persisted mesh record is invalid")
        if not isinstance(data.get("face_ids"), list) or len(data["face_ids"]) != len(data.get("faces", [])):
            data["face_ids"] = [str(uuid.uuid4()) for _ in data.get("faces", [])]
            self._write(data)
        return data

    def _write(self, mesh: dict[str, Any]) -> None:
        path = self._path(mesh["mesh_id"])
        temporary = path.with_name(f".{path.name}.{uuid.uuid4().hex}.tmp")
        try:
            with temporary.open("x", encoding="utf-8") as stream:
                json.dump(mesh, stream, indent=2, ensure_ascii=False, allow_nan=False)
                stream.flush()
                os.fsync(stream.fileno())
            temporary.replace(path)
        finally:
            temporary.unlink(missing_ok=True)

    def import_mesh(self, name: str, vertices: Any, faces: Any) -> dict[str, Any]:
        checked_vertices, checked_faces = self._validate_mesh(vertices, faces)
        mesh_id = str(uuid.uuid4())
        now = time.time()
        record = {"mesh_id": mesh_id, "name": str(name)[:96] or "Imported mesh",
                  "vertices": checked_vertices, "faces": checked_faces,
                  "face_ids": [str(uuid.uuid4()) for _ in checked_faces], "revision": 1,
                  "created_at": now, "updated_at": now,
                  "bot_state": {"bot_id": "BOT-001", "position": [0.0, 0.0, 0.0],
                                "rotation": [0.0, 0.0, 0.0], "work_bounds": None},
                  "operations": []}
        with self._lock:
            if sum(1 for _ in self.root.glob("*.json")) >= MAX_PERSISTED_MESHES:
                raise ValueError(f"Persisted mesh limit reached ({MAX_PERSISTED_MESHES})")
            self._write(record)
        return self.describe(record)

    def import_obj(self, name: str, source: str) -> dict[str, Any]:
        if not isinstance(source, str) or len(source.encode("utf-8")) > MAX_OBJ_BYTES:
            raise ValueError(f"OBJ input must be at most {MAX_OBJ_BYTES} bytes")
        vertices: list[list[float]] = []
        faces: list[list[int]] = []
        for line_number, line in enumerate(source.splitlines(), 1):
            fields = line.partition("#")[0].split()
            if not fields:
                continue
            if fields[0] == "v":
                if len(fields) < 4:
                    raise ValueError(f"OBJ line {line_number}: vertex needs x, y and z")
                vertices.append(_vector(fields[1:4], f"OBJ line {line_number} vertex"))
                if len(vertices) > MAX_MESH_VERTICES:
                    raise ValueError(f"OBJ exceeds {MAX_MESH_VERTICES} vertices")
            elif fields[0] == "f":
                if len(fields) < 4:
                    raise ValueError(f"OBJ line {line_number}: face needs at least three vertices")
                if len(fields) - 1 > MAX_MESH_FACES + 2:
                    raise ValueError(f"OBJ line {line_number}: polygon exceeds triangle limit")
                polygon = []
                for token in fields[1:]:
                    raw_index = token.split("/", 1)[0]
                    try:
                        obj_index = int(raw_index)
                    except ValueError:
                        raise ValueError(f"OBJ line {line_number}: invalid face index")
                    if obj_index == 0:
                        raise ValueError(f"OBJ line {line_number}: OBJ indices cannot be zero")
                    index = obj_index - 1 if obj_index > 0 else len(vertices) + obj_index
                    if not 0 <= index < len(vertices):
                        raise ValueError(f"OBJ line {line_number}: face index is out of range")
                    polygon.append(index)
                for i in range(1, len(polygon) - 1):
                    faces.append([polygon[0], polygon[i], polygon[i + 1]])
                    if len(faces) > MAX_MESH_FACES:
                        raise ValueError(f"OBJ exceeds {MAX_MESH_FACES} triangles")
        return self.import_mesh(name, vertices, faces)

    def snapshot(self) -> dict[str, Any]:
        with self._lock:
            rows = []
            for path in sorted(self.root.glob("*.json"), key=lambda item: item.stat().st_mtime, reverse=True)[:MAX_PERSISTED_MESHES]:
                try:
                    mesh = self._read(path.stem)
                except (KeyError, ValueError, OSError):
                    continue
                operations = mesh.get("operations", [])
                rows.append({"mesh_id": mesh["mesh_id"], "name": mesh["name"],
                             "revision": mesh["revision"], "inspection": inspect_mesh(mesh),
                             "bot_state": copy.deepcopy(mesh.get("bot_state", {})),
                             "can_rollback": isinstance(mesh.get("rollback_checkpoint"), dict),
                             "latest_operation": copy.deepcopy(operations[-1]) if operations else None})
            return {"bot_id": "BOT-001", "status": "ready", "mesh_count": len(rows), "meshes": rows}

    @staticmethod
    def describe(mesh: dict[str, Any]) -> dict[str, Any]:
        return {"mesh_id": mesh["mesh_id"], "name": mesh["name"], "revision": mesh["revision"],
                "geometry": {"vertices": copy.deepcopy(mesh["vertices"]), "faces": copy.deepcopy(mesh["faces"]),
                             "face_ids": copy.deepcopy(mesh.get("face_ids", []))},
                "inspection": inspect_mesh(mesh), "bot_state": copy.deepcopy(mesh["bot_state"]),
                "operations": copy.deepcopy(mesh["operations"])}

    def get_mesh(self, mesh_id: str) -> dict[str, Any]:
        with self._lock:
            return self.describe(self._read(mesh_id))

    def export_obj(self, mesh_id: str) -> tuple[str, dict[str, Any]]:
        with self._lock:
            mesh = self._read(mesh_id)
            lines = [f"# JARVIS BOT-001 mesh {mesh_id} revision {mesh['revision']}", f"o {mesh['name']}"]
            lines.extend("v {:.9g} {:.9g} {:.9g}".format(*vertex) for vertex in mesh["vertices"])
            lines.extend("f {} {} {}".format(a + 1, b + 1, c + 1) for a, b, c in mesh["faces"])
            source = "\n".join(lines) + "\n"
            report = {"mesh_id": mesh_id, "revision": mesh["revision"],
                      "vertex_count": len(mesh["vertices"]), "face_count": len(mesh["faces"]),
                      "sha256": hashlib.sha256(source.encode("utf-8")).hexdigest()}
            return source, report

    def execute_split_face(self, mesh_id: str, *, face_index: int, expected_revision: int | None,
                           position: Any, rotation: Any, bounds: Any,
                           bot_id: str = "BOT-001", face_id: str | None = None) -> dict[str, Any]:
        if not isinstance(bot_id, str) or not bot_id or len(bot_id) > 64:
            raise ValueError("bot_id must be a non-empty string of at most 64 characters")
        if isinstance(face_index, bool) or not isinstance(face_index, int) or face_index < 0:
            raise ValueError("face_index must be a nonnegative integer")
        if expected_revision is not None and (isinstance(expected_revision, bool) or
                                              not isinstance(expected_revision, int) or expected_revision < 1):
            raise ValueError("expected_revision must be a positive integer")
        position = _vector(position, "BOT-001 position")
        rotation = _vector(rotation, "BOT-001 rotation", maximum=360_000.0)
        if not isinstance(bounds, dict):
            raise ValueError("work bounds must include min and max")
        low, high = _vector(bounds.get("min"), "work bounds min"), _vector(bounds.get("max"), "work bounds max")
        if any(low[i] >= high[i] for i in range(3)):
            raise ValueError("work bounds min must be below max")

        with self._lock:
            original = self._read(mesh_id)
            if expected_revision is not None and original["revision"] != expected_revision:
                raise ValueError(f"Revision conflict: expected {expected_revision}, current revision is {original['revision']}")
            snapshot_revision = original["revision"]
            if face_id is not None:
                try:
                    face_index = original["face_ids"].index(face_id)
                except ValueError:
                    raise ValueError("Target face ID no longer exists")
            if face_index >= len(original["faces"]):
                raise ValueError("face_index is outside the mesh")
            target = list(original["faces"][face_index])
            original_face_id = original["face_ids"][face_index]
            triangle = [list(original["vertices"][index]) for index in target]

        # Independent bot perception and operation preparation happen without
        # holding the shared commit lock. Stable face identity is checked again
        # before the transaction is atomically applied to the latest revision.
        if inspect_mesh(original)["degenerate_face_indices"]:
            raise ValueError("Cannot edit a mesh with degenerate faces")
        world_points = [_local_to_world(vertex, position, rotation) for vertex in triangle]
        center_world = [sum(point[axis] for point in world_points) / 3 for axis in range(3)]
        if any(not low[axis] <= point[axis] <= high[axis]
               for point in world_points + [center_world] for axis in range(3)):
            raise ValueError("Target face lies outside BOT-001's leased work bounds")
        centroid = [sum(vertex[axis] for vertex in triangle) / 3 for axis in range(3)]

        with self._lock:
            current = self._read(mesh_id)
            if expected_revision is not None and current["revision"] != expected_revision:
                raise ValueError(f"Revision conflict: expected {expected_revision}, current revision is {current['revision']}")
            if face_id is None and current["revision"] != snapshot_revision:
                raise ValueError("Revision conflict: mesh changed while the operation was prepared")
            try:
                commit_index = current["face_ids"].index(original_face_id)
            except ValueError:
                raise ValueError("Transaction conflict: target face was changed by another bot")
            if current["faces"][commit_index] != target:
                raise ValueError("Transaction conflict: target face geometry changed")
            staged = copy.deepcopy(current)
            revision = current["revision"]
            before_hash = _mesh_hash(current)
            new_vertex = len(staged["vertices"])
            staged["vertices"].append(centroid)
            a, b, c = target
            children = [[a, b, new_vertex], [b, c, new_vertex], [c, a, new_vertex]]
            staged["faces"][commit_index:commit_index + 1] = children
            child_face_ids = [str(uuid.uuid4()) for _ in range(3)]
            staged["face_ids"][commit_index:commit_index + 1] = child_face_ids
            inspection = inspect_mesh(staged)
            if not inspection["valid_geometry"]:
                raise ValueError("BOT-001 edit failed geometry validation")
            now = time.time()
            operation = {"operation_id": str(uuid.uuid4()), "bot_id": bot_id, "type": "split_face",
                         "face_index": commit_index, "source_face_id": original_face_id,
                         "child_face_ids": child_face_ids, "status": "committed",
                         "base_revision": revision, "result_revision": revision + 1,
                         "before_sha256": before_hash, "after_sha256": _mesh_hash(staged),
                         "change": {"vertices_added": 1, "faces_replaced": 1, "faces_added": 3},
                         "validation": inspection, "world_pose": {"position": position, "rotation": rotation},
                         "work_bounds": {"min": low, "max": high}, "time": now}
            operation["rollback_patch"] = {"original_face": target, "original_face_id": original_face_id,
                                            "child_faces": children, "child_face_ids": child_face_ids,
                                            "added_vertex": new_vertex}
            staged["rollback_checkpoint"] = {"operation_id": operation["operation_id"]}
            staged["revision"] = revision + 1
            staged["updated_at"] = now
            staged["bot_state"] = {"bot_id": bot_id, "position": position,
                                    "rotation": rotation, "work_bounds": {"min": low, "max": high}}
            staged["operations"] = (staged.get("operations", []) + [operation])[-100:]
            self._write(staged)
            return {"mesh_id": mesh_id, "revision": staged["revision"], "operation": operation,
                    "inspection": inspection}

    def transform_vertices(self, mesh_id: str, *, expected_revision: int,
                           translation: Any, rotation: Any, bounds: Any,
                           vertex_indices: list[int] | None = None,
                           bot_id: str = "BOT-001") -> dict[str, Any]:
        if isinstance(expected_revision, bool) or not isinstance(expected_revision, int) or expected_revision < 1:
            raise ValueError("expected_revision must be a positive integer")
        translation = _vector(translation, "translation")
        rotation = _vector(rotation, "rotation", maximum=360_000.0)
        if not isinstance(bounds, dict):
            raise ValueError("work bounds must include min and max")
        low, high = _vector(bounds.get("min"), "work bounds min"), _vector(bounds.get("max"), "work bounds max")
        if any(low[i] >= high[i] for i in range(3)):
            raise ValueError("work bounds min must be below max")
        with self._lock:
            original = self._read(mesh_id)
            if original["revision"] != expected_revision:
                raise ValueError(f"Revision conflict: expected {expected_revision}, current revision is {original['revision']}")
            selected = list(range(len(original["vertices"]))) if vertex_indices is None else vertex_indices
            if not selected or len(set(selected)) != len(selected):
                raise ValueError("vertex_indices must be non-empty and unique")
            if any(isinstance(index, bool) or not isinstance(index, int) or not 0 <= index < len(original["vertices"])
                   for index in selected):
                raise ValueError("vertex_indices contains an invalid index")
            staged = copy.deepcopy(original)
            changes = []
            for index in selected:
                before = list(staged["vertices"][index])
                after = _local_to_world(before, translation, rotation)
                if any(not low[axis] <= after[axis] <= high[axis] for axis in range(3)):
                    raise ValueError("Transformed vertex lies outside BOT-001's leased work bounds")
                staged["vertices"][index] = after
                changes.append({"index": index, "before": before, "after": after})
            inspection = inspect_mesh(staged)
            if not inspection["valid_geometry"]:
                raise ValueError("Transform would create degenerate geometry")
            now = time.time()
            operation = {"operation_id": str(uuid.uuid4()), "bot_id": bot_id,
                         "type": "transform_vertices", "status": "committed",
                         "base_revision": expected_revision, "result_revision": expected_revision + 1,
                         "vertex_indices": selected, "change": {"vertices_modified": len(selected)},
                         "before_sha256": _mesh_hash(original), "after_sha256": _mesh_hash(staged),
                         "validation": inspection, "work_bounds": {"min": low, "max": high}, "time": now,
                         "rollback_patch": {"vertex_changes": changes}}
            staged["revision"] = expected_revision + 1
            staged["updated_at"] = now
            staged["operations"] = (staged.get("operations", []) + [operation])[-100:]
            staged["rollback_checkpoint"] = {"operation_id": operation["operation_id"]}
            self._write(staged)
            return {"mesh_id": mesh_id, "revision": staged["revision"],
                    "operation": operation, "inspection": inspection}

    def rollback_latest(self, mesh_id: str, *, expected_revision: int) -> dict[str, Any]:
        if isinstance(expected_revision, bool) or not isinstance(expected_revision, int) or expected_revision < 2:
            raise ValueError("expected_revision must be an integer of at least 2")
        with self._lock:
            original = self._read(mesh_id)
            if original.get("revision") != expected_revision:
                raise ValueError(f"Revision conflict: expected {expected_revision}, current revision is {original.get('revision')}")
            checkpoint = original.get("rollback_checkpoint")
            operation_id = checkpoint.get("operation_id") if isinstance(checkpoint, dict) else None
            if not operation_id:
                raise ValueError("No successful BOT-001 edit is available to roll back")
            return self.rollback_operation(mesh_id, operation_id=operation_id,
                                           expected_revision=expected_revision)

    def rollback_operation(self, mesh_id: str, *, operation_id: str,
                           expected_revision: int) -> dict[str, Any]:
        if not isinstance(operation_id, str) or not operation_id:
            raise ValueError("operation_id is required")
        if isinstance(expected_revision, bool) or not isinstance(expected_revision, int) or expected_revision < 2:
            raise ValueError("expected_revision must be an integer of at least 2")
        with self._lock:
            original = self._read(mesh_id)
            if original.get("revision") != expected_revision:
                raise ValueError(f"Revision conflict: expected {expected_revision}, current revision is {original.get('revision')}")
            already = set(original.get("rolled_back_operation_ids", []))
            if operation_id in already:
                raise ValueError("Operation has already been rolled back")
            target = next((row for row in original.get("operations", [])
                           if row.get("operation_id") == operation_id), None)
            patch = target.get("rollback_patch") if isinstance(target, dict) else None
            if not isinstance(patch, dict):
                raise ValueError("No committed reversible split operation was found")
            staged = copy.deepcopy(original)
            before_hash = _mesh_hash(original)
            if target.get("type") == "split_face":
                child_faces = patch.get("child_faces")
                child_face_ids = patch.get("child_face_ids")
                if not isinstance(child_faces, list) or len(child_faces) != 3 or not isinstance(child_face_ids, list) or len(child_face_ids) != 3:
                    raise ValueError("Rollback operation patch is invalid")
                positions = []
                for child, child_id in zip(child_faces, child_face_ids):
                    matches = [index for index, (face, face_id) in enumerate(zip(staged["faces"], staged["face_ids"]))
                               if face == child and face_id == child_id]
                    if len(matches) != 1:
                        raise ValueError("Rollback conflict: edited faces changed after this operation")
                    positions.append(matches[0])
                if len(set(positions)) != 3:
                    raise ValueError("Rollback conflict: operation faces are ambiguous")
                insert_at = min(positions)
                staged["faces"] = [face for index, face in enumerate(staged["faces"]) if index not in set(positions)]
                staged["face_ids"] = [face_id for index, face_id in enumerate(staged["face_ids"]) if index not in set(positions)]
                original_face = patch.get("original_face")
                if not isinstance(original_face, list) or len(original_face) != 3:
                    raise ValueError("Rollback operation patch is invalid")
                staged["faces"].insert(insert_at, original_face)
                staged["face_ids"].insert(insert_at, patch.get("original_face_id", str(uuid.uuid4())))
                added_vertex = patch.get("added_vertex")
                if isinstance(added_vertex, int) and not isinstance(added_vertex, bool) and added_vertex == len(staged["vertices"]) - 1:
                    if all(added_vertex not in face for face in staged["faces"]):
                        staged["vertices"].pop()
            elif target.get("type") == "transform_vertices":
                changes = patch.get("vertex_changes")
                if not isinstance(changes, list) or not changes:
                    raise ValueError("Rollback operation patch is invalid")
                for change in changes:
                    index = change.get("index")
                    if (isinstance(index, bool) or not isinstance(index, int) or
                            not 0 <= index < len(staged["vertices"]) or staged["vertices"][index] != change.get("after")):
                        raise ValueError("Rollback conflict: transformed vertex changed after this operation")
                for change in changes:
                    staged["vertices"][change["index"]] = change["before"]
            else:
                raise ValueError("No committed reversible geometry operation was found")
            inspection = inspect_mesh(staged)
            if not inspection["valid_geometry"]:
                raise ValueError("Rollback patch failed geometry validation")
            now = time.time()
            operation = {"operation_id": str(uuid.uuid4()), "bot_id": target.get("bot_id", "BOT-001"), "type": "rollback",
                         "rolled_back_operation_id": operation_id,
                         "status": "committed", "base_revision": expected_revision,
                         "result_revision": expected_revision + 1, "before_sha256": before_hash,
                         "after_sha256": _mesh_hash(staged), "validation": inspection, "time": now}
            staged["revision"] = expected_revision + 1
            staged["updated_at"] = now
            staged["rolled_back_operation_ids"] = (list(staged.get("rolled_back_operation_ids", [])) + [operation_id])[-100:]
            checkpoint = staged.get("rollback_checkpoint")
            if isinstance(checkpoint, dict) and checkpoint.get("operation_id") == operation_id:
                staged["rollback_checkpoint"] = None
            staged["operations"] = (staged.get("operations", []) + [operation])[-100:]
            self._write(staged)
            return {"mesh_id": mesh_id, "revision": staged["revision"],
                    "operation": operation, "inspection": inspection}
