"""A relay that never confirms: the cover must not be tracked as moving (#231).

With ``wait_for_relay_feedback`` on, a command whose relay never reports
switching on is taken as lost. The position stays where it was, nothing is left
waiting for a report that will not come, and no stop is tapped at a motor that
never started.
"""

import asyncio
import logging
import time
from datetime import UTC, datetime
from unittest.mock import AsyncMock, patch

import pytest
from homeassistant.core import State
from homeassistant.exceptions import HomeAssistantError

from custom_components.cover_time_based import (
    const,
    cover_base,
    cover_echo_filter,
    cover_single_button_mode,
)
from custom_components.cover_time_based.single_button_cycle import Phase
from tests.helpers import relay_calls, stub_switches, waiting_on
from tests.test_relay_feedback import (
    _echo_event,
    _make_dual_motor,
    _make_single_button,
    _make_stubbed,
    _parked,
    _stub,
    _taps,
    _turns,
)

TIMEOUT = 0.03
RELAY_MODES = ("switch", "toggle", "toggle_opposite", "toggle_any", "pulse")
TOGGLE_MODES = ("toggle", "toggle_opposite", "toggle_any")
# The relay a stop taps while the tilt motor closes.
TILT_STOP_TAP = {
    "toggle": "switch.tilt_close",
    "toggle_opposite": "switch.tilt_open",
    "toggle_any": "switch.tilt_close",
}
TRAVEL_TIMES = ("travel_time_open", "travel_time_close")
MODE_OPTIONS = {"pulse": {"stop_switch": "switch.stop", "pulse_time": 0.01}}


@pytest.fixture(autouse=True)
def short_timeout():
    with patch.object(cover_echo_filter, "RELAY_FEEDBACK_TIMEOUT", TIMEOUT):
        yield


@pytest.fixture
def no_settle():
    """Reversals and presses without their one-second rest."""
    with (
        patch.object(cover_base, "DIRECTION_CHANGE_DELAY", 0.0),
        patch.object(cover_single_button_mode, "DIRECTION_CHANGE_DELAY", 0.0),
    ):
        yield


def _make_unwaited(make_cover, **kwargs):
    return _stub(make_cover(**kwargs))


def _make(make_cover, mode, position=50, *, wait=True, **kwargs):
    options = {"travel_time_open": 10, "travel_time_close": 10, **kwargs}
    cover = (_make_stubbed if wait else _make_unwaited)(
        make_cover, control_mode=mode, **{**MODE_OPTIONS.get(mode, {}), **options}
    )
    if position is not None:
        cover.travel_calc.set_position(position)
    return cover


def _button(make_cover, phase, position=50, **kwargs):
    cover = _stub(
        _make_single_button(
            make_cover,
            **{
                "travel_time_open": 10,
                "travel_time_close": 10,
                "pulse_time": 0.001,
                **kwargs,
            },
        )
    )
    cover.travel_calc.set_position(position)
    cover._phase = phase
    return cover


async def _until_given_up(cover):
    """Wait for the parked start to end, then let its clean-up finish."""

    async def _wait():
        while cover._startup_delay_task is not None:
            await asyncio.sleep(0.002)

    await asyncio.wait_for(_wait(), 2)
    await _turns()


async def _lose(cover, command):
    """Send a command whose relay never reports, and wait out the give-up."""
    await command
    await asyncio.sleep(0)
    assert waiting_on(cover) is not None, "the move must be parked"
    await _until_given_up(cover)


async def _confirm(cover, entity_id):
    await cover._async_switch_state_changed(
        _echo_event(entity_id, "off", "on", datetime.now(UTC))
    )
    await _turns()


def _at_rest(cover):
    return not (cover.is_opening or cover.is_closing or cover._movement_in_progress())


class TestLostCommand:
    @pytest.mark.asyncio
    @pytest.mark.parametrize("mode", RELAY_MODES)
    @pytest.mark.parametrize("target", [0, 20, 80, 100])
    async def test_position_is_unchanged(self, make_cover, mode, target):
        cover = _make(make_cover, mode)
        await _lose(cover, cover.set_position(target))

        assert cover.current_cover_position == 50
        assert _at_rest(cover)

    @pytest.mark.asyncio
    async def test_the_warning_names_the_relay(self, make_cover, caplog):
        cover = _make(make_cover, "switch")
        await _lose(cover, cover.async_open_cover())

        warnings = [r for r in caplog.records if r.levelno == logging.WARNING]
        assert len(warnings) == 1
        assert "switch.open" in warnings[0].getMessage()

    @pytest.mark.asyncio
    @pytest.mark.parametrize("mode", RELAY_MODES)
    async def test_no_report_is_still_expected(self, make_cover, mode):
        cover = _make(make_cover, mode)
        await _lose(cover, cover.async_open_cover())

        assert cover._pending_switch == {}

    @pytest.mark.asyncio
    async def test_both_toggle_echoes_are_dropped_when_the_relay_read_on(
        self, make_cover
    ):
        """The relay is released first, so two reports were expected."""
        cover = _make(make_cover, "toggle")
        stub_switches(cover, on=("switch.open",))
        await _lose(cover, cover.async_open_cover())

        assert cover._pending_switch == {}

    @pytest.mark.asyncio
    async def test_switch_mode_turns_the_relay_off(self, make_cover):
        """Only the report may have been lost: a latched relay must not stay
        energized with nothing left to release it."""
        cover = _make(make_cover, "switch")
        await cover.async_open_cover()
        sent = len(cover.hass.services.async_call.call_args_list)
        await _until_given_up(cover)

        assert ("turn_off", "switch.open") in relay_calls(cover, sent)
        assert not [c for c in relay_calls(cover, sent) if c[0] == "turn_on"]

    @pytest.mark.asyncio
    @pytest.mark.parametrize("mode", [*TOGGLE_MODES, "pulse"])
    async def test_other_modes_send_nothing(self, make_cover, mode):
        """A stop could start the idle motor, or send it to its favourite."""
        cover = _make(make_cover, mode)
        await cover.async_open_cover()
        sent = len(cover.hass.services.async_call.call_args_list)
        await _until_given_up(cover)

        assert not [c for c in relay_calls(cover, sent) if c[0] == "turn_on"]

    @pytest.mark.asyncio
    @pytest.mark.parametrize("mode", RELAY_MODES)
    async def test_the_next_command_works(self, make_cover, mode, no_settle):
        cover = _make(make_cover, mode)
        await _lose(cover, cover.async_open_cover())
        cover.hass.services.async_call.reset_mock()

        with patch.object(cover_echo_filter, "RELAY_FEEDBACK_TIMEOUT", 5):
            await cover.async_open_cover()
            await asyncio.sleep(0)
            assert len(_taps(cover, "switch.open")) == 1
            await _confirm(cover, "switch.open")
        assert cover.is_opening

    @pytest.mark.asyncio
    @pytest.mark.parametrize("mode", RELAY_MODES)
    async def test_dual_motor_tilt(self, make_cover, mode):
        options = {"tilt_stop_switch": "switch.tilt_stop"} if mode == "pulse" else {}
        cover = _stub(
            _make_dual_motor(
                make_cover, control_mode=mode, **MODE_OPTIONS.get(mode, {}), **options
            )
        )
        cover.travel_calc.set_position(0)
        cover.tilt_calc.set_position(50)
        await cover.set_tilt_position(20)
        sent = len(cover.hass.services.async_call.call_args_list)
        await _until_given_up(cover)

        assert cover.current_cover_tilt_position == 50
        assert cover.current_cover_position == 0
        assert _at_rest(cover)
        assert cover._pending_switch == {}
        if mode == "switch":
            assert ("turn_off", "switch.tilt_close") in relay_calls(cover, sent)

    @pytest.mark.asyncio
    @pytest.mark.parametrize("mode", TOGGLE_MODES)
    async def test_a_stop_after_a_lost_tilt_taps_nothing(self, make_cover, mode):
        cover = _stub(_make_dual_motor(make_cover, control_mode=mode))
        cover.travel_calc.set_position(0)
        cover.tilt_calc.set_position(50)
        await _lose(cover, cover.set_tilt_position(20))
        cover.hass.services.async_call.reset_mock()

        await cover.async_stop_cover()
        await cover.async_open_cover()
        tapped = [e for s, e in relay_calls(cover) if s == "turn_on"]
        assert "switch.tilt_close" not in tapped

    @pytest.mark.asyncio
    @pytest.mark.parametrize("mode", RELAY_MODES)
    async def test_inline_tilt(self, make_cover, mode):
        cover = _make(
            make_cover,
            mode,
            tilt_mode="inline",
            tilt_time_open=2,
            tilt_time_close=2,
        )
        cover.tilt_calc.set_position(50)
        await _lose(cover, cover.set_tilt_position(0))

        assert cover.current_cover_position == 50
        assert cover.current_cover_tilt_position == 50
        assert _at_rest(cover)

    @pytest.mark.asyncio
    async def test_the_chained_slat_close_does_not_run(self, make_cover):
        cover = _make(
            make_cover,
            "switch",
            tilt_mode="sequential_close",
            tilt_time_open=2,
            tilt_time_close=2,
        )
        cover.tilt_calc.set_position(100)
        await _lose(cover, cover.async_close_cover())

        assert cover._tilt_restore_target is None
        assert cover.current_cover_position == 50
        assert cover.current_cover_tilt_position == 100

    @pytest.mark.asyncio
    async def test_a_confirmation_with_no_timestamp_still_starts(self, make_cover):
        cover = _make(make_cover, "switch")
        await cover.async_open_cover()
        await asyncio.sleep(0)
        await cover._async_switch_state_changed(
            _echo_event("switch.open", "off", "on", None)
        )
        await _turns()
        assert cover.is_opening

    @pytest.mark.asyncio
    async def test_the_outcome_is_shown_and_saved_though_the_release_fails(
        self, make_cover
    ):
        cover = _make(make_cover, "switch")
        await cover.async_open_cover()
        task = cover._startup_delay_task
        cover.async_write_ha_state.reset_mock()
        cover.hass.services.async_call.side_effect = HomeAssistantError("offline")
        with patch.object(
            cover, "_async_persist_position", new_callable=AsyncMock
        ) as persist:
            await asyncio.wait([task])

        assert isinstance(task.exception(), HomeAssistantError)
        cover.async_write_ha_state.assert_called()
        persist.assert_awaited_once()


class TestLateConfirmation:
    def test_the_wait_lasts_as_long_as_the_report_is_expected(self):
        assert const.RELAY_FEEDBACK_TIMEOUT == 12.0

    @pytest.mark.asyncio
    @pytest.mark.parametrize("mode", RELAY_MODES)
    async def test_a_report_after_eleven_seconds_starts_tracking(
        self, make_cover, mode
    ):
        """Waited out in scaled time: 11/12 of the window."""
        cover = _make(make_cover, mode, travel_time_open=1000)
        with patch.object(cover_echo_filter, "RELAY_FEEDBACK_TIMEOUT", 2.4):
            await cover.async_open_cover()
            await asyncio.sleep(2.2)
            assert _parked(cover, "switch.open")
            reported = time.monotonic()
            await _confirm(cover, "switch.open")

        assert cover.is_opening
        assert cover.current_cover_position == 50
        assert cover.travel_calc._last_known_position_timestamp == pytest.approx(
            reported, abs=0.5
        )

    @pytest.mark.asyncio
    async def test_an_on_not_matched_to_the_drive_still_counts_at_the_timeout(
        self, make_cover
    ):
        """An earlier tap's echo was lost, so the drive's own ON left one
        transition outstanding. The relay did switch: the motor is running."""
        cover = _make(make_cover, "toggle")
        cover._mark_switch_pending("switch.open", 1)
        await cover.async_open_cover()
        await asyncio.sleep(0)
        await cover._async_switch_state_changed(
            _echo_event("switch.open", "off", "on", datetime.now(UTC))
        )
        assert _parked(cover, "switch.open")
        await _until_given_up(cover)

        assert cover.is_opening


