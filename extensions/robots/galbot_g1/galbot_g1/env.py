"""RoboTenon EnvironmentAdapter for the Galbot G1.

The Adapter owns the observation side only: joint state, tool poses, gripper
widths and camera channels.  It never executes an action — that is the Body's
job — but it shares the same SDK connection through ``shared_driver``.

Raw pixels stay in the driver's frame cache; the feedback carries small
references (a logical URI plus freshness), which is what the framework's
context and JSON service protocol expect.
"""
from __future__ import annotations

import time
from uuid import uuid4

from robotenon.envs import register_environment
from robotenon.schemas import (
    EnvironmentDescriptor,
    EnvironmentFeedback,
    EnvironmentHealth,
    Observation,
    ObservationChannel,
)

from .driver import DEFAULT_URDF, shared_driver
from .robotio import CAMERA_ROLES


@register_environment("galbot-g1-env")
class GalbotG1Adapter:
    descriptor = EnvironmentDescriptor(
        env_id="galbot-g1-env",
        display_name="Galbot G1",
        capabilities={"manipulation"},
        action_types={"tool_delta", "joint_delta", "base_velocity", "gripper"},
        observation_modalities={"rgb", "proprioception"},
        backend_kind="remote",
    )

    def __init__(
        self,
        endpoint: str = "",
        urdf_path: str = DEFAULT_URDF,
        io_kind: str = "sdk",
        cameras: bool = True,
        mode_log: str = "",
        **kwargs,
    ):
        self.fake = io_kind == "fake"
        self.driver = shared_driver(
            fake=self.fake,
            endpoint=endpoint,
            urdf_path=urdf_path,
            io_kind=io_kind,
            cameras=cameras,
            mode_log=mode_log,
        )

    async def connect(self):
        if not self.driver._connected:  # noqa: SLF001 - same package, one owner
            self.driver.connect()
        return self

    async def open(self, spec):
        return GalbotG1Session(self.driver, spec)

    async def close(self):
        # The Body owns the connection lifetime; closing it here would break
        # action execution for the rest of the process.
        return None


class GalbotG1Session:
    """One run's view of the robot: reset reads state, observe returns it."""

    def __init__(self, driver, spec=None):
        self.driver = driver
        self.spec = spec
        self.session_id = getattr(spec, "session_id", None) or uuid4()
        self.sequence_no = 0
        self._started_at = time.monotonic()

    async def start(self):
        return self

    async def reset(self, ctx=None):
        self.sequence_no = 0
        self._started_at = time.monotonic()
        return self._feedback()

    async def observe(self):
        return self._feedback()

    async def command(self, name, **kwargs):
        if name in ("stop", "hold", "interrupt"):
            return self.driver.stop(name)
        raise ValueError("不支持的环境指令：%s" % name)

    async def health(self):
        payload = self.driver.health()
        return EnvironmentHealth(
            ready=bool(payload.get("ready", False)),
            degraded=bool(payload.get("degraded", True)),
            message=payload.get("message") or None,
        )

    async def close(self):
        return None

    # -- feedback ----------------------------------------------------------
    def _feedback(self):
        snapshot = self.driver.snapshot()
        self.sequence_no += 1
        channels = []
        for index, role in enumerate(CAMERA_ROLES):
            meta = snapshot["cameras"].get(role) or {}
            channels.append(
                ObservationChannel(
                    name=role,
                    modality="rgb",
                    uri="galbot://camera/%d" % index,
                    encoding="jpeg",
                    frame_id=role,
                    metadata={
                        "fresh": bool(meta.get("fresh")),
                        "bytes": int(meta.get("bytes") or 0),
                        "timestamp_ns": int(meta.get("timestamp_ns") or 0),
                    },
                )
            )
        state = {
            "joints_rad": snapshot["joints_rad"],
            "tool_pose": snapshot["tool_pose"],
            "tool_pose_unit": snapshot["tool_pose_unit"],
            "gripper_width_mm": snapshot["gripper_width_mm"],
            "mode": snapshot["mode"],
            "elapsed_s": round(time.monotonic() - self._started_at, 3),
        }
        return EnvironmentFeedback(
            session_id=self.session_id,
            sequence_no=self.sequence_no,
            observation=Observation(channels=channels, state=state),
        )


__all__ = ["GalbotG1Adapter", "GalbotG1Session"]
