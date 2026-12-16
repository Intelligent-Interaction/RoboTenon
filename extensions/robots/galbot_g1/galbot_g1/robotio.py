"""Robot I/O: one SDK connection shared by the Body and the Environment.

``SdkRobotIO`` talks to ``galbot_sdk``; ``FakeRobotIO`` is a small kinematic
simulator with the same surface so the whole chain (actions -> Jacobian ->
segment -> observation) can be exercised without hardware.

The module itself never imports ``galbot_sdk`` at import time, which keeps it
importable on a laptop and inside the framework's Python 3.10 environment.
"""
from __future__ import annotations

import threading
import time

import numpy as np

from .kin import ARMS, GROUPS, JOINT_COUNTS

CAMERA_ROLES = ("head_left", "left_wrist", "right_wrist", "head_right")


class FrameCache:
    """Latest RGB frame per camera, refreshed by one background thread.

    ``observe()`` reads this cache and never blocks on the camera; a stale
    entry reports ``fresh=False`` instead of returning an old picture.
    """

    def __init__(self, io, period=0.095, stale_after=0.45):
        self.io = io
        self.period = float(period)
        self.stale_after = float(stale_after)
        self._frames = {}
        self._lock = threading.Lock()
        self._stop = threading.Event()
        self._thread = None

    def start(self):
        if self._thread is not None:
            return
        self._thread = threading.Thread(target=self._run, name="galbot-frames", daemon=True)
        self._thread.start()

    def _run(self):
        while not self._stop.is_set():
            began = time.monotonic()
            for index in range(len(CAMERA_ROLES)):
                try:
                    data, timestamp_ns = self.io.rgb(index)
                except Exception:
                    continue
                if data:
                    with self._lock:
                        self._frames[index] = (time.monotonic(), data, timestamp_ns)
            time.sleep(max(0.015, self.period - (time.monotonic() - began)))

    def get(self, index):
        with self._lock:
            entry = self._frames.get(index)
        if entry is None:
            return None
        captured, data, timestamp_ns = entry
        return {
            "role": CAMERA_ROLES[index] if index < len(CAMERA_ROLES) else str(index),
            "bytes": len(data),
            "captured_monotonic": captured,
            "fresh": (time.monotonic() - captured) < self.stale_after,
            "timestamp_ns": timestamp_ns,
            "data": data,
        }

    def close(self):
        self._stop.set()
        if self._thread is not None:
            self._thread.join(timeout=1.0)
            self._thread = None


class SdkRobotIO:
    """Thin wrapper over the vendor SDK, matching what the driver needs."""

    kind = "sdk"

    def __init__(self, cameras=True):
        from galbot_sdk.g1 import (  # noqa: F401  (import here on purpose)
            ControlStatus,
            GalbotRobot,
            JointCommand,
            SensorType,
            Trajectory,
            TrajectoryPoint,
        )

        self._sdk = {
            "ControlStatus": ControlStatus,
            "Trajectory": Trajectory,
            "TrajectoryPoint": TrajectoryPoint,
            "JointCommand": JointCommand,
        }
        self._sensor_types = [
            SensorType.HEAD_LEFT_CAMERA,
            SensorType.LEFT_ARM_CAMERA,
            SensorType.RIGHT_ARM_CAMERA,
            SensorType.HEAD_RIGHT_CAMERA,
        ]
        self.cameras = cameras
        self.robot = GalbotRobot()

    # -- lifecycle ---------------------------------------------------------
    def init(self):
        sensors = set(self._sensor_types) if self.cameras else set()
        return bool(self.robot.init(sensors))

    def close(self):
        return None

    # -- state -------------------------------------------------------------
    def joint_positions(self, group):
        values = self.robot.get_joint_positions([group], [])
        if len(values) != JOINT_COUNTS.get(group, len(values)):
            raise ValueError("关节数据不可用 %s" % group)
        return np.array(values, float)

    def joint_states(self, group):
        return list(self.robot.get_joint_states([group], []))

    def transform(self, link):
        pose, timestamp_ns = self.robot.get_transform("base_link", link)
        if len(pose) != 7 or not np.isfinite(pose).all():
            raise ValueError("坐标数据无效 %s" % link)
        if abs(time.time_ns() - timestamp_ns) > 600000000:
            raise ValueError("坐标数据不新鲜 %s" % link)
        return np.array(pose, float)

    def battery(self):
        return self.robot.get_bms_information()

    def odom(self):
        return self.robot.get_odom()

    # -- motion ------------------------------------------------------------
    def control_status(self):
        return self._sdk["ControlStatus"]

    def build_path(self, arm, q, target, period):
        trajectory = self._sdk["Trajectory"]
        point = self._sdk["TrajectoryPoint"]
        command = self._sdk["JointCommand"]
        from .kin import build_points

        path = trajectory()
        path.joint_groups = [arm]
        points = []
        for when, positions, velocities in build_points(q, target, period):
            sample = point()
            sample.time_from_start_second = when
            commands = []
            for value, rate in zip(positions, velocities):
                item = command()
                item.position = float(value)
                item.velocity = float(rate)
                commands.append(item)
            sample.joint_command_vec = commands
            points.append(sample)
        path.points = points
        return path

    def execute_path(self, path):
        return self.robot.execute_joint_trajectory(path, False)

    def stop(self):
        return self.robot.stop_trajectory_execution()

    def base_velocity(self, linear, angular, timeout_s):
        return self.robot.set_base_velocity(linear, angular, timeout_s)

    def gripper_command(self, side, width, velocity, effort):
        return self.robot.set_gripper_command(
            side + "_gripper", float(width), float(velocity), float(effort), False
        )

    def gripper_state(self, side):
        return self.robot.get_gripper_state(side + "_gripper")

    # -- cameras -----------------------------------------------------------
    def rgb(self, index):
        data = self.robot.get_rgb_data(self._sensor_types[index])
        if not data or not data.get("data"):
            return None, 0
        header = data.get("header") or {}
        return bytes(data["data"]), int(header.get("timestamp_ns") or 0)


