"""The grid index and the physical length differ on a 45° connector."""

import json
import math
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest

from . import NavigationGeometry, RouteConfig, generate_routes
from .road_graph import diagonal_path


class DiagonalTests(unittest.TestCase):
    def setUp(self):
        folder = TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.directory = Path(folder.name)
        points = [(-16, -12), (-4, -12), (8, 0), (8, 12)]
        nodes = [dict(node_id=str(i), world_pos=[x, 5, z]) for i, (x, z) in enumerate(points)]
        segments = [dict(segment_id=f"s{i}", from_node=str(i), to_node=str(i+1),
                         kind="main", axis=axis, width=3,
                         centerline=[nodes[i]["world_pos"], nodes[i+1]["world_pos"]])
                    for i, axis in enumerate(("x", "diag", "z"))]
        self.diag = segments[1]
        self.diag.update(bbox_xz=dict(min=[-5, -13], max=[9, 1]),
                         cells_xz=[[x, z] for x in range(-5, 10) for z in range(-13, 2)
                                   if abs(x-z-8) <= 2])
        self.manifest = dict(world=dict(feet_y=5, bounds=dict(min=[-18, 0, -16], size=[40, 16, 40])),
                             road_network=dict(geometry="diagonal", nodes=nodes, segments=segments))

    def generate(self, **options):
        (self.directory / "manifest.json").write_text(json.dumps(self.manifest))
        return generate_routes(RouteConfig.from_map_dir(
            self.directory, num_routes=1, min_steps=36, max_sampling_attempts=64,
            min_landmark_decisions=0, min_landmark_dependent_junctions=0, **options))

    def test_exact_centerline_and_both_length_budgets(self):
        result = self.generate(max_steps=41)
        route, = result.routes
        self.assertEqual(route["num_steps"], 36)
        self.assertAlmostEqual(route["length_blocks"], 24 + 12*math.sqrt(2))
        self.assertEqual(route["diagonal_segments"], 1)
        self.assertEqual(route["edge_distances"], [12, 12, 12])
        expected = [[-4+i, 5, -12+i] for i in range(13)]
        self.assertIn(route["path_world"][12:25], [expected, expected[::-1]])
        self.assertEqual(result.report["diagonal_counts"], [1])
        self.assertEqual(self.generate(max_steps=40).routes, [])
        self.assertEqual(self.generate(min_diagonal_segments=2).routes, [])
        self.assertEqual(self.generate(max_diagonal_segments=0).routes, [])

    def test_missing_corner_is_unsafe_even_inside_bbox(self):
        geometry = NavigationGeometry(self.manifest)
        self.assertIsNotNone(diagonal_path(self.diag, geometry.origin, geometry))
        self.diag["cells_xz"].remove([0, -9])
        self.assertIsNone(diagonal_path(self.diag, geometry.origin, geometry))
        self.assertEqual(self.generate().routes, [])

    def test_obstructed_corner_cannot_be_skipped(self):
        self.manifest["buildings"] = [dict(instance_id="wall",
                                            footprint_xz=dict(min=[0, -9], max=[0, -9]))]
        self.assertEqual(self.generate().routes, [])

    def test_reject_135_degree_entry_in_both_directions(self):
        self.manifest["road_network"]["nodes"][0]["world_pos"][0] = 8
        self.assertEqual(self.generate().routes, [])

    def test_limits_are_integers_within_first_stage(self):
        for options in (dict(min_diagonal_segments=-1), dict(min_diagonal_segments=True),
                        dict(max_diagonal_segments=3), dict(min_diagonal_segments=2, max_diagonal_segments=1)):
            with self.subTest(options=options), self.assertRaises(ValueError):
                self.generate(**options)
