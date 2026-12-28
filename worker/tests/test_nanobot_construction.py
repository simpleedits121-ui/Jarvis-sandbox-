from pathlib import Path

import pytest

from jarvis_worker.nanobot.construction import (
    build_from_spec, combine_meshes, extrude_face, make_box, make_cylinder, make_uv_sphere,
)
from jarvis_worker.nanobot.mesh import Mesh
from jarvis_worker.nanobot.store import SpatialWorldStore
from jarvis_worker.nanobot.validation import validate_mesh


@pytest.mark.parametrize("mesh", [
    make_box((2, 3, 4)),
    make_cylinder(1.0, 2.0, segments=12),
    make_uv_sphere(1.0, rings=8, segments=12),
])
def test_primitives_are_closed_valid_meshes(mesh):
    report = validate_mesh(mesh, enforce_closed=True)
    assert report.valid, report.to_dict()
    assert report.boundary_edge_count == 0
    assert report.non_manifold_edge_count == 0
    assert mesh.normals


def _signed_volume(mesh):
    volume = 0.0
    for face in mesh.faces:
        origin = mesh.vertices[face[0]]
        for index in range(1, len(face) - 1):
            a = mesh.vertices[face[index]]
            b = mesh.vertices[face[index + 1]]
            volume += origin.dot(a.cross(b)) / 6.0
    return volume


def test_primitives_have_outward_face_winding():
    for mesh in (make_box((2, 2, 2)), make_cylinder(1, 2, 12), make_uv_sphere(1, 8, 12)):
        assert _signed_volume(mesh) > 0.0


def test_box_dimensions_and_center():
    mesh = make_box((2, 4, 6), center=(1, 2, 3))
    bounds = mesh.bounds()
    assert bounds.min_pt.to_tuple() == (0.0, 0.0, 0.0)
    assert bounds.max_pt.to_tuple() == (2.0, 4.0, 6.0)


def test_extrude_face_returns_new_closed_mesh_without_mutating_input():
    source = make_box((2, 2, 2))
    original = source.to_json()
    result = extrude_face(source, 5, 1.5)
    assert source.to_json() == original
    assert len(result.vertices) == len(source.vertices) + 4
    assert len(result.faces) == len(source.faces) + 4
    assert validate_mesh(result, enforce_closed=True).valid


def test_combine_offsets_indices_and_keeps_components():
    left = make_box((1, 1, 1), center=(-2, 0, 0))
    right = make_box((1, 1, 1), center=(2, 0, 0))
    combined = combine_meshes([left, right])
    assert len(combined.vertices) == 16
    assert len(combined.faces) == 12
    assert max(max(face) for face in combined.faces) == 15
    assert validate_mesh(combined, enforce_closed=True).valid


def test_build_spec_persists_and_obj_roundtrips(tmp_path: Path):
    spec = {
        "name": "tower",
        "parts": [
            {"id": "base", "primitive": "box", "size": [4, 1, 4], "position": [0, 0.5, 0]},
            {"id": "shaft", "primitive": "box", "size": [2, 5, 2], "position": [0, 3.5, 0]},
            {"id": "roof", "primitive": "cylinder", "radius": 1.6, "height": 1.5, "segments": 8, "position": [0, 6.75, 0]},
        ],
    }
    mesh = build_from_spec(spec)
    store = SpatialWorldStore(tmp_path)
    revision = store.create_scene("tower_scene", mesh, name="tower")
    assert revision == 0
    assert validate_mesh(mesh, enforce_closed=True).valid
    obj_path = store.export_scene_obj("tower_scene")
    restored = Mesh.load_obj(obj_path)
    assert len(restored.vertices) == len(mesh.vertices)
    assert len(restored.faces) == len(mesh.faces)
    store.close()
    reopened = SpatialWorldStore(tmp_path)
    rev2, persisted = reopened.get_scene("tower_scene")
    assert rev2 == 0
    assert len(persisted.vertices) == len(mesh.vertices)
    assert len(persisted.faces) == len(mesh.faces)
    reopened.close()


@pytest.mark.parametrize("spec", [
    {"name": "bad", "parts": [{"primitive": "box", "size": [1, 0, 1]}]},
    {"name": "bad", "parts": [{"primitive": "box", "size": [1, -1, 1]}]},
    {"name": "bad", "parts": [{"primitive": "box", "size": [1, 1, 1], "code": "import os"}]},
    {"name": "bad", "parts": [{"primitive": "cylinder", "radius": 1, "height": 1, "segments": 1000}]},
    {"name": "bad", "parts": [{"primitive": "sphere", "radius": 1}]},
    {"name": "bad", "parts": [{"primitive": "box", "size": [1, 1, 1], "id": "same"},
                               {"primitive": "box", "size": [1, 1, 1], "id": "same"}]},
])
def test_invalid_specs_are_rejected(spec):
    with pytest.raises(ValueError):
        build_from_spec(spec)


def test_extrusion_rejects_invalid_face():
    with pytest.raises(IndexError):
        extrude_face(make_box((1, 1, 1)), 99, 1.0)
