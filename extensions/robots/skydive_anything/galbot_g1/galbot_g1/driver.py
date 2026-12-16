"""Motion primitives for the Galbot G1, exposed as a RoboTenon driver.

``RealRobotBody`` only needs ``execute``, ``stop`` and (optionally) ``health``
and ``close``; synchronous methods are fine because the Body moves them onto a
worker thread.  Everything here is blocking on purpose: one call is one bounded
segment, so an interrupt can always land between segments.

No ``robotenon`` import in this module, so it can run under the robot's
Python 3.8 as a standalone Body host.
"""
from __future__ import annotations

import threading
import time
import tempfile
import xml.etree.ElementTree as ET
from pathlib import Path

import numpy as np

from . import kin
from .actions import ActionError, parse
from .robotio import CAMERA_ROLES, FrameCache, make_io

DEFAULT_URDF = (
    "/data/galbot/config/galbot_description/"
    "galbot_one_golf_description/galbot_one_golf_cali_user.urdf"
)
DEFAULT_MODE_LOG = "/userdata/log/hpu_launcher/hpu_launcher.INFO"


class GalbotG1Driver:
    """Bounded action execution plus a safe stop, for one Galbot G1."""

    def __init__(
        self,
        endpoint: str = "",
        urdf_path: str = DEFAULT_URDF,
        io_kind: str = "sdk",
        period_s: float = 1.0,
        cameras: bool = True,
        mode_log: str = DEFAULT_MODE_LOG,
        io=None,
    ):
        self.endpoint = endpoint
        self.urdf_path = urdf_path
        self.period_s = float(period_s)
        self.cameras = bool(cameras)
        self.mode_log = Path(mode_log)
        self.io = io if io is not None else make_io(io_kind, cameras=cameras)
        self.frames = FrameCache(self.io) if cameras else None
        self._urdf = None
        self._limits = None
        self._abort = threading.Event()
        self._lock = threading.Lock()
        self._connected = False
        self._last_error = ""
        self._last_result = ""
        self._mode = {"label": "未知", "time": ""}
        self._mode_checked = 0.0
        self._mode_mtime = None

    # -- lifecycle ---------------------------------------------------------
    def connect(self):
        if not self.io.init():
            raise RuntimeError("SDK 初始化失败")
        if self.frames is not None:
            self.frames.start()
        self._connected = True
        return self

    def close(self):
        try:
            self.stop("driver_close")
        finally:
            if self.frames is not None:
                self.frames.close()
            self.io.close()
            self._connected = False

    # -- geometry ----------------------------------------------------------
    def _load_urdf(self):
        if self._urdf is None:
            path = Path(self.urdf_path)
            if not path.exists():
                raise ActionError("找不到 URDF：%s" % self.urdf_path)
            self._urdf = ET.parse(str(path)).getroot()
            self._limits = kin.load_limits(self._urdf)
        return self._urdf

    def limits(self):
        self._load_urdf()
        return self._limits

    def _tf(self, link):
        return self.io.transform(link)

    # -- observation -------------------------------------------------------
    def snapshot(self):
        """One JSON-safe observation: joints, tool poses, grippers, frames."""
        joints = {}
        for group in kin.GROUPS:
            try:
                joints[group] = [round(float(v), 5) for v in self.io.joint_positions(group)]
            except Exception as exc:
                joints[group] = "ERR %s" % exc
        poses = {}
        for arm in kin.ARMS:
            try:
                poses[arm] = [round(float(v), 5) for v in self._tf(arm + "_end_effector_mount_link")]
            except Exception as exc:
                poses[arm] = "ERR %s" % exc
        grippers = {}
        for side in ("left", "right"):
            try:
                state = self.io.gripper_state(side)
                grippers[side] = round(float(state.width) * 1000, 1)
            except Exception as exc:
                grippers[side] = "ERR %s" % exc
        frames = {}
        if self.frames is not None:
            for index, role in enumerate(CAMERA_ROLES):
                entry = self.frames.get(index)
                frames[role] = {
                    "available": entry is not None,
                    "fresh": bool(entry and entry["fresh"]),
                    "bytes": entry["bytes"] if entry else 0,
                    "timestamp_ns": entry["timestamp_ns"] if entry else 0,
                }
        return {
            "joints_rad": joints,
            "tool_pose": poses,
            "tool_pose_unit": "m+quat(x,y,z,w)",
            "gripper_width_mm": grippers,
            "cameras": frames,
            "mode": dict(self._mode),
            "ts_monotonic": time.monotonic(),
        }

    def read_mode(self, ttl_s=2.0):
        """Latest launcher mode line, for diagnostics only."""
        now = time.monotonic()
        if now - self._mode_checked < ttl_s:
            return self._mode
        self._mode_checked = now
        try:
            stat = self.mode_log.stat()
            if self._mode_mtime == (stat.st_mtime_ns, stat.st_size):
                return self._mode
            self._mode_mtime = (stat.st_mtime_ns, stat.st_size)
            with self.mode_log.open("rb") as handle:
                tail = handle.read()[-8192:]
            label, stamp = "", ""
            for line in tail.splitlines():
                if b"Cur mode:" in line:
                    label = line.split(b"Cur mode:")[-1].strip().decode("ascii", "replace")
                    stamp = line[1:18].decode("ascii", "replace")
            if label:
                self._mode = {"label": label, "time": stamp}
        except OSError:
            self._mode = {"label": "未知", "time": ""}
        return self._mode

    def health(self):
        """Returned as a mapping; the Body converts it to EnvironmentHealth."""
        problems = []
        if not self._connected:
            problems.append("driver_not_connected")
        mode = self.read_mode()
        if mode["label"] not in ("WORKING_MODE", "未知"):
            problems.append("mode=%s" % mode["label"])
        if self.frames is not None:
            stale = [
                role
                for index, role in enumerate(CAMERA_ROLES)
                if not (self.frames.get(index) or {}).get("fresh")
            ]
            if stale:
                problems.append("camera_stale:" + ",".join(stale))
        return {
            "ready": not problems,
            "degraded": bool(problems),
            "message": ";".join(problems) if problems else "ok",
        }

    # -- execution ---------------------------------------------------------
    def execute(self, action):
        """Run one bounded action; returns a mapping describing what happened."""
        spec = parse(action)
        self._abort.clear()
        primitive = spec["primitive"]
        try:
            if primitive == "stop":
                self.stop("action_stop")
                return {"status": "succeeded", "primitive": "stop"}
            if primitive == "tool":
                return self._run_tool(spec)
            if primitive == "joint":
                return self._run_joint(spec)
            if primitive == "base":
                return self._run_base(spec)
            return self._run_gripper(spec)
        except Exception as exc:
            self._last_error = str(exc)
            raise

    def _wait(self, seconds):
        """Sleep for a segment, returning early (without raising) on abort."""
        deadline = time.monotonic() + max(0.0, seconds)
        while time.monotonic() < deadline:
            if self._abort.wait(min(0.02, max(0.0, deadline - time.monotonic()))):
                return False
        return not self._abort.is_set()

    def _status_ok(self, status):
        expected = getattr(self.io.control_status(), "SUCCESS", "SUCCESS")
        return status == expected or str(status) in ("SUCCESS", "ControlStatus.SUCCESS", "0")

    def _run_tool(self, spec):
        self._load_urdf()
        arm, axis, delta, speed = spec["group"], spec["axis"], spec["delta"], spec["speed"]
        sign = 1.0 if delta > 0 else -1.0
        size = abs(delta)
        budget = speed * self.period_s * spec["segments"]
        if size > budget + 1e-9:
            raise ActionError(
                "delta 超出可执行行程：%.4f m 需要 %.1f 段，请提高 speed 或增加 segments"
                % (size, size / (speed * self.period_s))
            )
        # Shorten the segment so its velocity feed-forward equals the requested
        # speed, and never let one segment reach past STEP_CAP.
        period = min(self.period_s, size / speed, kin.STEP_CAP / speed)
        moved = []
        for _ in range(spec["segments"]):
            if self._abort.is_set():
                break
            q = self.io.joint_positions(arm)
            dq = kin.solve(arm, axis, sign * size, self._tf, self._urdf)
            target = kin.clamp(arm, q + dq, self._limits)
            path = self.io.build_path(arm, q, target, period)
            if not self._status_ok(self.io.execute_path(path)):
                raise RuntimeError("轨迹未确认")
            moved.append(round(float(np.max(np.abs(target - q))), 5))
            self._wait(period)
        self._last_result = "tool %s axis%d %.4f x%d" % (arm, axis, delta, len(moved))
        return {
            "status": "succeeded" if len(moved) == spec["segments"] else "interrupted",
            "primitive": "tool",
            "segments": len(moved),
            "max_joint_delta_rad": moved,
        }

    def _run_joint(self, spec):
        self._load_urdf()
        group, index = spec["group"], spec["index"]
        delta, speed = spec["delta"], spec["speed"]
        sign = 1.0 if delta > 0 else -1.0
        size = abs(delta)
        budget = speed * self.period_s * spec["segments"]
        if size > budget + 1e-9:
            raise ActionError(
                "delta 超出可执行行程：%.3f rad 需要 %.1f 段，请提高 speed 或增加 segments"
                % (size, size / (speed * self.period_s))
            )
        period = min(self.period_s, size / speed)
        applied = []
        for _ in range(spec["segments"]):
            if self._abort.is_set():
                break
            q = self.io.joint_positions(group)
            target = np.array(q, float)
            target[index] = q[index] + sign * size
            target = kin.clamp(group, target, self._limits)
            if abs(target[index] - q[index]) < 1e-4:
                raise ActionError("已到限位")
            path = self.io.build_path(group, q, target, period)
            if not self._status_ok(self.io.execute_path(path)):
                raise RuntimeError("轨迹未确认")
            applied.append(round(float(target[index] - q[index]), 5))
            self._wait(period)
        self._last_result = "joint %s[%d] %.3f x%d" % (group, index, delta, len(applied))
        return {
            "status": "succeeded" if len(applied) == spec["segments"] else "interrupted",
            "primitive": "joint",
            "segments": len(applied),
            "applied_rad": applied,
        }

    def _run_base(self, spec):
        axis, speed, duration = spec["axis"], spec["speed"], spec["duration_s"]
        sign = spec.get("sign", 1)
        linear = [0.0, 0.0, 0.0]
        angular = [0.0, 0.0, 0.0]
        if axis in (0, 1):
            linear[axis] = sign * speed
        else:
            angular[2] = sign * speed * kin.ROT_SCALE
        if not self._status_ok(self.io.base_velocity(linear, angular, duration + 0.2)):
            raise RuntimeError("底盘指令未确认")
        completed = self._wait(duration)
        self.io.base_velocity([0.0, 0.0, 0.0], [0.0, 0.0, 0.0], 0.05)
        self._last_result = "base axis%d %.3f m/s" % (axis, speed)
        return {
            "status": "succeeded" if completed else "interrupted",
            "primitive": "base",
            "axis": axis,
            "duration_s": duration,
        }

    def _run_gripper(self, spec):
        side, width = spec["side"], spec["width"]
        if not self._status_ok(self.io.gripper_command(side, width, 0.05, 30.0)):
            raise RuntimeError("夹爪指令未确认")
        self._last_result = "%s gripper %.0f mm" % (side, width * 1000)
        return {"status": "succeeded", "primitive": "gripper", "width_mm": width * 1000}

    def stop(self, reason="stop_requested"):
        """Safe stop: abort in-flight work, zero the chassis, stop trajectories."""
        self._abort.set()
        problems = []
        with self._lock:
            try:
                self.io.base_velocity([0.0, 0.0, 0.0], [0.0, 0.0, 0.0], 0.05)
            except Exception as exc:
                problems.append("base:%s" % exc)
            try:
                if not self._status_ok(self.io.stop()):
                    problems.append("trajectory_not_confirmed")
            except Exception as exc:
                problems.append("trajectory:%s" % exc)
        self._last_result = "stop (%s)" % reason
        return {"status": "ok" if not problems else "degraded", "problems": problems}


