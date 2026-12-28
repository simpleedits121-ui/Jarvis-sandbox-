from pathlib import Path
import tempfile
import unittest

from jarvis_worker.nanobot.construction import (
    build_from_spec, combine_meshes, extrude_face, make_box, make_cylinder, make_uv_sphere,
)
from jarvis_worker.nanobot.mesh import Mesh
from jarvis_worker.nanobot.store import SpatialWorldStore
from jarvis_worker.nanobot.validation import validate_mesh


def signed_volume(mesh):
    volume = 0.0
    for face in mesh.faces:
        origin = mesh.vertices[face[0]]
        for index in range(1, len(face) - 1):
            a = mesh.vertices[face[index]]
            b = mesh.vertices[face[index + 1]]
            volume += origin.dot(a.cross(b)) / 6.0
    return volume


class ConstructionTests(unittest.TestCase):
    def test_primitives_are_closed_valid_and_outward_wound(self):
        meshes = (make_box((2, 3, 4)), make_cylinder(1.0, 2.0, 12), make_uv_sphere(1.0, 8, 12))
        for mesh in meshes:
            report = validate_mesh(mesh, enforce_closed=True)
            self.assertTrue(report.valid, report.to_dict())
            self.assertEqual(report.boundary_edge_count, 0)
            self.assertEqual(report.non_manifold_edge_count, 0)
            self.assertTrue(mesh.normals)
            self.assertGreater(signed_volume(mesh), 0.0)

    def test_box_dimensions_and_center(self):
        mesh = make_box((2, 4, 6), center=(1, 2, 3))
        bounds = mesh.bounds()
        self.assertEqual(bounds.min_pt.to_tuple(), (0.0, 0.0, 0.0))
        self.assertEqual(bounds.max_pt.to_tuple(), (2.0, 4.0, 6.0))

    def test_extrude_face_returns_new_closed_mesh_without_mutating_input(self):
        source = make_box((2, 2, 2))
        original = source.to_json()
        result = extrude_face(source, 5, 1.5)
        self.assertEqual(source.to_json(), original)
        self.assertEqual(len(result.vertices), len(source.vertices) + 4)
        self.assertEqual(len(result.faces), len(source.faces) + 4)
        self.assertTrue(validate_mesh(result, enforce_closed=True).valid)
        self.assertGreater(signed_volume(result), signed_volume(source))

    def test_combine_offsets_indices_and_keeps_components(self):
        left = make_box((1, 1, 1), center=(-2, 0, 0))
        right = make_box((1, 1, 1), center=(2, 0, 0))
        combined = combine_meshes([left, right])
        self.assertEqual(len(combined.vertices), 16)
        self.assertEqual(len(combined.faces), 12)
        self.assertEqual(max(max(face) for face in combined.faces), 15)
        self.assertTrue(validate_mesh(combined, enforce_closed=True).valid)

    def test_build_spec_persists_and_obj_roundtrips(self):
        spec = {
            "name": "tower",
            "parts": [
                {"id": "base", "primitive": "box", "size": [4, 1, 4], "position": [0, 0.5, 0]},
                {"id": "shaft", "primitive": "box", "size": [2, 5, 2], "position": [0, 3.5, 0]},
                {"id": "roof", "primitive": "cylinder", "radius": 1.6, "height": 1.5, "segments": 8, "position": [0, 6.75, 0]},
            ],
        }
        mesh = build_from_spec(spec)
        with tempfile.TemporaryDirectory() as directory:
            store = SpatialWorldStore(Path(directory))
            self.assertEqual(store.create_scene("tower_scene", mesh, name="tower"), 0)
            self.assertTrue(validate_mesh(mesh, enforce_closed=True).valid)
            restored = Mesh.load_obj(store.export_scene_obj("tower_scene"))
            self.assertEqual(len(restored.vertices), len(mesh.vertices))
            self.assertEqual(len(restored.faces), len(mesh.faces))
            store.close()
            reopened = SpatialWorldStore(Path(directory))
            revision, persisted = reopened.get_scene("tower_scene")
            self.assertEqual(revision, 0)
            self.assertEqual(len(persisted.vertices), len(mesh.vertices))
            self.assertEqual(len(persisted.faces), len(mesh.faces))
            reopened.close()

    def test_invalid_specs_are_rejected(self):
        invalid = [
            {"name": "bad", "parts": [{"primitive": "box", "size": [1, 0, 1]}]},
            {"name": "bad", "parts": [{"primitive": "box", "size": [1, -1, 1]}]},
            {"name": "bad", "parts": [{"primitive": "box", "size": [1, True, 1]}]},
            {"name": "bad", "parts": [{"primitive": "box", "size": [1, 1, 1], "code": "import os"}]},
            {"name": "bad", "parts": [{"primitive": "cylinder", "radius": 1, "height": 1, "segments": 1000}]},
            {"name": "bad", "parts": [{"primitive": "sphere", "radius": 1}]},
            {"name": "bad", "parts": [{"primitive": "box", "size": [1, 1, 1], "id": "same"},
                                       {"primitive": "box", "size": [1, 1, 1], "id": "same"}]},
        ]
        for spec in invalid:
            with self.subTest(spec=spec), self.assertRaises(ValueError):
                build_from_spec(spec)

    def test_extrusion_rejects_invalid_face(self):
        with self.assertRaises(IndexError):
            extrude_face(make_box((1, 1, 1)), 99, 1.0)


if __name__ == "__main__":
    unittest.main()
