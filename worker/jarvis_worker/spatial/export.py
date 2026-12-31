from __future__ import annotations

import json
import math
import struct
import uuid
from pathlib import Path
from typing import Any

ALLOWED_TYPES = {"cube", "sphere", "cylinder", "capsule", "plane", "terrain_chunk"}


def _geometry(kind: str, parameters: dict[str, Any] | None = None) -> tuple[list[tuple[float, float, float]], list[tuple[float, float, float]], list[int]]:
    vertices: list[tuple[float, float, float]] = []
    normals: list[tuple[float, float, float]] = []
    indices: list[int] = []

    if kind == "terrain_chunk":
        params = parameters if isinstance(parameters, dict) else {}
        resolution = int(params.get("resolution", 16))
        width = float(params.get("width", 16))
        depth = float(params.get("depth", 16))
        amplitude = float(params.get("amplitude", 2))
        seed = int(params.get("seed", 1))
        origin_x = float(params.get("world_origin_x", 0))
        origin_z = float(params.get("world_origin_z", 0))
        phase = (seed % 997) * 0.013

        def height_at(world_x: float, world_z: float) -> float:
            # Sample a seed-stable world-space field. Adjacent chunks therefore
            # evaluate the same height at shared world coordinates.
            wave = (
                math.sin((world_x * 0.1 + phase) * math.pi)
                * math.cos((world_z * 0.08 - phase) * math.pi) * 0.55
                + math.sin((world_x * 0.22 + world_z * 0.14 + phase) * math.pi) * 0.2
                + math.cos((world_z * 0.26 - world_x * 0.07 - phase) * math.pi) * 0.15
            )
            return wave * amplitude

        step_x = width / resolution
        step_z = depth / resolution
        for z in range(resolution + 1):
            local_z = (z / resolution - 0.5) * depth
            world_z = origin_z + local_z
            for x in range(resolution + 1):
                local_x = (x / resolution - 0.5) * width
                world_x = origin_x + local_x
                vertices.append((local_x, height_at(world_x, world_z), local_z))
        # Central differences sample beyond chunk edges, so adjacent chunks
        # with matching grids also produce identical shared-edge normals.
        for z in range(resolution + 1):
            world_z = origin_z + (z / resolution - 0.5) * depth
            for x in range(resolution + 1):
                world_x = origin_x + (x / resolution - 0.5) * width
                h_l = height_at(world_x - step_x, world_z)
                h_r = height_at(world_x + step_x, world_z)
                h_b = height_at(world_x, world_z - step_z)
                h_f = height_at(world_x, world_z + step_z)
                nx = -(h_r - h_l) / (2 * step_x)
                ny = 1.0
                nz = -(h_f - h_b) / (2 * step_z)
                length = math.sqrt(nx * nx + ny * ny + nz * nz) or 1.0
                normals.append((nx / length, ny / length, nz / length))
        for z in range(resolution):
            for x in range(resolution):
                a = z * (resolution + 1) + x
                b = a + 1
                d = (z + 1) * (resolution + 1) + x
                c = d + 1
                indices.extend((a, d, b, b, d, c))
    elif kind == "cube":
        faces = [
            ((0, 0, -1), [(-1,-1,-1),(1,-1,-1),(1,1,-1),(-1,1,-1)]),
            ((0, 0, 1), [(-1,-1,1),(-1,1,1),(1,1,1),(1,-1,1)]),
            ((0, -1, 0), [(-1,-1,-1),(-1,-1,1),(1,-1,1),(1,-1,-1)]),
            ((0, 1, 0), [(-1,1,-1),(1,1,-1),(1,1,1),(-1,1,1)]),
            ((-1, 0, 0), [(-1,-1,-1),(-1,1,-1),(-1,1,1),(-1,-1,1)]),
            ((1, 0, 0), [(1,-1,-1),(1,-1,1),(1,1,1),(1,1,-1)]),
        ]
        for normal, corners in faces:
            base = len(vertices)
            vertices.extend(corners)
            normals.extend([normal] * 4)
            indices.extend((base, base+2, base+1, base, base+3, base+2))
    elif kind == "plane":
        vertices = [(-1,0,-1),(1,0,-1),(1,0,1),(-1,0,1)]
        normals = [(0,1,0)] * 4
        indices = [0,2,1,0,3,2]
    elif kind == "cylinder":
        sides = 24
        for i in range(sides):
            angle = 2 * math.pi * i / sides
            x, z = math.cos(angle), math.sin(angle)
            vertices.extend(((x,-1,z),(x,1,z)))
            normals.extend(((x,0,z),(x,0,z)))
        for i in range(sides):
            a = i * 2
            b = ((i + 1) % sides) * 2
            indices.extend((a,a+1,b,b,a+1,b+1))
        for y, normal_y, reverse in ((-1,-1,True),(1,1,False)):
            center = len(vertices)
            vertices.append((0,y,0)); normals.append((0,normal_y,0))
            ring = len(vertices)
            for i in range(sides):
                angle = 2 * math.pi * i / sides
                vertices.append((math.cos(angle),y,math.sin(angle)))
                normals.append((0,normal_y,0))
            for i in range(sides):
                a = ring + i
                b = ring + ((i + 1) % sides)
                indices.extend((center,a,b) if reverse else (center,b,a))
    else:
        # UV sphere or capsule with a short cylindrical waist between hemispheres.
        segments, rings = 20, 16 if kind == "capsule" else 12
        for j in range(rings + 1):
            phi = math.pi * j / rings
            base_y, radius = math.cos(phi), math.sin(phi)
            offset = (0.5 if base_y >= 0 else -0.5) if kind == "capsule" else 0.0
            for i in range(segments):
                theta = 2 * math.pi * i / segments
                x, z = radius * math.cos(theta), radius * math.sin(theta)
                vertices.append((x,base_y + offset,z))
                length = math.sqrt(x*x + base_y*base_y + z*z) or 1.0
                normals.append((x/length,base_y/length,z/length))
        for j in range(rings):
            for i in range(segments):
                a = j * segments + i
                b = j * segments + (i + 1) % segments
                c = (j + 1) * segments + (i + 1) % segments
                d = (j + 1) * segments + i
                indices.extend((a,b,d,b,c,d))
    return vertices, normals, indices