def make_driver(fake=False, **kwargs):
    """Convenience factory used by the smoke test, the Body and the Adapter."""
    if fake:
        kwargs["io_kind"] = "fake"
        kwargs["urdf_path"] = fake_urdf_path()
    elif not kwargs.get("urdf_path"):
        kwargs["urdf_path"] = DEFAULT_URDF
    return GalbotG1Driver(**kwargs)


_SHARED = {}
_SHARED_LOCK = threading.Lock()


def shared_driver(fake=False, endpoint="", urdf_path="", io_kind="", cameras=True, mode_log=""):
    """One SDK connection per process, shared by the Body and the Environment.

    Two ``GalbotRobot`` instances in one process fight over the same vendor
    resources, so every provider goes through here.  Only the Body closes it.
    Fake mode always uses the generated stand-in URDF.
    """
    if fake:
        io_kind = "fake"
        resolved = fake_urdf_path()
    else:
        io_kind = io_kind or "sdk"
        resolved = urdf_path or DEFAULT_URDF
    key = (bool(fake), endpoint, resolved, io_kind, bool(cameras), mode_log)
    with _SHARED_LOCK:
        driver = _SHARED.get(key)
        if driver is None:
            kwargs = {
                "endpoint": endpoint,
                "urdf_path": resolved,
                "io_kind": io_kind,
                "cameras": cameras,
            }
            if mode_log:
                kwargs["mode_log"] = mode_log
            driver = GalbotG1Driver(**kwargs)
            _SHARED[key] = driver
        return driver


