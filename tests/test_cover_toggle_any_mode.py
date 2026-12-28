"""Tests for ToggleAnyModeCover.

Either-button hardware halts a moving cover with a pulse on EITHER direction
relay, and never reverses on that pulse: changing direction takes two presses.
"""

import itertools
from unittest.mock import AsyncMock, MagicMock, patch

import pytest

from custom_components.cover_time_based.const import CONTROL_MODE_TOGGLE_ANY
from tests.helpers import stub_switches

OPEN, CLOSE = "switch.open", "switch.close"
TILT_OPEN, TILT_CLOSE = "switch.tilt_open", "switch.tilt_close"

SHARED_MOTOR_TILT = {
    "tilt_mode": "inline",
    "tilt_time_close": 5.0,
    "tilt_time_open": 5.0,
}

DUAL_MOTOR_TILT = {
    "tilt_mode": "dual_motor",
    "tilt_time_close": 5.0,
    "tilt_time_open": 5.0,
    "tilt_open_switch": TILT_OPEN,
    "tilt_close_switch": TILT_CLOSE,
}


@pytest.fixture
def cover(make_cover):
    """An either-button cover parked halfway, with all relays off."""
    return _halfway(make_cover)


def _halfway(make_cover, **config):
    cover = make_cover(control_mode=CONTROL_MODE_TOGGLE_ANY, **config)
    stub_switches(cover)
    cover.travel_calc.set_position(50)
    if config:
        cover.tilt_calc.set_position(50)
    # Presses follow each other instantly here; the debounce is tested elsewhere.
    cover._EXTERNAL_TOGGLE_DEBOUNCE = 0
    return cover


@pytest.fixture(autouse=True)
def _instant():
    """Skip the direction-change gap and the state writes."""
    base = "custom_components.cover_time_based.cover_base"
    with (
        patch(f"{base}.sleep", new_callable=AsyncMock),
        patch(f"{base}.CoverTimeBased.async_write_ha_state"),
    ):
        yield


async def _edge(cover, entity_id, old="off", new="on"):
    """Report a relay edge the integration did not cause."""
    states = [MagicMock(state=state, attributes={}) for state in (old, new)]
    event = MagicMock()
    event.data = {
        "entity_id": entity_id,
        "old_state": states[0],
        "new_state": states[1],
    }
    await cover._async_switch_state_changed(event)


def _pulses(cover):
    """The relays turned on by the integration, in order."""
    return [
        c.args[2]["entity_id"]
        for c in cover.hass.services.async_call.call_args_list
        if c.args[1] == "turn_on"
    ]


class TestWallPress:
    @pytest.mark.parametrize(
        ("start", "press"), itertools.product((OPEN, CLOSE), repeat=2)
    )
    async def test_any_press_while_moving_stops(self, cover, start, press):
        """Neither direction continues nor reverses the movement."""
        await _edge(cover, start)
        assert cover.travel_calc.is_traveling()

        await _edge(cover, press)

        assert not cover.travel_calc.is_traveling()
        assert _pulses(cover) == [], "the press already reached the motor"

    @pytest.mark.parametrize(("press", "target"), [(OPEN, 100), (CLOSE, 0)])
    async def test_press_from_idle_starts_that_way(self, cover, press, target):
        await _edge(cover, press)

        assert cover.travel_calc._travel_to_position == target
        assert _pulses(cover) == []

    async def test_second_opposite_press_reverses(self, cover):
        await _edge(cover, OPEN)
        await _edge(cover, CLOSE)
        await _edge(cover, CLOSE)

        assert cover.travel_calc.is_closing()

    async def test_three_quick_presses_leave_the_cover_moving(self, cover):
        for _ in range(3):
            await _edge(cover, OPEN)

        assert cover.travel_calc.is_opening()

    async def test_relay_release_is_not_a_press(self, cover):
        await _edge(cover, OPEN)
        await _edge(cover, OPEN, old="on", new="off")

        assert cover.travel_calc.is_opening()

    async def test_unrelated_entity_is_ignored(self, cover):
        await cover._handle_external_state_change("switch.other", "off", "on")

        assert not cover.travel_calc.is_traveling()


class TestHomeAssistantCommands:
    @pytest.mark.parametrize(
        ("command", "relay"),
        [("async_open_cover", OPEN), ("async_close_cover", CLOSE)],
    )
    async def test_stop_pulses_the_driving_relay_again(self, cover, command, relay):
        await getattr(cover, command)()
        await cover.async_stop_cover()

        assert _pulses(cover) == [relay, relay]
        assert not cover.travel_calc.is_traveling()

    async def test_reversal_stops_first(self, cover):
        await cover.async_open_cover()
        await cover.async_close_cover()

        assert _pulses(cover) == [OPEN, OPEN, CLOSE]
        assert cover.travel_calc.is_closing()

    async def test_stop_when_idle_sends_nothing(self, cover):
        """A pulse on a stopped motor would start it."""
        await cover.async_stop_cover()

        assert cover.hass.services.async_call.call_args_list == []

    async def test_stop_after_a_wall_press_started_the_move(self, cover):
        await _edge(cover, CLOSE)
        await cover.async_stop_cover()

        assert _pulses(cover) == [CLOSE]


class TestTilt:
    @pytest.mark.parametrize("press", [OPEN, CLOSE])
    async def test_press_during_a_shared_motor_tilt_stops(self, make_cover, press):
        """The travel motor drives the slats, so the press halted it."""
        cover = _halfway(make_cover, **SHARED_MOTOR_TILT)
        await cover.async_close_cover_tilt()
        assert cover.tilt_calc.is_traveling()
        cover._pending_switch.clear()  # our own pulse has been echoed

        await _edge(cover, press)

        assert not cover.tilt_calc.is_traveling()
        assert not cover.travel_calc.is_traveling()

    @pytest.mark.parametrize("press", [TILT_OPEN, TILT_CLOSE])
    async def test_either_tilt_press_stops_a_tilt_motor(self, make_cover, press):
        cover = _halfway(make_cover, **DUAL_MOTOR_TILT)
        cover.travel_calc.set_position(0)
        await _edge(cover, TILT_OPEN)
        assert cover.tilt_calc.is_traveling()

        await _edge(cover, press)

        assert not cover.tilt_calc.is_traveling()

    async def test_travel_press_with_only_the_tilt_motor_running_moves(
        self, make_cover
    ):
        """The travel motor is idle, so the press started it.

        The slats are off their safe position, so the move is tracked as pending
        until they get there; a stop would have dropped it.
        """
        cover = _halfway(make_cover, **DUAL_MOTOR_TILT)
        cover.travel_calc.set_position(0)
        await _edge(cover, TILT_OPEN)

        await _edge(cover, OPEN)

        assert cover._pending_travel_target == 100
