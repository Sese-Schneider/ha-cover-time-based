"""A lost command under wait_for_relay_feedback, against a real Home Assistant.

The relays are input_booleans. With the ``relays`` fixture their
``homeassistant.turn_on`` can be dropped on the way, so a wall press made just
after the cover gives up is a real state change judged by the real echo filter;
without it the real service drives them.
"""

from __future__ import annotations

import asyncio
from unittest.mock import patch

import pytest
from homeassistant.core import HomeAssistant
from homeassistant.helpers.entity_component import DATA_INSTANCES

from custom_components.cover_time_based import cover_echo_filter
from tests.ha_harness import MockConfigEntry

from .conftest import DOMAIN

OPEN = "input_boolean.open_switch"
CLOSE = "input_boolean.close_switch"
COVER = "cover.test_cover"


class LossyRelays:
    """Delivers relay commands to the input_booleans unless told to drop them."""

    def __init__(self, hass: HomeAssistant) -> None:
        self.hass = hass
        self.dropping = False
        self.sent: list[tuple[str, str]] = []
        for service in ("turn_on", "turn_off"):
            hass.services.async_register("homeassistant", service, self._handle)

    async def _handle(self, call):
        ids = call.data["entity_id"]
        for entity_id in [ids] if isinstance(ids, str) else ids:
            self.sent.append((call.service, entity_id))
            if not self.dropping:
                await self.press(entity_id, call.service)

    async def press(self, entity_id, service="turn_on"):
        await self.hass.services.async_call(
            "input_boolean", service, {"entity_id": entity_id}, blocking=True
        )


@pytest.fixture
async def relays(hass, setup_input_booleans):
    return LossyRelays(hass)


@pytest.fixture
async def make_cover(hass, setup_input_booleans):
    entries = []

    async def _make(**options):
        base = {
            "control_mode": "switch",
            "open_switch_entity_id": OPEN,
            "close_switch_entity_id": CLOSE,
            "stop_switch_entity_id": "input_boolean.stop_switch",
            "travel_time_open": 10.0,
            "travel_time_close": 10.0,
            "endpoint_runon_time": 0,
            "pulse_time": 0.1,
            "wait_for_relay_feedback": True,
            **options,
        }
        entry = MockConfigEntry(
            domain=DOMAIN, version=2, title="Test Cover", data={}, options=base
        )
        entry.add_to_hass(hass)
        await hass.config_entries.async_setup(entry.entry_id)
        await hass.async_block_till_done()
        entries.append(entry)
        cover = next(
            e
            for e in hass.data[DATA_INSTANCES]["cover"].entities
            if e.entity_id == COVER
        )
        await cover.set_known_position(position=50)
        return cover

    yield _make

    for entry in entries:
        await hass.config_entries.async_unload(entry.entry_id)
    await hass.async_block_till_done()


@pytest.mark.parametrize(
    "options",
    [
        {"control_mode": "switch"},
        {"control_mode": "toggle"},
        {"control_mode": "toggle_opposite"},
        {"control_mode": "toggle_any"},
        {"control_mode": "pulse"},
        {"control_mode": "toggle", "release_relay_after_pulse": True},
        {"control_mode": "toggle_opposite", "release_relay_after_pulse": True},
        {"control_mode": "toggle_any", "release_relay_after_pulse": True},
    ],
    ids=lambda o: "-".join(str(v) for v in o.values()),
)
async def test_a_wall_press_just_after_giving_up_is_followed(
    hass, make_cover, relays, options
):
    cover = await make_cover(**options)
    relays.dropping = True
    with patch.object(cover_echo_filter, "RELAY_FEEDBACK_TIMEOUT", 0.3):
        await hass.services.async_call(
            "cover", "open_cover", {"entity_id": COVER}, blocking=True
        )
        assert ("turn_on", OPEN) in relays.sent
        while cover._startup_delay_task is not None:
            await asyncio.sleep(0.01)
    await hass.async_block_till_done()
    state = hass.states.get(COVER)
    assert state.attributes["current_position"] == 50
    assert state.state == "open"

    relays.dropping = False
    await relays.press(OPEN)
    await hass.async_block_till_done()

    assert cover.is_opening
    await cover.async_stop_cover()
    await asyncio.sleep(0.15)


@pytest.mark.parametrize("mode", ["switch", "toggle", "toggle_opposite", "pulse"])
async def test_a_report_after_a_reload_is_followed(hass, make_cover, relays, mode):
    """The reload saves the position unchanged; the late report then moves it."""
    cover = await make_cover(control_mode=mode)
    relays.dropping = True
    await hass.services.async_call(
        "cover", "open_cover", {"entity_id": COVER}, blocking=True
    )
    assert ("turn_on", OPEN) in relays.sent
    entry = hass.config_entries.async_entries(DOMAIN)[0]
    await hass.config_entries.async_reload(entry.entry_id)
    await hass.async_block_till_done()
    reloaded = next(
        e for e in hass.data[DATA_INSTANCES]["cover"].entities if e.entity_id == COVER
    )
    assert reloaded is not cover
    assert reloaded.current_cover_position == 50

    relays.dropping = False
    await relays.press(OPEN)
    await hass.async_block_till_done()

    assert reloaded.is_opening
    await reloaded.async_stop_cover()
    await asyncio.sleep(0.15)


PROMPT_MODES = ["switch", "toggle", "toggle_opposite", "pulse", "single_button"]


async def _within_a_second(condition):
    async with asyncio.timeout(1):
        while not condition():
            await asyncio.sleep(0.01)


@pytest.mark.parametrize("mode", PROMPT_MODES)
async def test_a_prompt_report_starts_the_move(hass, make_cover, mode):
    """The wait opens only after the command is sent, and these relays report at
    once: nothing may let the report in between, where it would be missed."""
    cover = await make_cover(control_mode=mode)
    await cover.set_known_position(position=0)
    await hass.services.async_call(
        "cover", "open_cover", {"entity_id": COVER}, blocking=True
    )

    await _within_a_second(lambda: cover.is_opening)
    await cover.async_stop_cover()
    await asyncio.sleep(0.15)


@pytest.mark.parametrize("mode", PROMPT_MODES)
async def test_a_prompt_report_confirms_a_calibration(hass, make_cover, mode):
    cover = await make_cover(control_mode=mode)
    await cover.set_known_position(position=0)
    await cover.start_calibration(attribute="travel_time_open", timeout=300)
    wait = cover._calibration.feedback_wait

    await _within_a_second(lambda: wait.confirmed)
    await cover.stop_calibration(cancel=True)
    await asyncio.sleep(0.15)
