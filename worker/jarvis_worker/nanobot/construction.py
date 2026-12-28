"""Deterministic, editable mesh construction primitives for JARVIS Phase 4.

Pure Python geometry only. Persistence, task planning and swarm scheduling remain
owned by SpatialWorldStore, the Phase 3 planner and CooperativeSwarmCoordinator.
"""
from __future__ import annotations

import math
from collections.abc import Sequence
from typing import Any

from .mesh import Mesh
from .models import Vec3
from .validation import validate_mesh

_MAX_DIMENSION = 1000.0
_MAX_PARTS = 128
_MAX_VERTICES = 100_000
_MAX_SEGMENTS = 128
_MAX_RINGS = 64


def _vec3(value: Vec3 | Sequence[float], label: str) -> Vec3:
    if isinstance(value, (str, bytes)):
        raise ValueError(f"{label} must be a 3D vector")
    if not isinstance(value, (Vec3, list, tuple, dict)):
        raise ValueError(f"{label} must be a 3D vector")
    if isinstance(value, (list, tuple)):
        if len(value) != 3:
            raise ValueError(f"{label} must contain exactly 3 components")
        if any(isinstance(v, bool) or not isinstance(v, (int, float)) for v in value):
            raise ValueError(f"{label} components must be numbers")
    if isinstance(value, dict):
        if any(k not in value for k in ("x", "y", "z")):
            raise ValueError(f"{label} must contain x, y and z")
        if any(isinstance(value[k], bool) or not isinstance(value[k], (int, float)) for k in ("x", "y", "z")):
            raise ValueError(f"{label} components must be numbers")
    try:
        result = Vec3.from_any(value)  # type: ignore[arg-type]
    except (TypeError, ValueError, KeyError, IndexError) as exc:
        raise ValueError(f"{label} must be a 3D vector") from exc
    if not result.is_finite():
        raise ValueError(f"{label} must contain only finite values")
    if any(abs(v) > _MAX_DIMENSION for v in result.to_tuple()):
        raise ValueError(f"{label} components must be within +/-{_MAX_DIMENSION}")
    return result


def _positive(value: float, label: str, *, maximum: float = _MAX_DIMENSION) -> float:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise ValueError(f"{label} must be a number")
    try:
        number = float(value)
    except (TypeError, ValueError) as exc:
        raise ValueError(f"{label} must be a number") from exc
    if not math.isfinite(number) or number <= 0.0 or number > maximum:
        raise ValueError(f"{label} must be finite and in (0, {maximum}]")
    return number


def _bounded_int(value: int, label: str, minimum: int, maximum: int) -> int:
    if isinstance(value, bool) or not isinstance(value, int) or not minimum <= value <= maximum:
        raise ValueError(f"{label} must be an integer in [{minimum}, {maximum}]")
    return value


def _finish(mesh: Mesh) -> Mesh:
    if len(mesh.vertices) > _MAX_VERTICES:
        raise ValueError(f"Construction exceeds {_MAX_VERTICES} vertices")
    mesh.recalculate_normals()
    if any(abs(value) > _MAX_DIMENSION for vertex in mesh.vertices for value in vertex.to_tuple()):
        raise ValueError(f"Generated coordinates must stay within +/-{_MAX_DIMENSION}")
    report = validate_mesh(mesh, enforce_closed=True)
    if not report.valid:
        details = "; ".join(issue.message for issue in report.issues[:4])
        raise ValueError(f"Generated mesh failed validation: {details}")
    return mesh


def make_box(
    size: Vec3 | Sequence[float],
    center: Vec3 | Sequence[float] = (0.0, 0.0, 0.0),
    name: str = "Box",
) -> Mesh:
    """Create a closed, outward-wound box with six quad faces."""
    s = _vec3(size, "size")
    c = _vec3(center, "center")
    hx, hy, hz = (_positive(v, "size component") * 0.5 for v in s.to_tuple())
    x, y, z = c.to_tuple()
    vertices = [
        Vec3(x-hx, y-hy, z-hz), Vec3(x+hx, y-hy, z-hz),
        Vec3(x+hx, y+hy, z-hz), Vec3(x-hx, y+hy, z-hz),
        Vec3(x-hx, y-hy, z+hz), Vec3(x+hx, y-hy, z+hz),
        Vec3(x+hx, y+hy, z+hz), Vec3(x-hx, y+hy, z+hz),
    ]
    faces = [
        (0, 3, 2, 1), (4, 5, 6, 7), (0, 4, 7, 3),
        (1, 2, 6, 5), (0, 1, 5, 4), (3, 7, 6, 2),
    ]
    return _finish(Mesh(vertices=vertices, faces=faces, name=str(name)[:64]))


