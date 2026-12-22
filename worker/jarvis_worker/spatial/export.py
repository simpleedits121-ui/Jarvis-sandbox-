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
    if value is None:
        value = default
    if not isinstance(value, (list, tuple)) or len(value) != 3:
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
            number = abs(number)
        result.append(max(lower, min(upper, number)))
    return result


def _quaternion(rotation: list[float]) -> list[float]:
    x, y, z = (math.radians(value) * 0.5 for value in rotation)
    sx, cx = math.sin(x), math.cos(x)
    sy, cy = math.sin(y), math.cos(y)
    sz, cz = math.sin(z), math.cos(z)
    return [sx*cy*cz - cx*sy*sz, cx*sy*cz + sx*cy*sz,
            cx*cy*sz - sx*sy*cz, cx*cy*cz + sx*sy*sz]


def export_scene(scene: dict[str, Any], destination: Path) -> dict[str, int]:
    objects = scene.get("objects", []) if isinstance(scene, dict) else []
    if not isinstance(objects, list):
        objects = []
    objects = [obj for obj in objects[-512:] if isinstance(obj, dict) and obj.get("type") in ALLOWED_TYPES]
    blob = bytearray()
    buffer_views: list[dict[str, Any]] = []
    accessors: list[dict[str, Any]] = []
    meshes: list[dict[str, Any]] = []
    materials: list[dict[str, Any]] = []
    nodes: list[dict[str, Any]] = []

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
        transform = obj.get("transform") if isinstance(obj.get("transform"), dict) else {}
        position = _vector(transform.get("position"), (0,0,0), "position", -100000, 100000)
        rotation = _vector(transform.get("rotation"), (0,0,0), "rotation", -360000, 360000)
        scale = _vector(obj.get("scale", [1,1,1]), (1,1,1), "scale", 0.001, 100, absolute=True)
        material = obj.get("material", {})
        if not isinstance(material, dict):
            material = {}
        color = material.get("base_color", [0.65,0.72,0.82,1.0])
        if not isinstance(color, (list, tuple)) or len(color) not in (3,4):
            color = [0.65,0.72,0.82,1.0]
        channels = []
        for channel in color:
            if isinstance(channel, bool):
                raise ValueError("Invalid material color")
            try:
                channel = float(channel)
            except (TypeError, ValueError, OverflowError):
                raise ValueError("Invalid material color")
            if not math.isfinite(channel):
                raise ValueError("Invalid material color")
            channels.append(max(0.0, min(1.0, channel)))
        if len(channels) == 3:
            channels.append(1.0)
        roughness = material.get("roughness", 0.7)
        if isinstance(roughness, bool):
            raise ValueError("Invalid material roughness")
        try:
            roughness = float(roughness)
        except (TypeError, ValueError, OverflowError):
            raise ValueError("Invalid material roughness")
        if not math.isfinite(roughness):
            raise ValueError("Invalid material roughness")
        roughness = max(0.0, min(1.0, roughness))

        pos_data = struct.pack("<%sf" % (len(vertices)*3), *(v for point in vertices for v in point))
        norm_data = struct.pack("<%sf" % (len(normals)*3), *(v for point in normals for v in point))
        index_data = struct.pack("<%sI" % len(indices), *indices)
        pv, nv, iv = add_view(pos_data, 34962), add_view(norm_data, 34962), add_view(index_data, 34963)
        flat = [value for point in vertices for value in point]
        accessors.append({"bufferView":pv,"componentType":5126,"count":len(vertices),"type":"VEC3",
                          "min":[min(flat[0::3]),min(flat[1::3]),min(flat[2::3])],
                          "max":[max(flat[0::3]),max(flat[1::3]),max(flat[2::3])]})
        pa = len(accessors)-1
        accessors.append({"bufferView":nv,"componentType":5126,"count":len(normals),"type":"VEC3"})
        na = len(accessors)-1
        accessors.append({"bufferView":iv,"componentType":5125,"count":len(indices),"type":"SCALAR"})
        ia = len(accessors)-1
        mi = len(materials)
        materials.append({"name":str(obj.get("name","Material"))[:64],
                          "pbrMetallicRoughness":{"baseColorFactor":channels,"metallicFactor":0.0,"roughnessFactor":roughness}})
        mesh_index = len(meshes)
        meshes.append({"name":str(obj.get("name","Object"))[:64],
                       "primitives":[{"attributes":{"POSITION":pa,"NORMAL":na},"indices":ia,"material":mi}]})
        node = {"name":str(obj.get("name","Object"))[:64],"mesh":mesh_index,
                "translation":position,"rotation":_quaternion(rotation),"scale":scale}
        metadata = {}
        for key in ("id", "region", "owner", "revision", "updated_by"):
            value = obj.get(key)
            if isinstance(value, str):
                metadata[key] = value[:128]
            elif isinstance(value, int) and not isinstance(value, bool):
                metadata[key] = value
        for key in ("created_at", "updated_at"):
            value = obj.get(key)
            if isinstance(value, (int, float)) and not isinstance(value, bool) and math.isfinite(value):
                metadata[key] = value
        if metadata:
            node["extras"] = metadata
        nodes.append(node)

    while len(blob) % 4:
        blob.append(0)
    scene_version = scene.get("version", 1) if isinstance(scene, dict) else 1
    if isinstance(scene_version, bool) or not isinstance(scene_version, int) or scene_version < 1:
        scene_version = 1
    scene_id = scene.get("scene_id", "main") if isinstance(scene, dict) else "main"
    document = {"asset":{"version":"2.0","generator":"JARVIS Spatial Forge local GLB exporter"},
                "extras":{"scene_id":str(scene_id)[:128],"scene_version":scene_version},
                "scene":0,"scenes":[{"nodes":list(range(len(nodes)))}],"nodes":nodes,"meshes":meshes,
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