class TestStopDuringTheWait:
    @pytest.mark.asyncio
    @pytest.mark.parametrize("mode", RELAY_MODES)
    async def test_stop(self, make_cover, mode):
        cover = _make(make_cover, mode)
        await cover.async_open_cover()
        await asyncio.sleep(0)
        cover.hass.services.async_call.reset_mock()
        await asyncio.wait_for(cover.async_stop_cover(), 1)

        assert _taps(cover, "switch.open") == []
        assert _taps(cover, "switch.close") == []
        assert cover.current_cover_position == 50
        assert _at_rest(cover)

    @pytest.mark.asyncio
    @pytest.mark.parametrize("mode", TOGGLE_MODES)
    async def test_tilt_stop(self, make_cover, mode):
        cover = _stub(_make_dual_motor(make_cover, control_mode=mode))
        cover.travel_calc.set_position(0)
        cover.tilt_calc.set_position(50)
        await cover.set_tilt_position(20)
        await asyncio.sleep(0)
        cover.hass.services.async_call.reset_mock()
        await asyncio.wait_for(cover.async_stop_cover(), 1)

        assert [c for c in relay_calls(cover) if c[0] == "turn_on"] == []
        assert cover.current_cover_tilt_position == 50

    @pytest.mark.asyncio
    @pytest.mark.parametrize("mode", TOGGLE_MODES)
    @pytest.mark.parametrize("command", ["button", "position", "zero"])
    async def test_reversal_drives_the_new_way_without_a_stop_tap(
        self, make_cover, mode, command, no_settle
    ):
        cover = _make(make_cover, mode)
        await cover.async_open_cover()
        await asyncio.sleep(0)
        cover.hass.services.async_call.reset_mock()
        with patch.object(cover, "_direction_change_delay", new_callable=AsyncMock):
            if command == "button":
                reversal = cover.async_close_cover()
            else:
                reversal = cover.async_set_cover_position(
                    position=0 if command == "zero" else 20
                )
            await asyncio.wait_for(reversal, 1)

        # One tap, the new drive: no stop tap ahead of it.
        assert [c for c in relay_calls(cover) if c[0] == "turn_on"] == [
            ("turn_on", "switch.close")
        ]
        assert cover.current_cover_position == 50

    @pytest.mark.asyncio
    @pytest.mark.parametrize("mode", TOGGLE_MODES)
    async def test_opposite_command_that_only_stops_sends_no_tap(
        self, make_cover, mode
    ):
        cover = _make(make_cover, mode, reverse_on_opposite_command=False)
        await cover.async_open_cover()
        await asyncio.sleep(0)
        cover.hass.services.async_call.reset_mock()
        await asyncio.wait_for(cover.async_close_cover(), 1)

        assert [c for c in relay_calls(cover) if c[0] == "turn_on"] == []
        assert cover.current_cover_position == 50

    @pytest.mark.asyncio
    @pytest.mark.parametrize("mode", TOGGLE_MODES)
    @pytest.mark.parametrize("command", ["button", "position"])
    async def test_tilt_reversal_does_not_tap_the_idle_tilt_motor(
        self, make_cover, mode, command, no_settle
    ):
        cover = _stub(_make_dual_motor(make_cover, control_mode=mode))
        cover.travel_calc.set_position(0)
        cover.tilt_calc.set_position(50)
        await cover.async_close_cover_tilt()
        await asyncio.sleep(0)
        cover.hass.services.async_call.reset_mock()
        if command == "button":
            reversal = cover.async_open_cover_tilt()
        else:
            reversal = cover.set_tilt_position(80)
        await asyncio.wait_for(reversal, 1)

        tapped = [c for c in relay_calls(cover) if c[0] == "turn_on"]
        # The button only stops a parked start; a position goes on to drive.
        driven = [] if command == "button" else [("turn_on", "switch.tilt_open")]
        assert tapped == driven

    @pytest.mark.asyncio
    @pytest.mark.parametrize("mode", TOGGLE_MODES)
    @pytest.mark.parametrize("command", ["close", "open", "same_position"])
    async def test_a_travel_command_does_not_tap_the_idle_tilt_motor(
        self, make_cover, mode, command
    ):
        cover = _stub(_make_dual_motor(make_cover, control_mode=mode))
        cover.travel_calc.set_position(50)
        cover.tilt_calc.set_position(100)
        await cover.async_close_cover_tilt()
        await asyncio.sleep(0)
        assert _parked(cover, "switch.tilt_close")
        cover.hass.services.async_call.reset_mock()
        if command == "close":
            move = cover.async_close_cover()
        elif command == "open":
            move = cover.async_open_cover()
        else:
            move = cover.set_position(50)
        await asyncio.wait_for(move, 1)

        assert [c for c in relay_calls(cover) if c[0] == "turn_on"] == []
        assert cover.current_cover_tilt_position == 100


class TestConfirmedTiltMotorIsStopped:
    """The relay does confirm, and the held stop must reach the tilt motor, and
    only that motor, though the slats have not visibly left their limit."""

    @pytest.mark.asyncio
    @pytest.mark.parametrize("mode", TOGGLE_MODES)
    @pytest.mark.parametrize("command", ["stop", "open", "close", "same_position"])
    async def test_only_the_tilt_motor_is_tapped(self, make_cover, mode, command):
        cover = _stub(_make_dual_motor(make_cover, control_mode=mode))
        cover.travel_calc.set_position(50)
        cover.tilt_calc.set_position(100)
        await cover.async_close_cover_tilt()
        await asyncio.sleep(0)
        cover.hass.services.async_call.reset_mock()
        sent = {
            "stop": cover.async_stop_cover,
            "open": cover.async_open_cover,
            "close": cover.async_close_cover,
            "same_position": lambda: cover.set_position(50),
        }[command]
        held = asyncio.ensure_future(sent())
        await asyncio.sleep(0)
        assert relay_calls(cover) == []
        await _confirm(cover, "switch.tilt_close")
        await asyncio.wait_for(held, 1)

        tapped = [c for c in relay_calls(cover) if c[0] == "turn_on"]
        assert tapped == [("turn_on", TILT_STOP_TAP[mode])]
        assert not cover.tilt_calc.is_traveling()

    @pytest.mark.asyncio
    @pytest.mark.parametrize("mode", RELAY_MODES)
    async def test_a_stop_during_the_tilt_startup_delay_reaches_the_motor(
        self, make_cover, mode
    ):
        cover = _stub(
            _make_dual_motor(
                make_cover,
                control_mode=mode,
                tilt_startup_delay=5,
                **(
                    {**MODE_OPTIONS[mode], "tilt_stop_switch": "switch.tilt_stop"}
                    if mode == "pulse"
                    else {}
                ),
            )
        )
        cover._wait_for_relay_feedback = False
        cover.travel_calc.set_position(50)
        cover.tilt_calc.set_position(100)
        await cover.async_close_cover_tilt()
        await asyncio.sleep(0)
        cover.hass.services.async_call.reset_mock()
        await cover.async_stop_cover()

        stop = {
            "switch": ("turn_off", "switch.tilt_close"),
            "toggle": ("turn_on", "switch.tilt_close"),
            "toggle_opposite": ("turn_on", "switch.tilt_open"),
            "toggle_any": ("turn_on", "switch.tilt_close"),
            "pulse": ("turn_on", "switch.tilt_stop"),
        }[mode]
        assert stop in relay_calls(cover)

    @pytest.mark.asyncio
    @pytest.mark.parametrize("mode", TOGGLE_MODES)
    @pytest.mark.parametrize("axis", ["travel", "tilt"])
    async def test_a_reversal_during_the_tilt_startup_delay_spares_travel(
        self, make_cover, mode, axis, no_settle
    ):
        cover = _stub(
            _make_dual_motor(make_cover, control_mode=mode, tilt_startup_delay=5)
        )
        cover._wait_for_relay_feedback = False
        cover.travel_calc.set_position(50)
        cover.tilt_calc.set_position(100)
        await cover.set_tilt_position(30)
        await asyncio.sleep(0)
        cover.hass.services.async_call.reset_mock()
        if axis == "travel":
            await cover.set_position(80)
        else:
            cover.tilt_calc.set_position(50)
            await cover.set_tilt_position(80)

        calls = relay_calls(cover)
        tapped = [c[1] for c in calls if c[0] == "turn_on"]
        assert tapped[0] == TILT_STOP_TAP[mode]
        assert "switch.close" not in tapped

    @pytest.mark.asyncio
    async def test_a_travel_command_over_a_waiting_tilt_keeps_unknown_positions(
        self, make_cover
    ):
        """Neither axis ends up at the start its dropped move had assumed."""
        cover = _stub(_make_dual_motor(make_cover, control_mode="switch"))
        await cover.async_close_cover_tilt()
        await asyncio.sleep(0)
        assert _parked(cover, "switch.tilt_close")
        await cover.set_position(20)

        assert cover.current_cover_tilt_position is None
        assert cover.current_cover_position is None

    @pytest.mark.asyncio
    @pytest.mark.parametrize("mode", TOGGLE_MODES)
    async def test_a_stop_as_the_slat_close_after_travel_starts(self, make_cover, mode):
        cover = _stub(
            make_cover(
                control_mode=mode,
                tilt_mode="dual_motor",
                tilt_open_switch="switch.tilt_open",
                tilt_close_switch="switch.tilt_close",
                tilt_time_open=300,
                tilt_time_close=300,
                travel_time_close=0.05,
            )
        )
        cover.travel_calc.set_position(50)
        cover.tilt_calc.set_position(100)
        await cover.async_close_cover()
        await asyncio.sleep(0.1)
        await cover.auto_stop_if_necessary()
        assert cover._tilt_restore_active
        assert cover.tilt_calc.current_position() == 100
        cover.hass.services.async_call.reset_mock()
        await cover.async_stop_cover()

        assert [c for c in relay_calls(cover) if c[0] == "turn_on"] == [
            ("turn_on", TILT_STOP_TAP[mode])
        ]


class TestReportsOutOfTheOrdinary:
    @pytest.mark.asyncio
    @pytest.mark.parametrize("mode", RELAY_MODES)
    async def test_a_relay_that_drops_offline_and_returns_on_is_tracked(
        self, make_cover, mode
    ):
        cover = _make(make_cover, mode)
        await cover.async_open_cover()
        await asyncio.sleep(0)
        for old, new in (("off", "unavailable"), ("unavailable", "on")):
            await cover._async_switch_state_changed(
                _echo_event("switch.open", old, new, datetime.now(UTC))
            )
        await _until_given_up(cover)

        assert cover.is_opening