def make_cylinder(
    radius: float,
    height: float,
    segments: int = 16,
    center: Vec3 | Sequence[float] = (0.0, 0.0, 0.0),
    name: str = "Cylinder",
) -> Mesh:
    """Create a closed cylinder along the Y axis."""
    r = _positive(radius, "radius")
    h = _positive(height, "height")
    n = _bounded_int(segments, "segments", 3, _MAX_SEGMENTS)
    c = _vec3(center, "center")
    cx, cy, cz = c.to_tuple()
    bottom_y, top_y = cy - h * 0.5, cy + h * 0.5
    ring_bottom = [Vec3(cx + r * math.cos(2*math.pi*i/n), bottom_y,
                        cz + r * math.sin(2*math.pi*i/n)) for i in range(n)]
    ring_top = [Vec3(cx + r * math.cos(2*math.pi*i/n), top_y,
                     cz + r * math.sin(2*math.pi*i/n)) for i in range(n)]
    vertices = ring_bottom + ring_top + [Vec3(cx, bottom_y, cz), Vec3(cx, top_y, cz)]
    bottom_center, top_center = 2*n, 2*n+1
    faces: list[tuple[int, ...]] = []
    for i in range(n):
        j = (i + 1) % n
        faces.append((bottom_center, i, j))
        faces.append((top_center, n+j, n+i))
        faces.append((i, n+i, n+j, j))
    return _finish(Mesh(vertices=vertices, faces=faces, name=str(name)[:64]))


def make_uv_sphere(
    radius: float,
    rings: int = 8,
    segments: int = 16,
    center: Vec3 | Sequence[float] = (0.0, 0.0, 0.0),
    name: str = "Sphere",
) -> Mesh:
    """Create a closed UV sphere with triangle and quad faces."""
    r = _positive(radius, "radius")
    ring_count = _bounded_int(rings, "rings", 2, _MAX_RINGS)
    segment_count = _bounded_int(segments, "segments", 3, _MAX_SEGMENTS)
    c = _vec3(center, "center")
    cx, cy, cz = c.to_tuple()
    vertices = [Vec3(cx, cy+r, cz)]
    for ring in range(1, ring_count):
        theta = math.pi * ring / ring_count
        sy, sr = math.cos(theta), math.sin(theta)
        for seg in range(segment_count):
            phi = 2.0 * math.pi * seg / segment_count
            vertices.append(Vec3(cx + r*sr*math.cos(phi), cy + r*sy,
                                 cz + r*sr*math.sin(phi)))
    bottom_index = len(vertices)
    vertices.append(Vec3(cx, cy-r, cz))
    faces: list[tuple[int, ...]] = []
    first_ring = 1
    for seg in range(segment_count):
        nxt = (seg + 1) % segment_count
        faces.append((0, first_ring+nxt, first_ring+seg))
    for ring in range(ring_count - 2):
        upper = 1 + ring * segment_count
        lower = upper + segment_count
        for seg in range(segment_count):
            nxt = (seg + 1) % segment_count
            faces.append((upper+seg, upper+nxt, lower+nxt, lower+seg))
    last_ring = 1 + (ring_count - 2) * segment_count
    for seg in range(segment_count):
        nxt = (seg + 1) % segment_count
        faces.append((last_ring+seg, last_ring+nxt, bottom_index))
    return _finish(Mesh(vertices=vertices, faces=faces, name=str(name)[:64]))


