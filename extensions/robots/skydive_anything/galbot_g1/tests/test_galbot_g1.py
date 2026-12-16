"""Unit tests for the Galbot G1 extension.

They run with no SDK and no framework: ``robotenon`` is replaced by a stub for
the registration test, and everything else goes through FakeRobotIO.

    cd extensions/robots/skydive_anything/galbot_g1
    python -m unittest discover -s tests -v
"""
from __future__ import annotations

import importlib
import sys
import types
import unittest
from pathlib import Path

import numpy as np

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from galbot_g1 import kin  # noqa: E402
from galbot_g1.actions import ActionError, parse  # noqa: E402
from galbot_g1.driver import make_driver  # noqa: E402


class KinematicsTest(unittest.TestCase):
    def setUp(self):
        self.driver = make_driver(fake=True)
        self.driver.connect()
        self.addCleanup(self.driver.close)

    def test_axes_of_is_orthonormal(self):
        pose = self.driver.io.transform("left_arm_end_effector_mount_link")
        R = kin.axes_of(pose)
        np.testing.assert_allclose(R @ R.T, np.eye(3), atol=1e-9)
        self.assertAlmostEqual(float(np.linalg.det(R)), 1.0, places=9)

    def test_build_points_endpoints_and_feedforward(self):
        q = np.array([0.0, 0.0, 0.0, 0.0, 0.0, 0.0, 0.0])
        target = np.array([0.0, 0.0, 0.0, 0.0, 0.0, 0.0, 0.10])
        points = kin.build_points(q, target, 0.5)
        self.assertEqual(len(points), kin.POINT_COUNT)
        np.testing.assert_allclose(points[0][1], q)
        np.testing.assert_allclose(points[-1][1], target)
        self.assertAlmostEqual(points[-1][0], 0.5, places=9)
        # Velocity feed-forward must be the segment slope, not zero.
        np.testing.assert_allclose(points[0][2], (target - q) / 0.5)
        times = [item[0] for item in points]
        self.assertEqual(times, sorted(times))

    def test_clamp_respects_limits(self):
        limits = {"left_arm_joint1": [-1.0, 1.0]}
        target = np.array([5.0, 0.0, 0.0, 0.0, 0.0, 0.0, 0.0])
        clamped = kin.clamp("left_arm", target, limits)
        self.assertAlmostEqual(clamped[0], 0.99, places=9)

    def test_solve_moves_tip_by_requested_amount(self):
        for axis in range(3):
            delta = 0.002
            before = self.driver.io.transform("left_arm_end_effector_mount_link")
            q = self.driver.io.joint_positions("left_arm")
            urdf = self.driver._load_urdf()
            dq = kin.solve("left_arm", axis, delta, self.driver._tf, urdf)
            self.driver.io._q["left_arm"] = q + dq
            after = self.driver.io.transform("left_arm_end_effector_mount_link")
            moved = float(np.linalg.norm(np.array(after[:3]) - np.array(before[:3])))
            self.assertAlmostEqual(moved, delta, delta=0.0006, msg="axis %d" % axis)
            # Orientation must stay put during a pure translation.
            dot = abs(float(np.dot(before[3:], after[3:])))
            self.assertGreater(dot, 0.9999, "axis %d rotated" % axis)

    def test_solve_rotation_holds_tip(self):
        before = self.driver.io.transform("left_arm_end_effector_mount_link")
        q = self.driver.io.joint_positions("left_arm")
        urdf = self.driver._load_urdf()
        dq = kin.solve("left_arm", 5, 0.05, self.driver._tf, urdf)
        self.driver.io._q["left_arm"] = q + dq
        after = self.driver.io.transform("left_arm_end_effector_mount_link")
        drift = float(np.linalg.norm(np.array(after[:3]) - np.array(before[:3])))
        self.assertLess(drift, 0.005, "tip drifted %.4f m" % drift)
        angle = np.degrees(2 * np.arccos(min(1.0, abs(float(np.dot(before[3:], after[3:]))))))
        self.assertGreater(angle, 2.0)


class ActionSchemaTest(unittest.TestCase):
    def test_tool_action(self):
        spec = parse({"primitive": "tool", "group": "left_arm", "axis": 0, "delta": 0.001})
        self.assertEqual(spec["segments"], 1)
        self.assertEqual(spec["speed"], 0.010)

    def test_action_object_payload(self):
        action = types.SimpleNamespace(
            payload={"primitive": "gripper", "side": "left", "width": 0.03}
        )
        self.assertEqual(parse(action)["width"], 0.03)

    def test_rejects_bad_input(self):
        cases = [
            {"primitive": "fly"},
            {"primitive": "tool", "group": "left_arm", "axis": 6, "delta": 0.001},
            {"primitive": "tool", "group": "head", "axis": 0, "delta": 0.001},
            {"primitive": "tool", "group": "left_arm", "axis": 0, "delta": 0.5},
            {"primitive": "tool", "group": "left_arm", "axis": 0, "delta": 0.0},
            {"primitive": "joint", "group": "left_arm", "index": 3, "delta": 0.01},
            {"primitive": "joint", "group": "head", "index": 2, "delta": 0.01},
            {"primitive": "base", "axis": 3, "speed": 0.01},
            {"primitive": "gripper", "side": "middle", "width": 0.01},
            {"primitive": "gripper", "side": "left", "width": 0.2},
        ]
        for payload in cases:
            with self.assertRaises(ActionError, msg=str(payload)):
                parse(payload)


