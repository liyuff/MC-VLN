"""Controller and passage checks. No game launches or API calls."""
import math
import unittest

from . import CaptureConfig, Pose, RouteFollower, capture_from_data
from .dynamic import check_dynamic_passages, may_depart
from route_generation.dynamic import mirror_dynamic


def site(kind, dx=0, dz=1):
    return dict(id="dynamic_001", kind=kind, center=[0, 5, 0], path_index=10,
                direction=[dx,dz], period_ticks=100 if kind=="rising_pillar" else 132)


class DynamicExpertTest(unittest.TestCase):
    def test_controller_waits_and_crosses_in_both_directions(self):
        for kind in ("rising_pillar", "rising_gate", "pendulum", "minecart"):
            for dx,dz in ((1,0),(-1,0),(0,1),(0,-1)):
                item=site(kind, dx, dz)
                path=[(i*dx,5,i*dz) for i in range(-10,11)]
                dynamics=mirror_dynamic([item], 20)
                route=dict(dynamic_obstacles=dynamics, turnaround_index=20)
                f=RouteFollower(path+path[-2::-1], CaptureConfig("."), dynamic_obstacles=dynamics)
                poses=[path[0]]
                phases=[]
                waits=0
                yaw=f.initial_yaw
                for tick in range(600):
                    # The initial offset puts the first approach in a closed window.
                    t=(tick + (72 if kind=="rising_pillar" else 124)) % item["period_ticks"]
                    phases.append({item["id"]:t})
                    x,y,z=poses[-1]
                    decision=f.update(Pose(x,y,z,yaw,0), tick, dynamic_phases=phases[-1])
                    if decision.done:
                        break
                    a=decision.action
                    if decision.phase=="wait_dynamic":
                        self.assertEqual(a["forward"],0)
                        waits += 1
                    yaw+=a["camera"][1]
                    distance=a["forward"]*.216
                    poses.append((x-distance*math.sin(math.radians(yaw)),y,
                                  z+distance*math.cos(math.radians(yaw))))
                self.assertTrue(f.done, (kind,dx,dz))
                self.assertGreater(waits,0)
                turn=f.alignment([],len(poses))["route_points"][20]["arrival_frame"]
                hits=check_dynamic_passages(route, poses, phases, turnaround=turn)
                self.assertEqual([p["passed"] for p in hits],[True,True], (kind,dx,dz,hits))
                self.assertLess(hits[0]["exit"],turn)
                self.assertLess(turn,hits[1]["entry"])

    def test_gate_entry_reserves_a_complete_passage(self):
        gate = site("rising_gate")
        def depart(t):
            return may_depart(gate, {"dynamic_001":t})
        for t in (0, 63, 86, 107, 131):
            self.assertFalse(depart(t))
        for t in (64, 85):
            self.assertTrue(depart(t))
        positions = [(.5,5,.5+i*.2) for i in range(-10,11)]
        for t, expected in ((63,False),(64,True),(107,True),(108,False)):
            hits = check_dynamic_passages(dict(dynamic_obstacles=[gate]), positions,
                                           [{"dynamic_001":t}] * len(positions))
            self.assertEqual(hits[0]["passed"], expected)

    def test_missing_or_malformed_phase_fails_closed(self):
        ob=site("rising_pillar")
        for value in (None, {}, 60, {"dynamic_001":-1}, {"dynamic_001":True}, {"dynamic_001":100}):
            with self.assertRaisesRegex(ValueError,"dynamic_phases"):
                may_depart(ob,value)
        self.assertTrue(may_depart(ob,{"dynamic_001":60}))
        self.assertFalse(may_depart(ob,{"dynamic_001":99}))
        route=dict(route_id="r1", dynamic_obstacles=[ob])
        with self.assertRaisesRegex(ValueError,"backend-factory"):
            capture_from_data([route], {"routes":[route]}, CaptureConfig("."))

    def test_wait_does_not_expire_by_frame_number(self):
        ob=site("rising_pillar")
        f=RouteFollower([(0,5,z) for z in range(-10,11)],CaptureConfig("."),dynamic_obstacles=[ob])
        for i,p in enumerate(f.path_world[:9]):
            decision=f.update(Pose(*p,0,0),i,dynamic_phases={"dynamic_001":10})
        self.assertEqual(decision.phase,"wait_dynamic")
        self.assertEqual(f.update(Pose(*p,0,0),500,dynamic_phases={"dynamic_001":10}).phase,"wait_dynamic")
        self.assertEqual(f.update(Pose(*p,0,0),501,dynamic_phases={"dynamic_001":60}).phase,"move")

    def test_rejects_off_road_jump_teleport_and_closed_phase(self):
        route=dict(dynamic_obstacles=[site("rising_pillar")])
        positions=[(.5,5,.5+i*.2) for i in range(-10,11)]
        def passed(seq,t=60):
            phases=[{"dynamic_001":t}]*len(seq)
            return check_dynamic_passages(route,seq,phases)[0]["passed"]
        self.assertTrue(passed(positions))
        self.assertFalse(passed(positions,35))
        self.assertFalse(passed([(x+1.4,y,z) for x,y,z in positions]))
        self.assertFalse(passed([(x,y+1,z) for x,y,z in positions]))
        self.assertFalse(passed([positions[0],positions[-1]]))
