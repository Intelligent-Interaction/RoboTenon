"""Action payload schema for the Galbot G1 Body.

RoboTenon ships ``Action.payload`` as free-form JSON; this module is the single
place that decides what is legal for this robot.  Everything is SI: metres for
translation, radians for rotation, seconds for time.

    tool     {"primitive": "tool", "group": "left_arm", "axis": 0,
              "delta": 0.001, "speed": 0.010, "segments": 1}
    joint    {"primitive": "joint", "group": "head", "index": 0,
              "delta": 0.05, "speed": 0.18, "segments": 1}
    base     {"primitive": "base", "axis": 0, "speed": 0.010, "duration_s": 0.5}
    gripper  {"primitive": "gripper", "side": "right", "width": 0.05}
    stop     {"primitive": "stop"}
"""
from __future__ import annotations

from typing import Any, Mapping

from .kin import ARMS, GROUPS, JOINT_COUNTS

PRIMITIVES = ("tool", "joint", "base", "gripper", "stop")

# Joint groups that support single-joint jogging, and the calibrated rad/s rate
# for each (group, index).  The controller tracks position and velocity together
# and runs about twice the nominal rate, so these are half the intended speed.
JOINT_RATE = {
    ("head", 0): 0.18,
    ("head", 1): 0.15,
    ("leg", 0): 0.04,
    ("leg", 1): 0.04,
    ("leg", 2): 0.04,
    ("leg", 3): 0.11,
    ("leg", 4): 0.11,
    ("left_arm", 6): 0.15,
    ("right_arm", 6): 0.15,
}

MAX_TOOL_DELTA_M = 0.040
MAX_TOOL_DELTA_RAD = 0.35
MAX_JOINT_DELTA_RAD = 0.35
MAX_SEGMENTS = 40
MIN_SPEED = 0.0005
MAX_SPEED = 0.100
MAX_BASE_DURATION_S = 5.0
GRIPPER_MAX_M = 0.100
GRIPPER_SIDES = ("left", "right")


class ActionError(ValueError):
    """Raised for a payload this robot refuses to execute."""


def payload_of(action: Any) -> dict:
    """Accept a robotenon ``Action``, a mapping, or a raw payload dict."""
    if action is None:
        raise ActionError("缺少 action")
    if isinstance(action, Mapping):
        if "payload" in action and isinstance(action["payload"], Mapping):
            return dict(action["payload"])
        return dict(action)
    payload = getattr(action, "payload", None)
    if isinstance(payload, Mapping):
        return dict(payload)
    raise ActionError("action 没有 payload")


def _number(payload, key, *, default=None, low=None, high=None, positive=False):
    value = payload.get(key, default)
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise ActionError("%s 必须是数字" % key)
    value = float(value)
    if positive and value <= 0:
        raise ActionError("%s 必须为正" % key)
    if low is not None and value < low:
        raise ActionError("%s 不能小于 %s" % (key, low))
    if high is not None and value > high:
        raise ActionError("%s 不能大于 %s" % (key, high))
    return value


def _integer(payload, key, *, default=None, low=None, high=None):
    value = payload.get(key, default)
    if isinstance(value, bool) or not isinstance(value, int):
        raise ActionError("%s 必须是整数" % key)
    if low is not None and value < low:
        raise ActionError("%s 不能小于 %s" % (key, low))
    if high is not None and value > high:
        raise ActionError("%s 不能大于 %s" % (key, high))
    return value


def parse(action: Any) -> dict:
    """Validate one action and normalise it into an execution spec."""
    payload = payload_of(action)
    primitive = payload.get("primitive") or payload.get("kind") or payload.get("op")
    if primitive not in PRIMITIVES:
        raise ActionError("primitive 必须是 %s 之一" % "/".join(PRIMITIVES))

    if primitive == "stop":
        return {"primitive": "stop"}

    if primitive == "tool":
        group = payload.get("group")
        if group not in ARMS:
            raise ActionError("tool 的 group 必须是 left_arm/right_arm")
        axis = _integer(payload, "axis", low=0, high=5)
        delta = _number(payload, "delta", positive=False)
        limit = MAX_TOOL_DELTA_M if axis < 3 else MAX_TOOL_DELTA_RAD
        if delta == 0:
            raise ActionError("delta 不能为 0")
        if abs(delta) > limit:
            raise ActionError("delta 超限，单段最多 %.4f" % limit)
        speed = _number(payload, "speed", default=0.010, low=MIN_SPEED, high=MAX_SPEED)
        return {
            "primitive": "tool",
            "group": group,
            "axis": axis,
            "delta": delta,
            "speed": speed,
            "segments": _integer(payload, "segments", default=1, low=1, high=MAX_SEGMENTS),
        }

    if primitive == "joint":
        group = payload.get("group")
        if group not in GROUPS:
            raise ActionError("joint 的 group 必须是 %s" % "/".join(GROUPS))
        index = _integer(payload, "index", low=0, high=JOINT_COUNTS[group] - 1)
        if (group, index) not in JOINT_RATE:
            raise ActionError("该关节暂不支持单轴点动")
        delta = _number(payload, "delta", positive=False)
        if delta == 0:
            raise ActionError("delta 不能为 0")
        if abs(delta) > MAX_JOINT_DELTA_RAD:
            raise ActionError("delta 超限，单段最多 %.2f rad" % MAX_JOINT_DELTA_RAD)
        speed = _number(
            payload, "speed", default=JOINT_RATE[(group, index)], low=0.001, high=1.0
        )
        return {
            "primitive": "joint",
            "group": group,
            "index": index,
            "delta": delta,
            "speed": speed,
            "segments": _integer(payload, "segments", default=1, low=1, high=MAX_SEGMENTS),
        }

    if primitive == "base":
        axis = _integer(payload, "axis", low=0, high=2)
        speed = _number(payload, "speed", default=0.010, low=MIN_SPEED, high=MAX_SPEED)
        sign = _integer(payload, "sign", default=1)
        if sign not in (1, -1):
            raise ActionError("sign 必须是 1 或 -1")
        return {
            "primitive": "base",
            "axis": axis,
            "sign": sign,
            "speed": speed,
            "duration_s": _number(
                payload, "duration_s", default=0.5, low=0.05, high=MAX_BASE_DURATION_S
            ),
        }

    side = payload.get("side")
    if side not in GRIPPER_SIDES:
        raise ActionError("gripper 的 side 必须是 left/right")
    return {
        "primitive": "gripper",
        "side": side,
        "width": _number(payload, "width", low=0.0, high=GRIPPER_MAX_M),
    }
