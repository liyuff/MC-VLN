import json
import random
import unittest
from itertools import combinations, product

from frontage import checked_frontage
from utils.config import DEFAULT_OUTPUT
from generation.canvas import build_canvas
from generation.geometry import overlaps
from generation.layout import layout
from generation.sampler import Pick, sample, templates_for_generation
from generation.spec import DISTRICT_LAYOUTS, STYLES, TOPOLOGIES, WorldSpec


@unittest.skipUnless((DEFAULT_OUTPUT / "worldgen_templates.json").exists(), "requires a template index")
class LayoutTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.records = json.loads((DEFAULT_OUTPUT / "worldgen_templates.json").read_text(encoding="utf-8"))

    def draw(self, **opts):
        spec = WorldSpec(output_dir="unused", **opts)
        rng = random.Random(spec.seed)
        topology, _, picks = sample(spec, self.records, rng)
        return layout(spec, topology, picks, rng)

    def test_diagonals_leave_buildings_and_streets_intact(self):
        from generation.diagonal import diagonal_cells
        from obstacles import plan_obstacles
        spec = WorldSpec(seed=42, road_geometry="diagonal", obstacle_mode="mixed")
        baseline, original, spawn = self.draw(seed=42)
        buildings, roads, new_spawn = self.draw(seed=42, road_geometry="diagonal")
        self.assertEqual((baseline, spawn), (buildings, new_spawn))
        self.assertNotIn("geometry", original)
        links = [s for s in roads["segments"] if s["axis"] == "diag"]
        self.assertGreater(len(links), 0)
        nodes = {n["node_id"]:n["world_pos"] for n in roads["nodes"]}
        for link in links:
            a, b = [nodes[link[key]][::2] for key in ("from_node", "to_node")]
            self.assertEqual(diagonal_cells(a,b), link["cells_xz"])
            self.assertEqual(abs(a[0]-b[0]), abs(a[1]-b[1]))
            self.assertLess(len(link["cells_xz"]), (abs(a[0]-b[0])+1)**2)
            for key in ("from_node", "to_node"):
                self.assertEqual(2, sum(link[key] in (s["from_node"], s["to_node"])
                                        for s in roads["segments"] if s["axis"] != "diag"))
        plan_obstacles(spec, roads)
        self.assertTrue(roads["obstacles"])
        self.assertTrue(all(site["axis"] in ("x","z") for site in roads["obstacles"]))

    def test_diagonal_limit(self):
        opts = dict(seed=100, road_geometry="diagonal", style="plains", all_templates=True)
        buildings, roads, _ = self.draw(**opts)
        links = [s for s in roads["segments"] if s["axis"] == "diag"]
        self.assertGreater(len(links), 6)
        self.assertLessEqual(len(links), 12)
        again, fewer, _ = self.draw(**opts, max_diagonal_roads=6)
        self.assertEqual(again, buildings)
        self.assertEqual([s for s in fewer["segments"] if s["axis"] == "diag"], links[:6])
        for invalid in (0, 13, 1.5, True):
            with self.assertRaisesRegex(ValueError, "max_diagonal_roads"):
                WorldSpec(max_diagonal_roads=invalid)

    def test_default_one_style_per_world(self):
        seen = set()
        for seed in range(32):
            spec = WorldSpec(seed=seed)
            topology, theme, picks = sample(spec, self.records, random.Random(seed))
            self.assertEqual(theme, "single_style")
            styles = {p.record["style"] for p in picks}
            self.assertEqual(len(styles), 1)
            seen.update(styles)
            fixed = WorldSpec(seed=seed, style=next(iter(styles)))
            self.assertEqual(sample(fixed, self.records, random.Random(seed)), (topology, theme, picks))
        self.assertEqual(seen, set(STYLES))

    def test_plains_pool_merges_templates_without_relabeling_the_library(self):
        self.assertEqual(set(STYLES), {"desert", "plains", "snowy", "taiga"})
        self.assertEqual(len(STYLES), 4)
        original = {r["template_id"]: (r["style"], tuple(r["keywords"]), r["structure_path"])
                    for r in self.records}
        pool = list(templates_for_generation(self.records))
        self.assertEqual([r["template_id"] for r in pool], list(original))
        for r in pool:
            source, _, path = original[r["template_id"]]
            self.assertEqual(r["structure_path"], path)
            if source in ("plains", "savanna"):
                self.assertEqual(r["style"], "plains")
                self.assertIn("plains", r["keywords"])
                self.assertNotIn("savanna", r["keywords"])
                self.assertNotIn("savanna", r["suitable_environments"])
            else:
                self.assertEqual(source, r["style"])
        spec = WorldSpec(seed=42, style="plains")
        _, _, picks = sample(spec, self.records, random.Random(spec.seed))
        self.assertEqual({p.record["style"] for p in picks}, {"plains"})
        self.assertEqual({original[p.record["template_id"]][0] for p in picks if not p.prop},
                         {"plains", "savanna"})
        self.assertEqual(original, {r["template_id"]: (r["style"], tuple(r["keywords"]), r["structure_path"])
                                    for r in self.records})

    def test_savanna_alias_and_quotas(self):
        quotas = {"plains": 2, "savanna": 1}
        spec = WorldSpec(seed=42, style="savanna", quota=quotas)
        self.assertEqual(spec.style, "plains")
        self.assertEqual(spec.quota, {"plains": 3})
        self.assertEqual(quotas, {"plains": 2, "savanna": 1})
        _, _, picks = sample(spec, self.records, random.Random(42))
        self.assertGreaterEqual(sum("plains" in p.record["keywords"] for p in picks), 3)
        old = [r for r in self.records if r["style"] == "savanna"]
        _, _, picks = sample(WorldSpec(seed=11, style="plains", building_count=5, quota={"house": 2},
                                      all_templates=True),
                             old, random.Random(11))
        self.assertEqual({p.record["style"] for p in picks}, {"plains"})

    def test_all_modes_respect_one_style_including_landmarks_and_props(self):
        for theme, style, seed in product(("auto", "single_style", "frontier_abandoned",
                                           "landmark_expedition"), (*STYLES, "savanna", None), range(8)):
            with self.subTest(theme=theme, style=style, seed=seed):
                spec = WorldSpec(seed=seed, style=style, theme=theme, building_count=12)
                _, actual, picks = sample(spec, self.records, random.Random(seed))
                self.assertNotEqual(actual, "mixed_style")
                styles = {p.record["style"] for p in picks}
                self.assertEqual(len(styles), 1)
                self.assertTrue(styles <= set(STYLES))
                if style:
                    self.assertEqual(styles, {spec.style})

    def test_single_style_quota_never_borrows_other_styles(self):
        spec = WorldSpec(seed=34, quota={"hospital": 2, "windmill": 2, "fountain": 1},
                         all_templates=True)
        _, _, picks = sample(spec, self.records, random.Random(spec.seed))
        self.assertEqual({p.record["style"] for p in picks}, {"plains"})
        for key, count in spec.quota.items():
            self.assertGreaterEqual(sum(key in p.record["keywords"] for p in picks), count)
        with self.assertRaisesRegex(ValueError, "quota 'windmill'"):
            self.draw(seed=34, style="snowy", quota={"windmill": 1})

    def test_reviewed_quota_stays_in_one_style(self):
        spec = WorldSpec(seed=34, quota={"hospital": 2, "windmill": 2})
        _, _, picks = sample(spec, self.records, random.Random(spec.seed))
        self.assertEqual({p.record["style"] for p in picks}, {"plains"})
        for key, count in spec.quota.items():
            self.assertGreaterEqual(sum(key in p.record["keywords"] for p in picks), count)
        with self.assertRaisesRegex(ValueError, "park_bench"):
            self.draw(seed=34, quota={"park_bench": 1})

    def test_no_mixed_style_or_conflicting_quota_in_other_modes(self):
        with self.assertRaisesRegex(ValueError, "mixed_style"):
            WorldSpec(theme="mixed_style")
        for theme in ("auto", "frontier_abandoned", "landmark_expedition"):
            for key in ("windmill", "fountain"):
                with self.subTest(theme=theme, key=key), self.assertRaisesRegex(ValueError, "quota"):
                    self.draw(seed=0, style="snowy", theme=theme, quota={key: 1})
            with self.assertRaisesRegex(ValueError, "quota"):
                self.draw(seed=0, theme=theme, quota={"snowy": 1, "desert": 1})

    def test_quota(self):
        quota = {"house": 5, "library": 1, "smith": 1, "watchtower": 1, "windmill": 1}
        buildings, _, _ = self.draw(seed=12, building_count=1, quota=quota, theme="single_style")
        for key, count in quota.items():
            matched = [b for b in buildings if key in b["keywords"]]
            self.assertEqual(len(matched), count)
            if key == "house":
                self.assertTrue(all(b["subcategory"] == "house" for b in matched))
        buildings, _, _ = self.draw(seed=34, building_count=3, quota={"igloo": 3}, topology="plaza_grid")
        self.assertEqual(len({b["rotation"] for b in buildings if "igloo" in b["keywords"]}), 3)
        with self.assertRaisesRegex(ValueError, "missing-keyword"):
            self.draw(seed=1, quota={"missing-keyword": 1})

    def test_doorless_entrances_face_the_road_in_all_rotations(self):
        # Check the actual opening, independently of the declared facing.
        records = {r["template_id"]: r for r in templates_for_generation(self.records)}
        for tid in ("minecraft:igloo/top", "minecraft:pillager_outpost/watchtower",
                    "minecraft:pillager_outpost/watchtower_overgrown"):
            seen = set()
            record = records[tid]
            for seed in range(32):
                spec = WorldSpec("unused", seed=seed, topology="plaza_grid", building_count=1)
                buildings, roads, _ = layout(spec, spec.topology, [Pick(record, 0)], random.Random(seed))
                building, = buildings
                angle = building["rotation"]
                if angle in seen:
                    continue
                seen.add(angle)
                with self.subTest(template=tid, rotation=angle):
                    canvas = build_canvas(spec, buildings, roads, [record])
                    ox, _, oz = canvas.origin
                    spur, = [s for s in roads["segments"] if s["kind"] == "spur"]
                    (sx, _, sz), (x, y, z) = spur["centerline"]
                    dx = (x > sx) - (x < sx)
                    dz = (z > sz) - (z < sz)
                    self.assertEqual(abs(dx) + abs(dz), 1)
                    for i in (1, 2, 3):
                        column = canvas.grid[x+i*dx-ox, y:y+2, z+i*dz-oz]
                        self.assertFalse(column.any(), "road faces a blocked doorway")
                if len(seen) == 4:
                    break
            self.assertEqual(seen, {0, 90, 180, 270}, tid)

    def test_bundled_library_and_landmark_names(self):
        self.assertEqual(len({frozenset(r) for r in self.records}), 1)
        for theme in ("frontier_abandoned", "landmark_expedition"):
            buildings, _, _ = self.draw(seed=42, building_count=8, theme=theme,
                                        quota={"watchtower": 1, "windmill": 1})
            windmill = next(b for b in buildings if "windmill" in b["keywords"])
            self.assertIn(windmill["name_en"], {"windmill with white sails", "red brick windmill",
                                                "timber-framed windmill"})
            self.assertEqual(windmill["building_ref"], "the " + windmill["name_en"])
            self.assertIn("windmill", windmill["building_ref"])

    def test_special_quota_and_regular_pool(self):
        buildings, _, _ = self.draw(seed=0, building_count=1, quota={"watchtower": 1}, all_templates=True)
        self.assertTrue(any("watchtower" in b["keywords"] for b in buildings))
        for seed, raw in product(range(10), (False, True)):
            spec = WorldSpec(seed=seed, theme="landmark_expedition", quota={"house": 6}, all_templates=raw)
            _, _, picks = sample(spec, self.records, random.Random(seed))
            for p in picks:
                self.assertFalse(p.record["abandoned"])
                self.assertNotIn(p.record["category"], ("ruined_portal", "shipwreck"))
                self.assertNotEqual(p.record["structure_kind"], "camp_component")

    def test_frontier_requires_abandoned_building(self):
        for style in STYLES:
            for quota in ({}, {"house": 1}):
                spec = WorldSpec(style=style, building_count=1, theme="frontier_abandoned", quota=quota)
                _, _, picks = sample(spec, self.records, random.Random(0))
                self.assertTrue(any(p.record["abandoned"] and p.record["style"] == style for p in picks))
        with self.assertRaisesRegex(ValueError, "quota"):
            self.draw(seed=0, building_count=1, theme="frontier_abandoned", quota={"windmill": 1})
        # This synthetic library omits IDs from the default selection.
        reduced = [r for r in self.records if not r["abandoned"]]
        with self.assertRaisesRegex(ValueError, "frontier_abandoned"):
            sample(WorldSpec(theme="frontier_abandoned", all_templates=True), reduced, random.Random(0))
        for seed in range(20):
            spec = WorldSpec(theme="auto", building_count=3, all_templates=True)
            _, theme, _ = sample(spec, reduced, random.Random(seed))
            self.assertNotEqual(theme, "frontier_abandoned")

    def test_seeded_district_layout(self):
        modes = {WorldSpec(output_dir="unused", seed=i).district_layout for i in range(100)}
        self.assertEqual(modes, set(DISTRICT_LAYOUTS))
        self.assertEqual(modes, {"rural_west", "rural_east", "rural_north", "rural_south",
                                 "rural_center", "urban_center"})
        with self.assertRaisesRegex(ValueError, "district_layout"):
            WorldSpec(output_dir="unused", district_layout="diagonal")
        opts = dict(seed=42, building_count=6, quota={"house": 2, "windmill": 2})
        chosen = WorldSpec(output_dir="unused", **opts).district_layout
        self.assertEqual(self.draw(**opts), self.draw(**opts, district_layout=chosen))

    def assert_district_clearance(self, buildings, mode):
        regions = {"rural": [], "urban": []}
        for b in buildings:
            expected = "urban" if b["template_id"].startswith("mcvln:") else "rural"
            self.assertEqual(b["district"], expected)
            regions[expected].append(b["footprint_xz"])
        rural, urban = regions["rural"], regions["urban"]
        if mode.endswith("_center"):
            inner, outer = (rural, urban) if mode == "rural_center" else (urban, rural)

            # A box can straddle either axis, so its nearest point need not be a corner.
            def nearest_radius(box):
                xmin, zmin = box["min"]
                xmax, zmax = box["max"]
                return max(0, xmin, zmin, -xmax, -zmax)

            farthest = max(abs(v) for box in inner for v in box["min"] + box["max"])
            nearest = min(map(nearest_radius, outer))
            self.assertGreaterEqual(nearest - farthest, 8)
        else:
            axis = 0 if mode in ("rural_west", "rural_east") else 1
            low, high = (rural, urban) if mode in ("rural_west", "rural_north") else (urban, rural)
            self.assertGreaterEqual(min(b["min"][axis] for b in high) - max(b["max"][axis] for b in low), 8)

    def use_town_center(self):
        # Exercise external libraries with a plaza anchor without bundling an extra structure.
        house = next(r for r in self.records if r["style"] == "plains" and r["subcategory"] == "house"
                     and r["worldgen_tier"] == "core_building" and r["template_id"].startswith("minecraft:"))
        center = dict(house, template_id="test:town_center", subcategory="town_center",
                      keywords=["town_center", "plains", "core_building"])
        self.records = [*self.records, center]

    def test_separate_districts(self):
        # Include explicit props, the village center and an urban landmark.
        self.use_town_center()
        quota = {"town_center": 1, "house": 2, "clock_tower": 1, "windmill": 2,
                 "fountain": 1, "statue": 1}
        for topology, mode in product((*TOPOLOGIES, "auto"), DISTRICT_LAYOUTS):
            with self.subTest(topology=topology, district_layout=mode):
                buildings, roads, spawn = self.draw(seed=42, topology=topology, building_count=24,
                                                    style="plains", quota=quota,
                                                    district_layout=mode, all_templates=True)
                self.assert_district_clearance(buildings, mode)
                graph = {tuple(n["world_pos"]): set() for n in roads["nodes"]}
                for segment in roads["segments"]:
                    a, b = map(tuple, segment["centerline"])
                    graph[a].add(b)
                    graph[b].add(a)
                todo, reached = [tuple(spawn)], set()
                while todo:
                    point = todo.pop()
                    if point not in reached:
                        reached.add(point)
                        todo.extend(graph[point] - reached)
                self.assertEqual(reached, set(graph))

    def test_single_district_props(self):
        for key, zone, style in (("house", "rural", "snowy"), ("windmill", "urban", "plains")):
            with self.subTest(key=key):
                buildings, _, _ = self.draw(seed=42, building_count=3, topology="plaza_grid",
                                            style=style, theme="single_style", quota={key: 3})
                self.assertEqual({b["district"] for b in buildings}, {zone})
                self.assertTrue(any(b["worldgen_tier"] == "prop" for b in buildings))

    def test_building_gap_default_and_override(self):
        self.assertEqual(WorldSpec(seed=17).building_gap, 4)
        with self.assertRaisesRegex(ValueError, "building_gap"):
            WorldSpec(seed=17, building_gap=3)
        buildings, _, _ = self.draw(seed=17, building_count=20, building_gap=5)
        main = [b["footprint_xz"] for b in buildings if b["worldgen_tier"] != "prop"]
        for a, b in combinations(main, 2):
            self.assertFalse(overlaps(a, b, 5))

    def test_only_supported_topologies_can_be_generated(self):
        self.assertEqual(set(TOPOLOGIES), {"plaza_grid", "multi_cluster"})
        for name in ("plaza_hub", "crossroads", "unknown"):
            with self.subTest(topology=name):
                with self.assertRaisesRegex(ValueError, "topology"):
                    WorldSpec(topology=name)
                with self.assertRaisesRegex(ValueError, "topology"):
                    layout(WorldSpec(seed=42), name, [], random.Random(42))

    def test_auto_topology_and_explicit_replay(self):
        for count in (1, 5, 6, 20):
            chosen = set()
            for seed in range(8):
                with self.subTest(count=count, seed=seed):
                    opts = dict(seed=seed, building_count=count)
                    spec = WorldSpec(topology="auto", **opts)
                    topology, _, _ = sample(spec, self.records, random.Random(seed))
                    chosen.add(topology)
                    self.assertEqual(self.draw(topology="auto", **opts),
                                     self.draw(topology=topology, **opts))
            self.assertEqual(chosen, {"plaza_grid"} if count < 6 else set(TOPOLOGIES))

    def test_topologies(self):
        for seed in (17, 20261210):
            for topology in TOPOLOGIES:
                for count in (1, 8, 20, 35):
                    with self.subTest(seed=seed, topology=topology, count=count):
                        buildings, roads, _ = self.draw(seed=seed, topology=topology, building_count=count)
                        segments = {s["segment_id"]: s for s in roads["segments"]}
                        for a, b in combinations(buildings, 2):
                            gap = 2 if "prop" in (a["worldgen_tier"], b["worldgen_tier"]) else 4
                            self.assertFalse(overlaps(a["footprint_xz"], b["footprint_xz"], gap))
                        for b in buildings:
                            own = checked_frontage(b, segments)
                            self.assertEqual([s for s in segments.values()
                                              if overlaps(b["footprint_xz"], s["bbox_xz"])],
                                             [own] if own else [])
                            if b["worldgen_tier"] == "prop":
                                self.assertEqual(b["entrances"], [])
                                self.assertIsNone(b["primary_entrance_id"])
                                self.assertFalse(any(s["target_building_id"] == b["instance_id"]
                                                     for s in segments.values()))
                                if topology == "multi_cluster":
                                    # A three-wide main road ends one cell from its centerline.
                                    self.assertTrue(any(s["kind"] == "main"
                                                        and overlaps(b["footprint_xz"], s["bbox_xz"], 2)
                                                        for s in segments.values()))
                                continue
                            e = next(e for e in b["entrances"] if e["is_primary"])
                            junction, end = segments[e["connected_road_segment_id"]]["centerline"]
                            self.assertEqual(e["approach_world_pos"], end)
                            dx, dz = junction[0]-end[0], junction[2]-end[2]
                            if topology == "multi_cluster":
                                # Measure the setback to the lot, excluding the inset path.
                                setback = abs(dx) + abs(dz) + 1 - b.get("approach_inset", 0)
                                self.assertEqual(setback, 5)
                            facing = "east" if dx > 0 else "west" if dx < 0 else "south" if dz > 0 else "north"
                            self.assertEqual(facing, e["outdoor_facing"])

    def test_empty_plaza_is_a_four_way_crossing(self):
        self.use_town_center()
        # Cover a single district without a landmark, odd and even mixed grids,
        # and both orientations of the district split.
        for count, mode in ((3, "rural_west"), (26, "rural_north"), (60, "auto")):
            with self.subTest(count=count, mode=mode):
                quota = {"windmill": 3} if count == 3 else {"town_center": 1, "windmill": 1}
                _, roads, spawn = self.draw(seed=42, building_count=count,
                                            district_layout=mode, quota=quota,
                                            all_templates="town_center" in quota)
                self.assertEqual(spawn, [0, 5, 0])
                directions, main_nodes = [], set()
                for s in roads["segments"]:
                    if s["kind"] != "main":
                        continue
                    main_nodes.update((s["from_node"], s["to_node"]))
                    a, b = s["centerline"]
                    if any(max(abs(p[0]), abs(p[2])) <= 4 for p in (a, b)):
                        self.assertTrue(a[0] == b[0] == 0 or a[2] == b[2] == 0)
                    if spawn in (a, b):
                        x, _, z = b if a == spawn else a
                        dist = abs(x) + abs(z)
                        directions.append((x // dist, z // dist))
                self.assertCountEqual(directions, [(1, 0), (-1, 0), (0, 1), (0, -1)])
                for s in roads["segments"]:
                    if s["kind"] == "spur":
                        self.assertIn(s["from_node"], main_nodes)

    def test_crossing_driveways_do_not_form_a_smaller_ring(self):
        # These four houses can put two driveways in the same quadrant.
        _, roads, _ = self.draw(seed=2, topology="plaza_grid", building_count=4, quota={"house": 4})
        spurs = [s for s in roads["segments"] if s["kind"] == "spur"]
        for a, b in combinations(spurs, 2):
            if a["axis"] != b["axis"]:
                self.assertFalse(overlaps(a["bbox_xz"], b["bbox_xz"]))

    def test_occupied_plaza_keeps_its_ring(self):
        self.use_town_center()
        buildings, roads, spawn = self.draw(seed=42, building_count=1,
                                            quota={"town_center": 1}, all_templates=True)
        box = buildings[0]["footprint_xz"]
        xmin, zmin = box["min"]
        xmax, zmax = box["max"]
        self.assertEqual(spawn, [0, 5, zmax + 3])
        corners = set(product((xmin - 3, xmax + 3), (zmin - 3, zmax + 3)))
        points = {(x, z) for s in roads["segments"] if s["kind"] == "main"
                  for x, _, z in s["centerline"]}
        self.assertTrue(corners <= points)
        self.assertNotIn((0, 0), points)

    def test_single_style_plaza_keeps_town_center(self):
        self.use_town_center()
        for count in (1, 10, 11, 25, 26, 45, 46, 60):
            with self.subTest(count=count):
                buildings, _, _ = self.draw(seed=42, topology="plaza_grid", building_count=count,
                                             theme="single_style", style="plains", all_templates=True)
                self.assertEqual(buildings[0]["subcategory"], "town_center")
                self.assertEqual({b["style"] for b in buildings}, {"plains"})

    def test_plaza_grid_perimeter_and_connectivity(self):
        self.use_town_center()
        for count in (1, 10, 11, 25, 26, 45, 46, 60):
            with self.subTest(count=count):
                buildings, roads, spawn = self.draw(seed=42, topology="plaza_grid", building_count=count,
                                                    all_templates=True)
                self.assertEqual(sum(b["worldgen_tier"] != "prop" for b in buildings), count)
                styles = {b["style"] for b in buildings if b["worldgen_tier"] != "prop"}
                self.assertEqual(len(styles), 1)
                network = {tuple(n["world_pos"]): set() for n in roads["nodes"]}
                for s in roads["segments"]:
                    a, b = map(tuple, s["centerline"])
                    self.assertNotEqual(a, b)
                    self.assertNotIn(b, network[a])
                    network[a].add(b)
                    network[b].add(a)
                todo, seen = [tuple(spawn)], set()
                while todo:
                    pos = todo.pop()
                    if pos not in seen:
                        seen.add(pos)
                        todo.extend(network[pos] - seen)
                self.assertEqual(seen, set(network))
                r = max(x for x, _, _ in network)
                for b in buildings:
                    box = b["footprint_xz"]
                    self.assertTrue(min(box["min"]) > -r and max(box["max"]) < r)
                for axis in (0, 2):
                    for side in (-r, r):
                        on_side = sorted(p for p in network if p[axis] == side)
                        self.assertEqual(on_side[0][2-axis], -r)
                        self.assertEqual(on_side[-1][2-axis], r)
                        for a, b in zip(on_side, on_side[1:]):
                            self.assertIn(b, network[a])

    def test_plaza_grid_reproducible(self):
        self.assertEqual(self.draw(seed=42, building_count=60),
                         self.draw(seed=42, building_count=60, topology="plaza_grid"))
