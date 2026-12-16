"""RoboTenon Body provider for the Galbot G1.

Two registrations, one per I/O backend:

``galbot-g1``       vendor SDK, the real robot
``galbot-g1-fake``  kinematic stand-in, no hardware

Both subclass ``RealRobotBody``, which already owns the watchdog polling, the
per-action thread pool and the driver timeout; we only supply a driver built
from JSON-serializable config, because the CLI cannot inject Python objects.
"""
from __future__ import annotations

from robotenon.bodies import register_body
from robotenon.bodies.real_robot_body import RealRobotBody

from .driver import DEFAULT_URDF, shared_driver

ACTION_FORMAT = "galbot_g1_delta_v1"


@register_body(
    "galbot-g1",
    kind="robot",
    version="0.1.0",
    description="Galbot G1 arms, head, waist, chassis and grippers through the vendor SDK",
)
class GalbotG1Body(RealRobotBody):
    def __init__(
        self,
        endpoint: str = "",
        urdf_path: str = DEFAULT_URDF,
        period_s: float = 1.0,
        cameras: bool = True,
        mode_log: str = "",
        **kwargs,
    ):
        driver = shared_driver(
            endpoint=endpoint,
            urdf_path=urdf_path,
            io_kind="sdk",
            cameras=cameras,
            mode_log=mode_log,
        )
        super().__init__(
            robot_name="g1",
            driver=driver,
            action_format=ACTION_FORMAT,
            control_rate_hz=20.0,
            safe_stop_mode="stop",
            # A 0.5 mm/s segment takes two seconds; the 5 s default leaves too
            # little room once the vendor call itself is slow.
            driver_timeout_s=max(8.0, period_s * 2.0),
            **kwargs,
        )
        self.driver = driver


@register_body(
    "galbot-g1-fake",
    kind="robot",
    version="0.1.0",
    description="Galbot G1 kinematic stand-in for dry runs without hardware",
)
class GalbotG1FakeBody(RealRobotBody):
    def __init__(
        self,
        endpoint: str = "",
        urdf_path: str = "",
        period_s: float = 1.0,
        cameras: bool = True,
        mode_log: str = "",
        **kwargs,
    ):
        driver = shared_driver(
            fake=True,
            endpoint=endpoint,
            urdf_path=urdf_path,
            io_kind="fake",
            cameras=cameras,
            mode_log=mode_log,
        )
        super().__init__(
            robot_name="g1-fake",
            driver=driver,
            action_format=ACTION_FORMAT,
            control_rate_hz=20.0,
            safe_stop_mode="stop",
            driver_timeout_s=8.0,
            **kwargs,
        )
        self.driver = driver


__all__ = ["GalbotG1Body", "GalbotG1FakeBody"]
