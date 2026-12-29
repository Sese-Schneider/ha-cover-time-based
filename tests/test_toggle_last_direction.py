"""Tests for last-direction memory and CoverTimeBased.async_toggle."""

from unittest.mock import AsyncMock, MagicMock, patch

import pytest

from custom_components.cover_time_based.cover import CONTROL_MODE_SWITCH


class TestAsyncToggleDefaultDisabled:
    """When toggle_reverses_last_direction is off (default), HA's default toggle runs."""

    @pytest.mark.asyncio
    async def test_default_is_false_and_delegates_to_super(self, make_cover):
        cover = make_cover(
            control_mode=CONTROL_MODE_SWITCH,
            travel_time_close=10.0,
            travel_time_open=10.0,
        )
        assert cover.extra_state_attributes["toggle_reverses_last_direction"] is False

        # Stopped at 60% after closing: with option off, default HA toggle closes
        cover.travel_calc.set_position(60)
        cover._last_direction = "closing"
        with patch.object(cover, "async_write_ha_state"):
            await cover.async_toggle()
        assert cover.is_closing


class TestAsyncToggleReversesLastDirection:
    """With toggle_reverses_last_direction on, toggle stops or reverses last direction."""

    @pytest.mark.asyncio
    async def test_toggle_stops_when_opening_then_closes(self, make_cover):
        cover = make_cover(
            control_mode=CONTROL_MODE_SWITCH,
            travel_time_close=10.0,
            travel_time_open=10.0,
            toggle_reverses_last_direction=True,
        )
        assert cover.extra_state_attributes["toggle_reverses_last_direction"] is True
        cover.travel_calc.set_position(0)

        with patch.object(cover, "async_write_ha_state"):
            # Closed -> toggle opens
            await cover.async_toggle()
            assert cover.is_opening
            assert cover._last_direction == "opening"
            assert cover.extra_state_attributes["last_direction"] == "opening"

            # Simulate mid-travel stop via toggle
            cover.travel_calc.set_position(40)
            cover.travel_calc.start_travel_up()
            await cover.async_toggle()
            assert not cover.is_opening
            assert not cover.is_closing
            assert cover._last_direction == "opening"

            # Stopped at 40% after opening -> toggle closes
            cover.travel_calc.set_position(40)
            await cover.async_toggle()
            assert cover.is_closing
            assert cover._last_direction == "closing"
            assert cover.extra_state_attributes["last_direction"] == "closing"

    @pytest.mark.asyncio
    async def test_toggle_stops_when_closing_then_opens(self, make_cover):
        cover = make_cover(
            control_mode=CONTROL_MODE_SWITCH,
            travel_time_close=10.0,
            travel_time_open=10.0,
            toggle_reverses_last_direction=True,
        )
        cover.travel_calc.set_position(100)

        with patch.object(cover, "async_write_ha_state"):
            # Fully open -> toggle closes
            await cover.async_toggle()
            assert cover.is_closing
            assert cover._last_direction == "closing"

            # Simulate mid-travel stop via toggle
            cover.travel_calc.set_position(60)
            cover.travel_calc.start_travel_down()
            await cover.async_toggle()
            assert not cover.is_closing
            assert cover._last_direction == "closing"

            # Stopped at 60% after closing -> toggle opens
            cover.travel_calc.set_position(60)
            await cover.async_toggle()
            assert cover.is_opening
            assert cover._last_direction == "opening"

    @pytest.mark.asyncio
    async def test_toggle_at_endpoints_moves_away_from_limit(self, make_cover):
        cover = make_cover(
            control_mode=CONTROL_MODE_SWITCH,
            toggle_reverses_last_direction=True,
        )

        with patch.object(cover, "async_write_ha_state"):
            # At 0%, even if last_direction is opening, toggle must open
            cover.travel_calc.set_position(0)
            cover._last_direction = "opening"
            await cover.async_toggle()
            assert cover.is_opening

            # Stop and set to 100%, even if last_direction is closing, toggle must close
            await cover.async_stop_cover()
            cover.travel_calc.set_position(100)
            cover._last_direction = "closing"
            await cover.async_toggle()
            assert cover.is_closing


class TestLastDirectionPersistence:
    """last_direction is persisted in PositionStore and restored on startup."""

    @pytest.mark.asyncio
    async def test_stop_persists_last_direction(self, make_cover, _mock_position_store):
        cover = make_cover(
            control_mode=CONTROL_MODE_SWITCH,
            travel_time_close=10.0,
            travel_time_open=10.0,
        )
        cover.travel_calc.set_position(100)

        with patch.object(cover, "async_write_ha_state"):
            await cover.async_close_cover()
            await cover.async_stop_cover()

        saved_data = _mock_position_store.async_save.await_args.args[1]
        assert saved_data["last_direction"] == "closing"

    @pytest.mark.asyncio
    async def test_restores_last_direction_from_position_store(
        self, make_cover, _mock_position_store
    ):
        _mock_position_store.async_get = AsyncMock(
            return_value={"position": 50, "last_direction": "closing"}
        )
        cover = make_cover(
            control_mode=CONTROL_MODE_SWITCH,
            toggle_reverses_last_direction=True,
        )

        with patch(
            "custom_components.cover_time_based.cover_base.async_track_state_change_event"
        ):
            await cover.async_added_to_hass()

        assert cover.travel_calc.current_position() == 50
        assert cover._last_direction == "closing"

        # Toggle after restart should open (opposite of restored "closing")
        with patch.object(cover, "async_write_ha_state"):
            await cover.async_toggle()
        assert cover.is_opening

    @pytest.mark.asyncio
    async def test_restores_last_direction_from_restore_entity_fallback(
        self, make_cover, _mock_position_store
    ):
        _mock_position_store.async_get = AsyncMock(return_value=None)
        old_state = MagicMock()
        old_state.attributes = {
            "current_position": 50,
            "last_direction": "closing",
        }
        cover = make_cover(control_mode=CONTROL_MODE_SWITCH)
        cover.async_get_last_state = AsyncMock(return_value=old_state)

        with patch(
            "custom_components.cover_time_based.cover_base.async_track_state_change_event"
        ):
            await cover.async_added_to_hass()

        assert cover.travel_calc.current_position() == 50
        assert cover._last_direction == "closing"