class TestAssumedPositions:
    """Some moves put the tracker at the opposite end before commanding."""

    @pytest.mark.asyncio
    @pytest.mark.parametrize("mode", RELAY_MODES)
    @pytest.mark.parametrize("target", [0, 20, 60, 100])
    async def test_a_retry_during_the_wait_keeps_the_real_position(
        self, make_cover, mode, target
    ):
        cover = _make(make_cover, mode, 40, recalibrate_before_position=True)
        await cover.set_position(target)
        await asyncio.sleep(0)
        await cover.set_position(target)
        await _until_given_up(cover)

        assert cover.current_cover_position == 40

    @pytest.mark.asyncio
    @pytest.mark.parametrize("mode", RELAY_MODES)
    async def test_another_target_during_the_wait_drives_the_right_way(
        self, make_cover, mode, no_settle
    ):
        """Closing from 40 is timed from 100; 60 is then still an opening."""
        cover = _make(make_cover, mode, 40, recalibrate_before_position=True)
        await cover.set_position(0)
        await asyncio.sleep(0)
        cover.hass.services.async_call.reset_mock()
        await cover.set_position(60)

        assert _taps(cover, "switch.close") == []
        assert len(_taps(cover, "switch.open")) == 1
        await _until_given_up(cover)
        assert cover.current_cover_position == 40

    @pytest.mark.asyncio
    async def test_a_position_held_behind_a_lost_tilt_assumes_its_start_again(
        self, make_cover, no_settle
    ):
        """Travel is unknown: the give-up puts it back to unknown while the
        new move, which had assumed it, waits."""
        cover = _make(
            make_cover,
            "toggle",
            None,
            tilt_mode="inline",
            tilt_time_open=2,
            tilt_time_close=2,
        )
        cover.tilt_calc.set_position(50)
        await cover.set_tilt_position(0)
        await asyncio.sleep(0)
        await asyncio.wait_for(cover.set_position(80), 1)
        await asyncio.sleep(0)
        assert _parked(cover, "switch.open")
        await _until_given_up(cover)

        assert cover.current_cover_position is None

    @pytest.mark.asyncio
    async def test_a_tilt_held_behind_a_lost_start_assumes_its_start_again(
        self, make_cover, no_settle
    ):
        cover = _make(
            make_cover,
            "toggle",
            tilt_mode="inline",
            tilt_time_open=2,
            tilt_time_close=2,
        )
        assert cover.current_cover_tilt_position is None
        await cover.async_open_cover()
        await asyncio.sleep(0)
        await asyncio.wait_for(cover.set_tilt_position(20), 1)
        await asyncio.sleep(0)
        assert _parked(cover, "switch.close")
        await _until_given_up(cover)

        assert cover.current_cover_tilt_position is None

    @pytest.mark.asyncio
    async def test_a_reload_during_the_wait_keeps_the_real_position(self, make_cover):
        cover = _make(make_cover, "switch", 0, force_endpoint_redrive=True)
        await cover.async_close_cover()
        await asyncio.sleep(0)
        await cover.async_will_remove_from_hass()

        assert cover.current_cover_position == 0

    @pytest.mark.asyncio
    async def test_a_stop_during_the_startup_delay_keeps_the_real_position(
        self, make_cover
    ):
        """The same false start shows without relay confirmation too."""
        cover = _make(
            make_cover,
            "switch",
            0,
            force_endpoint_redrive=True,
            travel_startup_delay=5,
            wait=False,
        )
        await cover.async_close_cover()
        await asyncio.sleep(0)
        await cover.async_stop_cover()

        assert cover.current_cover_position == 0

    @pytest.mark.asyncio
    @pytest.mark.parametrize("stop", [False, True])
    @pytest.mark.parametrize("mode", RELAY_MODES)
    @pytest.mark.parametrize("position", [0, 100])
    async def test_forced_endpoint_redrive(
        self, make_cover, mode, position, stop, no_settle
    ):
        cover = _make(make_cover, mode, position, force_endpoint_redrive=True)
        move = cover.async_open_cover if position else cover.async_close_cover
        await move()
        await asyncio.sleep(0)
        assert waiting_on(cover) is not None
        if stop:
            await asyncio.wait_for(cover.async_stop_cover(), 1)
        await _until_given_up(cover)

        assert cover.current_cover_position == position
        assert _at_rest(cover)

    @pytest.mark.asyncio
    async def test_fully_open_first(self, make_cover):
        """The second leg must not run after a first leg that never moved."""
        cover = _make(make_cover, "switch", 40, recalibrate_before_position=True)
        await _lose(cover, cover.set_position(20))

        assert cover.current_cover_position == 40
        assert cover._pending_recalibrated_target is None

    @pytest.mark.asyncio
    @pytest.mark.parametrize("stop", [False, True])
    @pytest.mark.parametrize("command", ["open", "position"])
    async def test_an_unknown_position_stays_unknown(self, make_cover, command, stop):
        cover = _make(make_cover, "switch", None)
        assert cover.current_cover_position is None
        if command == "open":
            await cover.async_open_cover()
        else:
            await cover.set_position(20)
        await asyncio.sleep(0)
        if stop:
            await cover.async_stop_cover()
        await _until_given_up(cover)

        assert cover.current_cover_position is None
        assert _at_rest(cover)

    @pytest.mark.asyncio
    @pytest.mark.parametrize("command", ["open", "position"])
    async def test_an_unknown_tilt_stays_unknown(self, make_cover, command):
        cover = _stub(_make_dual_motor(make_cover))
        cover.travel_calc.set_position(0)
        assert cover.current_cover_tilt_position is None
        if command == "open":
            await _lose(cover, cover.async_open_cover_tilt())
        else:
            await _lose(cover, cover.set_tilt_position(20))

        assert cover.current_cover_tilt_position is None

    @pytest.mark.asyncio
    async def test_a_lost_inline_tilt_from_unknown_does_not_shift_travel(
        self, make_cover
    ):
        cover = _make(
            make_cover,
            "switch",
            tilt_mode="inline",
            tilt_time_open=2,
            tilt_time_close=2,
        )
        assert cover.current_cover_tilt_position is None
        await _lose(cover, cover.async_open_cover_tilt())

        assert cover.current_cover_position == 50

    @pytest.mark.asyncio
    @pytest.mark.parametrize("mode", ["inline", "sequential"])
    @pytest.mark.parametrize("wait", [True, False])
    async def test_a_start_cancelled_by_the_other_axis_is_put_back(
        self, make_cover, no_settle, mode, wait
    ):
        cover = _make(
            make_cover,
            "switch",
            None,
            wait=wait,
            tilt_mode=mode,
            tilt_time_open=200,
            tilt_time_close=200,
            travel_startup_delay=5,
            travel_time_open=1000,
            travel_time_close=1000,
        )
        cover.tilt_calc.set_position(80)
        await cover.async_open_cover()
        await asyncio.sleep(0)
        assert cover.current_cover_position == 0
        await cover.set_tilt_position(20)

        assert cover.current_cover_position is None
        assert cover.current_cover_tilt_position == 80

    @pytest.mark.asyncio
    @pytest.mark.parametrize("wait", [True, False])
    @pytest.mark.parametrize("mode", ["switch", "toggle"])
    async def test_a_stop_before_the_tilt_motor_has_made_way(
        self, make_cover, mode, wait
    ):
        """The slats move out of the way first: the cover has yet to start."""
        cover = _stub(
            _make_dual_motor(
                make_cover,
                control_mode=mode,
                safe_tilt_position=100,
                tilt_time_open=100,
            )
        )
        cover._wait_for_relay_feedback = wait
        cover.tilt_calc.set_position(50)
        assert cover.current_cover_position is None
        await cover.async_open_cover()
        assert cover._pending_travel_target == 100
        await cover.async_stop_cover()

        assert cover.current_cover_position is None
        assert cover.current_cover_tilt_position == 50

    @pytest.mark.asyncio
    @pytest.mark.parametrize("mode", ["switch", "toggle", "pulse"])
    async def test_a_reload_before_the_tilt_motor_has_made_way(self, make_cover, mode):
        options = {"tilt_stop_switch": "switch.tilt_stop"} if mode == "pulse" else {}
        cover = _stub(
            _make_dual_motor(
                make_cover,
                control_mode=mode,
                safe_tilt_position=100,
                tilt_time_open=1,
                **MODE_OPTIONS.get(mode, {}),
                **options,
            )
        )
        cover.tilt_calc.set_position(50)
        await cover.async_open_cover()
        assert cover._pending_travel_target == 100
        await cover.async_will_remove_from_hass()

        assert cover.travel_calc.current_position() is None

    @pytest.mark.asyncio
    @pytest.mark.parametrize("ended_by", ["stop", "reload"])
    @pytest.mark.parametrize("mode", ["switch", "toggle"])
    async def test_slats_waiting_for_the_cover_to_travel_stay_unknown(
        self, make_cover, mode, ended_by
    ):
        cover = _stub(
            _make_dual_motor(
                make_cover,
                control_mode=mode,
                max_tilt_allowed_position=0,
                travel_time_open=10,
                travel_time_close=10,
            )
        )
        cover._wait_for_relay_feedback = False
        cover.travel_calc.set_position(50)
        assert cover.current_cover_tilt_position is None
        await cover.set_tilt_position(20)
        assert cover._pending_tilt_target == 20
        assert cover.is_closing
        if ended_by == "stop":
            await cover.async_stop_cover()
            assert cover.current_cover_position == pytest.approx(50, abs=1)
        else:
            await cover.async_will_remove_from_hass()

        assert cover.tilt_calc.current_position() is None

    def _cover_waiting_for_the_slats(self, make_cover, wait):
        cover = _stub(_make_dual_motor(make_cover, safe_tilt_position=100))
        cover._wait_for_relay_feedback = wait
        cover.tilt_calc.set_position(50)
        return cover

    def _slats_waiting_for_the_cover(self, make_cover, wait):
        cover = _stub(_make_dual_motor(make_cover, max_tilt_allowed_position=0))
        cover._wait_for_relay_feedback = wait
        cover.travel_calc.set_position(50)
        return cover

    @pytest.mark.asyncio
    @pytest.mark.parametrize("wait", [True, False])
    @pytest.mark.parametrize("command", ["same", "position", "open", "close"])
    async def test_a_tilt_that_takes_over_leaves_the_position_unknown(
        self, make_cover, no_settle, command, wait
    ):
        cover = self._cover_waiting_for_the_slats(make_cover, wait)
        await cover.async_open_cover()
        assert cover._pending_travel_target == 100
        if command == "same":
            await cover.set_tilt_position(cover.tilt_calc.current_position())
        elif command == "position":
            await cover.set_tilt_position(20)
        elif command == "open":
            await cover.async_open_cover_tilt()
        else:
            await cover.async_close_cover_tilt()

        assert cover._pending_travel_target is None
        assert cover.current_cover_position is None

    @pytest.mark.asyncio
    @pytest.mark.parametrize("wait", [True, False])
    async def test_a_position_replacing_one_not_started_is_still_driven(
        self, make_cover, no_settle, wait
    ):
        """The start assumed for the Open reads 0, but the cover may be anywhere."""
        cover = self._cover_waiting_for_the_slats(make_cover, wait)
        await cover.async_open_cover()
        await cover.set_position(0)

        assert cover._pending_travel_target == 0

    @pytest.mark.asyncio
    @pytest.mark.parametrize("wait", [True, False])
    @pytest.mark.parametrize("command", ["same", "position", "open", "close"])
    async def test_a_travel_that_takes_over_leaves_the_tilt_unknown(
        self, make_cover, no_settle, command, wait
    ):
        cover = self._slats_waiting_for_the_cover(make_cover, wait)
        await cover.set_tilt_position(20)
        assert cover._pending_tilt_target == 20
        if command == "same":
            await cover.set_position(cover.travel_calc.current_position())
        elif command == "position":
            await cover.set_position(80)
        elif command == "open":
            await cover.async_open_cover()
        else:
            await cover.async_close_cover()

        assert cover._pending_tilt_target is None
        assert cover.tilt_calc.current_position() is None

    @pytest.mark.asyncio
    @pytest.mark.parametrize("wait", [True, False])
    @pytest.mark.parametrize("command", ["position", "open"])
    async def test_a_tilt_replacing_one_not_started_is_still_driven(
        self, make_cover, no_settle, command, wait
    ):
        cover = self._slats_waiting_for_the_cover(make_cover, wait)
        await cover.set_tilt_position(20)
        assert cover.tilt_calc.current_position() == 100
        if command == "position":
            await cover.set_tilt_position(100)
        else:
            await cover.async_open_cover_tilt()

        assert cover._pending_tilt_target == 100 or cover.tilt_calc.is_opening()

    @pytest.mark.asyncio
    @pytest.mark.parametrize("limit", [0, 100])
    async def test_a_repeated_redrive_is_still_driven(
        self, make_cover, no_settle, limit
    ):
        """Back at the limit it was sent to, it would look already done."""
        cover = self._cover_waiting_for_the_slats(make_cover, False)
        cover._force_endpoint_redrive = True
        cover.travel_calc.set_position(limit)
        await cover.set_position(limit)
        assert cover._pending_travel_target == limit
        await cover.set_position(limit)

        assert cover._pending_travel_target == limit
        assert cover.current_cover_position == 100 - limit

    @pytest.mark.asyncio
    @pytest.mark.parametrize("axis", ["travel", "tilt"])
    async def test_a_redrive_that_takes_over_keeps_the_start_it_assumed(
        self, make_cover, no_settle, axis
    ):
        cover = self._slats_waiting_for_the_cover(make_cover, False)
        cover.tilt_calc.set_position(50)
        await cover.set_tilt_position(20)
        assert cover._pending_tilt_target == 20
        cover._recalibrate_before_position = True
        if axis == "travel":
            await cover.set_position(0)
            calc = cover.travel_calc
        else:
            await cover.set_tilt_position(0)
            calc = cover.tilt_calc

        assert calc.current_position() >= 99

    @pytest.mark.asyncio
    async def test_a_position_that_cancels_a_tilt_start_assumes_its_own_again(
        self, make_cover, no_settle
    ):
        cover = _make(
            make_cover,
            "switch",
            None,
            tilt_mode="inline",
            tilt_time_open=2,
            tilt_time_close=2,
        )
        await cover.async_close_cover_tilt()
        await asyncio.sleep(0)
        await cover.set_position(80)
        await _confirm(cover, "switch.open")

        assert cover.travel_calc._travel_to_position == 80
        assert cover.is_opening

    @pytest.mark.asyncio
    async def test_a_confirmed_redrive_is_not_undone_by_a_later_stop(self, make_cover):
        cover = _make(make_cover, "switch", 0, force_endpoint_redrive=True)
        await cover.async_close_cover()
        await asyncio.sleep(0)
        await _confirm(cover, "switch.close")
        assert cover.is_closing
        await cover.async_stop_cover()

        assert cover.current_cover_position >= 98


