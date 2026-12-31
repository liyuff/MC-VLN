"""Check mode selection, forward-only features and real route heights."""
from copy import deepcopy
import json
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest

from common.navigation import NavigationGeometry
from common.world_context import WorldContext
from dataset_tools.validation import check_path
from instruction.config import VISIBILITY_DEFAULTS
from .pipeline import _route_features, generate
from .profiles import make_plan


class WorldModes(unittest.TestCase):
    def test_default_plan_keeps_old_receipts_reusable(self):
        explicit = dict(block_layout="regular", topology="plaza_grid",
                        junction_mode="standard", landmark_set="classic", bridge_mode="off")
        normal = make_plan(seed=4)
        self.assertEqual(normal, make_plan(seed=4, wording_set="classic", **explicit))
        self.assertTrue(set(explicit).isdisjoint(normal["world"]))
        self.assertNotIn("wording_set", normal["instruction"])
        self.assertNotIn("require_feature", normal["path_limits"])

    def test_feature_constraints(self):
        for options in (dict(require_feature="bridge"), dict(require_feature="slope"),
                        dict(require_feature="fork"), dict(require_feature="arch"),
                        dict(junction_mode="y", require_feature="fork", difficulty="easy"),
                        dict(topology="multi_cluster", junction_mode="y"),
                        dict(topology="multi_cluster", difficulty="hard"),
                        dict(topology="multi_cluster", block_layout="irregular"),
                        dict(block_layout="free"), dict(bridge_mode="water"),
                        dict(landmark_set="new"), dict(wording_set="new")):
            with self.subTest(options=options), self.assertRaises(ValueError):
                make_plan(seed=4, **options)
        plan = make_plan(seed=5, junction_mode="y", require_feature="fork")
        self.assertEqual(plan["path_limits"]["require_feature"], "fork")
        self.assertEqual(plan["route"]["min_diagonal_segments"], 1)
        self.assertEqual(plan["route"]["max_diagonal_segments"], 1)
        cluster = make_plan("medium", seed=4, topology="multi_cluster")
        self.assertEqual(cluster["world"]["road_geometry"], "orthogonal")

    def test_retired_generation_options_are_rejected_before_writing(self):
        with self.assertRaises(TypeError):
            make_plan(terrain="rolling")
        with TemporaryDirectory() as temp:
            root = Path(temp)/"unexpected"
            for section, key, value in (("world", "terrain", "gentle"),
                                        ("path_limits", "require_feature", "slope")):
                plan = make_plan(seed=4)
                plan[section][key] = value
                with self.assertRaisesRegex(ValueError, "level roads"):
                    generate(root, plan)
                self.assertFalse(root.exists())

    def test_ignore_merge_and_bridge_approaches_when_counting_slopes(self):
        seq = [5,5.5,6,6,6.5,7,6.5,6,5.5,5]
        route = {"path_world":[[i,y,0] for i,y in enumerate(seq)],
                 "anchor_ids":["stem","fork","branch","bank","end"],
                 "edge_distances":[2,1,4,2], "road_segment_ids":["lead","arm","deck","exit"]}
        network = {"bridge":{"road_segment_id":"deck"}}
        forward = _route_features(route, network, {"fork":"stem"})
        self.assertEqual(forward, dict(low_y=5, high_y=7, ascent=1, descent=1, fork_count=1, bridge=True))
        reverse = {k:items[::-1] for k,items in route.items()}
        backward = _route_features(reverse, network, {"fork":"stem"})
        self.assertEqual(backward, dict(forward, fork_count=0))

    def test_body_can_touch_a_higher_cell_at_integer_coordinates(self):
        nav = NavigationGeometry.__new__(NavigationGeometry)
        nav.origin = (0,5,0)
        nav.pavement = {(1,1):1, (2,1):0, (3,1):0, (1,2):0, (2,2):0}
        self.assertEqual(nav.feet_at(1,1), 5.5)
        self.assertEqual(nav.feet_at(2,1), 5.5)
        self.assertEqual(nav.feet_at(1,2), 5.5)
        self.assertEqual(nav.feet_at(2,2), 5.5)
        self.assertEqual(nav.feet_at(3,1), 5)
        with self.assertRaisesRegex(ValueError, "no grade"):
            nav.feet_at(4,1)

    def test_two_cabins_must_be_in_the_same_view(self):
        with TemporaryDirectory() as temp:
            root = Path(temp)/"map_95305"
            plan = make_plan("medium", seed=95305, route_seed=42, style="snowy", block_layout="irregular",
                             landmark_set="expanded", wording_set="expanded",
                             junction_mode="y", bridge_mode="stream", granularity="natural",
                             num_routes=5, num_variants=3)
            result = generate(root, plan)
            world = WorldContext.load(root)
            labels = json.loads(Path(result["instructions_path"]).read_bytes())
            routes = json.loads(Path(result["routes_path"]).read_bytes())["routes"]
            old = world.visibility(VISIBILITY_DEFAULTS)
            views = world.visibility(dict(VISIBILITY_DEFAULTS, feature_version=2))
            bid = "bldg_033"
            self.assertTrue(world.scene.buildings[bid]["template_id"].endswith("/ski_gondolas"))
            self.assertEqual(len(views.paired[bid]), 2)
            # From here a pylon and just one car fill the old bounding box.
            point = [0, 5, 25]
            self.assertGreaterEqual(old.visible_ratio(bid, point, 180), old.min_ratio)
            self.assertEqual(views.visible_ratio(bid, point, 180), 0)
            path = routes[4]["path_world"]
            self.assertEqual(path[44], point)
            seen = views.visible_span(bid, path, 36, 51)
            self.assertEqual(seen, [36, 40])
            for version in labels["routes"][4]["instructions"]:
                mentions = [m for s in version["sentences"] for m in s["landmark_mentions"]
                            if m["building_id"] == bid]
                self.assertTrue(mentions)
                self.assertEqual(mentions[0]["expected_visible_span"], seen)

    def test_gates_and_moving_obstacles_share_the_bridge_map(self):
        with TemporaryDirectory() as temp:
            root = Path(temp)/"map_83810"
            plan = make_plan("medium", seed=83810, style="desert", block_layout="irregular",
                             landmark_set="expanded", wording_set="expanded",
                             junction_mode="y", bridge_mode="stream", granularity="natural",
                             interaction_mode="on", dynamic_types="all")
            result = generate(root, plan)
            world = WorldContext.load(root)
            manifest = world.manifest
            self.assertEqual({g["kind"] for g in manifest["interactions"]},
                             {"button", "lever", "pressure_plate", "wooden_door"})
            self.assertEqual({m["kind"] for m in manifest["dynamic_obstacles"]},
                             {"rising_pillar", "rising_gate", "minecart", "pendulum"})
            bridge = manifest["road_network"]["bridge"]["road_segment_id"]
            for item in manifest["interactions"] + manifest["dynamic_obstacles"]:
                self.assertNotEqual(item["road_segment_id"], bridge)
            route, = json.loads(Path(result["routes_path"]).read_bytes())["routes"]
            self.assertTrue(route["interactions"] and route["dynamic_obstacles"] and route["obstacles"])
            check_path((world.geometry, world.obstacles), route)

    def test_live_format_with_front_steps_and_level_bridge(self):
        with TemporaryDirectory() as temp:
            root = Path(temp)/"map_95307"
            plan = make_plan("easy", seed=95307, style="desert", block_layout="irregular",
                             landmark_set="expanded", wording_set="expanded", overrides={"route":"medium"},
                             junction_mode="y", bridge_mode="stream", require_feature="bridge",
                             granularity="natural", num_routes=2, num_variants=3)
            result = generate(root, plan)
            self.assertEqual(result["num_instructions"], 6)
            world = WorldContext.load(root)
            self.assertFalse(world.anchors.issues)
            data = json.loads(Path(result["routes_path"]).read_bytes())
            labels = json.loads(Path(result["instructions_path"]).read_bytes())
            self.assertEqual(labels["config"]["wording_set"], "expanded")
            self.assertTrue(all(row["features"]["bridge"] for row in result["routes"]))
            for route in data["routes"]:
                check_path((world.geometry, world.obstacles), route)
                self.assertEqual({p[1] for p in route["path_world"]}, {world.manifest["world"]["feet_y"]})
                point = len(route["path_world"]) // 2
                bad = deepcopy(route)
                bad["path_world"][point][1] -= .5
                with self.assertRaisesRegex(ValueError,"Invalid route point"):
                    check_path((world.geometry,world.obstacles), bad)
            # The row before the butcher shop's steps was retained as paving.
            # Standing on its integer corner would put one foot on the stairs.
            shop, = (b for b in world.manifest["buildings"] if b["template_id"].endswith("desert_butcher_shop_1"))
            entry, = (e for e in shop["entrances"] if e["is_primary"])
            self.assertEqual(entry["approach_world_pos"], [-86,5,87])
            self.assertEqual(world.geometry.feet_at(-86,86),5)
            changed = deepcopy(plan)
            changed["world"]["block_layout"] = "ring"
            with self.assertRaisesRegex(ValueError, "settings or files changed"):
                generate(root, changed, reuse_world=True)
