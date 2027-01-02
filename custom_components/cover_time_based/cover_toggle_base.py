"""Shared base for toggle-style momentary-relay covers.

Toggle-style motor controllers act on a relay's OFF->ON edge and self-release
their momentary relays. Three modes build on this base and differ only in
which button stops a moving cover:

- ToggleModeCover (same button): a second pulse on the *same* direction relay
  stops the motor.
- ToggleOppositeModeCover (opposite button): a pulse on the *opposite* direction
  relay stops the motor.
- ToggleAnyModeCover (either button): a pulse on *either* direction relay stops
  the motor.

Everything else — the rising-edge pulse machinery, the relay_reports_off
handling for hardware-managed pulse modules (Aqara T2, issue #105), the
stale-reappearance guard, direction-change orchestration and the shared
open/close/tilt-open/tilt-close relay commands — lives here.
"""

import asyncio
import time
from asyncio import sleep

from homeassistant.const import (
    SERVICE_CLOSE_COVER,
    SERVICE_OPEN_COVER,
)

from .const import ECHO_PENDING_WINDOW
from .cover_switch import SwitchCoverTimeBased


class ToggleBaseCover(SwitchCoverTimeBased):
    """Shared machinery for toggle-style momentary-relay covers."""

    # Short debounce window (seconds) to suppress contact bounce on external
    # momentary switches. Must be shorter than any realistic human click cadence
    # (>= 200ms) so legitimate rapid toggles ("start then stop") are not dropped.
    _EXTERNAL_TOGGLE_DEBOUNCE = 0.1

    # A toggle stop is a tap (the driving relay again, or the opposite one),
    # and a tap sent before the start is confirmed can be swallowed or stop a
    # run nothing tracks yet — see _await_confirmation_before_stop.
    _stop_is_a_tap = True
    # Nothing of ours trails the confirming ON: a release comes before the
    # pulse, and the relay's self-release OFF is deliberately never pre-counted
    # (see _pulse_relay).
    _own_echoes_after_confirming_on = 0

    def __init__(
        self,
        relay_reports_off=True,
        release_relay_after_pulse=False,
        pulse_time=1.0,
        **kwargs,
    ):
        super().__init__(**kwargs)
        self._relay_reports_off = relay_reports_off
        # Releasing is a turn_off, which hardware that never reports its OFF
        # reads as another activation pulse (see _turn_off_relay).
        self._release_relay_after_pulse = (
            release_relay_after_pulse and relay_reports_off
        )
        self._pulse_time = pulse_time
        # entity_id -> the in-flight release task for that relay.
        self._release_tasks: dict[str, asyncio.Task] = {}
        if self._release_relay_after_pulse:
            # The release's OFF follows the confirming ON of every pulse.
            self._own_echoes_after_confirming_on = 1
        self._last_external_toggle_time = {}
        self._last_tilt_direction = None

    def _motor_opening(self) -> bool:
        """Whether the travel MOTOR is physically running in the open direction.

        External-toggle decisions key off physical motor motion. Shared-motor
        tilt (inline/sequential) drives the travel motor off ``tilt_calc``,
        which ``_travel_axis_opening`` folds in. On dual-motor that helper also
        reports a *pending* travel direction while the tilt-to-safe pre-step
        runs — right for the base reversal guard, which decides what a new
        command must supersede, but wrong here: the travel motor is idle during
        the pre-step, so keying off ``travel_calc`` keeps a press against the
        idle motor from being mis-read as motion.
        """
        if self._has_tilt_motor():
            return self.travel_calc.is_opening()
        return self._travel_axis_opening()

    def _motor_closing(self) -> bool:
        """Travel-motor counterpart of :meth:`_motor_opening`."""
        if self._has_tilt_motor():
            return self.travel_calc.is_closing()
        return self._travel_axis_closing()

    def _debounce_external_toggle(self, entity_id) -> bool:
        """Return True if this edge should be dropped as contact bounce.

        Records the accept time on the entity when it is NOT dropped, so the
        next edge within the debounce window is suppressed. Momentary switches
        produce OFF->ON->OFF per physical click; without this a single click
        could double-trigger. With ``relay_reports_off`` disabled either edge is
        an actionable press (see :meth:`_ignore_external_toggle_edge`), so both
        are debounced here.
        """
        now = time.monotonic()
        last = self._last_external_toggle_time.get(entity_id, 0)
        if now - last < self._EXTERNAL_TOGGLE_DEBOUNCE:
            return True
        self._last_external_toggle_time[entity_id] = now
        return False

    def _ignore_external_toggle_edge(self, entity_id, new_val, caller) -> bool:
        """Return True if this external edge is not an actionable press.

        On a self-releasing relay only the rising edge (OFF->ON) is a button
        press; the ON->OFF release is ignored. Contact bounce (a repeat edge
        within the debounce window) is dropped too, logging the drop under
        ``caller``. Both toggle modes gate their external handlers on this, so
        the edge + debounce boilerplate lives in one place.

        When ``relay_reports_off`` is disabled the relay never reports its OFF
        (e.g. an Aqara T2 in hardware-pulse mode), so its entity is left stuck
        ``on`` and the next physical press flips it ON->OFF; on that hardware
        every edge is a real motor pulse, so the falling edge IS a press and
        must act too (issue #232). This is echo-safe: that mode never issues a
        ``turn_off`` (see ``_turn_off_relay``), so any ``off`` observed here is
        external, never one of our own echoes. ``unavailable``/``unknown``
        transitions are still never presses (a reappearance is guarded upstream
        in ``_async_switch_state_changed`` before it reaches here).
        """
        actionable = (
            new_val in ("on", "off") if not self._relay_reports_off else new_val == "on"
        )
        if not actionable:
            return True
        if self._debounce_external_toggle(entity_id):
            self._log("%s :: debounced toggle on %s", caller, entity_id)
            return True
        return False

    async def _pulse_relay(self, entity_id, arm_feedback=False, *, stop: bool = False):
        """Pulse a relay ON with a guaranteed rising edge.

        A toggle motor controller acts on the relay's OFF→ON edge, so a plain
        ``turn_on`` is enough when the relay is already OFF (the momentary relay
        released itself — see the class docstring); no deferred ``turn_off`` is
        scheduled. Only when the relay still *reports* ON (a non-self-releasing
        relay, or one left ON across a restart) is it driven OFF first, so the
        ``turn_on`` is a genuine edge rather than a no-op on an already-on relay
        (which the motor would miss while the position tracker keeps advancing,
        desyncing the entity from the physical cover).

        With ``relay_reports_off`` disabled the OFF→ON-edge release is skipped
        entirely: the relay never reports its OFF (so a reported ON is stale,
        not the real state) and a ``turn_off`` would fire a spurious activation
        pulse. A lone ``turn_on`` still pulses the motor on such hardware.

        Mark only the echoes this pulse actually emits, so the integration
        ignores its own state changes without over-counting. Marking more echoes
        than are emitted would leave a stale pending count that swallows the
        user's next genuine press until the safety timeout clears it. A service
        call that doesn't change the entity's state (``turn_off`` on an
        already-off relay, ``turn_on`` on an already-on one) fires no event and
        so produces no echo to mark.

        Each branch logs the relay's reported state and whether its ``turn_on``
        can carry a rising edge, so a user-supplied debug log shows which
        pulses could have moved the motor (issue #153).

        When ``arm_feedback`` is set (a movement send, not a stop), the two
        rising-edge branches arm ``wait_for_relay_feedback`` on this relay's ON
        echo via ``_mark_driving_relay_pending``, which also widens the pending
        window so a slow confirmation stays classifiable as our own for the
        whole feedback wait (issue #231). The no-rising-edge branch marks
        nothing and never arms — there is no echo to gate on.
        """
        # A release still pending from an earlier pulse will not fire: this
        # pulse releases the relay itself, or schedules a release of its own.
        self._cancel_relay_release(entity_id)
        # The release of this pulse is one more echo, arriving a pulse later.
        release_echoes = 1 if self._release_relay_after_pulse else 0
        window = (
            self._held_echo_window(self._pulse_time)
            if release_echoes
            else ECHO_PENDING_WINDOW
        )
        is_on = self._switch_is_on(entity_id)
        if self._relay_reports_off and is_on:
            # Relay reports ON and we trust that report: release it first so the
            # following turn_on is a genuine OFF->ON edge. Two state changes
            # (off, then on) → two echoes.
            self._log(
                "_pulse_relay :: %s reports on, releasing first so the"
                " turn_on is a rising edge",
                entity_id,
            )
            self._mark_driving_relay_pending(
                entity_id,
                expected_transitions=2 + release_echoes,
                arm=arm_feedback,
                base_timeout=window,
            )
            await self._turn_off_relay(entity_id)
        elif not is_on:
            # Relay reports OFF: the turn_on produces a real OFF->ON edge → one
            # echo.
            self._log(
                "_pulse_relay :: %s reports off, turn_on is a rising edge",
                entity_id,
            )
            self._mark_driving_relay_pending(
                entity_id,
                expected_transitions=1 + release_echoes,
                arm=arm_feedback,
                base_timeout=window,
            )
        else:
            # relay_reports_off is disabled and the relay still *reports* ON
            # (it never announced its self-release). The turn_on lands on an
            # already-on entity, so HA emits no state change and no echo —
            # marking one would orphan a pending count that could swallow the
            # user's next genuine press until the safety timeout clears it.
            # Log it: if the relay is also *physically* still on (a rapid
            # re-pulse inside its own pulse window), this turn_on carries no
            # edge and the motor never sees the command (issue #153).
            self._log(
                '_pulse_relay :: %s still reports on ("Relay reports its own'
                ' OFF" disabled): no rising edge if the relay is physically'
                " still on",
                entity_id,
            )
        await self._call_service(
            "homeassistant",
            "turn_on",
            {"entity_id": entity_id},
            stop=stop,
        )
        if release_echoes:
            self._schedule_relay_release(entity_id, stop=stop)

    # --- Release after the pulse (release_relay_after_pulse) -----------------

    async def _release_after_pulse(self, entity_id):
        """Turn a pulsed relay OFF again once the pulse time has passed."""
        try:
            await sleep(self._pulse_time)
            await self._turn_off_relay(entity_id)
        except asyncio.CancelledError:
            pass
        finally:
            # Only clear the registry if we are still the registered task; a
            # re-pulse may already have replaced us with a newer release.
            if self._release_tasks.get(entity_id) is asyncio.current_task():
                self._release_tasks.pop(entity_id, None)

    def _schedule_relay_release(self, entity_id, stop=False) -> None:
        """Schedule the deferred ``turn_off`` for a relay we just pulsed ON."""
        # A removed entity's driving turn_on was refused by _call_service, so
        # the relay is not ON; a stop pulse is exempt and still needs releasing.
        if self._removed and not stop:
            return
        self._release_tasks[entity_id] = self.hass.async_create_task(
            self._release_after_pulse(entity_id)
        )

    def _cancel_relay_release(self, entity_id) -> bool:
        """Cancel a relay's pending release, dropping the echo counted for it.

        Returns True when a live release was cancelled. Its ``turn_off`` will
        never fire, so its pre-counted OFF echo would otherwise orphan a
        pending count and swallow the next genuine press.
        """
        task = self._release_tasks.pop(entity_id, None)
        if task is not None and not task.done():
            task.cancel()
            self._unmark_switch_pending(entity_id, 1)
            return True
        return False

    async def _cancel_background_pulses(self) -> None:
        """On removal, cancel every pending release and turn its relay off.

        A relay caught mid-pulse is ON with its OFF still scheduled; cancelling
        the task alone would leave it latched ON.
        """
        pending = list(self._release_tasks.items())
        self._release_tasks.clear()
        for entity_id, task in pending:
            if not task.done():
                task.cancel()
            await self._turn_off_relay(entity_id)

    async def _turn_off_relay(self, entity_id):
        """The single, gated path for every toggle-mode ``turn_off``.

        Funnelling all OFF commands through here keeps one invariant enforceable
        in one place: when ``relay_reports_off`` is disabled the relay never
        receives a ``turn_off`` at all, because that hardware treats a
        ``turn_off`` as an activation pulse rather than an idempotent "off"
        (issue #105). A new relay path can't reintroduce the bug by forgetting
        the gate as long as it issues its OFF through this method.

        Echo-marking stays with the caller: how many echoes a command emits
        depends on whether a ``turn_on`` follows the OFF, which only the caller
        knows.
        """
        if not self._relay_reports_off:
            return
        await self._call_service(
            "homeassistant",
            "turn_off",
            {"entity_id": entity_id},
        )

    async def _release_relay(self, entity_id):
        """Drive the opposite-direction relay OFF before pulsing a direction.

        Clears a direction relay that may still be latched (or reporting ON
        across a restart) so the two directions are never energised together.

        Delegates the actual OFF to :meth:`_turn_off_relay`, so it is skipped
        entirely when ``relay_reports_off`` is disabled (that hardware
        self-releases physically — the opposite direction is already clear — and
        a ``turn_off`` there is a spurious extra activation). An echo is marked
        only when the relay both reports OFF *and* actually reports ON now, since
        a ``turn_off`` on a relay already reporting OFF produces no state change
        to filter.
        """
        self._cancel_relay_release(entity_id)
        if self._relay_reports_off and self._switch_is_on(entity_id):
            self._mark_switch_pending(entity_id, 1)
        await self._turn_off_relay(entity_id)

    async def async_stop_cover(
        self, *, supersede: bool = True, tilt_axis_reported: bool = False, **kwargs
    ):
        """Stop the cover and publish the result.

        See CoverTimeBased.async_stop_cover for ``supersede`` and
        ``tilt_axis_reported``.
        """
        await self._stop_hardware(
            supersede=supersede, tilt_axis_reported=tilt_axis_reported
        )
        self.async_write_ha_state()
        await self._async_persist_position()

    async def _stop_hardware(
        self, *, supersede: bool = True, tilt_axis_reported: bool = False
    ) -> None:
        """Stop the cover without publishing, only tapping the relay if it was active.

        See CoverTimeBased._stop_hardware for ``supersede`` and
        ``tilt_axis_reported``.
        """
        # The confirmation lets the parked start run, so the ``was_active``
        # read below reflects the motor that is genuinely running.
        await self._await_confirmation_before_stop()
        # Narrower than the base's _movement_in_progress (which also counts a
        # tilt tracker, a pre-step, a tilt restore and a tilt motor) and than
        # _movement_started ("did the move just commanded begin"): a toggle stop
        # is a tap, and a tap on an idle motor starts it, so only what is/was
        # about to be driven here may be tapped.
        was_active = (
            self.is_opening
            or self.is_closing
            or (self._startup_delay_task and not self._startup_delay_task.done())
            or (self._delay_task and not self._delay_task.done())
        )
        tilt_restore_was_active = self._tilt_restore_active
        tilt_pre_step_was_active = self._pending_travel_target is not None
        stop_tilt = was_active and self._should_stop_tilt_motor(
            tilt_restore_was_active
            or tilt_pre_step_was_active
            or self._moving_tilt_motor,  # plain dual-motor tilt move
            tilt_axis_reported=tilt_axis_reported,
        )
        travel_was_moving = self.travel_calc.is_traveling()
        tilt_departing = self._tilt_motor_is_departing()
        self._neutralize_tracked_movement(supersede=supersede)
        if self._tilt_strategy is not None:
            self._tilt_strategy.snap_trackers_to_physical(
                self.travel_calc, self.tilt_calc
            )
        if (
            not self._triggered_externally
            and was_active
            and not (
                self._has_tilt_motor()
                and self._self_stops_at_endpoints()
                and not travel_was_moving
            )
        ):
            # Skip the internal TRAVEL stop only for a dual-motor cover whose
            # travel axis did not move (a plain tilt move): _last_command stays
            # at the travel command while the travel motor is idle, and toggle
            # _send_stop PULSES that relay — on a stopped motor a pulse is itself
            # a movement command (#153). Non-dual-motor toggle covers keep
            # sending _send_stop unchanged, and a dual-motor mid-travel stop
            # (travel_was_moving) still fires. See CoverTimeBased.async_stop_cover.
            # (Toggle modes are always momentary, so _self_stops_at_endpoints is
            # True here; the term mirrors the base gate.)
            await self._send_travel_stop()
        elif (
            tilt_axis_reported
            and travel_was_moving
            and self._self_initiated_movement
            and was_active
        ):
            # The TILT relay reported, not the travel relay. The travel motor
            # is one we drive ourselves and nothing external stopped it —
            # suppressing here strands a latched relay (switch mode) or a
            # running motor. Mirror image of _should_stop_tilt_motor.
            await self._send_travel_stop()
        elif self._triggered_externally:
            # The hardware stopped the motor itself.
            self._note_travel_motor_stop()
        if stop_tilt:
            # See CoverTimeBased.async_stop_cover — endpoint-safe teardown.
            await self._tilt_settle(departing=tilt_departing)
        self._moving_tilt_motor = False
        self._moving_tilt = False
        self._last_command = None
        self._last_tilt_direction = None

    def _on_tilt_motor_move_complete(self) -> None:
        """Clear the stale-direction bookkeeping once a tilt-motor move ends.

        A tilt move completing at a tilt endpoint takes ``_tilt_settle``'s
        self-stop skip (the motor self-stops there, so no relay stop is
        sent) and so never reaches ``async_stop_cover``'s own
        ``_last_tilt_direction = None`` above. Without this hook the stale
        direction survives into a later ``_abandon_active_lifecycle`` call
        and — keyed off that stale direction — ``_send_tilt_stop`` would
        pulse the direction relay even though the tilt motor is idle
        (audit finding B4, a #153-class phantom pulse).
        """
        self._last_tilt_direction = None

    def _forget_unconfirmed_drive(self, wait) -> int | None:
        if wait.entity_id in (self._tilt_open_switch_id, self._tilt_close_switch_id):
            self._last_tilt_direction = None
        return super()._forget_unconfirmed_drive(wait)

    # --- Stale-reappearance guard ---

    def _is_stale_reappearance(self, old_val, new_val) -> bool:
        """A non-self-reporting relay coming back online is not a press.

        When ``relay_reports_off`` is disabled the relay pulses and physically
        releases but never reports its OFF (e.g. an Aqara T2 in hardware-pulse
        mode — see issue #105), so its HA entity stays stuck ``on``. After a
        restart or Zigbee reconnect the entity reappears as
        ``unavailable``/``unknown`` → ``on``: that is the stale retained state
        resurfacing, not a button press. Treating it as one would start a
        phantom movement with no relay fired and desync the tracker. Relays
        that report their OFF (the default) come back ``off``, so there is
        nothing to guard and a genuine ``off`` → ``on`` press is unambiguous.
        """
        return not self._relay_reports_off and self._came_back_online(old_val)

    # --- Raw direction commands (calibration screen) ---

    async def _raw_direction_command(self, command: str) -> None:
        """In toggle mode, opposite-direction = stop, not reverse.

        To change direction: stop first, wait for pulse, then send new direction.
        """
        if command in ("open", "close"):
            opposite = SERVICE_CLOSE_COVER if command == "open" else SERVICE_OPEN_COVER
            if self._last_command == opposite:
                await self._send_travel_stop()
                await self._direction_change_delay()
        elif command in ("tilt_open", "tilt_close"):
            opposite_dir = "close" if command == "tilt_open" else "open"
            if self._last_tilt_direction == opposite_dir:
                await self._send_tilt_stop()
                await self._direction_change_delay()
        await super()._raw_direction_command(command)

    # --- Internal relay commands ---

    async def _send_open(self) -> None:
        # Clear any stale feedback arm (mirrors switch mode; matters for the
        # direct calibration _raw_direction_command path). The driving pulse
        # arms on its ON edge under wait_for_relay_feedback.
        self._feedback_armed_entity = None
        await self._release_relay(self._close_switch_entity_id)
        # Motor controller acts on the ON edge (_pulse_relay marks its echoes)
        await self._pulse_relay(self._open_switch_entity_id, arm_feedback=True)

    async def _send_close(self) -> None:
        self._feedback_armed_entity = None
        await self._release_relay(self._open_switch_entity_id)
        # Motor controller acts on the ON edge (_pulse_relay marks its echoes)
        await self._pulse_relay(self._close_switch_entity_id, arm_feedback=True)

    # --- Tilt motor relay commands ---

    async def _send_tilt_open(self) -> None:
        self._feedback_armed_entity = None
        await self._release_relay(self._tilt_close_switch_id)
        await self._pulse_relay(self._tilt_open_switch_id, arm_feedback=True)
        self._last_tilt_direction = "open"

    async def _send_tilt_close(self) -> None:
        self._feedback_armed_entity = None
        await self._release_relay(self._tilt_open_switch_id)
        await self._pulse_relay(self._tilt_close_switch_id, arm_feedback=True)
        self._last_tilt_direction = "close"