def extrude_face(mesh: Mesh, face_index: int, distance: float) -> Mesh:
    """Extrude one polygon face along its normal; input mesh is never mutated."""
    if isinstance(face_index, bool) or not isinstance(face_index, int):
        raise ValueError("face_index must be an integer")
    if face_index < 0 or face_index >= len(mesh.faces):
        raise IndexError(f"Face index {face_index} out of range")
    if isinstance(distance, bool) or not isinstance(distance, (int, float)):
        raise ValueError("distance must be a number")
    amount = float(distance)
    if not math.isfinite(amount) or abs(amount) <= 1e-9 or abs(amount) > _MAX_DIMENSION:
        raise ValueError(f"distance must be finite, non-zero and <= {_MAX_DIMENSION} in magnitude")
    result = mesh.clone()
    face = result.faces[face_index]
    if len(face) < 3 or len(set(face)) != len(face):
        raise ValueError("Selected face is not a valid polygon")
    normal = result.face_normal(face_index).normalized()
    if normal.length() <= 1e-12:
        raise ValueError("Selected face has no usable normal")
    new_indices: dict[int, int] = {}
    for old_index in face:
        new_indices[old_index] = len(result.vertices)
        result.vertices.append(result.vertices[old_index] + normal.scale(amount))
    result.faces.pop(face_index)
    for i, old_a in enumerate(face):
        old_b = face[(i + 1) % len(face)]
        result.faces.append((old_a, old_b, new_indices[old_b], new_indices[old_a]))
    result.faces.append(tuple(new_indices[i] for i in face))
    return _finish(result)


def combine_meshes(meshes: Sequence[Mesh], name: str = "Construction") -> Mesh:
    """Combine indexed meshes without welding; disconnected components remain editable."""
    if not meshes:
        raise ValueError("At least one mesh is required")
    vertices: list[Vec3] = []
    faces: list[tuple[int, ...]] = []
    for mesh in meshes:
        offset = len(vertices)
        vertices.extend(mesh.vertices)
        faces.extend(tuple(index + offset for index in face) for face in mesh.faces)
        if len(vertices) > _MAX_VERTICES:
            raise ValueError(f"Construction exceeds {_MAX_VERTICES} vertices")
    return _finish(Mesh(vertices=vertices, faces=faces, name=str(name)[:64]))


def build_from_spec(spec: dict[str, Any]) -> Mesh:
    """Build a bounded multi-part mesh from a declarative JSON-compatible spec."""
    if not isinstance(spec, dict) or set(spec) - {"name", "parts"}:
        raise ValueError("spec must contain only 'name' and 'parts'")
    parts = spec.get("parts")
    if not isinstance(parts, list) or not 1 <= len(parts) <= _MAX_PARTS:
        raise ValueError(f"parts must contain 1..{_MAX_PARTS} items")
    built: list[Mesh] = []
    seen_ids: set[str] = set()
    for index, part in enumerate(parts):
        if not isinstance(part, dict):
            raise ValueError(f"parts[{index}] must be an object")
        primitive = part.get("primitive")
        common = {"id", "primitive", "position"}
        allowed = {
            "box": common | {"size"},
            "cylinder": common | {"radius", "height", "segments"},
            "uv_sphere": common | {"radius", "rings", "segments"},
        }.get(primitive)
        if allowed is None:
            raise ValueError(f"parts[{index}].primitive is unsupported")
        unknown = set(part) - allowed
        if unknown:
            raise ValueError(f"parts[{index}] has unsupported field(s): {', '.join(sorted(unknown))}")
        part_id = part.get("id", f"part_{index}")
        if not isinstance(part_id, str) or not part_id.strip() or len(part_id) > 64 or part_id in seen_ids:
            raise ValueError(f"parts[{index}].id must be a unique non-empty string of at most 64 characters")
        seen_ids.add(part_id)
        position = _vec3(part.get("position", (0.0, 0.0, 0.0)), f"parts[{index}].position")
        if primitive == "box":
            mesh = make_box(part.get("size"), position, name=part_id)
        elif primitive == "cylinder":
            mesh = make_cylinder(part.get("radius"), part.get("height"),
                                 part.get("segments", 16), position, name=part_id)
        else:
            mesh = make_uv_sphere(part.get("radius"), part.get("rings", 8),
                                  part.get("segments", 16), position, name=part_id)
        built.append(mesh)
    return combine_meshes(built, name=str(spec.get("name", "Construction"))[:64])