def close_shared():
    with _SHARED_LOCK:
        drivers = list(_SHARED.values())
        _SHARED.clear()
    for driver in drivers:
        try:
            driver.close()
        except Exception:
            pass


def fake_urdf_path():
    """Build the URDF the fake robot needs and return its path.

    Written next to the system temp directory so the package stays clean.
    The fake chain uses non-parallel joint axes so the Jacobian is full rank;
    the URDF only has to declare joint names, children and limits because the
    solver takes each axis from the live transform, not from the file.
    """
    handle = Path(tempfile.gettempdir()) / "galbot_g1_fake_urdf.xml"
    links = ['<link name="base_link"/>']
    joints = []
    for arm in ("left_arm", "right_arm"):
        parent = "base_link"
        for index in range(1, 8):
            link = "%s_joint%d_link" % (arm, index)
            joints.append(
                '<joint name="%s_joint%d" type="revolute">'
                '<parent link="%s"/><child link="%s"/>'
                '<axis xyz="0 0 1"/><limit lower="-3.0" upper="3.0" effort="100" velocity="2"/>'
                "</joint>" % (arm, index, parent, link)
            )
            links.append('<link name="%s"/>' % link)
            parent = link
        joints.append(
            '<joint name="%s_tool" type="fixed">'
            '<parent link="%s"/><child link="%s_end_effector_mount_link"/>'
            '<axis xyz="0 0 1"/></joint>' % (arm, parent, arm)
        )
    handle.write_text(
        "<robot name='fake'>" + "".join(links) + "".join(joints) + "</robot>", encoding="utf8"
    )
    return str(handle)


__all__ = [
    "DEFAULT_URDF",
    "GalbotG1Driver",
    "close_shared",
    "fake_urdf_path",
    "make_driver",
    "shared_driver",
]