class TestForcedRedriveOverAWaitingStart:
    """The re-drive is timed from the opposite end, and the start it finds
    waiting must not be judged, or run, from there."""

    @pytest.mark.asyncio
    @pytest.mark.parametrize("mode", RELAY_MODES)
    @pytest.mark.parametrize("position", [0, 100])
    async def test_a_tilt_start_it_ends_leaves_the_position(
        self, make_cover, mode, position, no_settle
    ):
        options = {"tilt_stop_switch": "switch.tilt_stop"} if mode == "pulse" else {}
        cover = _stub(
            _make_dual_motor(
                make_cover,
                control_mode=mode,
                force_endpoint_redrive=True,
                **MODE_OPTIONS.get(mode, {}),
                **options,
            )
        )
        cover.travel_calc.set_position(position)
        cover.tilt_calc.set_position(50)
        if position:
            await cover.async_open_cover_tilt()
        else:
            await cover.async_close_cover_tilt()
        assert "tilt" in waiting_on(cover)
        again = cover.async_open_cover if position else cover.async_close_cover
        await asyncio.wait_for(again(), 1)
        await _until_given_up(cover)

        assert cover.current_cover_position == position

    @pytest.mark.asyncio
    @pytest.mark.parametrize("mode", TOGGLE_MODES)
    @pytest.mark.parametrize("target", [40, 60, 100])
    async def test_a_start_confirmed_while_it_is_held_runs_from_the_real_position(
        self, make_cover, mode, target, no_settle
    ):
        cover = _make(make_cover, mode, 50, recalibrate_before_position=True)
        await cover.async_close_cover()
        with patch.object(cover_echo_filter, "RELAY_FEEDBACK_TIMEOUT", 0.1):
            held = asyncio.ensure_future(cover.set_position(target))
            await _turns()
            await _confirm(cover, "switch.close")
            await asyncio.wait_for(held, 1)
            await _until_given_up(cover)

        assert cover.current_cover_position == pytest.approx(50, abs=3)

    @pytest.mark.asyncio
    @pytest.mark.parametrize("mode", TOGGLE_MODES)
    async def test_a_newer_target_while_it_is_held_wins(
        self, make_cover, mode, no_settle
    ):
        cover = _make(make_cover, mode, 50, recalibrate_before_position=True)
        await cover.async_close_cover()
        cover.hass.services.async_call.reset_mock()
        held = asyncio.ensure_future(cover.set_position(60))
        await asyncio.sleep(0)
        newer = asyncio.ensure_future(cover.set_position(100))
        assert await asyncio.wait_for(asyncio.gather(held, newer), 1) == [False, True]

        assert len(_taps(cover, "switch.open")) == 1
        assert cover._pending_recalibrated_target is None


class TestSingleButton:
    @pytest.mark.asyncio
    async def test_a_lost_press_leaves_position_and_phase(self, make_cover):
        cover = _button(make_cover, Phase.AT_CLOSED, 0)
        await _lose(cover, cover.async_open_cover())

        assert cover.current_cover_position == 0
        assert cover._phase is Phase.AT_CLOSED
        assert _at_rest(cover)

    @pytest.mark.asyncio
    async def test_the_next_open_presses_again(self, make_cover, no_settle):
        cover = _button(make_cover, Phase.AT_CLOSED, 0)
        await _lose(cover, cover.async_open_cover())
        cover.hass.services.async_call.reset_mock()
        await cover.async_open_cover()
        await _turns()

        assert len(_taps(cover, "switch.button")) == 1

    @pytest.mark.asyncio
    async def test_a_stop_held_until_the_give_up_does_not_press(self, make_cover):
        cover = _button(make_cover, Phase.AT_CLOSED, 0)
        await cover.async_open_cover()
        await _turns()
        cover.hass.services.async_call.reset_mock()
        await asyncio.wait_for(cover.async_stop_cover(), 1)

        assert _taps(cover, "switch.button") == []
        assert cover._phase is Phase.AT_CLOSED

    @pytest.mark.asyncio
    async def test_only_the_reported_presses_advance_the_phase(
        self, make_cover, no_settle
    ):
        """Closing after a stop on the way down takes three presses: up, stop,
        down. The first two are reported, the last is lost."""
        cover = _button(make_cover, Phase.STOPPED_AFTER_DOWN)
        with patch.object(cover_echo_filter, "RELAY_FEEDBACK_TIMEOUT", 0.2):
            await cover.async_close_cover()
            await asyncio.sleep(0.05)
            assert len(_taps(cover, "switch.button")) == 3
            for _ in range(2):
                await cover._async_switch_state_changed(
                    _echo_event("switch.button", "off", "on", datetime.now(UTC))
                )
                await cover._async_switch_state_changed(
                    _echo_event("switch.button", "on", "off", datetime.now(UTC))
                )
            await _until_given_up(cover)

        assert cover._phase is Phase.STOPPED_AFTER_UP
        assert cover.current_cover_position == 50

    @pytest.mark.asyncio
    async def test_the_wait_counts_from_the_press_that_starts_the_motor(
        self, make_cover
    ):
        """Three presses take longer to send than the relay is given to
        report: giving up before the last one would leave its run untracked."""
        # Below the 0.2 s the presses take, with room for a slow machine.
        with (
            patch.object(cover_single_button_mode, "DIRECTION_CHANGE_DELAY", 0.05),
            patch.object(cover_echo_filter, "RELAY_FEEDBACK_TIMEOUT", 0.15),
        ):
            cover = _button(make_cover, Phase.STOPPED_AFTER_DOWN, pulse_time=0.05)
            await cover.async_close_cover()
            await asyncio.sleep(0)
            async with asyncio.timeout(2):
                while len(_taps(cover, "switch.button")) < 3:
                    await asyncio.sleep(0.005)
            assert _parked(cover, "switch.button")
            for _ in range(3):
                await cover._async_switch_state_changed(
                    _echo_event("switch.button", "off", "on", datetime.now(UTC))
                )
                if cover.is_closing:
                    break
                await cover._async_switch_state_changed(
                    _echo_event("switch.button", "on", "off", datetime.now(UTC))
                )
            await _turns()
        assert cover.is_closing

    @pytest.mark.asyncio
    @pytest.mark.parametrize("lost", [False, True])
    async def test_prompt_reports_start_tracking_only_at_the_last_press(
        self, make_cover, lost
    ):
        """Every press is reported at once, so each ON finds nothing else
        outstanding; only the third starts the motor the wanted way."""
        cover = _button(make_cover, Phase.STOPPED_AFTER_DOWN, pulse_time=0.01)
        moving = []
        presses = 0
        reports = []

        async def report(on):
            await _turns()
            old, new = ("off", "on") if on else ("on", "off")
            await cover._async_switch_state_changed(
                _echo_event("switch.button", old, new, datetime.now(UTC))
            )
            await _turns()
            if on:
                moving.append(cover.is_closing)

        async def relay(_domain, service, _data, *_args):
            nonlocal presses
            on = service == "turn_on"
            presses += on
            if not (lost and presses == 3):
                reports.append(asyncio.ensure_future(report(on)))

        cover.hass.services.async_call.side_effect = relay
        with (
            patch.object(cover_echo_filter, "RELAY_FEEDBACK_TIMEOUT", 0.5),
            patch.object(cover_single_button_mode, "DIRECTION_CHANGE_DELAY", 0.02),
        ):
            await cover.async_close_cover()
            await _until_given_up(cover)
            if not lost:
                if cover._press_task is not None:
                    await cover._press_task
                await asyncio.gather(*reports)
                assert moving == [False, False, True]
                return

        assert moving == [False, False]
        assert cover.current_cover_position == 50
        assert cover._phase is Phase.STOPPED_AFTER_UP