def _vector(value: Any, default: tuple[float, float, float], label: str,
            lower: float, upper: float, absolute: bool = False) -> list[float]:
    if value is None or not isinstance(value, (list, tuple)) or len(value) != 3:
        raise ValueError(f"Invalid {label}")
    result = []
    for component in value:
        if isinstance(component, bool):
            raise ValueError(f"Invalid {label}")
        try:
            number = float(component)
        except (TypeError, ValueError, OverflowError):
            raise ValueError(f"Invalid {label}")
        if not math.isfinite(number):
            raise ValueError(f"Invalid {label}")
        if absolute:
            if number <= 0:
                raise ValueError(f"Invalid {label}")
        elif not lower <= number <= upper:
            raise ValueError(f"Invalid {label}")
        result.append(number)
    return result


def _quaternion(rotation: list[float]) -> list[float]:
    x, y, z = (math.radians(value) * 0.5 for value in rotation)
    sx, cx = math.sin(x), math.cos(x)
    sy, cy = math.sin(y), math.cos(y)
    sz, cz = math.sin(z), math.cos(z)
    return [sx*cy*cz - cx*sy*sz, cx*sy*cz + sx*cy*sz,
            cx*cy*sz - sx*sy*cz, cx*cy*cz + sx*sy*sz]


def _quat_inverse(q: list[float]) -> list[float]:
    return [-q[0], -q[1], -q[2], q[3]]


def _quat_normalize(q: list[float]) -> list[float]:
    length = math.sqrt(sum(value * value for value in q)) or 1.0
    return [value / length for value in q]


def _quat_multiply(a: list[float], b: list[float]) -> list[float]:
    ax, ay, az, aw = a
    bx, by, bz, bw = b
    return [
        aw * bx + ax * bw + ay * bz - az * by,
        aw * by - ax * bz + ay * bw + az * bx,
        aw * bz + ax * by - ay * bx + az * bw,
        aw * bw - ax * bx - ay * by - az * bz,
    ]


def _quat_rotate(q: list[float], vector: list[float]) -> list[float]:
    rotated = _quat_multiply(
        _quat_multiply(q, [vector[0], vector[1], vector[2], 0.0]),
        _quat_inverse(q),
    )
    return [rotated[0], rotated[1], rotated[2]]


