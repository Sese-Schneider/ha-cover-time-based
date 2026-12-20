"""A relay that never confirms: the cover must not be tracked as moving (#231).

With ``wait_for_relay_feedback`` on, a command whose relay never reports
switching on is taken as lost. The position stays where it was, nothing is left
waiting for a report that will not come, and no stop is tapped at a motor that
never started.
"""

import asyncio
import logging
from datetime import UTC, datetime
from unittest.mock import AsyncMock, patch

import pytest
from homeassistant.exceptions import HomeAssistantError

from custom_components.cover_time_based import (
    const,
    cover_base,
    cover_echo_filter,
    cover_single_button_mode,
)
from custom_components.cover_time_based.single_button_cycle import Phase
from tests.helpers import relay_calls, stub_switches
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
RELAY_MODES = ("switch", "toggle", "toggle_opposite", "pulse")
TOGGLE_MODES = ("toggle", "toggle_opposite")
# The relay a stop taps while the tilt motor closes.
TILT_STOP_TAP = {"toggle": "switch.tilt_close", "toggle_opposite": "switch.tilt_open"}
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
    assert cover._feedback_wait_entity is not None, "the move must be parked"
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
        cover = _make(make_cover, mode)
        with patch.object(cover_echo_filter, "RELAY_FEEDBACK_TIMEOUT", 0.6):
            await cover.async_open_cover()
            await asyncio.sleep(0.55)
            await _confirm(cover, "switch.open")

        assert cover.is_opening
        assert cover.current_cover_position == 50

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
                tilt_time_open=3,
                tilt_time_close=3,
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
        assert cover._feedback_wait_entity is not None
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
    async def test_a_confirmed_redrive_is_not_undone_by_a_later_stop(self, make_cover):
        cover = _make(make_cover, "switch", 0, force_endpoint_redrive=True)
        await cover.async_close_cover()
        await asyncio.sleep(0)
        await _confirm(cover, "switch.close")
        assert cover.is_closing
        await cover.async_stop_cover()

        assert cover.current_cover_position >= 98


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
        with patch.object(cover_single_button_mode, "DIRECTION_CHANGE_DELAY", 0.05):
            cover = _button(make_cover, Phase.STOPPED_AFTER_DOWN, pulse_time=0.05)
            await cover.async_close_cover()
            await asyncio.sleep(0)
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
            patch.object(cover_echo_filter, "RELAY_FEEDBACK_TIMEOUT", 0.1),
            patch.object(cover_single_button_mode, "DIRECTION_CHANGE_DELAY", 0.02),
        ):
            await cover.async_close_cover()
            await _until_given_up(cover)
            if not lost:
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
    async def test_the_end_is_shown_though_the_release_fails(self, make_cover):
        cover = await self._start(make_cover)
        shown = []
        cover.async_write_ha_state.side_effect = lambda: shown.append(
            cover.extra_state_attributes
        )
        task = cover._calibration.feedback_task
        cover.hass.services.async_call.side_effect = HomeAssistantError("offline")
        await asyncio.wait([task])

        assert isinstance(task.exception(), HomeAssistantError)
        assert shown[-1]["calibration_unconfirmed_relay"] == "switch.open"
        assert "calibration_active" not in shown[-1]