class FakeRobotIO:
    """Kinematic stand-in used by the smoke test and the unit tests.

    Seven revolutes per arm with fixed, non-parallel axes give a full-rank
    Jacobian, so rotation axes genuinely exercise the solver instead of
    collapsing into a singularity.
    """

    kind = "fake"

    _AXES = [
        np.array([0.0, 0.0, 1.0]),
        np.array([0.0, 1.0, 0.0]),
        np.array([0.0, 1.0, 0.0]),
        np.array([0.0, 0.0, 1.0]),
        np.array([0.0, 1.0, 0.0]),
        np.array([1.0, 0.0, 0.0]),
        np.array([0.0, 0.0, 1.0]),
    ]
    _OFFSETS = [
        np.array([0.000, 0.180, 0.300]),
        np.array([0.120, 0.000, 0.420]),
        np.array([-0.090, 0.060, 0.390]),
        np.array([0.150, 0.030, 0.360]),
        np.array([-0.060, 0.120, 0.300]),
        np.array([0.090, -0.060, 0.240]),
        np.array([0.030, 0.030, 0.180]),
    ]
    # Chosen so the Jacobian stays well away from a singularity: with these
    # offsets the smallest singular value is ~0.10 at this pose.
    _START = np.array([1.292, 0.796, 1.742, -0.329, 1.982, -0.376, -1.053])

    def __init__(self, cameras=True):
        self.cameras = cameras
        self._q = {name: np.zeros(JOINT_COUNTS[name]) for name in GROUPS}
        for arm in ARMS:
            self._q[arm] = np.array(self._START, float)
        self._width = {"left": 0.05, "right": 0.05}
        self._base = np.zeros(3)

    def init(self):
        return True

    def close(self):
        return None

    # -- transforms --------------------------------------------------------
    def _chain(self, arm):
        """Forward kinematics as a serial chain about local +Z.

        Each joint frame is pre-rotated so its local Z points along the joint
        axis, then rotated about that Z.  Keeping the rotation on local Z is
        what lets ``kin.jacobian`` read every axis from the live transform, the
        same way it does on the real robot.
        """
        pose = np.eye(4)
        poses = []
        for index, (axis, offset) in enumerate(zip(self._AXES, self._OFFSETS)):
            step = np.eye(4)
            step[:3, 3] = offset
            pose = pose @ step @ _align_to(axis)
            pose = pose @ _rotation(np.array([0.0, 0.0, 1.0]), self._q[arm][index])
            poses.append(pose.copy())
        return pose, poses

    def transform(self, link):
        for arm in ARMS:
            if link.startswith(arm):
                pose, poses = self._chain(arm)
                if "_joint" in link:
                    try:
                        index = int(link.split("_joint")[1].split("_")[0]) - 1
                    except (IndexError, ValueError):
                        index = len(poses) - 1
                    matrix = poses[min(max(index, 0), len(poses) - 1)]
                else:
                    matrix = pose
                return _pose_vector(matrix)
        if link.startswith("left_gripper"):
            return _pose_vector(self._chain("left_arm")[0])
        if link.startswith("right_gripper"):
            return _pose_vector(self._chain("right_arm")[0])
        return np.array([0.0, 0.0, 0.0, 0.0, 0.0, 0.0, 1.0])

    # -- state -------------------------------------------------------------
    def joint_positions(self, group):
        return np.array(self._q[group], float)

    def joint_states(self, group):
        return [_State(float(v), 0.0, 0.0) for v in self._q[group]]

    def battery(self):
        return {"battery_level": 88.0}

    def odom(self):
        return {"position": list(self._base), "orientation": [0.0, 0.0, 0.0, 0.0, 0.0, 0.0, 1.0]}

    # -- motion ------------------------------------------------------------
    def control_status(self):
        return _Status()

    def build_path(self, arm, q, target, period):
        from .kin import build_points

        return {"group": arm, "points": build_points(q, target, period)}

    def execute_path(self, path):
        # Perfect tracking: the arm lands on the last waypoint immediately.
        self._q[path["group"]] = np.array(path["points"][-1][1], float)
        return _Status()

    def stop(self):
        return _Status()

    def base_velocity(self, linear, angular, timeout_s):
        self._base = self._base + np.array(linear, float) * float(timeout_s)
        return _Status()

    def gripper_command(self, side, width, velocity, effort):
        self._width[side] = float(width)
        return _Status()

    def gripper_state(self, side):
        return _GripperState(self._width[side])

    # -- cameras -----------------------------------------------------------
    def rgb(self, index):
        return b"\xff\xd8fake-frame\xff\xd9", time.time_ns()


