"""Pure kinematics for the Galbot G1 arms.

No SDK import here: every function takes a ``tf`` callable (link name -> pose)
and an ``urdf`` ElementTree, so the math can be unit-tested with a simulated
robot.  This is the same algorithm that drives the press-and-hold web console;
do not "simplify" it back to a three-row angular solve (see README, 已知坑).
"""
from __future__ import annotations

import numpy as np

ARMS = ("left_arm", "right_arm")
GROUPS = ARMS + ("head", "leg")
JOINT_COUNTS = {"left_arm": 7, "right_arm": 7, "head": 2, "leg": 5}

# 1 mm/s of slider maps to 0.01 rad/s of tool rotation.
ROT_SCALE = 0.01
# A single segment may not reach further than this, or the controller spends the
# whole segment accelerating and the arm falls short of the setpoint.
STEP_CAP = 0.040
FIRST_POINT = 0.01
POINT_COUNT = 11


def axes_of(pose):
    """Rotation matrix (columns are tool axes in base_link) from [x,y,z,qx,qy,qz,qw]."""
    x, y, z, w = pose[3:]
    return np.array(
        [
            [1 - 2 * (y * y + z * z), 2 * (x * y - z * w), 2 * (x * z + y * w)],
            [2 * (x * y + z * w), 1 - 2 * (x * x + z * z), 2 * (y * z - x * w)],
            [2 * (x * z - y * w), 2 * (y * z + x * w), 1 - 2 * (x * x + y * y)],
        ]
    )


def axis_of(pose):
    """A joint's local +Z expressed in base_link."""
    x, y, z, w = pose[3:]
    return np.array([2 * (x * z + w * y), 2 * (y * z - w * x), 1 - 2 * (x * x + y * y)])


def load_limits(urdf):
    """Revolute joint limits keyed by joint name, read from the URDF."""
    out = {}
    for joint in urdf.findall("joint"):
        if joint.get("type") != "revolute":
            continue
        limit = joint.find("limit")
        if limit is None:
            continue
        out[joint.get("name")] = [float(limit.get("lower")), float(limit.get("upper"))]
    return out


def jacobian(arm, tf, urdf):
    """6x7 geometric Jacobian of the arm tip, in base_link."""
    pose = tf(arm + "_end_effector_mount_link")
    tip = np.array(pose[:3], float)
    cols = []
    for i in range(1, 8):
        joint = urdf.find("joint[@name='%s_joint%d']" % (arm, i))
        if joint is None:
            raise ValueError("URDF 缺少 %s_joint%d" % (arm, i))
        axis = joint.find("axis")
        if axis is None or axis.get("xyz") != "0 0 1":
            raise ValueError("关节模型不符 %s_joint%d" % (arm, i))
        child = joint.find("child")
        link_pose = tf(child.get("link"))
        v = axis_of(link_pose)
        cols.append(np.r_[np.cross(v, tip - np.array(link_pose[:3], float)), v])
    return np.array(cols).T


def solve(arm, axis, delta, tf, urdf, damp=1e-4, tolerance=0.08):
    """Damped least-squares step for one tool axis.

    ``delta`` is in metres for axis 0-2 and radians for axis 3-5, signed, and
    describes motion in the *tool* frame.  Rotation keeps the tip position
    softly held (linear rows weighted 0.2, target 0): without that the arm
    swings and the tip drifts tens of millimetres per second.
    """
    pose = tf(arm + "_end_effector_mount_link")
    R = axes_of(pose)
    J = jacobian(arm, tf, urdf)
    target = np.zeros(6)
    if axis < 3:
        target[:3] = R[:, axis] * delta
    else:
        J = J * np.array([0.2, 0.2, 0.2, 1.0, 1.0, 1.0])[:, None]
        target[3:] = R[:, axis - 3] * delta
    dq = J.T @ np.linalg.solve(J @ J.T + damp * np.eye(6), target)
    error = J @ dq - target
    if axis > 2:
        error = error[3:]
    if np.linalg.norm(error) >= abs(delta) * tolerance:
        raise ValueError("接近奇异位形，请换方向")
    return dq


def clamp(arm, target, limits, margin=0.01):
    """Clamp a joint vector into the URDF limits, keeping a small margin."""
    out = np.array(target, float)
    for i, value in enumerate(out):
        key = "%s_joint%d" % (arm, i + 1)
        if key not in limits:
            continue
        lo, hi = limits[key]
        out[i] = min(max(value, lo + margin), hi - margin)
    return out


def period_for(speed, period, step_cap=STEP_CAP):
    """Shorten the segment so it never reaches further than ``step_cap``."""
    if speed <= 0:
        raise ValueError("速度必须为正")
    return min(period, step_cap / speed)


def build_points(q, target, period, first_point=FIRST_POINT, count=POINT_COUNT):
    """Sample one segment: [(time_s, positions, velocities), ...].

    The velocity feed-forward is what carries speed through waypoints; leaving
    it at zero makes the controller stop at every point.
    """
    q = np.asarray(q, float)
    target = np.asarray(target, float)
    rate = (target - q) / period
    step = (period - first_point) / (count - 1)
    return [
        (first_point + i * step, q + (target - q) * (i / (count - 1)), rate)
        for i in range(count)
    ]