class TestCalibration:
    async def _start(self, make_cover, mode="switch", attribute="travel_time_open"):
        cover = _make(make_cover, mode, 0, travel_startup_delay=1.5)
        await cover.start_calibration(attribute=attribute, timeout=300)
        await asyncio.sleep(0)
        return cover

    @pytest.mark.asyncio
    @pytest.mark.parametrize("mode", RELAY_MODES)
    async def test_a_time_test_ends(self, make_cover, mode, caplog):
        cover = await self._start(make_cover, mode)
        await asyncio.sleep(TIMEOUT * 3)

        assert cover._calibration is None
        assert cover.current_cover_position == 0
        assert cover._pending_switch == {}
        attributes = cover.extra_state_attributes
        assert "calibration_active" not in attributes
        assert attributes["calibration_unconfirmed_relay"] == "switch.open"
        assert "switch.open" in caplog.text

    @pytest.mark.asyncio
    async def test_the_message_goes_when_the_next_one_starts(self, make_cover):
        cover = await self._start(make_cover)
        await asyncio.sleep(TIMEOUT * 3)
        await cover.start_calibration(attribute="travel_time_open", timeout=300)

        assert "calibration_unconfirmed_relay" not in cover.extra_state_attributes
        assert cover._calibration is not None

    @pytest.mark.asyncio
    async def test_switch_mode_turns_the_relay_off(self, make_cover):
        cover = await self._start(make_cover)
        sent = len(cover.hass.services.async_call.call_args_list)
        await asyncio.sleep(TIMEOUT * 3)

        assert ("turn_off", "switch.open") in relay_calls(cover, sent)

    @pytest.mark.asyncio
    async def test_the_startup_delay_test_puts_the_delay_back(self, make_cover):
        cover = _make(make_cover, "switch", 0, travel_startup_delay=1.5)
        with (
            patch(
                "custom_components.cover_time_based.calibration.CALIBRATION_STEP_PAUSE",
                0.0,
            ),
            patch(
                "custom_components.cover_time_based.calibration.CALIBRATION_OVERHEAD_STEPS",
                0,
            ),
        ):
            await cover.start_calibration(attribute="travel_startup_delay", timeout=300)
            assert cover._travel_startup_delay is None
            await asyncio.sleep(TIMEOUT * 4)

        assert cover._calibration is None
        assert cover._travel_startup_delay == 1.5

    @pytest.mark.asyncio
    @pytest.mark.parametrize("mode", TOGGLE_MODES)
    async def test_cancel_during_the_wait_taps_nothing(self, make_cover, mode):
        cover = await self._start(make_cover, mode)
        cover.hass.services.async_call.reset_mock()
        result = await asyncio.wait_for(cover.stop_calibration(cancel=True), 1)

        assert result == {}
        assert [c for c in relay_calls(cover) if c[0] == "turn_on"] == []
        assert cover._calibration is None

    @pytest.mark.asyncio
    async def test_cancel_waits_for_the_confirmation_then_taps(self, make_cover):
        cover = await self._start(make_cover, "toggle")
        cover.hass.services.async_call.reset_mock()
        with patch.object(cover_echo_filter, "RELAY_FEEDBACK_TIMEOUT", 5):
            cancel = asyncio.ensure_future(cover.stop_calibration(cancel=True))
            await asyncio.sleep(0)
            assert _taps(cover, "switch.open") == []
            await _confirm(cover, "switch.open")
            await cancel

        assert len(_taps(cover, "switch.open")) == 1

    @pytest.mark.asyncio
    async def test_cancel_after_its_own_timeout_still_stops_the_motor(self, make_cover):
        cover = _make(make_cover, "toggle", 0)
        with patch.object(cover_echo_filter, "RELAY_FEEDBACK_TIMEOUT", 5):
            await cover.start_calibration(attribute="travel_time_open", timeout=0.01)
            await asyncio.sleep(0.03)
            assert cover._calibration is not None
            cover.hass.services.async_call.reset_mock()
            cancel = asyncio.ensure_future(cover.stop_calibration(cancel=True))
            await asyncio.sleep(0)
            await _confirm(cover, "switch.open")
            await cancel

        assert len(_taps(cover, "switch.open")) == 1
        assert cover.current_cover_position == 0

    @pytest.mark.asyncio
    @pytest.mark.parametrize("mode", ["switch", "pulse"])
    async def test_its_own_timeout_leaves_no_report_expected(self, make_cover, mode):
        cover = _make(make_cover, mode, 0)
        with patch.object(cover_echo_filter, "RELAY_FEEDBACK_TIMEOUT", 5):
            await cover.start_calibration(attribute="travel_time_open", timeout=0.01)
            await asyncio.sleep(0.03)
        assert cover._calibration is None
        await _confirm(cover, "switch.open")

        assert cover.is_opening

    @pytest.mark.asyncio
    async def test_finish_during_the_wait_reports_no_time(self, make_cover):
        cover = await self._start(make_cover)
        with pytest.raises(HomeAssistantError) as err:
            await cover.stop_calibration()

        assert str(err.value) == (
            "Calibration stopped: switch.open did not report that it switched on,"
            " so nothing was measured"
        )
        assert cover._calibration is None
        assert (
            cover.extra_state_attributes["calibration_unconfirmed_relay"]
            == "switch.open"
        )
        assert "switch.open" not in cover._pending_switch

    @pytest.mark.asyncio
    async def test_a_timed_out_calibration_does_not_end_the_next(self, make_cover):
        cover = _make(make_cover, "switch", 0)
        with patch.object(cover_echo_filter, "RELAY_FEEDBACK_TIMEOUT", 0.06):
            await cover.start_calibration(attribute="travel_time_open", timeout=0.01)
            await asyncio.sleep(0.03)
            assert cover._calibration is None
            await cover.start_calibration(attribute="min_movement_time", timeout=300)
            await asyncio.sleep(0.06)

        assert cover._calibration is not None

    @pytest.mark.asyncio
    async def test_single_button_phase_is_put_back(self, make_cover):
        cover = _button(make_cover, Phase.AT_CLOSED, 0)
        await cover.start_calibration(attribute="travel_time_open", timeout=300)
        await asyncio.sleep(TIMEOUT * 3)

        assert cover._calibration is None
        assert cover._phase is Phase.AT_CLOSED

    @pytest.mark.asyncio
    @pytest.mark.parametrize("mode", TOGGLE_MODES)
    async def test_its_own_timeout_waits_for_a_lost_start(self, make_cover, mode):
        cover = _make(make_cover, mode, 0)
        await cover.start_calibration(attribute="travel_time_open", timeout=0.01)
        cover.hass.services.async_call.reset_mock()
        await asyncio.sleep(TIMEOUT * 3)

        assert cover._calibration is None
        assert cover.current_cover_position == 0
        assert (
            cover.extra_state_attributes["calibration_unconfirmed_relay"]
            == "switch.open"
        )
        assert [c for c in relay_calls(cover) if c[0] == "turn_on"] == []

    @pytest.mark.asyncio
    @pytest.mark.parametrize("mode", TOGGLE_MODES)
    async def test_its_own_timeout_carries_on_once_confirmed(self, make_cover, mode):
        cover = _make(make_cover, mode, 0)
        with patch.object(cover_echo_filter, "RELAY_FEEDBACK_TIMEOUT", 5):
            await cover.start_calibration(attribute="travel_time_open", timeout=0.01)
            cover.hass.services.async_call.reset_mock()
            await asyncio.sleep(0.03)
            assert cover._calibration is not None
            assert cover.current_cover_position == 0
            await _confirm(cover, "switch.open")

        assert cover._calibration is None
        assert "calibration_unconfirmed_relay" not in cover.extra_state_attributes
        assert cover.current_cover_position == 100
        assert [c for c in relay_calls(cover) if c[0] == "turn_on"] == []

    @pytest.mark.asyncio
    async def test_the_final_step_times_out_the_same_way(self, make_cover):
        """Its automation task is still running when the relay is given up."""
        cover = _make(make_cover, "toggle", 0, travel_startup_delay=1.5)
        base = "custom_components.cover_time_based.calibration."
        with (
            patch(base + "CALIBRATION_STEP_PAUSE", 0.0),
            patch(base + "CALIBRATION_OVERHEAD_STEPS", 0),
        ):
            await cover.start_calibration(
                attribute="travel_startup_delay", timeout=0.01
            )
            automation = cover._calibration.automation_task
            await asyncio.sleep(TIMEOUT * 4)

        assert automation.done()
        assert cover._calibration is None
        assert cover._travel_startup_delay == 1.5
        assert cover.current_cover_position == 0

    @pytest.mark.asyncio
    @pytest.mark.parametrize("cancel", [True, False])
    @pytest.mark.parametrize("mode", RELAY_MODES)
    async def test_giving_up_leaves_a_newer_move_alone(
        self, make_cover, mode, cancel, no_settle
    ):
        """With ``cancel``, a Cancel held since before the newer move: only
        tap hardware holds one."""
        if cancel and mode not in TOGGLE_MODES:
            pytest.skip("a Cancel is not held")
        cover = _make(make_cover, mode)
        with patch.object(cover_echo_filter, "RELAY_FEEDBACK_TIMEOUT", 0.3):
            await cover.start_calibration(attribute="travel_time_close", timeout=300)
            given_up = cover._calibration.feedback_wait.task
            await asyncio.sleep(0)
            held = (
                [asyncio.create_task(cover.stop_calibration(cancel=True))]
                if cancel
                else []
            )
            await asyncio.sleep(0)
            await cover.async_open_cover()
            await asyncio.sleep(0)
            await _confirm(cover, "switch.open")
            assert cover.is_opening
            await asyncio.sleep(0.02)
            sent = len(cover.hass.services.async_call.call_args_list)
            await asyncio.wait([given_up, *held], timeout=2)
            await _turns()

        assert cover._calibration is None
        assert cover.is_opening
        assert cover._last_command == "open_cover"
        assert relay_calls(cover, sent) == []
        assert [task.result() for task in held] == [{}] * len(held)

    @pytest.mark.asyncio
    @pytest.mark.parametrize("mode", ["switch", "button"])
    async def test_giving_up_still_cleans_up_after_a_command_that_moved_nothing(
        self, make_cover, mode
    ):
        cover = (
            _button(make_cover, Phase.AT_CLOSED)
            if mode == "button"
            else _make(make_cover, mode)
        )
        with patch.object(cover_echo_filter, "RELAY_FEEDBACK_TIMEOUT", 0.1):
            await cover.start_calibration(attribute="travel_time_open", timeout=300)
            given_up = cover._calibration.feedback_wait.task
            await asyncio.sleep(0.02)
            sent = len(cover.hass.services.async_call.call_args_list)
            await cover.set_position(50)
            assert relay_calls(cover, sent) == []
            await asyncio.wait([given_up], timeout=2)

        assert cover._last_command is None
        assert "switch.open" not in cover._pending_switch
        if mode == "button":
            assert cover._phase is Phase.AT_CLOSED
        else:
            assert ("turn_off", "switch.open") in relay_calls(cover, sent)

    async def _given_up_after(self, make_cover, attribute, command, relay):
        """Give up a calibration of a cover with a separate tilt motor after
        ``command`` has moved on ``relay``; return what was sent since."""
        cover = _stub(_make_dual_motor(make_cover, control_mode="switch"))
        cover.travel_calc.set_position(0)
        cover.tilt_calc.set_position(50 if "tilt" in command else 100)
        with patch.object(cover_echo_filter, "RELAY_FEEDBACK_TIMEOUT", 0.2):
            await cover.start_calibration(attribute=attribute, timeout=300)
            given_up = cover._calibration.feedback_wait.task
            await asyncio.sleep(0)
            await getattr(cover, command)()
            await asyncio.sleep(0)
            await _confirm(cover, relay)
            sent = len(cover.hass.services.async_call.call_args_list)
            await asyncio.wait([given_up], timeout=2)
            await _turns()
        assert cover._calibration is None
        return cover, relay_calls(cover, sent)

    @pytest.mark.asyncio
    async def test_giving_up_a_tilt_test_releases_its_relay_after_a_travel_command(
        self, make_cover, no_settle
    ):
        cover, sent = await self._given_up_after(
            make_cover, "tilt_time_close", "async_open_cover", "switch.open"
        )
        assert ("turn_off", "switch.tilt_close") in sent
        assert ("turn_off", "switch.open") not in sent
        assert cover.is_opening
        assert cover._last_command == "open_cover"

    @pytest.mark.asyncio
    async def test_giving_up_a_travel_test_releases_its_relay_after_a_tilt_command(
        self, make_cover, no_settle
    ):
        cover, sent = await self._given_up_after(
            make_cover, "travel_time_open", "async_open_cover_tilt", "switch.tilt_open"
        )
        assert ("turn_off", "switch.open") in sent
        assert ("turn_off", "switch.tilt_open") not in sent
        assert cover.tilt_calc.is_traveling()

    @pytest.mark.asyncio
    async def test_giving_up_a_tilt_test_leaves_a_newer_tilt_alone(
        self, make_cover, no_settle
    ):
        cover, sent = await self._given_up_after(
            make_cover, "tilt_time_close", "async_open_cover_tilt", "switch.tilt_open"
        )
        assert sent == []
        assert cover.tilt_calc.is_traveling()
        assert cover._moving_tilt_motor
        assert cover._last_command == "open_cover"

    @pytest.mark.asyncio
    async def test_giving_up_keeps_a_position_declared_meanwhile(self, make_cover):
        cover = _button(make_cover, Phase.STOPPED_AFTER_DOWN)
        with patch.object(cover_echo_filter, "RELAY_FEEDBACK_TIMEOUT", 0.2):
            await cover.start_calibration(attribute="travel_time_open", timeout=300)
            given_up = cover._calibration.feedback_wait.task
            await asyncio.sleep(0.02)
            await cover.set_known_position(position=100)
            assert cover._calibration is not None
            await asyncio.wait([given_up], timeout=2)

        assert cover._calibration is None
        assert cover._phase is Phase.AT_OPEN
        assert cover.current_cover_position == 100

    @pytest.mark.asyncio
    async def test_giving_up_lets_a_newer_press_sequence_finish(self, make_cover):
        cover = _button(make_cover, Phase.AT_CLOSED)
        with (
            patch.object(cover_echo_filter, "RELAY_FEEDBACK_TIMEOUT", 0.3),
            patch.object(cover_single_button_mode, "DIRECTION_CHANGE_DELAY", 0.4),
            patch.object(cover_base, "DIRECTION_CHANGE_DELAY", 0.0),
        ):
            await cover.start_calibration(attribute="travel_time_open", timeout=300)
            given_up = cover._calibration.feedback_wait.task
            await asyncio.sleep(0.02)
            await cover.async_close_cover()
            await asyncio.sleep(0.02)
            presses = cover._press_task
            await asyncio.wait([given_up], timeout=2)
            assert cover._calibration is None
            assert cover._last_command == "close_cover"
            await asyncio.wait([presses], timeout=2)

        assert len(_taps(cover, "switch.button")) == 3
        assert cover._phase is Phase.MOVING_DOWN

    @pytest.mark.asyncio
    @pytest.mark.parametrize("mode", TOGGLE_MODES)
    async def test_a_cancel_held_until_a_reload_taps_nothing(self, make_cover, mode):
        cover = await self._start(make_cover, mode)
        cancel = asyncio.create_task(cover.stop_calibration(cancel=True))
        await asyncio.sleep(0)
        cover.hass.services.async_call.reset_mock()
        await cover.async_will_remove_from_hass()
        # What a stop would go by, as a newer command would have left it.
        cover._last_command = "open_cover"
        assert await asyncio.wait_for(cancel, 1) == {}

        assert [c for c in relay_calls(cover) if c[0] == "turn_on"] == []

    @pytest.mark.asyncio
    async def test_the_end_is_shown_though_the_release_fails(self, make_cover):
        cover = await self._start(make_cover)
        shown = []
        cover.async_write_ha_state.side_effect = lambda: shown.append(
            cover.extra_state_attributes
        )
        task = cover._calibration.feedback_wait.task
        cover.hass.services.async_call.side_effect = HomeAssistantError("offline")
        await asyncio.wait([task])

        assert isinstance(task.exception(), HomeAssistantError)
        assert shown[-1]["calibration_unconfirmed_relay"] == "switch.open"
        assert "calibration_active" not in shown[-1]


