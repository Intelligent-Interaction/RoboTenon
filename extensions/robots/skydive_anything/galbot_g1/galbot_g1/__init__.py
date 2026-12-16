"""Galbot G1 site extension for RoboTenon.

Importing this package does not import ``robotenon``: the driver, kinematics
and action schema stay usable as a standalone library (and under the robot's
Python 3.8).  The framework-facing providers live in ``body.py`` and ``env.py``
and are only imported when the plugin path is loaded.
"""
from __future__ import annotations

__version__ = "0.1.0"

from .actions import ActionError, parse
from .driver import GalbotG1Driver, close_shared, make_driver, shared_driver

__all__ = [
    "ActionError",
    "GalbotG1Driver",
    "__version__",
    "close_shared",
    "make_driver",
    "parse",
    "shared_driver",
]