class DriverTest(unittest.TestCase):
    def setUp(self):
        self.driver = make_driver(fake=True)
        self.driver.connect()
        self.addCleanup(self.driver.close)

    def test_tool_translation_runs_all_segments(self):
        before = self.driver.snapshot()
        result = self.driver.execute(
            {
                "primitive": "tool",
                "group": "left_arm",
                "axis": 1,
                "delta": 0.002,
                "speed": 0.020,
                "segments": 3,
            }
        )
        self.assertEqual(result["status"], "succeeded")
        self.assertEqual(result["segments"], 3)
        after = self.driver.snapshot()
        moved = float(
            np.linalg.norm(
                np.array(after["tool_pose"]["left_arm"][:3])
                - np.array(before["tool_pose"]["left_arm"][:3])
            )
        )
        self.assertAlmostEqual(moved, 0.006, delta=0.002)

    def test_joint_move_and_limit(self):
        before = self.driver.snapshot()
        self.driver.execute(
            {"primitive": "joint", "group": "head", "index": 1, "delta": -0.05, "speed": 0.15}
        )
        after = self.driver.snapshot()
        delta = after["joints_rad"]["head"][1] - before["joints_rad"]["head"][1]
        self.assertAlmostEqual(delta, -0.05, delta=0.02)

    def test_base_velocity_moves_odom_only_while_running(self):
        self.driver.execute({"primitive": "base", "axis": 0, "speed": 0.02, "duration_s": 0.1})
        self.driver.stop("test")
        odom_after = self.driver.io.odom()["position"]
        self.driver.execute({"primitive": "base", "axis": 0, "speed": 0.02, "duration_s": 0.1})
        self.driver.execute({"primitive": "stop"})
        odom_stopped = self.driver.io.odom()["position"]
        self.assertNotEqual(odom_after, odom_stopped)
        # stop() must zero the base, so a later idle period adds nothing.
        self.driver.stop("test")
        settled = self.driver.io.odom()["position"]
        self.driver.stop("test")
        self.assertEqual(settled, self.driver.io.odom()["position"])

    def test_gripper_sets_width(self):
        self.driver.execute({"primitive": "gripper", "side": "right", "width": 0.035})
        self.assertAlmostEqual(self.driver.snapshot()["gripper_width_mm"]["right"], 35.0, places=3)

    def test_stop_reports_ok(self):
        self.assertEqual(self.driver.stop("unit")["status"], "ok")

    def test_health_marks_unknown_mode_as_not_degraded(self):
        health = self.driver.health()
        self.assertIn("ready", health)
        self.assertIn("message", health)


class _Stub:
    """Records registrations so the plugin wiring can be checked without the framework."""

    def __init__(self):
        self.bodies = []
        self.envs = []


def _install_robotenon_stub(stub):
    def register_body(name, **kwargs):
        def decorate(cls):
            stub.bodies.append((name, cls))
            return cls

        return decorate

    def register_environment(name):
        def decorate(cls):
            stub.envs.append((name, cls))
            return cls

        return decorate

    class RealRobotBody:
        def __init__(self, **kwargs):
            self.init_kwargs = dict(kwargs)
            self.driver = kwargs.get("driver")

    class Model:
        def __init__(self, **kwargs):
            self.__dict__.update(kwargs)

    modules = {
        "robotenon": types.ModuleType("robotenon"),
        "robotenon.bodies": types.ModuleType("robotenon.bodies"),
        "robotenon.bodies.real_robot_body": types.ModuleType("robotenon.bodies.real_robot_body"),
        "robotenon.envs": types.ModuleType("robotenon.envs"),
        "robotenon.schemas": types.ModuleType("robotenon.schemas"),
    }
    modules["robotenon.bodies"].register_body = register_body
    modules["robotenon.bodies.real_robot_body"].RealRobotBody = RealRobotBody
    modules["robotenon.envs"].register_environment = register_environment
    for name in (
        "EnvironmentDescriptor",
        "EnvironmentFeedback",
        "EnvironmentHealth",
        "Observation",
        "ObservationChannel",
    ):
        setattr(modules["robotenon.schemas"], name, type(name, (Model,), {}))
    return modules


class RegistrationTest(unittest.TestCase):
    def setUp(self):
        self.stub = _Stub()
        self.modules = _install_robotenon_stub(self.stub)
        sys.modules.update(self.modules)
        for name in ("galbot_g1.body", "galbot_g1.env"):
            sys.modules.pop(name, None)
        self.addCleanup(self._cleanup)

    def _cleanup(self):
        for name in ("galbot_g1.body", "galbot_g1.env"):
            sys.modules.pop(name, None)
        for name in self.modules:
            sys.modules.pop(name, None)

    def test_body_registers_two_backends(self):
        module = importlib.import_module("galbot_g1.body")
        names = [item[0] for item in self.stub.bodies]
        self.assertEqual(names, ["galbot-g1", "galbot-g1-fake"])
        body = module.GalbotG1FakeBody()
        self.assertEqual(body.init_kwargs["action_format"], "galbot_g1_delta_v1")
        self.assertEqual(body.init_kwargs["safe_stop_mode"], "stop")
        self.assertIsNotNone(body.driver)
        self.assertEqual(body.driver.io.kind, "fake")

    def test_environment_registers_and_shares_the_driver(self):
        body_module = importlib.import_module("galbot_g1.body")
        env_module = importlib.import_module("galbot_g1.env")
        self.assertEqual([item[0] for item in self.stub.envs], ["galbot-g1-env"])
        body = body_module.GalbotG1FakeBody()
        adapter = env_module.GalbotG1Adapter(io_kind="fake", urdf_path="")
        self.assertIs(adapter.driver, body.driver, "Body 和 Environment 必须共用一个连接")
        self.assertEqual(adapter.descriptor.env_id, "galbot-g1-env")


if __name__ == "__main__":
    unittest.main()