def _reports_no_off(make_cover, mode="toggle"):
    return _make(make_cover, mode, relay_reports_off=False)


class TestReloadDuringTheWait:
    """The saved position is where the cover is, not where it was sent: if the
    report does come, the reloaded cover follows it like a wall press."""

    @pytest.mark.asyncio
    @pytest.mark.parametrize("mode", RELAY_MODES)
    async def test_an_ordinary_move(self, make_cover, mode):
        cover = _make(make_cover, mode)
        await cover.async_open_cover()
        await cover.async_will_remove_from_hass()

        assert cover.current_cover_position == 50

    @pytest.mark.asyncio
    @pytest.mark.parametrize("mode", RELAY_MODES)
    async def test_a_forced_redrive(self, make_cover, mode):
        cover = _make(make_cover, mode, 0, force_endpoint_redrive=True)
        await cover.async_close_cover()
        await cover.async_will_remove_from_hass()

        assert cover.current_cover_position == 0

    @pytest.mark.asyncio
    @pytest.mark.parametrize("mode", TOGGLE_MODES)
    async def test_a_separate_tilt_motor(self, make_cover, mode):
        cover = _stub(_make_dual_motor(make_cover, control_mode=mode))
        cover.travel_calc.set_position(0)
        cover.tilt_calc.set_position(50)
        await cover.async_close_cover_tilt()
        await cover.async_will_remove_from_hass()

        assert cover.current_cover_tilt_position == 50

    @pytest.mark.asyncio
    @pytest.mark.parametrize("mode", TOGGLE_MODES)
    async def test_a_calibration(self, make_cover, mode):
        cover = _make(make_cover, mode, 30)
        await cover.start_calibration(attribute="travel_time_open", timeout=300)
        await cover.async_will_remove_from_hass()

        assert cover.current_cover_position == 30

    @pytest.mark.asyncio
    async def test_a_confirmed_move_still_ends_at_its_limit(self, make_cover):
        cover = _make(make_cover, "toggle")
        await cover.async_open_cover()
        await _confirm(cover, "switch.open")
        await cover.async_will_remove_from_hass()

        assert cover.current_cover_position == 100

    @pytest.mark.asyncio
    async def test_single_button(self, make_cover):
        cover = _button(make_cover, Phase.STOPPED_AFTER_UP)
        await cover.async_close_cover()
        await _turns()
        assert len(_taps(cover, "switch.button")) == 1
        await cover.async_will_remove_from_hass()

        assert cover.current_cover_position == 50
        assert cover._phase is Phase.STOPPED_AFTER_UP

    @pytest.mark.asyncio
    async def test_single_button_left_running_the_wrong_way(
        self, make_cover, no_settle
    ):
        """Closing takes up, stop, down, and only the up arrived."""
        cover = _button(make_cover, Phase.STOPPED_AFTER_DOWN)
        with patch.object(cover_echo_filter, "RELAY_FEEDBACK_TIMEOUT", 5):
            await cover.async_close_cover()
            await asyncio.sleep(0.05)
            await _confirm(cover, "switch.button")
            assert waiting_on(cover) == "switch.button"
            await cover.async_will_remove_from_hass()

        assert cover.current_cover_position == 100
        assert cover._phase is Phase.AT_OPEN


class TestCommandsInTheSameInstant:
    """A command can land before the loop has run the task that waits."""

    @pytest.mark.asyncio
    @pytest.mark.parametrize("mode", TOGGLE_MODES)
    async def test_a_stop_is_held(self, make_cover, mode):
        cover = _make(make_cover, mode)
        await cover.async_open_cover()
        cover.hass.services.async_call.reset_mock()
        await asyncio.wait_for(cover.async_stop_cover(), 1)

        assert [c for c in relay_calls(cover) if c[0] == "turn_on"] == []
        assert cover.current_cover_position == 50

    @pytest.mark.asyncio
    async def test_a_stop_just_after_the_report_taps_a_tracked_move(self, make_cover):
        """The report is in, but the task it wakes has not run yet."""
        cover = _make(make_cover, "toggle")
        await cover.async_open_cover()
        await asyncio.sleep(0)
        started = []
        start = cover.travel_calc.start_travel
        cover.travel_calc = _spy_start(cover.travel_calc, started, start)
        await cover._async_switch_state_changed(
            _echo_event("switch.open", "off", "on", datetime.now(UTC))
        )
        cover.hass.services.async_call.reset_mock()
        await asyncio.wait_for(cover.async_stop_cover(), 1)

        assert started == [100]
        assert len(_taps(cover, "switch.open")) == 1

    @pytest.mark.asyncio
    async def test_finish_is_refused_before_the_wait_has_run(self, make_cover):
        cover = _make(make_cover, "switch", 0)
        await cover.start_calibration(attribute="travel_time_open", timeout=300)
        with pytest.raises(HomeAssistantError):
            await cover.stop_calibration()

    @pytest.mark.asyncio
    async def test_finish_as_the_wait_runs_out_is_refused(self, make_cover):
        """The timeout has cancelled the wait, but its task has yet to run."""
        cover = _make(make_cover, "switch", 0)
        await cover.start_calibration(attribute="travel_time_open", timeout=300)
        await asyncio.sleep(0)
        finishing = asyncio.get_running_loop().create_future()

        def finish():
            assert cover._calibration.feedback_wait.future.cancelled()
            finishing.set_result(
                asyncio.Task(
                    cover.stop_calibration(),
                    loop=asyncio.get_running_loop(),
                    eager_start=True,
                )
            )

        asyncio.get_running_loop().call_later(TIMEOUT + 0.005, finish)
        # A busy loop, so both timers fall due in the same pass.
        time.sleep(TIMEOUT + 0.02)
        with pytest.raises(HomeAssistantError, match="No calibration in progress"):
            await (await finishing)

        assert cover.current_cover_position == 0
        assert cover._calibration is None

    @pytest.mark.asyncio
    async def test_finish_just_after_the_report_measures(self, make_cover):
        cover = _make(make_cover, "switch", 0)
        await cover.start_calibration(attribute="travel_time_open", timeout=300)
        await asyncio.sleep(0)
        await cover._async_switch_state_changed(
            _echo_event("switch.open", "off", "on", datetime.now(UTC))
        )
        cover._calibration.started_at -= 5  # a command sent 5 s before it
        result = await cover.stop_calibration()

        assert result == {"attribute": "travel_time_open", "value": 0.0}

    @pytest.mark.asyncio
    async def test_two_finishes_just_after_the_report_measure_once(self, make_cover):
        cover = _make(make_cover, "switch", 0)
        await cover.start_calibration(attribute="travel_time_open", timeout=300)
        await asyncio.sleep(0)
        finishes = [asyncio.create_task(cover.stop_calibration()) for _ in range(2)]
        await _confirm(cover, "switch.open")
        outcomes = await asyncio.gather(*finishes, return_exceptions=True)

        assert outcomes[0] == {"attribute": "travel_time_open", "value": 0.0}
        assert isinstance(outcomes[1], HomeAssistantError)
        assert str(outcomes[1]) == "No calibration in progress"

    @pytest.mark.asyncio
    @pytest.mark.parametrize("cancel_first", [True, False])
    @pytest.mark.parametrize("mode", ["switch", "toggle"])
    async def test_cancel_and_finish_just_after_the_report(
        self, make_cover, mode, cancel_first
    ):
        """Whichever gets there first ends it; the other finds it ended."""
        cover = _make(make_cover, mode, 0)
        await cover.start_calibration(attribute="travel_time_open", timeout=300)
        await asyncio.sleep(0)
        stops = {
            cancel: asyncio.create_task(cover.stop_calibration(cancel=cancel))
            for cancel in (cancel_first, not cancel_first)
        }
        await _confirm(cover, "switch.open")
        await asyncio.wait(stops.values())

        assert cover._calibration is None
        assert stops[True].result() == {}
        # Only a stop that is a tap makes a cancel wait for the report's task.
        if cancel_first or mode == "switch":
            assert str(stops[False].exception()) == "No calibration in progress"
        else:
            assert stops[False].result()["attribute"] == "travel_time_open"

    @pytest.mark.asyncio
    @pytest.mark.parametrize("cancel", [True, False])
    async def test_a_stop_does_not_end_the_calibration_that_replaced_its_own(
        self, make_cover, cancel
    ):
        cover = _make(make_cover, "toggle", 0)
        await cover.start_calibration(attribute="travel_time_open", timeout=300)
        await asyncio.sleep(0)
        stop = asyncio.create_task(cover.stop_calibration(cancel=cancel))
        await cover._async_switch_state_changed(
            _echo_event("switch.open", "off", "on", datetime.now(UTC))
        )
        await asyncio.sleep(0)
        assert not stop.done()
        old, cover._calibration = cover._calibration, None
        old.timeout_task.cancel()
        await cover.start_calibration(attribute="min_movement_time", timeout=300)
        newer = cover._calibration
        await asyncio.wait([stop])

        assert cover._calibration is newer
        if cancel:
            assert stop.result() == {}
        else:
            assert str(stop.exception()) == "No calibration in progress"
        await cover.stop_calibration(cancel=True)

    @pytest.mark.asyncio
    @pytest.mark.parametrize("cancel", [True, False])
    async def test_a_second_stop_while_the_first_is_pressing(self, make_cover, cancel):
        """Cancelling inside a press rests before its stop press. A Finish let in
        meanwhile would record the limit and drop that press; a Cancel would
        press without the rest."""
        cover = _button(make_cover, Phase.AT_CLOSED, 0, pulse_time=0.1)
        with (
            patch.object(cover_echo_filter, "RELAY_FEEDBACK_TIMEOUT", 5),
            patch.object(cover_single_button_mode, "DIRECTION_CHANGE_DELAY", 0.1),
        ):
            await cover.start_calibration(attribute="travel_time_open", timeout=300)
            await _turns()
            await _confirm(cover, "switch.button")
            first = asyncio.create_task(cover.stop_calibration(cancel=True))
            await _turns()
            assert not first.done()
            second = asyncio.create_task(cover.stop_calibration(cancel=cancel))
            await _turns()
            assert second.done()
            assert len(_taps(cover, "switch.button")) == 1
            with pytest.raises(HomeAssistantError, match="already in progress"):
                await cover.start_calibration(attribute="travel_time_open", timeout=300)
            assert await first == {}
            await cover._press_task

        if cancel:
            assert second.result() == {}
        else:
            assert str(second.exception()) == "No calibration in progress"
        assert cover._calibration is None
        assert cover._phase is Phase.STOPPED_AFTER_UP
        assert len(_taps(cover, "switch.button")) == 2

    @pytest.mark.asyncio
    async def test_a_cancelled_start_leaves_nothing_waiting(self, make_cover):
        """Cancelled before its first step, a task never runs its clean-up."""
        cover = _make(make_cover, "switch")
        await cover.async_open_cover()
        await cover.async_stop_cover()
        await _turns()

        assert cover._feedback_wait is None


