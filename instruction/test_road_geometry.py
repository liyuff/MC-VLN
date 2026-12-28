"""Road-selection geometry tests without loading a Minecraft runtime."""
from math import sqrt
from unittest import TestCase
from unittest.mock import Mock

from .events import NavigationEvent, build_scene_context
from .road_geometry import road_distances, road_options


def graph(ends, edges=None, **settings):
    points = {"j": (0, 0), **ends}
    nodes = [dict(id=k, world_pos=p) for k, p in points.items()]
    segments = [dict(id=k, from_node=a, to_node=b, **settings.get(k, {}))
                for k, (a, b) in (edges or {k: ("j", k) for k in ends}).items()]
    return build_scene_context(dict(road_network=dict(nodes=nodes, segments=segments)))


def event(target="out"):
    return NavigationEvent("ev", "JUNCTION", 1, (1, 1), (0, 5, 0), source_ids=dict(
        node_id="j", incoming_segment_id="in", outgoing_segment_id=target))


class RoadDistanceTests(TestCase):
    def test_main_continuation_not_a_choice_even_when_targeted(self):
        ends = {"in": (0, -8), "out": (-8, 0), "east": (8, 0), "ahead": (0, 8)}
        scene = graph(ends, **{sid: dict(kind="main") for sid in ends})
        box = (1, 5, 2, 6)
        for target in ("out", "east", "ahead"):
            self.assertEqual(set(road_distances(scene, event(target), box)), {"out", "east"})
        # Replaying an old document on the same scene must not leak the old pool.
        old = road_options(scene, event(), exclude_main_straight=False)
        self.assertEqual(set(old(box)), {"out", "east", "ahead"})
        self.assertEqual(set(road_distances(scene, event(), box)), {"out", "east"})

    def test_heading_uses_local_tangents_with_reversed_diagonal_centerlines(self):
        scene = graph({"in": (-8, -5), "ahead": (8, 8), "out": (8, 0), "west": (-8, 0)},
                      **{"in": dict(kind="main", centerline=[[-8, -5], [-5, -5], [0, 0]]),
                         "ahead": dict(kind="main", centerline=[[8, 8], [0, 0]]),
                         "out": dict(kind="main"), "west": dict(kind="main")})
        self.assertEqual(set(road_distances(scene, event(), (1, 5, 2, 6))), {"out", "west"})

    def test_spur_is_not_a_continuation_of_a_main_road(self):
        ends = {"in": (0, -8), "out": (-8, 0), "ahead": (0, 8)}
        for src, dst in (("spur", "main"), ("main", "spur"), ("spur", "spur")):
            scene = graph(ends, **{"in": dict(kind=src), "ahead": dict(kind=dst),
                                   "out": dict(kind="main")})
            self.assertEqual(set(road_distances(scene, event(), (1, 5, 2, 6))), {"out", "ahead"})

    def test_excluded_main_still_contributes_to_shared_paving(self):
        scene = graph({"in": (0, -8), "out": (-8, 0), "east": (8, 0), "ahead": (0, 8)},
                      **{"in": dict(kind="main", bbox_xz=[-1, -8, 1, 0]),
                         "out": dict(kind="main", bbox_xz=[-8, -1, 0, 1]),
                         "east": dict(kind="main", bbox_xz=[0, -1, 8, 1]),
                         "ahead": dict(kind="main", bbox_xz=[-1, 0, 1, 8])})
        self.assertEqual(road_distances(scene, event(), (0, 4, 0, 4)),
                         {"out": sqrt(5.), "east": sqrt(5.)})

    def test_geometry_shared_by_approach_and_separate_across_maps(self):
        ends = {"in": (0, -8), "out": (-10, 0), "east": (10, 0)}
        scene = graph(ends)
        box = (-6, 2, -5, 3)
        expected = road_distances(scene, event(), box)
        self.assertEqual(len(scene.road_measures), 1)
        self.assertEqual(road_distances(scene, event(), box), expected)
        self.assertEqual(len(scene.road_measures), 1)
        road_distances(scene, event("east"), box)
        self.assertEqual(len(scene.road_measures), 2)
        self.assertFalse(graph(ends).road_measures)

    def test_measure_once_per_box_without_sharing_mutable_evidence(self):
        scene = graph({"in": (0, -8), "out": (-10, 0), "east": (10, 0)})
        options = road_options(scene, event())
        gap = options.measures["out"] = Mock(wraps=options.measures["out"])
        box = [-6, 2, -5, 3]
        distances = options(box)
        distances["out"] = 99.
        self.assertEqual(road_distances(scene, event(), tuple(box))["out"], 2.)
        gap.assert_called_once()
        box[1] = 1
        self.assertEqual(options(box)["out"], 1.)
        self.assertEqual(gap.call_count, 2)

    def test_opposite_exits_are_finite_and_use_the_whole_footprint(self):
        scene = graph({"in": (0, -8), "out": (-10, 0), "east": (10, 0)})
        # An infinite line would assign equal distances. The foot of the
        # perpendicular only lies on the west road.
        self.assertEqual(road_distances(scene, event(), (-8, -5, -6, -3)),
                         {"out": 3., "east": sqrt(45.)})
        self.assertEqual(road_distances(scene, event(), (11, -1, 15, 1))["east"], 1.)

    def test_diagonal_projection_end_cap_and_crossing(self):
        scene = graph({"in": (0, -8), "out": (5, 5), "west": (-10, 0)},
                      out=dict(centerline=[[5, 5], [0, 0]]))
        options = road_options(scene, event())
        self.assertAlmostEqual(options((4, 1, 5, 2))["out"], sqrt(2.))
        self.assertAlmostEqual(options((8, 6, 9, 7))["out"], sqrt(10.))
        self.assertEqual(options((2, 0, 3, 5))["out"], 0.)

    def test_width_and_common_start_trim(self):
        scene = graph({"in": (0, -10), "out": (-8, 0), "east": (8, 0)},
                      out=dict(width=2), east=dict(width=2))
        self.assertEqual(road_distances(scene, event(), (0, 2, 0, 2)),
                         {"out": sqrt(2.), "east": sqrt(2.)})
        self.assertEqual(road_distances(scene, event(), (-5, 3, -2, 4))["out"], 2.)

    def test_exact_paving_and_shared_junction_cells(self):
        scene = graph({"in": (0, 10), "out": (-10, 0), "east": (10, 0)},
                      **{"in": dict(bbox_xz=[-1, 0, 1, 10]),
                         "out": dict(bbox_xz=[-10, -1, 0, 1]),
                         "east": dict(bbox_xz=[0, 0, 10, 1])})
        options = road_options(scene, event())
        self.assertEqual(options((0, 4, 0, 4))["out"], sqrt(5.))
        # The even-width spur extends toward +Z, not symmetrically around 0.
        self.assertEqual(options((5, 4, 5, 4))["east"], 2.)
        self.assertEqual(options((5, -4, 5, -4))["east"], 3.)

    def test_diagonal_paving_does_not_fill_its_bounding_box(self):
        scene = graph({"in": (0, -9), "out": (8, 8), "east": (10, 0)},
                      **{"in": dict(bbox_xz=[0, -9, 0, 0]),
                         "out": dict(bbox_xz=[0, 0, 8, 8], cells_xz=[[x, x] for x in range(9)]),
                         "east": dict(bbox_xz=[0, 0, 10, 0])})
        self.assertEqual(road_distances(scene, event(), (8, 0, 8, 0))["out"], sqrt(18.))

    def test_continue_past_alias_and_stop_at_next_real_choice(self):
        ends = {"a": (0, -10), "b": (0, 0), "c": (2, 0), "d": (9, 0),
                "e": (20, 0), "f": (9, 8), "g": (-5, 0)}
        scene = graph(ends, {"in": "aj", "zero": "jb", "out": "bc", "copy": "bc",
                             "next": "cd", "further": "de", "side": "df", "west": "jg"})
        self.assertEqual(road_distances(scene, event(), (12, 0, 13, 2)), {"out": 3., "west": 12.})

    def test_no_selection_when_geometry_is_missing_or_ambiguous(self):
        scene = graph({"in": (0, 8), "out": (-8, 0)})
        self.assertFalse(road_distances(scene, event(), (1, 2, 3, 4)))
        scene = graph({"in": (0, 8), "out": (-8, 0), "east": (4, 0)})
        for target in ("in", "unknown"):
            self.assertFalse(road_distances(scene, event(target), (1, 2, 3, 4)))
        for box in (None, (1, 2, -1, 3), (0, float("nan"), 1, 3)):
            self.assertFalse(road_distances(scene, event(), box))
        short = graph({"in": (0, 8), "out": (-1, 0), "east": (4, 0)}, east=dict(width=3))
        self.assertFalse(road_distances(short, event(), (1, 2, 3, 4)))
