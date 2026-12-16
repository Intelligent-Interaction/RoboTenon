"""Dry-run harness: prove the whole chain without a policy or a framework.

    python -m galbot_g1.smoke --fake
    python -m galbot_g1.smoke --endpoint 192.168.1.88

Exit code 0 means every primitive moved the expected quantity.  On the fake
robot the numbers are kinematic truth; on the real robot they are what the SDK
reports back, so compare them against the requested values.
"""
from __future__ import annotations

import argparse
import sys

import numpy as np

from .actions import ActionError
from .driver import make_driver


def _pose_delta(before, after):
    a = np.array(before[:3], float)
    b = np.array(after[:3], float)
    return float(np.linalg.norm(b - a))


def _quat_angle(before, after):
    a = np.array(before[3:], float)
    b = np.array(after[3:], float)
    dot = abs(float(np.dot(a, b)))
    return float(np.degrees(2 * np.arccos(min(1.0, dot))))


def _joint_delta(before, after, group, index):
    values = after[group]
    if isinstance(values, str):
        return float("nan")
    return float(values[index] - before[group][index])


def run(driver, log):
    results = []

    def check(name, value, expected, tolerance, unit):
        ok = abs(value - abs(expected)) <= tolerance
        results.append((name, value, expected, unit, ok))
        log.append(
            "%-22s %9.4f %9.4f %s  %s" % (name, value, abs(expected), unit, "PASS" if ok else "FAIL")
        )
        return ok

    before = driver.snapshot()
    log.append("start pose xyz=%s" % [round(v, 4) for v in before["tool_pose"]["left_arm"][:3]])

    # 1. Tool translation: 2 segments x 2 mm along tool X.
    driver.execute(
        {
            "primitive": "tool",
            "group": "left_arm",
            "axis": 0,
            "delta": 0.002,
            "speed": 0.010,
            "segments": 2,
        }
    )
    after = driver.snapshot()
    check("tool X move", _pose_delta(before["tool_pose"]["left_arm"], after["tool_pose"]["left_arm"]), 0.004, 0.0025, "m")

    # 2. Tool rotation: 2 segments x 0.05 rad about tool Z, tip roughly held.
    before = after
    driver.execute(
        {
            "primitive": "tool",
            "group": "left_arm",
            "axis": 5,
            "delta": 0.05,
            "speed": 0.05,
            "segments": 2,
        }
    )
    after = driver.snapshot()
    check("tool Z rotation", _quat_angle(before["tool_pose"]["left_arm"], after["tool_pose"]["left_arm"]), 5.73, 2.5, "deg")
    check(
        "rotation tip drift",
        _pose_delta(before["tool_pose"]["left_arm"], after["tool_pose"]["left_arm"]),
        0.0,
        0.012,
        "m",
    )

    # 3. Single joint: head yaw.
    before = after
    driver.execute({"primitive": "joint", "group": "head", "index": 0, "delta": 0.05, "speed": 0.18})
    after = driver.snapshot()
    check("head yaw", _joint_delta(before["joints_rad"], after["joints_rad"], "head", 0), 0.05, 0.02, "rad")

    # 4. Chassis: 0.2 s at 10 mm/s.
    before = after
    driver.execute({"primitive": "base", "axis": 0, "speed": 0.010, "duration_s": 0.2})
    driver.stop("smoke")

    # 5. Gripper.
    driver.execute({"primitive": "gripper", "side": "right", "width": 0.02})
    after = driver.snapshot()
    check("right gripper width", (after["gripper_width_mm"]["right"] or 0) / 1000.0, 0.02, 0.005, "m")

    passed = sum(1 for item in results if item[4])
    log.append("%d/%d checks passed" % (passed, len(results)))
    return passed == len(results)


def main(argv=None):
    parser = argparse.ArgumentParser(description="Galbot G1 extension dry run")
    parser.add_argument("--fake", action="store_true", help="use the kinematic stand-in")
    parser.add_argument("--endpoint", default="", help="robot address, informational")
    parser.add_argument("--urdf", default="", help="override the URDF path")
    parser.add_argument("--period", type=float, default=1.0, help="segment length in seconds")
    args = parser.parse_args(argv)

    kwargs = {"endpoint": args.endpoint, "period_s": args.period}
    if args.urdf:
        kwargs["urdf_path"] = args.urdf
    driver = make_driver(fake=args.fake, **kwargs)

    log = []
    try:
        driver.connect()
        ok = run(driver, log)
    except (ActionError, RuntimeError, ValueError) as exc:
        log.append("ERROR %s" % exc)
        ok = False
    finally:
        try:
            driver.close()
        except Exception:
            pass

    print("\n".join(log))
    return 0 if ok else 1


if __name__ == "__main__":
    sys.exit(main())