def _spy_start(calc, started, start):
    class Spy(type(calc)):
        __slots__ = ()

        def start_travel(self, target, **kwargs):
            started.append(target)
            super().start_travel(target, **kwargs)

    calc.__class__ = Spy
    return calc


class TestStaleState:
    """Without OFF reports the relay still reads on from an earlier press, so
    coming back online on is no sign that this one arrived."""

    async def _comes_back_on(self, cover):
        await cover.async_open_cover()
        await asyncio.sleep(0)
        await cover._async_switch_state_changed(
            _echo_event("switch.open", "unknown", "on", datetime.now(UTC))
        )
        await _until_given_up(cover)

    @pytest.mark.asyncio
    @pytest.mark.parametrize("mode", TOGGLE_MODES)
    async def test_coming_back_on_is_not_a_confirmation(self, make_cover, mode):
        cover = _reports_no_off(make_cover, mode)
        cover.hass.states.get = lambda _: State("switch.open", "unknown")
        await self._comes_back_on(cover)

        assert cover.current_cover_position == 50
        assert _at_rest(cover)

    @pytest.mark.asyncio
    @pytest.mark.parametrize("mode", TOGGLE_MODES)
    async def test_coming_back_on_confirms_a_relay_that_read_off(
        self, make_cover, mode
    ):
        """It read off when commanded, so something has pressed it since."""
        cover = _reports_no_off(make_cover, mode)
        await self._comes_back_on(cover)

        assert cover.is_opening


class TestDisplacedTiltMotor:
    @pytest.mark.asyncio
    @pytest.mark.parametrize("mode", ["switch", "pulse"])
    @pytest.mark.parametrize("command", ["tilt", "position"])
    async def test_it_is_stopped_once(self, make_cover, mode, command, no_settle):
        options = {"tilt_stop_switch": "switch.tilt_stop"} if mode == "pulse" else {}
        cover = _stub(
            _make_dual_motor(
                make_cover, control_mode=mode, **MODE_OPTIONS.get(mode, {}), **options
            )
        )
        cover.travel_calc.set_position(0 if command == "tilt" else 50)
        cover.tilt_calc.set_position(50)
        await cover.async_close_cover_tilt()
        await asyncio.sleep(0)
        cover.hass.services.async_call.reset_mock()
        if command == "tilt":
            await asyncio.wait_for(cover.set_tilt_position(80), 1)
        else:
            await asyncio.wait_for(cover.set_position(80), 1)

        calls = relay_calls(cover)
        stop = (
            ("turn_on", "switch.tilt_stop")
            if mode == "pulse"
            else ("turn_off", "switch.tilt_open")
        )
        travel = ("turn_on", "switch.stop")
        drive = calls.index(("turn_on", "switch.tilt_open"))
        assert calls[:drive].count(stop) == 1
        assert travel not in calls


