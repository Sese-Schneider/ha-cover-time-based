"""Calibration mixin for time-based cover entities."""

from __future__ import annotations

import asyncio
import logging
import time
from asyncio import sleep
from typing import TYPE_CHECKING

from homeassistant.const import (
    SERVICE_CLOSE_COVER,
    SERVICE_OPEN_COVER,
)
from homeassistant.exceptions import HomeAssistantError

from .calibration import STEPPED_CALIBRATION_ATTRIBUTES, CalibrationState
from .errors import RelayNotConfirmedError

if TYPE_CHECKING:
    from .cover_host import _CoverHost
    from .feedback_wait import FeedbackWait

    _MixinBase = _CoverHost
else:
    _MixinBase = object

_LOGGER = logging.getLogger(__name__)


class CalibrationMixin(_MixinBase):
    """Mixin providing calibration functionality for CoverTimeBased."""

    async def start_calibration(self, **kwargs):
        """Start a calibration test for the given attribute."""
        attribute = kwargs["attribute"]
        timeout = kwargs["timeout"]
        direction = kwargs.get("direction")  # "open", "close", or None (auto)

        if self._calibration is not None:
            raise HomeAssistantError("Calibration already in progress")

        # Validate BEFORE creating state
        if attribute in ("tilt_time_close", "tilt_time_open") and (
            self._tilt_strategy is not None
            and not self._tilt_strategy.can_calibrate_tilt()
        ):
            raise HomeAssistantError(
                "Tilt time calibration not available for this tilt mode"
            )

        if (
            attribute in STEPPED_CALIBRATION_ATTRIBUTES
            and not self._supports_stepped_calibration()
        ):
            raise HomeAssistantError(
                "Startup delay and minimum movement calibration are not"
                " available for this control mode"
            )

        # The stepped test runs the axis tracker, which needs both directions.
        if attribute == "travel_startup_delay" and not (
            self._travel_time_close and self._travel_time_open
        ):
            raise HomeAssistantError(
                "Travel times must be configured before calibrating startup delay"
            )

        if attribute == "tilt_startup_delay" and not (
            self._tilting_time_close and self._tilting_time_open
        ):
            raise HomeAssistantError(
                "Tilt times must be configured before calibrating startup delay"
            )

        # Calibration drives the motors directly, and a still-armed
        # auto-updater would fire a relay STOP mid-measurement when the old
        # target is reached.
        self._neutralize_tracked_movement()

        # Create state only after validation passes
        self._calibration_unconfirmed_relay = None
        self._calibration = CalibrationState(attribute=attribute, timeout=timeout)
        self._calibration.uses_tilt_motor = self._calibration_uses_tilt_motor(attribute)
        self._calibration.timeout_task = self.hass.async_create_task(
            self._calibration_timeout()
        )

        # Dispatch to appropriate test type
        if attribute in (
            "travel_time_close",
            "travel_time_open",
            "tilt_time_close",
            "tilt_time_open",
        ):
            await self._start_simple_time_test(attribute, direction)
        elif attribute in ("travel_startup_delay", "tilt_startup_delay"):
            await self._start_overhead_test(attribute, direction)
        elif attribute == "min_movement_time":
            self._calibration.move_command = self._resolve_direction(
                direction, self.current_cover_position
            )
            self._calibration.automation_task = self.hass.async_create_task(
                self._run_min_movement_pulses()
            )

        self.async_write_ha_state()

    @staticmethod
    def _resolve_direction(direction, position):
        """Resolve move command from explicit direction or current position."""
        if direction == "close":
            return SERVICE_CLOSE_COVER
        if direction == "open":
            return SERVICE_OPEN_COVER
        # Auto-detect from position
        if position is not None and position < 50:
            return SERVICE_OPEN_COVER
        return SERVICE_CLOSE_COVER

    def _calibration_uses_tilt_motor(self, attribute: str) -> bool:
        if not self.supports_tilt:
            # A control mode that structurally has no tilt (single_button:
            # one button, no direction to choose) must never route
            # calibration to a tilt motor, even under a raw-YAML/API
            # misconfig (tilt_mode: dual_motor + tilt switches wired up).
            return False
        if not attribute.startswith("tilt_"):
            return False
        if self._tilt_strategy is not None:
            return self._tilt_strategy.uses_tilt_motor and self._has_tilt_motor()
        # _tilt_strategy hasn't been resolved yet: _resolve_tilt_strategy
        # (cover.py) only instantiates one once BOTH tilt times are set, and
        # calibration is the only way to set them, so a freshly-configured
        # dual-motor cover's very first tilt calibration runs with no
        # strategy at all. Fall back to the raw configured tilt_mode string,
        # mirroring _tilt_calibration_command's issue-#61 fallback below.
        # _has_tilt_motor() itself requires _tilt_strategy, so this branch
        # delegates to _has_dual_motor_tilt_route(), which is overridden per
        # cover type: the base checks dedicated tilt switch ids, while a wrapped
        # cover (no tilt switch ids — tilt routes through the underlying) admits
        # the route whenever it wraps a cover entity. A hard-coded switch-id
        # check here would misfire for wrapped and drive the whole shade.
        return self._tilt_mode_str == "dual_motor" and self._has_dual_motor_tilt_route()

    async def _calibration_drive(self, move_command: str) -> None:
        """Send the calibration move on the right motor."""
        assert self._calibration is not None
        if self._calibration.uses_tilt_motor:
            if move_command == SERVICE_CLOSE_COVER:
                await self._send_tilt_close()
            else:
                await self._send_tilt_open()
        else:
            await self._async_handle_command(move_command)

    def _arm_calibration_feedback_timing(self, field: str) -> None:
        """Re-baseline a calibration timing stamp on the relay's confirmation.

        When wait_for_relay_feedback is on, the ``_send_*`` the drive just made
        armed ``_feedback_armed_entity`` with the relay it energized. Wait for
        that relay's ON echo (in the background) and re-stamp ``field``
        (``started_at`` for a time test, ``continuous_start`` for the overhead
        test) to the confirmation, so the Zigbee round-trip is excluded from the
        measured time — the same delay the tracker now excludes at runtime.
        If the relay never confirms, that wait ends the calibration.
        """
        entity_id = self._consume_feedback_arm()
        if entity_id is None or self._calibration is None:
            return
        # A second drive within one calibration run must not orphan the first
        # wait: it would still be parked on the shared feedback slot.
        previous = self._calibration.feedback_wait
        if previous is not None and previous.task is not None:
            previous.task.cancel()
        wait = self._open_feedback_wait(entity_id)
        self._calibration.feedback_wait = wait
        self._own_feedback_wait(
            wait,
            self.hass.async_create_task(
                self._await_calibration_feedback(
                    wait, field, self._movement_epoch, self._travel_motor_drives
                )
            ),
        )

    async def _await_calibration_feedback(
        self, wait: FeedbackWait, field: str, epoch: int, drives: int
    ) -> None:
        calibration = self._calibration
        try:
            confirmed = await self._wait_for_relay_echo(wait)
        except RelayNotConfirmedError:
            if self._calibration is calibration:
                await self._abort_unconfirmed_calibration(wait, epoch, drives)
            return
        # None means the report carried no time: keep the command-fire baseline.
        if confirmed is not None and calibration is not None:
            setattr(calibration, field, confirmed)
            _LOGGER.debug(
                "calibration: %s re-baselined on %s confirmation",
                field,
                wait.entity_id,
            )

    async def _abort_unconfirmed_calibration(
        self, wait: FeedbackWait, epoch: int, drives: int
    ) -> None:
        """End a calibration whose relay never confirmed: it would be timing a
        move that may not have happened.

        ``epoch`` and ``drives`` are the movement epoch and the count of travel
        drives as the wait began. A command that has driven this calibration's
        motor since owns it and all that was recorded. One that drove the other
        motor, or only claimed the movement (to where the cover already was),
        leaves a latched relay for this to release.
        """
        assert self._calibration is not None
        uses_tilt_motor = self._calibration.uses_tilt_motor
        self._note_calibration_unconfirmed(wait.entity_id)
        # This runs on the wait's own task, which must not cancel itself.
        self._calibration.feedback_wait = None
        self._cancel_calibration_tasks()
        self._restore_calibration_startup_delay()
        self._calibration = None
        if epoch != self._movement_epoch and (
            drives != self._travel_motor_drives or self._movement_in_progress()
        ):
            self.async_write_ha_state()
            took_over = (
                self._moving_tilt_motor
                or (self._has_tilt_support() and self.tilt_calc.is_traveling())
                if uses_tilt_motor
                else drives != self._travel_motor_drives
            )
            if not took_over:
                self._clear_pending_switch(wait.entity_id)
                await self._release_unconfirmed_relay(wait.entity_id)
            return
        self._follow_unfinished_drive(wait, self._forget_unconfirmed_drive(wait))
        self.async_write_ha_state()
        await self._release_unconfirmed_relay(wait.entity_id)
        await self._async_persist_position()

    async def _stop_after_give_up(self) -> None:
        """Stop a motor that part of a given-up calibration drive left running.

        Sends nothing to one that never started: the give-up put back what a
        stop goes by.
        """
        self._neutralize_tracked_movement()
        await self._send_travel_stop()
        self._last_command = None
        self.async_write_ha_state()
        await self._async_persist_position()

    def _note_calibration_unconfirmed(self, entity_id: str) -> None:
        assert self._calibration is not None
        self._calibration_unconfirmed_relay = entity_id
        _LOGGER.warning(
            "(%s) Calibration of '%s' stopped: %s did not report that it switched"
            " on, so nothing was measured",
            self.entity_id,
            self._calibration.attribute,
            entity_id,
        )

    async def _calibration_stop(self) -> None:
        assert self._calibration is not None
        if self._calibration.uses_tilt_motor:
            await self._send_tilt_stop()
        else:
            await self._send_travel_stop()

    async def _stop_running_calibration_step(self) -> None:
        """Stop a step the cancelled automation task left driving the motor,
        and end its move on the tracker as the step itself would have, so the
        next command does not send a second stop (a restart on toggle)."""
        assert self._calibration is not None
        await self._calibration_stop()
        self._calibration.step_running = False
        is_tilt = "tilt" in self._calibration.attribute and hasattr(self, "tilt_calc")
        calc = self.tilt_calc if is_tilt else self.travel_calc
        if calc.is_traveling():
            calc.stop()

    async def _start_simple_time_test(self, attribute, direction):
        """Start a simple travel/tilt time test by moving the cover."""
        assert self._calibration is not None
        if direction:
            move_command = self._resolve_direction(direction, None)
        elif attribute.startswith("tilt_"):
            closing_tilt = "close" in attribute
            move_command = self._tilt_calibration_command(closing_tilt)
        elif "close" in attribute:
            move_command = SERVICE_CLOSE_COVER
        else:
            move_command = SERVICE_OPEN_COVER
        self._calibration.move_command = move_command
        await self._calibration_drive(move_command)
        self._arm_calibration_feedback_timing("started_at")

    def _tilt_calibration_command(self, closing_tilt: bool) -> str:
        """Resolve the relay direction for tilt calibration.

        Prefers the live tilt strategy, but falls back to the raw configured
        tilt_mode string when the strategy hasn't been resolved yet — this
        happens before both tilt times are set, i.e. during first-time
        calibration. Without this fallback sequential_open would send the
        sequential_close-shaped default (issue #61).
        """
        if self._tilt_strategy is not None:
            return self._tilt_strategy.tilt_command_for(closing_tilt)
        if getattr(self, "_tilt_mode_str", None) == "sequential_open":
            return SERVICE_OPEN_COVER if closing_tilt else SERVICE_CLOSE_COVER
        return SERVICE_CLOSE_COVER if closing_tilt else SERVICE_OPEN_COVER

    async def _start_overhead_test(self, attribute, direction):
        """Start automated step test for motor overhead."""
        assert self._calibration is not None
        from .calibration import (
            CALIBRATION_OVERHEAD_STEPS,
            CALIBRATION_TILT_OVERHEAD_STEPS,
        )

        is_tilt = "tilt" in attribute

        if not is_tilt:
            position = self.current_cover_position
            move_command = self._resolve_direction(direction, position)
            if move_command == SERVICE_OPEN_COVER:
                travel_time = self._travel_time_open
            else:
                travel_time = self._travel_time_close
            num_steps = CALIBRATION_OVERHEAD_STEPS
            # Zero startup delay during test so tracker doesn't compensate
            self._calibration.saved_startup_delay = self._travel_startup_delay
            self._travel_startup_delay = None
        else:
            position = self.current_cover_tilt_position
            move_command = self._resolve_direction(direction, position)
            if move_command == SERVICE_OPEN_COVER:
                travel_time = self._tilting_time_open
            else:
                travel_time = self._tilting_time_close
            num_steps = CALIBRATION_TILT_OVERHEAD_STEPS
            # Zero startup delay during test so tracker doesn't compensate
            self._calibration.saved_startup_delay = self._tilt_startup_delay
            self._tilt_startup_delay = None

        assert travel_time is not None
        _LOGGER.debug(
            "overhead test: position=%s, direction=%s, travel_time=%.2f",
            position,
            move_command,
            travel_time,
        )

        total_divisions = num_steps + 2
        step_pct = 100 // total_divisions
        step_duration = travel_time * step_pct / 100
        self._calibration.step_duration = step_duration
        self._calibration.step_pct = step_pct
        self._calibration.move_command = move_command

        self._calibration.automation_task = self.hass.async_create_task(
            self._run_overhead_steps(step_duration, num_steps, step_pct, is_tilt)
        )

    async def _run_overhead_steps(self, _step_duration, num_steps, step_pct, is_tilt):
        """Execute stepped moves then one continuous move for overhead test.

        Phase 1: num_steps stepped moves using the travel calculator's
        position tracking (same timing as normal operation).  After each
        step, force-set position to compensate for motor startup delay.
        Phase 2: Continuous move for the remaining distance.
        The user calls stop_calibration when the cover reaches the endpoint.
        """
        assert self._calibration is not None
        from .calibration import CALIBRATION_STEP_PAUSE

        move_command = self._calibration.move_command
        assert move_command is not None
        closing = move_command == SERVICE_CLOSE_COVER
        calc = self.tilt_calc if is_tilt else self.travel_calc

        try:
            # Phase 1: Stepped moves using travel calculator timing
            for i in range(num_steps):
                pct = (i + 1) * step_pct
                target = (100 - pct) if closing else pct

                self._calibration.step_count = i + 1
                self.async_write_ha_state()

                _LOGGER.debug(
                    "overhead step %d/%d: target=%d%%",
                    i + 1,
                    num_steps,
                    target,
                )
                calc.start_travel(target)
                await self._calibration_drive(move_command)
                self._calibration.step_running = True

                # Wait for travel calculator to say position reached
                while calc.current_position() != target:
                    await sleep(0.05)

                await self._calibration_stop()
                self._calibration.step_running = False
                calc.stop()

                # Force position — motor fell short due to startup delay
                calc.set_position(target)

                if i < num_steps - 1:
                    await sleep(CALIBRATION_STEP_PAUSE)

            # Pause before continuous phase
            await sleep(CALIBRATION_STEP_PAUSE)

            # Phase 2: Continuous move for remaining distance
            _LOGGER.debug(
                "overhead test: starting continuous phase for remaining distance"
            )
            self._calibration.final_step = True
            self.async_write_ha_state()
            self._calibration.continuous_start = time.monotonic()
            await self._calibration_drive(move_command)
            self._arm_calibration_feedback_timing("continuous_start")

            # Wait indefinitely until user calls stop_calibration
            while True:
                await sleep(1.0)
        except asyncio.CancelledError:
            pass

    async def _run_min_movement_pulses(self):
        """Send increasingly longer pulses until user sees movement."""
        assert self._calibration is not None
        assert self._calibration.move_command is not None
        from .calibration import (
            CALIBRATION_MIN_MOVEMENT_INCREMENT,
            CALIBRATION_MIN_MOVEMENT_INITIAL_PAUSE,
            CALIBRATION_MIN_MOVEMENT_START,
            CALIBRATION_STEP_PAUSE,
        )

        move_command = self._calibration.move_command
        pulse_duration = CALIBRATION_MIN_MOVEMENT_START

        try:
            # Give user time to prepare stop_calibration call
            _LOGGER.debug(
                "min_movement: waiting %.0fs before first pulse",
                CALIBRATION_MIN_MOVEMENT_INITIAL_PAUSE,
            )
            await sleep(CALIBRATION_MIN_MOVEMENT_INITIAL_PAUSE)

            while True:
                self._calibration.last_pulse_duration = pulse_duration
                self._calibration.step_count += 1

                step_start = time.monotonic()
                await self._async_handle_command(move_command)
                self._calibration.step_running = True
                elapsed = time.monotonic() - step_start
                await sleep(max(0, pulse_duration - elapsed))
                await self._send_travel_stop()
                self._calibration.step_running = False
                self.async_write_ha_state()

                await sleep(CALIBRATION_STEP_PAUSE)
                pulse_duration += CALIBRATION_MIN_MOVEMENT_INCREMENT
        except asyncio.CancelledError:
            pass

    def _restore_calibration_startup_delay(self) -> None:
        """Put back the startup delay an overhead test zeroed."""
        if self._calibration is None:
            return
        if self._calibration.saved_startup_delay is not None:
            if "tilt" in self._calibration.attribute:
                self._tilt_startup_delay = self._calibration.saved_startup_delay
            else:
                self._travel_startup_delay = self._calibration.saved_startup_delay

    def _cancel_calibration_tasks(self) -> None:
        """Cancel any live timeout/automation tasks for the current calibration."""
        assert self._calibration is not None
        wait = self._calibration.feedback_wait
        for task in (
            self._calibration.timeout_task,
            self._calibration.automation_task,
            wait.task if wait is not None else None,
        ):
            if task is not None and not task.done():
                task.cancel()

    async def _calibration_timeout(self):
        """Handle calibration timeout."""
        assert self._calibration is not None
        calibration = self._calibration
        try:
            await sleep(self._calibration.timeout)
            wait = self._calibration.feedback_wait
            feedback = wait.task if wait is not None else None
            if (
                feedback is not None
                and not feedback.done()
                and (self._stop_is_a_tap or self._self_stops_at_endpoints())
            ):
                # The motor may never have started: it cannot be taken to have
                # reached its limit, and a tap could start it. If the relay
                # never confirms, the give-up cancels this task. Any other stop
                # is safe now, and must not leave a latched relay on.
                await asyncio.wait([feedback])
            _LOGGER.warning(
                "Calibration timed out after %fs for attribute '%s'",
                self._calibration.timeout,
                self._calibration.attribute,
            )
            # Cancel automation task if running
            if (
                self._calibration.automation_task is not None
                and not self._calibration.automation_task.done()
            ):
                self._calibration.automation_task.cancel()
            try:
                mid_step = (
                    self._calibration.step_running
                    and not self._driven_continuously_to_endpoint()
                )
                if mid_step:
                    await self._stop_running_calibration_step()
                elif self._self_stops_at_endpoints():
                    # A stop pulse to a motor that is not running would be a
                    # movement command on this hardware (#153/#133), so nothing
                    # is sent. The motor is at the limit only if it was being
                    # driven continuously towards one; a stepped test's motor
                    # is parked between steps at an unknown position, which is
                    # left alone. A timeout is never a user cancel.
                    epoch = self._movement_epoch
                    await self._release_unconfirmed_relay(None)
                    # A command let in during the release owns the motor.
                    if epoch == self._movement_epoch:
                        self._note_travel_motor_stop()
                        if self._driven_continuously_to_endpoint():
                            self._set_position_after_calibration(calibration)
                else:
                    await self._calibration_stop()
            finally:
                # Always undo the startup-delay zeroing and clear the
                # calibration state, even if the relay stop above raised —
                # otherwise the delay stays silently zeroed forever, i.e.
                # the exact drift the Task 7 fix exists to prevent.
                # Whoever ended this one first has done both, and the next may
                # have begun.
                if self._calibration is calibration:
                    self._restore_calibration_startup_delay()
                    self._calibration = None
                if wait is not None and feedback is not None and not feedback.done():
                    feedback.cancel()
                    if not wait.confirmed:
                        self._clear_pending_switch(wait.entity_id)
            self.async_write_ha_state()
        except asyncio.CancelledError:
            _LOGGER.debug("_calibration_timeout :: cancelled")

    def _driven_continuously_to_endpoint(self) -> bool:
        """Is the running calibration driving the motor at a limit right now?

        True for the travel/tilt time tests, which run to the endpoint from
        the first command, and for a stepped test once it reaches its final
        continuous step. False during a stepped test's stepped phase, where
        the motor is somewhere between the limits.
        """
        assert self._calibration is not None
        return (
            self._calibration.attribute not in STEPPED_CALIBRATION_ATTRIBUTES
            or self._calibration.final_step
        )

    async def stop_calibration(self, **kwargs):
        """Stop an in-progress calibration test."""
        calibration = self._calibration
        if calibration is None:
            raise HomeAssistantError("No calibration in progress")

        cancel = kwargs.get("cancel", False)
        epoch = self._movement_epoch
        unconfirmed = None
        if cancel:
            # The stop may be a tap, which would start a motor whose start was
            # lost; that start's own give-up then ends the calibration. The
            # calibration's own timeout must not end it first, unstopped.
            if calibration.timeout_task is not None:
                calibration.timeout_task.cancel()
            await self._await_confirmation_before_stop()
        elif (wait := calibration.feedback_wait) is not None:
            if wait.future.done():
                # Reported or timed out, but the task that stamps the start, or
                # ends the calibration, may have yet to run.
                assert wait.task is not None
                await asyncio.wait([wait.task])
            else:
                unconfirmed = wait

        # Another stop may have got here first, or a newer calibration begun.
        if self._calibration is not calibration or calibration.ending:
            if cancel:
                if (
                    self._calibration is None
                    and not calibration.ending
                    and epoch == self._movement_epoch
                ):
                    calibration.ending = True
                    await self._stop_after_give_up()
                return {}
            raise HomeAssistantError("No calibration in progress")
        calibration.ending = True

        # Cancel timeout/automation tasks
        self._cancel_calibration_tasks()

        result = {}
        try:
            # Stop the motor. On momentary hardware (toggle/pulse-no-endpoint-stop)
            # the time-test protocol means the motor already self-stopped at its
            # limit — a stop pulse there is a movement command (#153/#133), so skip
            # it. Cancel always stops: the user is bailing mid-run. So does a
            # stepped test's step still driving the motor, which the cancelled
            # automation task never stops.
            if calibration.step_running:
                await self._stop_running_calibration_step()
            elif cancel or not self._self_stops_at_endpoints():
                await self._calibration_stop()
            else:
                await self._release_unconfirmed_relay(
                    unconfirmed.entity_id if unconfirmed is not None else None
                )
                if (
                    self._calibration is not calibration
                    or epoch != self._movement_epoch
                ):
                    # Reloaded, or a newer command let in, during the release.
                    raise HomeAssistantError("No calibration in progress")
            # Self-stopping hardware got no stop above: it is at rest.
            self._note_travel_motor_stop()

            if unconfirmed is not None:
                # Finishing says the cover got to its endpoint, so that is
                # recorded, but when the motor started is unknown: there is no
                # time to report. Reports that leave the motor running the
                # other way say otherwise, and it is followed instead.
                self._note_calibration_unconfirmed(unconfirmed.entity_id)
                limit = self._forget_unconfirmed_drive(unconfirmed)
                if limit is None or limit == self._calibration_endpoint(calibration):
                    self._set_position_after_calibration(calibration)
                else:
                    self._follow_unfinished_drive(unconfirmed, limit)
            elif not cancel:
                value = self._calculate_calibration_result()
                result["attribute"] = calibration.attribute
                result["value"] = value

                # For successful completion, update the tracked position to
                # reflect where the cover ended up (at an endpoint).
                self._set_position_after_calibration(calibration, value)
        finally:
            # Always undo the startup-delay zeroing and clear the calibration
            # state, even if the relay stop or result computation above
            # raised — otherwise the delay stays silently zeroed forever,
            # i.e. the exact drift the Task 7 fix exists to prevent.
            if self._calibration is calibration:
                self._restore_calibration_startup_delay()
                self._calibration = None

        self.async_write_ha_state()
        if unconfirmed is not None:
            raise HomeAssistantError(
                f"Calibration stopped: {unconfirmed.entity_id} did not report that it"
                " switched on, so nothing was measured"
            )
        return result

    def _calibration_endpoint(self, calibration=None) -> int | None:
        """The endpoint the given (or running) calibration drives its axis to.

        Travel/tilt time and startup-delay tests reach the limit in their
        command's direction. min_movement_time only nudges, and a test with no
        recorded command commits to no direction, so both return None.
        """
        calibration = calibration if calibration is not None else self._calibration
        assert calibration is not None
        move_command = calibration.move_command
        if not move_command or calibration.attribute == "min_movement_time":
            return None
        return 0 if move_command == SERVICE_CLOSE_COVER else 100

    def _set_position_after_calibration(
        self, calibration, measured: float | None = None
    ):
        """Update tracked position after successful calibration.

        For travel/tilt time and startup delay tests, the cover has
        reached an endpoint. For min_movement_time the cover only nudged
        slightly so we leave the tracked position unchanged. An inline slat
        test also moves the travel position (see
        _shift_travel_after_inline_tilt_test).
        """
        endpoint = self._calibration_endpoint(calibration)
        if endpoint is None:
            return

        is_tilt = "tilt" in calibration.attribute
        if is_tilt:
            self._shift_travel_after_inline_tilt_test(calibration, endpoint, measured)
        if is_tilt and not hasattr(self, "tilt_calc"):
            return
        calc = self.tilt_calc if is_tilt else self.travel_calc

        _LOGGER.debug(
            "calibration: resetting %s position to %d",
            "tilt" if is_tilt else "travel",
            endpoint,
        )
        calc.set_position(endpoint)
        if not is_tilt:
            # A mode that tracks more than the position (single-button's cycle
            # phase) anchors it at the limit the same way a declared position does.
            self._on_known_position(endpoint)

    def _shift_travel_after_inline_tilt_test(
        self, calibration, endpoint: int, measured: float | None
    ) -> None:
        """Move the travel position by how far an inline slat test moved it.

        Decided from the tilt mode rather than the tilt strategy: on a first
        calibration no tilt times are set yet, so there is no strategy.
        """
        if self._tilt_mode_str != "inline":
            return
        if self._use_native_tilt():
            return
        current = self.travel_calc.current_position()
        if current is None:
            return
        closing = endpoint == 0
        if measured is not None and calibration.attribute in (
            "tilt_time_close",
            "tilt_time_open",
        ):
            slat_time = measured
        else:
            slat_time = self._tilting_time_close if closing else self._tilting_time_open
        travel_time = self._travel_time_close if closing else self._travel_time_open
        if not slat_time or not travel_time:
            return
        delta = round(100 * slat_time / travel_time)
        target = current - delta if closing else current + delta
        target = max(0, min(100, target))
        _LOGGER.debug("calibration: inline slat test moved travel to %d", target)
        self.travel_calc.set_position(target)

    def _calculate_calibration_result(self):
        """Calculate the calibration result based on attribute type."""
        assert self._calibration is not None
        attribute = self._calibration.attribute

        if "travel_time" in attribute or "tilt_time" in attribute:
            elapsed = time.monotonic() - self._calibration.started_at
            return round(elapsed, 1)

        if attribute in ("travel_startup_delay", "tilt_startup_delay"):
            closing = self._calibration.move_command == SERVICE_CLOSE_COVER
            if attribute == "travel_startup_delay":
                total_time = (
                    self._travel_time_close if closing else self._travel_time_open
                )
            else:
                total_time = (
                    self._tilting_time_close if closing else self._tilting_time_open
                )

            if not total_time:
                _LOGGER.warning(
                    "%s times must be configured before calibrating startup delay",
                    "Travel" if attribute == "travel_startup_delay" else "Tilt",
                )
                return 0.0
            step_count = self._calibration.step_count
            continuous_start = self._calibration.continuous_start
            if continuous_start is None:
                _LOGGER.warning(
                    "Overhead calibration stopped before continuous phase started"
                )
                return 0.0
            continuous_time = time.monotonic() - continuous_start
            # Subtract pulse overhead from the continuous phase for pulse mode
            # (the ON command holds the relay for pulse_time, which doesn't
            # contribute to motor travel time). Toggle mode no longer sets
            # _pulse_time — it sends a momentary edge with no hold — so getattr
            # yields None and nothing is subtracted.
            pulse_time = getattr(self, "_pulse_time", None)
            if pulse_time:
                continuous_time -= pulse_time
            # Each step covers step_pct% of travel; remaining depends on step
            # count and the actual per-step size for this axis (travel steps
            # 10% at a time, tilt steps 20% at a time).
            step_pct = self._calibration.step_pct or 10
            expected_remaining = (1.0 - step_count * step_pct / 100.0) * total_time
            overhead = (continuous_time - expected_remaining) / step_count
            _LOGGER.debug(
                "overhead calculation: total_time=%.2f, step_count=%d, "
                "continuous_time=%.2f, expected_remaining=%.2f, overhead=%.4f",
                total_time,
                step_count,
                continuous_time,
                expected_remaining,
                overhead,
            )
            return round(max(0, overhead), 2)

        if attribute == "min_movement_time":
            if self._calibration.last_pulse_duration is None:
                _LOGGER.warning(
                    "Min movement calibration stopped before any pulses sent"
                )
                return 0.0
            return round(self._calibration.last_pulse_duration, 2)

        raise ValueError(f"Unexpected calibration attribute: {attribute}")
