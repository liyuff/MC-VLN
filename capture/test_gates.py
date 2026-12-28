from math import cos, radians, sin
from types import SimpleNamespace
import unittest

from common.interactions import KINDS, REMOTE, annotate, encounters, mirror_interactions, reference_path, validate_interactions
from .config import CaptureConfig
from .follower import RouteFollower
from .gates import check_gate_passages
from .models import Pose


def scene(kind, sign=1, axis="z", side=1):
    dx, dz = (sign, 0) if axis=="x" else (0, sign)
    path = [[j*dx, 5, j*dz] for j in range(-9, 10)]
    gate = dict(interaction_id="gate", center=[0,5,0], kind=kind, axis=axis)
    if kind == "button":
        gate["buttons"] = [[(-dx-side*dz)*s, 6, (-dz+side*dx)*s] for s in (1,-1)]
    if kind in REMOTE:
        gate["trigger"] = [-2*dx-2*side*dz, 5+int(kind=="lever"), -2*dz+2*side*dx]
    route = dict(path_world=path)
    route["interactions"] = encounters(route,[gate])
    if kind in REMOTE:
        route["reference_path_world"] = reference_path(path, route["interactions"])
    return route, [gate]


class Gates(unittest.TestCase):
    def test_visit_roadside_controls_and_reject_wrong_distance(self):
        for kind in REMOTE:
            route, gates = scene(kind)
            g = route["interactions"][0]
            self.assertEqual(abs(g["trigger"][0]), 2)
            self.assertEqual(abs(g["visit"][0]), 1 if kind == "lever" else 2)
            # Straight walking down the center cannot operate either control.
            path = [(.5, 5, .5+i/5) for i in range(-45, 46)]
            self.assertFalse(check_gate_passages(route, path, [0]*(len(path)-1))[0]["passed"])
            for offset in (0, 1, 3, 4, 5):
                shifted = dict(gates[0], trigger=[offset, g["trigger"][1], -2])
                with self.assertRaises(ValueError):
                    encounters(route, [shifted])
            for gap in range(2, 6):
                moved = dict(gates[0], trigger=[2, g["trigger"][1], -gap])
                hit, = encounters(route, [moved])
                self.assertEqual(hit["path_index"]-hit["branch_index"], gap)
            for gap in (1, 6):
                moved = dict(gates[0], trigger=[2, g["trigger"][1], -gap])
                with self.assertRaises(ValueError):
                    encounters(route, [moved])
            long_path = {"path_world": [[0,5,j] for j in range(-18,10)]}
            moved = dict(gates[0], trigger=[2,g["trigger"][1],-12])
            with self.assertRaises(ValueError):
                encounters(long_path, [moved], max_trigger_distance=11)
            hit, = encounters(long_path, [moved], max_trigger_distance=12)
            self.assertEqual(hit["branch_index"], 6)

    def test_remote_route_does_not_credit_a_direct_crossing_or_forged_target(self):
        for kind in REMOTE:
            route, gates = scene(kind)
            gate = route["interactions"][0]
            self.assertIn(gate["visit"], route["reference_path_world"])
            self.assertNotIn(gate["visit"], route["path_world"])
            straight = [(.5,5,.5+i/5) for i in range(-40,15)]
            self.assertFalse(check_gate_passages(route,straight,[1]*len(straight),
                                               views=[(0,0)]*len(straight))[0]["passed"])
            with self.assertRaises(ValueError):
                validate_interactions(dict(route,reference_path_world=route["path_world"]),
                                      {"interactions":gates})
            with self.assertRaises(ValueError):
                encounters(dict(path_world=route["path_world"][::-1]),gates)
            with self.assertRaises(ValueError):
                encounters(route, [dict(gates[0],trigger=[0,5,-1])])
            with self.assertRaises(ValueError):
                encounters(route, [dict(gates[0],trigger=None)])

    def test_encounters_and_limits(self):
        route, gates = scene("button")
        cfg = SimpleNamespace(min_interactions=None,max_interactions=None,required_interactions=())
        self.assertIsNone(annotate(route,cfg,gates))
        cfg.required_interactions = ("wooden_door",)
        self.assertEqual(annotate(route,cfg,gates),"required_interaction_missing")
        cfg.max_interactions = 0
        self.assertEqual(annotate(route,cfg,gates),"interaction_count")
        route["interactions"][0]["side"] = "left"
        with self.assertRaises(ValueError):
            validate_interactions(route,{"interactions":gates})
        route["path_world"][8][0] = 1
        with self.assertRaises(ValueError):
            encounters(route,gates)

    def test_bidirectional_following_and_interaction_order(self):
        for kind in KINDS:
            for axis, sign, side in (("x",1,-1), ("x",-1,1), ("z",1,1), ("z",-1,-1)):
                with self.subTest(kind=kind, axis=axis, sign=sign, side=side):
                    route, gates = scene(kind,sign,axis,side)
                    path = route["path_world"]
                    route.update(turnaround_index=18, path_world=path+path[-2::-1],
                                 interactions=mirror_interactions(route["interactions"],18))
                    if kind in REMOTE:
                        ref = route["reference_path_world"]
                        route["reference_path_world"] = ref + ref[-2::-1]
                    validate_interactions(route,{"interactions":gates})
                    follower = RouteFollower(route["path_world"], CaptureConfig(map_dir="."),
                                             interactions=route["interactions"])
                    x,y,z = path[0]
                    yaw,pitch = follower.initial_yaw,0.
                    positions,uses,views = [],[],[]
                    for frame in range(500):
                        positions.append((x,y,z))
                        views.append((yaw,pitch))
                        d = follower.update(Pose(x,y,z,yaw,pitch),frame)
                        if d.done:
                            break
                        a = d.action
                        uses.append(a.get("use",0))
                        if uses[-1] and kind == "button":
                            dx,dz = route["interactions"][sum(uses)-1]["direction"]
                            error = (yaw - { (0,1):0, (0,-1):180, (1,0):-90, (-1,0):90 }[(dx,dz)] + 180)%360-180
                            self.assertTrue(15 < side*error < 40)
                        pitch += a["camera"][0]
                        yaw += a["camera"][1]
                        x -= a["forward"]*.20*sin(radians(yaw))
                        z += a["forward"]*.20*cos(radians(yaw))
                    self.assertTrue(follower.done)
                    self.assertEqual(sum(uses),dict(wooden_door=1,pressure_plate=0,button=2,lever=1)[kind])
                    turn = follower.alignment([],len(positions))["route_points"][18]["arrival_frame"]
                    hits = check_gate_passages(route,positions,uses,turnaround=turn,views=views)
                    self.assertEqual([v["passed"] for v in hits],[True,True])
                    if kind in REMOTE:
                        self.assertLess(hits[0]["trigger_frame"], hits[0]["entry"])
                        self.assertNotIn("trigger_frame", hits[1])
                    if kind == "lever":
                        bad = [(yaw+90,pitch) for yaw,pitch in views]
                        self.assertFalse(check_gate_passages(route,positions,uses,turnaround=turn,views=bad)[0]["passed"])

    def test_no_credit_for_click_only_bypass_teleport_or_missing_use(self):
        route, _ = scene("button")
        positions = [(.5,5,.5+i/5) for i in range(-14,15)]
        uses = [1]+[0]*(len(positions)-2)
        def passes(pos, actions):
            return check_gate_passages(route,pos,actions)[0]["passed"]
        self.assertTrue(passes(positions,uses))
        self.assertFalse(passes(positions,[0]*len(uses)))
        self.assertFalse(passes(positions[:10],uses[:9]))
        self.assertFalse(passes([positions[0],positions[-1]],[1]))
        self.assertFalse(passes([(x+1,y,z) for x,y,z in positions],uses))