class TestPartlyReportedPresses:
    """Closing after a stop on the way down takes up, stop, down."""

    async def _report(self, cover, stamp):
        await cover._async_switch_state_changed(
            _echo_event("switch.button", "off", "on", stamp)
        )
        await cover._async_switch_state_changed(
            _echo_event("switch.button", "on", "off", stamp)
        )

    @pytest.mark.asyncio
    async def test_a_motor_left_running_is_followed(self, make_cover, no_settle):
        """Only the first press arrived: the motor runs up to its limit."""
        cover = _button(make_cover, Phase.STOPPED_AFTER_DOWN)
        with patch.object(cover_echo_filter, "RELAY_FEEDBACK_TIMEOUT", 0.3):
            await cover.async_close_cover()
            await asyncio.sleep(0.05)
            await self._report(cover, datetime.now(UTC))
            reported = time.monotonic()
            await _until_given_up(cover)

        assert cover._phase is Phase.MOVING_UP
        assert cover.is_opening
        assert cover.travel_calc._travel_to_position == 100
        assert cover.travel_calc._last_known_position_timestamp == pytest.approx(
            reported, abs=0.05
        )

    @pytest.mark.asyncio
    async def test_a_calibration_left_running_is_followed(self, make_cover, no_settle):
        cover = _button(make_cover, Phase.STOPPED_AFTER_DOWN)
        with patch.object(cover_echo_filter, "RELAY_FEEDBACK_TIMEOUT", 0.2):
            await cover.start_calibration(attribute="travel_time_close", timeout=300)
            await asyncio.sleep(0.05)
            await self._report(cover, datetime.now(UTC))
            await asyncio.wait([cover._calibration.feedback_wait.task], timeout=2)

        assert cover._calibration is None
        assert cover._phase is Phase.MOVING_UP
        assert cover.is_opening

    @pytest.mark.asyncio
    @pytest.mark.parametrize("configured", [True, False])
    async def test_a_cancel_held_meanwhile_stops_it(
        self, make_cover, no_settle, _mock_position_store, configured
    ):
        times = {} if configured else dict.fromkeys(TRAVEL_TIMES)
        cover = _button(make_cover, Phase.STOPPED_AFTER_DOWN, **times)
        with patch.object(cover_echo_filter, "RELAY_FEEDBACK_TIMEOUT", 0.4):
            await cover.start_calibration(attribute="travel_time_close", timeout=300)
            await asyncio.sleep(0.05)
            await self._report(cover, datetime.now(UTC))
            cover.hass.services.async_call.reset_mock()
            given_up = cover._calibration.feedback_wait.task
            given_up.add_done_callback(
                lambda _: _mock_position_store.async_save.reset_mock()
            )
            cancels = [
                asyncio.create_task(cover.stop_calibration(cancel=True))
                for _ in range(2)
            ]
            assert await asyncio.wait_for(asyncio.gather(*cancels), 2) == [{}, {}]
            await _turns()

        assert len(_taps(cover, "switch.button")) == 1
        assert cover._phase is Phase.STOPPED_AFTER_UP
        assert _at_rest(cover)
        assert cover._last_command is None
        _mock_position_store.async_save.assert_awaited_once()

    @pytest.mark.asyncio
    @pytest.mark.parametrize("at_limit", [True, False])
    async def test_a_close_after_it_stopped_rests_first(
        self, make_cover, no_settle, at_limit
    ):
        """It ran up, though the drive given up was a Close."""
        times = dict.fromkeys(TRAVEL_TIMES, 0.1) if at_limit else {}
        cover = _button(make_cover, Phase.STOPPED_AFTER_DOWN, **times)
        with patch.object(cover_echo_filter, "RELAY_FEEDBACK_TIMEOUT", 0.4):
            await cover.async_close_cover()
            await asyncio.sleep(0.05)
            await self._report(cover, datetime.now(UTC))
            await _until_given_up(cover)
        if at_limit:
            assert cover._phase is Phase.AT_OPEN
        else:
            await cover.async_stop_cover()
            await _turns()
        with (
            patch.object(cover_base, "DIRECTION_CHANGE_DELAY", 60),
            patch.object(cover, "_direction_change_delay", AsyncMock()) as rest,
        ):
            await cover.async_close_cover()

        rest.assert_awaited_once()

    @pytest.mark.asyncio
    async def test_a_cancel_held_for_no_report_presses_nothing(
        self, make_cover, no_settle
    ):
        cover = _button(make_cover, Phase.STOPPED_AFTER_DOWN)
        with patch.object(cover_echo_filter, "RELAY_FEEDBACK_TIMEOUT", 0.1):
            await cover.start_calibration(attribute="travel_time_close", timeout=300)
            await asyncio.sleep(0.05)
            cover.hass.services.async_call.reset_mock()
            await asyncio.wait_for(cover.stop_calibration(cancel=True), 2)
            await _turns()

        assert _taps(cover, "switch.button") == []
        assert cover._phase is Phase.STOPPED_AFTER_DOWN

    @pytest.mark.asyncio
    async def test_a_calibration_with_no_travel_times_yet(self, make_cover, no_settle):
        """There is nothing to time the motor by, so it is not tracked."""
        cover = _button(
            make_cover, Phase.STOPPED_AFTER_DOWN, **dict.fromkeys(TRAVEL_TIMES)
        )
        with patch.object(cover_echo_filter, "RELAY_FEEDBACK_TIMEOUT", 0.2):
            await cover.start_calibration(attribute="travel_time_close", timeout=300)
            await asyncio.sleep(0.05)
            await self._report(cover, datetime.now(UTC))
            await asyncio.wait([cover._calibration.feedback_wait.task], timeout=2)

        assert cover._phase is Phase.MOVING_UP
        assert cover.current_cover_position == 50
        assert _at_rest(cover)

    @pytest.mark.asyncio
    async def test_a_calibration_left_at_its_limit_is_saved(
        self, make_cover, no_settle, _mock_position_store
    ):
        cover = _button(
            make_cover, Phase.STOPPED_AFTER_DOWN, **dict.fromkeys(TRAVEL_TIMES, 0.1)
        )
        with patch.object(cover_echo_filter, "RELAY_FEEDBACK_TIMEOUT", 0.4):
            await cover.start_calibration(attribute="travel_time_close", timeout=300)
            await asyncio.sleep(0.05)
            await self._report(cover, datetime.now(UTC))
            await asyncio.wait([cover._calibration.feedback_wait.task], timeout=2)

        assert cover._phase is Phase.AT_OPEN
        saved = str(_mock_position_store.async_save.call_args)
        assert "100" in saved
        assert "at_open" in saved

    @pytest.mark.asyncio
    @pytest.mark.parametrize("reported", [True, False])
    async def test_finish_between_presses_sends_no_more(self, make_cover, reported):
        cover = _button(make_cover, Phase.STOPPED_AFTER_DOWN, pulse_time=0.05)
        with (
            patch.object(cover_echo_filter, "RELAY_FEEDBACK_TIMEOUT", 5),
            patch.object(cover_single_button_mode, "DIRECTION_CHANGE_DELAY", 0.05),
        ):
            await cover.start_calibration(attribute="travel_time_close", timeout=300)
            await _turns()
            if reported:
                await _confirm(cover, "switch.button")
            with pytest.raises(HomeAssistantError, match="nothing was measured"):
                await cover.stop_calibration()
            await asyncio.sleep(0.3)

        assert len(_taps(cover, "switch.button")) == 1
        assert relay_calls(cover)[-1] == ("turn_off", "switch.button")
        if reported:
            assert cover._phase is Phase.MOVING_UP
            assert cover.is_opening
        else:
            assert cover._phase is Phase.AT_CLOSED
            assert cover.current_cover_position == 0

    @pytest.mark.asyncio
    @pytest.mark.parametrize("ons", [1, 2])
    async def test_finish_with_every_press_reported_records_the_limit(
        self, make_cover, no_settle, ons
    ):
        """Echoes still owed from before kept the report from confirming."""
        cover = _button(make_cover, Phase.AT_CLOSED)
        cover._mark_switch_pending("switch.button", 3)
        with patch.object(cover_echo_filter, "RELAY_FEEDBACK_TIMEOUT", 5):
            await cover.start_calibration(attribute="travel_time_open", timeout=300)
            await asyncio.sleep(0.02)
            for _ in range(ons):
                await self._report(cover, datetime.now(UTC))
            assert not cover._calibration.feedback_wait.confirmed
            with pytest.raises(HomeAssistantError, match="nothing was measured"):
                await cover.stop_calibration()

        assert cover.current_cover_position == 100
        assert cover._phase is Phase.AT_OPEN
        assert _at_rest(cover)

    @pytest.mark.asyncio
    async def test_a_reload_while_finish_releases_the_button(self, make_cover):
        cover = _button(make_cover, Phase.STOPPED_AFTER_DOWN, pulse_time=0.5)
        with (
            patch.object(cover_echo_filter, "RELAY_FEEDBACK_TIMEOUT", 5),
            patch.object(cover_single_button_mode, "DIRECTION_CHANGE_DELAY", 0.1),
        ):
            await cover.start_calibration(attribute="travel_time_close", timeout=300)
            await _turns()
            finish = asyncio.create_task(cover.stop_calibration())
            await _turns()
            assert not finish.done()
            await cover.async_will_remove_from_hass()
            with pytest.raises(HomeAssistantError, match="No calibration in progress"):
                await finish

    def _unreported(self, make_cover, reports_off, **kwargs):
        """A button no confirmation is awaited from when it takes more presses."""
        if not reports_off:
            return _button(
                make_cover, Phase.STOPPED_AFTER_DOWN, relay_reports_off=False, **kwargs
            )
        cover = _button(make_cover, Phase.STOPPED_AFTER_DOWN, **kwargs)
        cover._wait_for_relay_feedback = False
        return cover

    @pytest.mark.asyncio
    @pytest.mark.parametrize("ended_by", ["finish", "timeout"])
    @pytest.mark.parametrize("reports_off", [True, False])
    @pytest.mark.parametrize("presses", [1, 2, 3])
    async def test_an_end_with_no_confirmation_awaited_sends_no_more(
        self, make_cover, reports_off, ended_by, presses
    ):
        """What the presses sent left the motor doing is what is recorded."""
        cover = self._unreported(make_cover, reports_off)
        gap = 0.2
        timeout = 300 if ended_by == "finish" else gap * (presses - 0.5)
        with patch.object(cover_single_button_mode, "DIRECTION_CHANGE_DELAY", gap):
            await cover.start_calibration(
                attribute="travel_time_close", timeout=timeout
            )
            assert cover._calibration.feedback_wait is None
            async with asyncio.timeout(2):
                while len(_taps(cover, "switch.button")) < presses:
                    await asyncio.sleep(0.005)
            await asyncio.sleep(0.02)
            if ended_by == "finish":
                await cover.stop_calibration()
            else:
                await asyncio.wait([cover._calibration.timeout_task], timeout=2)
            await asyncio.sleep(gap * 1.5)

        assert cover._calibration is None
        assert len(_taps(cover, "switch.button")) == presses
        if presses == 1:
            assert cover._phase is Phase.MOVING_UP
            assert cover.is_opening
        elif presses == 2:
            assert cover._phase is Phase.STOPPED_AFTER_UP
            assert cover.current_cover_position is None
            assert _at_rest(cover)
        else:
            assert cover._phase is Phase.AT_CLOSED
            assert cover.current_cover_position == 0
            assert _at_rest(cover)

    @pytest.mark.asyncio
    async def test_a_close_after_finishing_just_stopped_rests_first(self, make_cover):
        """The presses sent ran the motor up and stopped it."""
        cover = self._unreported(make_cover, True, pulse_time=0.3)
        with patch.object(cover_single_button_mode, "DIRECTION_CHANGE_DELAY", 0.05):
            await cover.start_calibration(attribute="travel_time_close", timeout=300)
            async with asyncio.timeout(5):
                while cover._phase is not Phase.STOPPED_AFTER_UP:
                    await asyncio.sleep(0.01)
            await cover.stop_calibration()
        assert cover._phase is Phase.STOPPED_AFTER_UP
        with (
            patch.object(cover_base, "DIRECTION_CHANGE_DELAY", 60),
            patch.object(cover, "_direction_change_delay", AsyncMock()) as rest,
        ):
            await cover.async_close_cover()
            await cover.async_will_remove_from_hass()

        rest.assert_awaited_once()

    @pytest.mark.asyncio
    @pytest.mark.parametrize("ended_by", ["finish", "timeout"])
    @pytest.mark.parametrize("reports_off", [True, False])
    async def test_an_end_after_the_motor_reached_its_limit_leaves_it_there(
        self, make_cover, reports_off, ended_by
    ):
        """The motor has run since the press, not since the calibration ended."""
        cover = self._unreported(
            make_cover, reports_off, **dict.fromkeys(TRAVEL_TIMES, 0.1)
        )
        timeout = 300 if ended_by == "finish" else 0.3
        with patch.object(cover_single_button_mode, "DIRECTION_CHANGE_DELAY", 5):
            await cover.start_calibration(
                attribute="travel_time_close", timeout=timeout
            )
            if ended_by == "finish":
                await asyncio.sleep(0.3)
                await cover.stop_calibration()
            else:
                await asyncio.wait([cover._calibration.timeout_task], timeout=2)
            assert cover._phase is Phase.AT_OPEN
            assert cover.current_cover_position == 100
            cover.hass.services.async_call.reset_mock()
            await cover.async_stop_cover()
            await _turns()

        assert _taps(cover, "switch.button") == []

    @pytest.mark.asyncio
    async def test_finish_while_the_timeout_releases_the_button(self, make_cover):
        """Finish takes over, and what it records is not lost."""
        cover = self._unreported(make_cover, True, pulse_time=0.5)
        with patch.object(cover_single_button_mode, "DIRECTION_CHANGE_DELAY", 0.1):
            await cover.start_calibration(attribute="travel_time_close", timeout=0.02)
            await asyncio.sleep(0.06)
            assert cover._press_task is None
            assert cover._calibration is not None
            result = await cover.stop_calibration()

        assert result["attribute"] == "travel_time_close"
        assert cover._calibration is None
        assert cover.is_opening

    @pytest.mark.asyncio
    @pytest.mark.parametrize("ended_by", ["finish", "timeout"])
    async def test_a_close_while_the_button_is_released_is_tracked(
        self, make_cover, ended_by
    ):
        cover = self._unreported(make_cover, True, pulse_time=0.5)
        with patch.object(cover_single_button_mode, "DIRECTION_CHANGE_DELAY", 0.1):
            await cover.start_calibration(
                attribute="travel_time_open",
                timeout=300 if ended_by == "finish" else 0.02,
            )
            calibration = cover._calibration
            # What a startup-delay test sets aside.
            calibration.saved_startup_delay = 1.5
            await _turns()
            if ended_by == "finish":
                ending = asyncio.create_task(cover.stop_calibration())
                await _turns()
            else:
                ending = calibration.timeout_task
                await asyncio.sleep(0.06)
            assert cover._press_task is None
            assert not ending.done()
            await cover.async_close_cover()
            await asyncio.wait([ending], timeout=2)

            if ended_by == "finish":
                with pytest.raises(HomeAssistantError, match="No calibration"):
                    ending.result()
            assert cover._calibration is None
            assert cover._travel_startup_delay == 1.5
            assert cover.is_closing
            assert cover._travel_motor_direction is not None
            assert cover.current_cover_position <= 50
            await cover.async_will_remove_from_hass()

    @pytest.mark.asyncio
    async def test_an_ended_timeout_leaves_the_next_calibration_alone(self, make_cover):
        cover = self._unreported(make_cover, True, pulse_time=0.5)
        with patch.object(cover_single_button_mode, "DIRECTION_CHANGE_DELAY", 0.1):
            await cover.start_calibration(attribute="travel_time_open", timeout=0.02)
            timeout = cover._calibration.timeout_task
            await asyncio.sleep(0.06)
            assert not timeout.done()
            await cover.stop_calibration()
            await cover.start_calibration(attribute="travel_time_close", timeout=300)
            started = cover._calibration
            await asyncio.wait([timeout], timeout=2)

            assert started is not None
            assert cover._calibration is started
            await cover.async_will_remove_from_hass()

    @pytest.mark.asyncio
    async def test_a_motor_already_at_its_limit_is_not_restarted(
        self, make_cover, no_settle
    ):
        cover = _button(
            make_cover, Phase.STOPPED_AFTER_DOWN, **dict.fromkeys(TRAVEL_TIMES, 0.1)
        )
        with patch.object(cover_echo_filter, "RELAY_FEEDBACK_TIMEOUT", 0.4):
            await cover.async_close_cover()
            await asyncio.sleep(0.05)
            await self._report(cover, datetime.now(UTC))
            cover.hass.services.async_call.reset_mock()
            await asyncio.wait_for(cover.async_stop_cover(), 2)
            await _turns()

        assert _taps(cover, "switch.button") == []
        assert cover._phase is Phase.AT_OPEN
        assert cover.current_cover_position == 100

    @pytest.mark.asyncio
    async def test_a_report_before_the_wait_has_run_counts(self, make_cover, no_settle):
        cover = _button(make_cover, Phase.AT_CLOSED, 0)
        await cover.async_open_cover()
        await self._report(cover, datetime.now(UTC))
        await _turns()
        await _until_given_up(cover)

        assert cover._phase is Phase.MOVING_UP
        assert cover.is_opening


class TestCalibrationTiming:
    @pytest.mark.asyncio
    async def test_an_on_accepted_at_the_timeout_is_timed_from_the_on(self, make_cover):
        cover = _make(make_cover, "switch", 0)
        with patch.object(cover_echo_filter, "RELAY_FEEDBACK_TIMEOUT", 0.4):
            await cover.start_calibration(attribute="travel_time_open", timeout=300)
            await asyncio.sleep(0.05)
            now = datetime.now(UTC)
            switched = time.monotonic()
            for old, new in (("off", "unavailable"), ("unavailable", "on")):
                await cover._async_switch_state_changed(
                    _echo_event("switch.open", old, new, now)
                )
            await asyncio.wait([cover._calibration.feedback_wait.task], timeout=2)

        assert cover._calibration.started_at == pytest.approx(switched, abs=0.05)

    @pytest.mark.asyncio
    async def test_a_calibration_that_times_out_stops_waiting(self, make_cover):
        """Its wait must not pick up the next calibration's report."""
        cover = _make(make_cover, "switch", 0)
        with patch.object(cover_echo_filter, "RELAY_FEEDBACK_TIMEOUT", 0.2):
            await cover.start_calibration(attribute="travel_time_open", timeout=0.01)
            old_wait = cover._calibration.feedback_wait.task
            await asyncio.sleep(0.03)
            assert cover._calibration is None
            assert cover._feedback_wait is None
            await cover.start_calibration(attribute="travel_time_open", timeout=300)
            await asyncio.sleep(0)
            now = datetime.now(UTC)
            for old, new in (("off", "unavailable"), ("unavailable", "on")):
                await cover._async_switch_state_changed(
                    _echo_event("switch.open", old, new, now)
                )
            cover._calibration.started_at = untouched = -1.0
            await asyncio.wait([old_wait], timeout=2)

        assert cover._calibration.started_at == untouched
