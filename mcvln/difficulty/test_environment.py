"""Coverage of physical junction counting and environment presets."""
import unittest

from ..instruction.events import build_scene_context
from .environment import environment_options, environment_stats, route_environment


class EnvironmentTests(unittest.TestCase):
    def setUp(self):
        points = dict(w=(-5, 0), j=(0, 0), alias=(0, 0), t=(5, 0), e=(10, 0),
                      n=(0, -5), s=(0, 5), p=(5, -5), x=(5, 5))
        connections = [("w","j"), ("j","t"), ("alias","n"), ("j","s"), ("t","e"), ("t","p")]
        self.manifest = dict(
            road_network=dict(nodes=[dict(id=k, world_pos=p) for k,p in points.items()],
                              segments=[dict(id=a+b, from_node=a, to_node=b) for a,b in connections]
                              + [dict(id="tx", kind="spur", target_building_id="prop",
                                      from_node="t", to_node="x")]),
            buildings=[dict(id=str(i), template_id=k, worldgen_tier="core_building",
                            building_ref="the barn") for i,k in enumerate(("barn", "barn", "barn2"))]
                       + [dict(id="prop", worldgen_tier="prop", template_id="chair")],
            world=dict(bounds=dict(size=[100,32,100])), spec=dict(building_gap=8,template_reuse=0.3))
        self.scene = build_scene_context(self.manifest)

    def test_profiles_and_statistics(self):
        self.assertEqual([environment_options(k)["building_count"] for k in ("easy","medium","hard")],
                         [36,50,60])
        result = environment_stats(self.manifest)
        # Reading a previous world must preserve its actual, non-default gap.
        self.assertEqual(result["building_gap"], 8)
        self.assertEqual(result["buildings_per_10000_blocks"], 3)
        self.assertEqual(result["repeated_names"], 2)
        self.assertEqual(result["template_reuse_actual"], 0.333333)
        self.assertEqual(result["junctions"], 2)
        self.assertEqual(result["complex_junctions"], 1)

    def test_outbound_only_ignore_endpoints_aliases_and_props(self):
        route = dict(path_world=[[x, 1, 0] for x in (-5,0,5,10,5,0,-5)],turnaround_index=3)
        for level in ("easy","medium","hard"):
            stats, reason = route_environment(self.scene,route,level)
            self.assertIsNone(reason)
            self.assertEqual(stats["junctions"], 2)
            self.assertEqual(stats["complex_junction_fraction"], 0.5)

    def test_gates(self):
        def reason(level, path):
            return route_environment(self.scene,dict(path_world=[[x, 1, 0] for x in path]),level)[1]
        self.assertEqual(reason("medium", [0,5]), "too_few_junctions")
        self.assertEqual(reason("hard", [0,5,10]), "too_few_complex_junctions")
        self.assertEqual(reason("easy", [-5,0,5]), "too_many_complex_junctions")
        self.assertIsNone(reason("hard", [-5,0,5]))