class _Status:
    def __eq__(self, other):
        return other is self or str(other) in ("SUCCESS", "0", "ControlStatus.SUCCESS")

    def __str__(self):
        return "SUCCESS"

    def __repr__(self):
        return "SUCCESS"


class _State:
    def __init__(self, position, velocity, effort):
        self.position = position
        self.velocity = velocity
        self.effort = effort


class _GripperState:
    def __init__(self, width):
        self.width = float(width)
        self.is_moving = False
        self.timestamp_ns = time.time_ns()


def _align_to(axis):
    """Rotation that takes local +Z onto ``axis``, as a 4x4 transform."""
    target = np.asarray(axis, float)
    target = target / np.linalg.norm(target)
    source = np.array([0.0, 0.0, 1.0])
    cross = np.cross(source, target)
    dot = float(np.dot(source, target))
    matrix = np.eye(4)
    if dot > 1.0 - 1e-12:
        return matrix
    if dot < -1.0 + 1e-12:
        return _rotation(np.array([1.0, 0.0, 0.0]), np.pi)
    skew = np.array(
        [
            [0.0, -cross[2], cross[1]],
            [cross[2], 0.0, -cross[0]],
            [-cross[1], cross[0], 0.0],
        ]
    )
    matrix[:3, :3] = np.eye(3) + skew + skew @ skew * (1.0 / (1.0 + dot))
    return matrix


def _rotation(axis, angle):
    axis = np.asarray(axis, float)
    axis = axis / np.linalg.norm(axis)
    x, y, z = axis
    c, s = np.cos(angle), np.sin(angle)
    matrix = np.eye(4)
    matrix[:3, :3] = np.array(
        [
            [c + x * x * (1 - c), x * y * (1 - c) - z * s, x * z * (1 - c) + y * s],
            [y * x * (1 - c) + z * s, c + y * y * (1 - c), y * z * (1 - c) - x * s],
            [z * x * (1 - c) - y * s, z * y * (1 - c) + x * s, c + z * z * (1 - c)],
        ]
    )
    return matrix


def _pose_vector(matrix):
    """4x4 transform -> [x, y, z, qx, qy, qz, qw]."""
    rotation = matrix[:3, :3]
    trace = rotation[0, 0] + rotation[1, 1] + rotation[2, 2]
    if trace > 0:
        s = np.sqrt(trace + 1.0) * 2
        w = 0.25 * s
        x = (rotation[2, 1] - rotation[1, 2]) / s
        y = (rotation[0, 2] - rotation[2, 0]) / s
        z = (rotation[1, 0] - rotation[0, 1]) / s
    elif rotation[0, 0] > rotation[1, 1] and rotation[0, 0] > rotation[2, 2]:
        s = np.sqrt(1.0 + rotation[0, 0] - rotation[1, 1] - rotation[2, 2]) * 2
        w = (rotation[2, 1] - rotation[1, 2]) / s
        x = 0.25 * s
        y = (rotation[0, 1] + rotation[1, 0]) / s
        z = (rotation[0, 2] + rotation[2, 0]) / s
    elif rotation[1, 1] > rotation[2, 2]:
        s = np.sqrt(1.0 + rotation[1, 1] - rotation[0, 0] - rotation[2, 2]) * 2
        w = (rotation[0, 2] - rotation[2, 0]) / s
        x = (rotation[0, 1] + rotation[1, 0]) / s
        y = 0.25 * s
        z = (rotation[1, 2] + rotation[2, 1]) / s
    else:
        s = np.sqrt(1.0 + rotation[2, 2] - rotation[0, 0] - rotation[1, 1]) * 2
        w = (rotation[1, 0] - rotation[0, 1]) / s
        x = (rotation[0, 2] + rotation[2, 0]) / s
        y = (rotation[1, 2] + rotation[2, 1]) / s
        z = 0.25 * s
    return np.array([matrix[0, 3], matrix[1, 3], matrix[2, 3], x, y, z, w], float)


def make_io(kind="sdk", cameras=True):
    if kind == "fake":
        return FakeRobotIO(cameras=cameras)
    return SdkRobotIO(cameras=cameras)


__all__ = ["CAMERA_ROLES", "FakeRobotIO", "FrameCache", "SdkRobotIO", "make_io"]