def _local_transform(child: dict[str, Any], parent: dict[str, Any]) -> tuple[list[float], list[float], list[float]]:
    """Express a world-space child transform relative to its parent node."""
    inverse = _quat_inverse(parent["quaternion"])
    delta = [(child["position"][axis] - parent["position"][axis]) / parent["scale"][axis]
             for axis in range(3)]
    position = _quat_rotate(inverse, delta)
    quaternion = _quat_normalize(_quat_multiply(inverse, child["quaternion"]))
    scale = [child["scale"][axis] / parent["scale"][axis] for axis in range(3)]
    return position, quaternion, scale


def _uvs(kind: str, vertex_count: int, parameters: dict[str, Any] | None = None) -> list[tuple[float, float]]:
    """Generate deterministic TEXCOORD_0 coordinates matching exported vertex order."""
    if kind == "cube":
        face = [(0.0, 0.0), (1.0, 0.0), (1.0, 1.0), (0.0, 1.0)]
        return (face * (vertex_count // 4))[:vertex_count]
    if kind == "plane":
        return [(0.0, 0.0), (1.0, 0.0), (1.0, 1.0), (0.0, 1.0)][:vertex_count]
    if kind == "cylinder":
        sides = 24
        uv: list[tuple[float, float]] = []
        for i in range(sides):
            u = i / sides
            uv.extend(((u, 0.0), (u, 1.0)))
        for _cap in range(2):
            uv.append((0.5, 0.5))
            for i in range(sides):
                angle = 2 * math.pi * i / sides
                uv.append((0.5 + 0.5 * math.cos(angle), 0.5 + 0.5 * math.sin(angle)))
        return uv[:vertex_count]
    if kind == "terrain_chunk":
        params = parameters if isinstance(parameters, dict) else {}
        resolution = int(params.get("resolution", 16))
        uv = []
        for z in range(resolution + 1):
            for x in range(resolution + 1):
                uv.append((x / resolution, z / resolution))
        return uv[:vertex_count]
    segments = 20
    rings = 16 if kind == "capsule" else 12
    uv = []
    for j in range(rings + 1):
        v = j / rings
        for i in range(segments):
            uv.append((i / segments, v))
    return uv[:vertex_count]


def _validate_accessor_binding(accessor: dict[str, Any], view: dict[str, Any], buffer_length: int) -> int:
    """Validate an accessor against its bufferView and return its byte length."""
    if not isinstance(accessor, dict):
        raise ValueError("GLB accessor is invalid")
    if "bufferView" not in accessor:
        return 0
    view_index = accessor.get("bufferView")
    if isinstance(view_index, bool) or not isinstance(view_index, int):
        raise ValueError("GLB accessor bufferView is invalid")
    count = accessor.get("count")
    if isinstance(count, bool) or not isinstance(count, int) or count <= 0:
        raise ValueError("GLB accessor count is invalid")
    component = accessor.get("componentType")
    component_sizes = {5120: 1, 5121: 1, 5122: 2, 5123: 2, 5125: 4, 5126: 4}
    if isinstance(component, bool) or component not in component_sizes:
        raise ValueError("GLB accessor componentType is invalid")
    kind = accessor.get("type")
    components = {"SCALAR": 1, "VEC2": 2, "VEC3": 3, "VEC4": 4, "MAT2": 4, "MAT3": 9, "MAT4": 16}
    if kind not in components:
        raise ValueError("GLB accessor type is invalid")
    offset = accessor.get("byteOffset", 0)
    if isinstance(offset, bool) or not isinstance(offset, int) or offset < 0:
        raise ValueError("GLB accessor byteOffset is invalid")
    element = components[kind] * component_sizes[component]
    view_offset = view.get("byteOffset", 0)
    view_length = view.get("byteLength")
    if (isinstance(view_offset, bool) or not isinstance(view_offset, int) or view_offset < 0
            or isinstance(view_length, bool) or not isinstance(view_length, int) or view_length <= 0
            or view_offset + view_length > buffer_length):
        raise ValueError("GLB bufferView is out of bounds")
    if offset % component_sizes[component] != 0 or view_offset % 4 != 0:
        raise ValueError("GLB accessor is not correctly aligned")
    required = offset + count * element
    if required > view_length:
        raise ValueError("GLB accessor exceeds its bufferView")
    return required


def validate_glb(path: Path, expected_objects: int | None = None) -> dict[str, Any]:
    """Strict structural validation of a binary glTF 2.0 file written by this exporter."""
    try:
        data = Path(path).read_bytes()
    except OSError as exc:
        raise ValueError("GLB file is missing or unreadable") from exc
    if len(data) < 28 or data[:4] != b"glTF":
        raise ValueError("Invalid GLB magic or truncated header")
    version, total = struct.unpack_from("<II", data, 4)
    if version != 2:
        raise ValueError("Unsupported GLB version")
    if total != len(data):
        raise ValueError("GLB header length does not match file size")
    json_length, json_type = struct.unpack_from("<II", data, 12)
    if json_type != 0x4E4F534A or json_length < 2 or 20 + json_length > len(data):
        raise ValueError("Invalid GLB JSON chunk")
    try:
        document = json.loads(data[20:20 + json_length].decode("utf-8").strip())
    except (UnicodeDecodeError, ValueError) as exc:
        raise ValueError("GLB JSON chunk is not valid JSON") from exc
    if not isinstance(document, dict) or not isinstance(document.get("asset"), dict) or document["asset"].get("version") != "2.0":
        raise ValueError("GLB asset is not glTF 2.0")
    binary_offset = 20 + json_length
    binary_length = 0
    binary = b""
    if binary_offset < len(data):
        if binary_offset + 8 > len(data):
            raise ValueError("Truncated GLB BIN chunk header")
        binary_length, binary_type = struct.unpack_from("<II", data, binary_offset)
        if binary_type != 0x004E4942 or binary_offset + 8 + binary_length != len(data):
            raise ValueError("Invalid GLB BIN chunk")
        binary = data[binary_offset + 8:]
    nodes = document.get("nodes")
    meshes = document.get("meshes")
    materials = document.get("materials")
    accessors = document.get("accessors")
    views = document.get("bufferViews")
    buffers = document.get("buffers")
    if not all(isinstance(item, list) for item in (nodes, meshes, materials, accessors, views, buffers)):
        raise ValueError("GLB is missing required top-level arrays")
    if not buffers or len(buffers) != 1 or not isinstance(buffers[0], dict):
        raise ValueError("GLB must contain exactly one binary buffer")
    if expected_objects is not None and len(nodes) != expected_objects:
        raise ValueError(f"GLB node count {len(nodes)} does not match expected {expected_objects}")
    scenes = document.get("scenes")
    if not isinstance(scenes, list) or not scenes or not isinstance(scenes[0], dict):
        raise ValueError("GLB has no scene")
    roots = scenes[0].get("nodes", [])
    if (not isinstance(roots, list) or any(
            isinstance(i, bool) or not isinstance(i, int) or not 0 <= i < len(nodes)
            for i in roots)):
        raise ValueError("GLB scene references an invalid node")
    buffer_length = buffers[0].get("byteLength")
    if (isinstance(buffer_length, bool) or not isinstance(buffer_length, int)
            or buffer_length <= 0 or buffers[0].get("uri") is not None):
        raise ValueError("GLB buffer length is invalid")
    if not binary or buffer_length > binary_length:
        raise ValueError("GLB buffer exceeds the BIN chunk")
    if binary_length - buffer_length > 3:
        raise ValueError("GLB BIN chunk contains unreferenced trailing data")
    for index, view in enumerate(views):
        if not isinstance(view, dict):
            raise ValueError(f"GLB bufferView {index} is invalid")
        if view.get("buffer") != 0:
            raise ValueError(f"GLB bufferView {index} references an invalid buffer")
        target = view.get("target")
        if target is not None and target not in (34962, 34963):
            raise ValueError(f"GLB bufferView {index} has an invalid target")
    for index, accessor in enumerate(accessors):
        if not isinstance(accessor, dict):
            raise ValueError(f"GLB accessor {index} is invalid")
        if "bufferView" not in accessor:
            raise ValueError(f"GLB accessor {index} has no bufferView")
        view_index = accessor.get("bufferView")
        if isinstance(view_index, bool) or not isinstance(view_index, int) or not 0 <= view_index < len(views):
            raise ValueError(f"GLB accessor {index} references an invalid bufferView")
        _validate_accessor_binding(accessor, views[view_index], buffer_length)
        if accessor.get("type") == "VEC3" and ("min" in accessor or "max" in accessor):
            for key in ("min", "max"):
                vec = accessor.get(key)
                if (not isinstance(vec, list) or len(vec) != 3
                        or any(isinstance(v, bool) or not isinstance(v, (int, float))
                               or not math.isfinite(float(v)) for v in vec)):
                    raise ValueError(f"GLB accessor {index} has invalid bounds")
    for index, material in enumerate(materials):
        pbr = material.get("pbrMetallicRoughness") if isinstance(material, dict) else None
        if not isinstance(pbr, dict):
            raise ValueError(f"GLB material {index} is invalid")
        color = pbr.get("baseColorFactor")
        if (not isinstance(color, list) or len(color) != 4
                or any(isinstance(c, bool) or not isinstance(c, (int, float))
                       or not math.isfinite(float(c)) or not 0 <= float(c) <= 1 for c in color)):
            raise ValueError(f"GLB material {index} has an invalid base color")
        roughness = pbr.get("roughnessFactor")
        if (isinstance(roughness, bool) or not isinstance(roughness, (int, float))
                or not math.isfinite(float(roughness)) or not 0 <= float(roughness) <= 1):
            raise ValueError(f"GLB material {index} has an invalid roughness")
        metallic = pbr.get("metallicFactor")
        if (isinstance(metallic, bool) or not isinstance(metallic, (int, float))
                or not math.isfinite(float(metallic)) or not 0 <= float(metallic) <= 1):
            raise ValueError(f"GLB material {index} has an invalid metallic factor")
    for index, mesh in enumerate(meshes):
        primitives = mesh.get("primitives") if isinstance(mesh, dict) else None
        if not isinstance(primitives, list) or not primitives:
            raise ValueError(f"GLB mesh {index} is invalid")
        for primitive in primitives:
            if not isinstance(primitive, dict):
                raise ValueError(f"GLB mesh {index} primitive is invalid")
            attributes = primitive.get("attributes", {})
            if not isinstance(attributes, dict):
                raise ValueError(f"GLB mesh {index} attributes are invalid")
            for key in ("POSITION", "NORMAL"):
                accessor_index = attributes.get(key)
                if isinstance(accessor_index, bool) or not isinstance(accessor_index, int) or not 0 <= accessor_index < len(accessors):
                    raise ValueError(f"GLB mesh {index} is missing {key}")
                if accessors[accessor_index].get("type") != "VEC3" or accessors[accessor_index].get("componentType") != 5126:
                    raise ValueError(f"GLB mesh {index} has an invalid {key} accessor")
            position_count = accessors[attributes["POSITION"]].get("count")
            if accessors[attributes["NORMAL"]].get("count") != position_count:
                raise ValueError(f"GLB mesh {index} normal count does not match positions")
            if "TEXCOORD_0" in attributes:
                uv_index = attributes["TEXCOORD_0"]
                if (isinstance(uv_index, bool) or not isinstance(uv_index, int)
                        or not 0 <= uv_index < len(accessors)
                        or accessors[uv_index].get("type") != "VEC2"
                        or accessors[uv_index].get("componentType") != 5126
                        or accessors[uv_index].get("count") != position_count):
                    raise ValueError(f"GLB mesh {index} has invalid texture coordinates")
            idx = primitive.get("indices")
            if isinstance(idx, bool) or not isinstance(idx, int) or not 0 <= idx < len(accessors):
                raise ValueError(f"GLB mesh {index} has invalid indices")
            index_accessor = accessors[idx]
            if index_accessor.get("type") != "SCALAR" or index_accessor.get("componentType") not in (5121, 5123, 5125):
                raise ValueError(f"GLB mesh {index} index accessor is invalid")
            index_count = index_accessor.get("count")
            if not isinstance(index_count, int) or index_count <= 0 or index_count % 3 != 0:
                raise ValueError(f"GLB mesh {index} index count is invalid")
            index_view = views[index_accessor["bufferView"]]
            index_start = index_view.get("byteOffset", 0) + index_accessor.get("byteOffset", 0)
            fmt, width = {5121: ("B", 1), 5123: ("H", 2), 5125: ("I", 4)}[index_accessor["componentType"]]
            if index_start + index_count * width > len(binary):
                raise ValueError(f"GLB mesh {index} indices exceed the BIN chunk")
            indices = struct.unpack_from(f"<{index_count}{fmt}", binary, index_start)
            if indices and max(indices) >= position_count:
                raise ValueError(f"GLB mesh {index} references vertices outside POSITION")
            mat = primitive.get("material")
            if isinstance(mat, bool) or not isinstance(mat, int) or not 0 <= mat < len(materials):
                raise ValueError(f"GLB mesh {index} has invalid material")
    for index, node in enumerate(nodes):
        if not isinstance(node, dict):
            raise ValueError(f"GLB node {index} is invalid")
        mesh_index = node.get("mesh")
        if isinstance(mesh_index, bool) or not isinstance(mesh_index, int) or not 0 <= mesh_index < len(meshes):
            raise ValueError(f"GLB node {index} references an invalid mesh")
        for key, length in (("translation", 3), ("rotation", 4), ("scale", 3)):
            if key in node:
                vec = node[key]
                if (not isinstance(vec, list) or len(vec) != length
                        or any(isinstance(v, bool) or not isinstance(v, (int, float)) or not math.isfinite(float(v)) for v in vec)):
                    raise ValueError(f"GLB node {index} has an invalid {key}")
        if "scale" in node and any(float(v) <= 0 for v in node["scale"]):
            raise ValueError(f"GLB node {index} has a non-positive scale")
        children = node.get("children")
        if children is not None:
            if (not isinstance(children, list)
                    or any(isinstance(i, bool) or not isinstance(i, int)
                           or not 0 <= i < len(nodes) or i == index for i in children)
                    or len(children) != len(set(children))):
                raise ValueError(f"GLB node {index} has invalid children")
    # Every node must be reachable from the scene root exactly once with no cycles.
    visiting: set[int] = set()
    visited: set[int] = set()
    def visit(node_index: int) -> None:
        if node_index in visiting:
            raise ValueError("GLB node hierarchy contains a cycle")
        if node_index in visited:
            raise ValueError("GLB node hierarchy contains multiple parents")
        visiting.add(node_index)
        for child in nodes[node_index].get("children", []):
            visit(child)
        visiting.remove(node_index)
        visited.add(node_index)
    for root in roots:
        visit(root)
    if len(visited) != len(nodes):
        raise ValueError("GLB contains orphaned nodes")
    return {"objects": len(nodes), "meshes": len(meshes), "materials": len(materials),
            "buffer_bytes": buffer_length, "has_uvs": all(
                "TEXCOORD_0" in primitive.get("attributes", {})
                for mesh in meshes for primitive in mesh.get("primitives", [])
            )}

def export_scene(scene: dict[str, Any], destination: Path) -> dict[str, int]:
    if not isinstance(scene, dict) or not isinstance(scene.get("objects"), list):
        raise ValueError("Scene must contain an objects list")
    raw_objects = scene["objects"]
    if len(raw_objects) > 512:
        raise ValueError("Scene exceeds the 512 object limit")
    objects: list[dict[str, Any]] = []
    for index, obj in enumerate(raw_objects):
        if not isinstance(obj, dict):
            raise ValueError(f"Scene object {index} is invalid")
        if obj.get("type") not in ALLOWED_TYPES:
            raise ValueError(f"Scene object {index} has an unsupported primitive type")
        objects.append(obj)
    blob = bytearray()
    buffer_views: list[dict[str, Any]] = []
    accessors: list[dict[str, Any]] = []
    meshes: list[dict[str, Any]] = []
    materials: list[dict[str, Any]] = []
    nodes: list[dict[str, Any]] = []
    node_records: list[dict[str, Any]] = []

    for obj in objects:
        name = obj.get("name")
        if not isinstance(name, str) or not name.strip():
            raise ValueError("Scene object is missing a name")
        if any(ord(character) < 32 or ord(character) == 127 for character in name):
            raise ValueError("Scene object name contains control characters")
    id_to_index: dict[str, int] = {}
    for index, obj in enumerate(objects):
        object_id = obj.get("id")
        if isinstance(object_id, str) and object_id and object_id not in id_to_index:
            id_to_index[object_id] = index
    parent_indices: list[int | None] = []
    for index, obj in enumerate(objects):
        parent = obj.get("parent")
        if parent is None:
            parent_indices.append(None)
            continue
        if not isinstance(parent, str) or not parent:
            raise ValueError(f"Object {obj.get('name', 'unnamed')} has an invalid parent reference")
        parent_index = id_to_index.get(parent)
        if parent_index is None:
            raise ValueError(f"Object {obj.get('name', 'unnamed')} references a missing parent")
        if parent_index == index:
            raise ValueError(f"Object {obj.get('name', 'unnamed')} cannot be its own parent")
        parent_indices.append(parent_index)
    for index in range(len(objects)):
        seen: set[int] = set()
        cursor: int | None = index
        while cursor is not None:
            if cursor in seen:
                raise ValueError("Scene parent hierarchy contains a cycle")
            seen.add(cursor)
            cursor = parent_indices[cursor]

    def add_view(data: bytes, target: int) -> int:
        while len(blob) % 4:
            blob.append(0)
        offset = len(blob)
        blob.extend(data)
        buffer_views.append({"buffer": 0, "byteOffset": offset, "byteLength": len(data), "target": target})
        return len(buffer_views) - 1

    for obj in objects:
        kind = obj["type"]
        vertices, normals, indices = _geometry(kind, obj.get("parameters"))
        transform = obj.get("transform")
        if not isinstance(transform, dict):
            raise ValueError(f"Object {name} has an invalid transform")
        position = _vector(transform.get("position", (0,0,0)), (0,0,0), "position", -100000, 100000)
        rotation = _vector(transform.get("rotation", (0,0,0)), (0,0,0), "rotation", -360000, 360000)
        scale = _vector(obj.get("scale", [1,1,1]), (1,1,1), "scale", 0.001, 100, absolute=True)
        material = obj.get("material")
        if material is None:
            material = {}
        if not isinstance(material, dict):
            raise ValueError(f"Object {name} has an invalid material")
        color = material.get("base_color", [0.65,0.72,0.82,1.0])
        if not isinstance(color, (list, tuple)) or len(color) not in (3,4):
            raise ValueError(f"Object {name} has an invalid material color")
        channels = []
        for channel in color:
            if isinstance(channel, bool):
                raise ValueError("Invalid material color")
            try:
                channel = float(channel)
            except (TypeError, ValueError, OverflowError):
                raise ValueError("Invalid material color")
            if not math.isfinite(channel) or not 0.0 <= channel <= 1.0:
                raise ValueError("Invalid material color")
            channels.append(channel)
        if len(channels) == 3:
            channels.append(1.0)
        roughness = material.get("roughness", 0.7)
        if isinstance(roughness, bool):
            raise ValueError("Invalid material roughness")
        try:
            roughness = float(roughness)
        except (TypeError, ValueError, OverflowError):
            raise ValueError("Invalid material roughness")
        if not math.isfinite(roughness) or not 0.0 <= roughness <= 1.0:
            raise ValueError("Invalid material roughness")

        pos_data = struct.pack("<%sf" % (len(vertices)*3), *(v for point in vertices for v in point))
        norm_data = struct.pack("<%sf" % (len(normals)*3), *(v for point in normals for v in point))
        uvs = _uvs(kind, len(vertices), obj.get("parameters"))
        if len(uvs) != len(vertices):
            raise ValueError("UV coordinates do not match exported vertex count")
        uv_data = struct.pack("<%sf" % (len(uvs)*2), *(v for pair in uvs for v in pair))
        index_data = struct.pack("<%sI" % len(indices), *indices)
        pv, nv, uv = add_view(pos_data, 34962), add_view(norm_data, 34962), add_view(uv_data, 34962)
        iv = add_view(index_data, 34963)
        flat = [value for point in vertices for value in point]
        accessors.append({"bufferView":pv,"componentType":5126,"count":len(vertices),"type":"VEC3",
                          "min":[min(flat[0::3]),min(flat[1::3]),min(flat[2::3])],
                          "max":[max(flat[0::3]),max(flat[1::3]),max(flat[2::3])]})
        pa = len(accessors)-1
        accessors.append({"bufferView":nv,"componentType":5126,"count":len(normals),"type":"VEC3"})
        na = len(accessors)-1
        accessors.append({"bufferView":uv,"componentType":5126,"count":len(uvs),"type":"VEC2"})
        ua = len(accessors)-1
        accessors.append({"bufferView":iv,"componentType":5125,"count":len(indices),"type":"SCALAR"})
        ia = len(accessors)-1
        mi = len(materials)
        materials.append({"name":str(obj.get("name","Material"))[:64],
                          "pbrMetallicRoughness":{"baseColorFactor":channels,"metallicFactor":0.0,"roughnessFactor":roughness}})
        mesh_index = len(meshes)
        meshes.append({"name":str(obj.get("name","Object"))[:64],
                       "primitives":[{"attributes":{"POSITION":pa,"NORMAL":na,"TEXCOORD_0":ua},"indices":ia,"material":mi}]})
        metadata = {}
        for key in ("id", "parent", "region", "owner", "revision", "updated_by"):
            value = obj.get(key)
            if isinstance(value, str):
                metadata[key] = value[:128]
            elif isinstance(value, int) and not isinstance(value, bool):
                metadata[key] = value
        for key in ("created_at", "updated_at"):
            value = obj.get(key)
            if isinstance(value, (int, float)) and not isinstance(value, bool) and math.isfinite(value):
                metadata[key] = value
        node_records.append({
            "name": str(obj.get("name", "Object"))[:64],
            "mesh": mesh_index,
            "position": position,
            "quaternion": _quaternion(rotation),
            "scale": scale,
            "extras": metadata,
        })

    children_indices: list[list[int]] = [[] for _ in node_records]
    roots: list[int] = []
    for index, parent_index in enumerate(parent_indices):
        if parent_index is None:
            roots.append(index)
        else:
            children_indices[parent_index].append(index)
    for index, record in enumerate(node_records):
        parent_index = parent_indices[index]
        if parent_index is None:
            translation, quaternion, scale = record["position"], record["quaternion"], record["scale"]
        else:
            translation, quaternion, scale = _local_transform(record, node_records[parent_index])
        node = {
            "name": record["name"], "mesh": record["mesh"],
            "translation": translation, "rotation": quaternion, "scale": scale,
        }
        if record["extras"]:
            node["extras"] = record["extras"]
        if children_indices[index]:
            node["children"] = children_indices[index]
        nodes.append(node)

    while len(blob) % 4:
        blob.append(0)
    scene_version = scene.get("version", 1) if isinstance(scene, dict) else 1
    if isinstance(scene_version, bool) or not isinstance(scene_version, int) or scene_version < 1:
        scene_version = 1
    scene_id = scene.get("scene_id", "main") if isinstance(scene, dict) else "main"
    document = {"asset":{"version":"2.0","generator":"JARVIS Spatial Forge local GLB exporter"},
                "extras":{"scene_id":str(scene_id)[:128],"scene_version":scene_version},
                "scene":0,"scenes":[{"nodes":roots}],"nodes":nodes,"meshes":meshes,
                "materials":materials,"buffers":[{"byteLength":len(blob)}],
                "bufferViews":buffer_views,"accessors":accessors}
    json_chunk = json.dumps(document,separators=(",",":")).encode("utf-8")
    while len(json_chunk) % 4:
        json_chunk += b" "
    total = 12 + 8 + len(json_chunk) + 8 + len(blob)
    destination.parent.mkdir(parents=True,exist_ok=True)
    data = (struct.pack("<III",0x46546C67,2,total)
        + struct.pack("<II",len(json_chunk),0x4E4F534A) + json_chunk
        + struct.pack("<II",len(blob),0x004E4942) + blob)
    temporary = destination.with_name(f".{destination.name}.{uuid.uuid4().hex}.tmp")
    try:
        temporary.write_bytes(data)
        temporary.replace(destination)
    finally:
        temporary.unlink(missing_ok=True)
    return {"objects":len(nodes),"meshes":len(meshes),"materials":len(materials)}
