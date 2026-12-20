"""Calibration support for cover_time_based."""

from __future__ import annotations

import time
from asyncio import Task
from dataclasses import dataclass, field
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from .feedback_wait import FeedbackWait

CALIBRATION_STEP_PAUSE = 2.0
CALIBRATION_OVERHEAD_STEPS = 8
CALIBRATION_TILT_OVERHEAD_STEPS = 3
CALIBRATION_MIN_MOVEMENT_START = 0.1
CALIBRATION_MIN_MOVEMENT_INCREMENT = 0.1
CALIBRATION_MIN_MOVEMENT_INITIAL_PAUSE = 3.0

CALIBRATABLE_ATTRIBUTES = [
    "travel_time_close",
    "travel_time_open",
    "travel_startup_delay",
    "tilt_time_close",
    "tilt_time_open",
    "tilt_startup_delay",
    "min_movement_time",
]

# The tests that restart the motor in one direction from a stop: an overhead
# test steps, a minimum-movement test pulses. A cycling (single-button) motor
# reverses on every restart, so neither measures anything there.
STEPPED_CALIBRATION_ATTRIBUTES = frozenset(
    {"travel_startup_delay", "tilt_startup_delay", "min_movement_time"}
)

SERVICE_START_CALIBRATION = "start_calibration"
SERVICE_STOP_CALIBRATION = "stop_calibration"


@dataclass
class CalibrationState:
    """Holds state for an in-progress calibration test."""

    attribute: str
    timeout: float
    started_at: float = field(default_factory=time.monotonic)
    step_count: int = 0
    step_pct: int | None = None
    final_step: bool = False
    step_duration: float | None = None
    last_pulse_duration: float | None = None
    continuous_start: float | None = None
    move_command: str | None = None
    # A stepped test's step has driven the motor and its stop has not gone
    # out: cancelling the test now leaves the motor running.
    step_running: bool = False
    saved_startup_delay: float | None = None
    timeout_task: Task | None = field(default=None, repr=False)
    automation_task: Task | None = field(default=None, repr=False)
    # A stop has taken over ending this test. Its motor stop can take a while
    # (single button rests before pressing): a Finish let in meanwhile would
    # record the limit and drop that press, and a Cancel would press without
    # the rest.
    ending: bool = False
    # Waits for the driving relay's confirmation echo (wait_for_relay_feedback)
    # to re-baseline the timing stamp, so a calibrated time excludes the Zigbee
    # round-trip the tracker also excludes at runtime. Ends the calibration if
    # the relay never confirms.
    feedback_wait: FeedbackWait | None = field(default=None, repr=False)
    uses_tilt_motor: bool = False
