"""Tests for cover factory and YAML config parsing in cover.py."""

from unittest.mock import MagicMock, patch

import pytest
import voluptuous as vol

from custom_components.cover_time_based.cover import (
    CONF_CLOSE_SWITCH_ENTITY_ID,
    CONF_CONTROL_MODE,
    CONF_COVER_ENTITY_ID,
    CONF_DEFAULTS,
    CONF_DEVICES,
    CONF_DIRECTION_CHANGE_DELAY,
    CONF_ENDPOINT_RUNON_TIME,
    CONF_INPUT_MODE,
    CONF_IS_BUTTON,
    CONF_MIN_MOVEMENT_TIME,
    CONF_OPEN_SWITCH_ENTITY_ID,
    CONF_PULSE_TIME,
    CONF_RELAY_REPORTS_OFF,
    CONF_REVERSE_ON_OPPOSITE_COMMAND,
    CONF_SKIP_STOP_WHEN_IDLE,
    CONF_STOP_SWITCH_ENTITY_ID,
    CONF_TILT_STARTUP_DELAY,
    CONF_TILT_TIME_CLOSE,
    CONF_TILT_TIME_OPEN,
    CONF_TILTING_TIME_DOWN,
    CONF_TILTING_TIME_UP,
    CONF_TRAVEL_DELAY_AT_END,
    CONF_TRAVEL_MOVES_WITH_TILT,
    CONF_TRAVEL_STARTUP_DELAY,
    CONF_TRAVEL_TIME_CLOSE,
    CONF_TRAVEL_TIME_OPEN,
    CONF_TRAVELLING_TIME_DOWN,
    CONF_TRAVELLING_TIME_UP,
    CONF_WAIT_FOR_RELAY_FEEDBACK,
    CONTROL_MODE_PULSE,
    CONTROL_MODE_SINGLE_BUTTON,
    CONTROL_MODE_SWITCH,
    CONTROL_MODE_TOGGLE,
    CONTROL_MODE_TOGGLE_ANY,
    CONTROL_MODE_TOGGLE_OPPOSITE,
    CONTROL_MODE_WRAPPED,
    DEFAULTS_SCHEMA,
    PLATFORM_SCHEMA,
    _create_cover_from_options,
    _resolve_tilt_strategy,
    devices_from_config,
)
from custom_components.cover_time_based.cover_pulse_mode import PulseModeCover
from custom_components.cover_time_based.cover_single_button_mode import (
    SingleButtonModeCover,
)
from custom_components.cover_time_based.cover_switch_mode import SwitchModeCover
from custom_components.cover_time_based.cover_toggle_any_mode import ToggleAnyModeCover
from custom_components.cover_time_based.cover_toggle_mode import ToggleModeCover
from custom_components.cover_time_based.cover_toggle_opposite_mode import (
    ToggleOppositeModeCover,
)
from custom_components.cover_time_based.cover_wrapped import WrappedCoverTimeBased
from custom_components.cover_time_based.tilt_strategies import (
    DualMotorTilt,
    InlineTilt,
    SequentialCloseTilt,
    SequentialOpenTilt,
)

# ===================================================================
# _create_cover_from_options
# ===================================================================


class TestCreateCoverFromOptions:
    """Test the factory function for creating cover subclasses."""

    def test_creates_switch_mode_cover(self):
        cover = _create_cover_from_options(
            {
                CONF_CONTROL_MODE: CONTROL_MODE_SWITCH,
                CONF_OPEN_SWITCH_ENTITY_ID: "switch.open",
                CONF_CLOSE_SWITCH_ENTITY_ID: "switch.close",
            },
            device_id="test",
            name="Test",
        )
        assert isinstance(cover, SwitchModeCover)

    def test_creates_pulse_mode_cover(self):
        cover = _create_cover_from_options(
            {
                CONF_CONTROL_MODE: CONTROL_MODE_PULSE,
                CONF_OPEN_SWITCH_ENTITY_ID: "switch.open",
                CONF_CLOSE_SWITCH_ENTITY_ID: "switch.close",
                CONF_PULSE_TIME: 0.5,
            },
            device_id="test",
            name="Test",
        )
        assert isinstance(cover, PulseModeCover)

    def test_creates_toggle_mode_cover(self):
        cover = _create_cover_from_options(
            {
                CONF_CONTROL_MODE: CONTROL_MODE_TOGGLE,
                CONF_OPEN_SWITCH_ENTITY_ID: "switch.open",
                CONF_CLOSE_SWITCH_ENTITY_ID: "switch.close",
                CONF_PULSE_TIME: 0.5,
            },
            device_id="test",
            name="Test",
        )
        assert isinstance(cover, ToggleModeCover)
        # Default: relay is trusted to report its own OFF.
        assert cover._relay_reports_off is True

    def test_toggle_mode_relay_reports_off_from_options(self):
        cover = _create_cover_from_options(
            {
                CONF_CONTROL_MODE: CONTROL_MODE_TOGGLE,
                CONF_OPEN_SWITCH_ENTITY_ID: "switch.open",
                CONF_CLOSE_SWITCH_ENTITY_ID: "switch.close",
                CONF_RELAY_REPORTS_OFF: False,
            },
            device_id="test",
            name="Test",
        )
        assert isinstance(cover, ToggleModeCover)
        assert cover._relay_reports_off is False

    def test_creates_toggle_opposite_mode_cover(self):
        cover = _create_cover_from_options(
            {
                CONF_CONTROL_MODE: CONTROL_MODE_TOGGLE_OPPOSITE,
                CONF_OPEN_SWITCH_ENTITY_ID: "switch.open",
                CONF_CLOSE_SWITCH_ENTITY_ID: "switch.close",
            },
            device_id="test",
            name="Test",
        )
        assert isinstance(cover, ToggleOppositeModeCover)
        assert cover._relay_reports_off is True

    def test_toggle_opposite_relay_reports_off_from_options(self):
        cover = _create_cover_from_options(
            {
                CONF_CONTROL_MODE: CONTROL_MODE_TOGGLE_OPPOSITE,
                CONF_OPEN_SWITCH_ENTITY_ID: "switch.open",
                CONF_CLOSE_SWITCH_ENTITY_ID: "switch.close",
                CONF_RELAY_REPORTS_OFF: False,
            },
            device_id="test",
            name="Test",
        )
        assert isinstance(cover, ToggleOppositeModeCover)
        assert cover._relay_reports_off is False

    def test_creates_toggle_any_mode_cover(self):
        cover = _create_cover_from_options(
            {
                CONF_CONTROL_MODE: CONTROL_MODE_TOGGLE_ANY,
                CONF_OPEN_SWITCH_ENTITY_ID: "switch.open",
                CONF_CLOSE_SWITCH_ENTITY_ID: "switch.close",
                CONF_RELAY_REPORTS_OFF: False,
            },
            device_id="test",
            name="Test",
        )
        assert isinstance(cover, ToggleAnyModeCover)
        assert cover._relay_reports_off is False

    def test_creates_wrapped_cover(self):
        cover = _create_cover_from_options(
            {
                CONF_CONTROL_MODE: CONTROL_MODE_WRAPPED,
                CONF_COVER_ENTITY_ID: "cover.inner",
            },
            device_id="test",
            name="Test",
        )
        assert isinstance(cover, WrappedCoverTimeBased)
        # Defaults: native set_position auto-detected (override off);
        # command-echo interpretation off.
        assert cover._force_time_based_position is False
        assert cover._reporting.state_is_command is False

    def test_wrapped_cover_force_time_based_position(self):
        from custom_components.cover_time_based.const import (
            CONF_FORCE_TIME_BASED_POSITION,
        )

        cover = _create_cover_from_options(
            {
                CONF_CONTROL_MODE: CONTROL_MODE_WRAPPED,
                CONF_COVER_ENTITY_ID: "cover.inner",
                CONF_FORCE_TIME_BASED_POSITION: True,
            },
            device_id="test",
            name="Test",
        )
        assert isinstance(cover, WrappedCoverTimeBased)
        assert cover._force_time_based_position is True

    def test_wrapped_cover_reports_command_not_endpoint_true(self):
        from custom_components.cover_time_based.const import (
            CONF_POSITION_REPORTING,
            POSITION_REPORTING_COMMAND_ECHO,
        )

        cover = _create_cover_from_options(
            {
                CONF_CONTROL_MODE: CONTROL_MODE_WRAPPED,
                CONF_COVER_ENTITY_ID: "cover.inner",
                CONF_POSITION_REPORTING: POSITION_REPORTING_COMMAND_ECHO,
            },
            device_id="test",
            name="Test",
        )
        assert isinstance(cover, WrappedCoverTimeBased)
        assert cover._reporting.state_is_command is True

    def test_wrapped_invert_threads_into_cover(self):
        from custom_components.cover_time_based.cover import CONF_INVERT

        cover = _create_cover_from_options(
            {
                CONF_CONTROL_MODE: CONTROL_MODE_WRAPPED,
                CONF_COVER_ENTITY_ID: "cover.real",
                CONF_INVERT: True,
            },
            device_id="d",
            name="n",
        )
        assert isinstance(cover, WrappedCoverTimeBased)
        assert cover._invert is True

    def test_wrapped_invert_defaults_false(self):
        cover = _create_cover_from_options(
            {
                CONF_CONTROL_MODE: CONTROL_MODE_WRAPPED,
                CONF_COVER_ENTITY_ID: "cover.real",
            },
            device_id="d",
            name="n",
        )
        assert cover._invert is False

    def test_defaults_to_switch_mode(self):
        """When control_mode is not specified, defaults to switch."""
        cover = _create_cover_from_options(
            {
                CONF_OPEN_SWITCH_ENTITY_ID: "switch.open",
                CONF_CLOSE_SWITCH_ENTITY_ID: "switch.close",
            },
            device_id="test",
            name="Test",
        )
        assert isinstance(cover, SwitchModeCover)

    def test_passes_common_params(self):
        cover = _create_cover_from_options(
            {
                CONF_CONTROL_MODE: CONTROL_MODE_SWITCH,
                CONF_OPEN_SWITCH_ENTITY_ID: "switch.open",
                CONF_CLOSE_SWITCH_ENTITY_ID: "switch.close",
                CONF_TRAVEL_TIME_CLOSE: 25.0,
                CONF_TRAVEL_TIME_OPEN: 20.0,
                CONF_TILT_TIME_CLOSE: 5.0,
                CONF_TILT_TIME_OPEN: 4.0,
                CONF_MIN_MOVEMENT_TIME: 0.5,
            },
            device_id="myid",
            name="My Cover",
        )
        assert cover.name == "My Cover"
        assert cover._travel_time_close == 25.0
        assert cover._travel_time_open == 20.0
        assert cover._tilting_time_close == 5.0
        assert cover._tilting_time_open == 4.0
        assert cover._min_movement_time == 0.5

    def test_wait_for_relay_feedback_from_options(self):
        cover = _create_cover_from_options(
            {
                CONF_CONTROL_MODE: CONTROL_MODE_SWITCH,
                CONF_OPEN_SWITCH_ENTITY_ID: "switch.open",
                CONF_CLOSE_SWITCH_ENTITY_ID: "switch.close",
                CONF_WAIT_FOR_RELAY_FEEDBACK: True,
            },
            device_id="myid",
            name="My Cover",
        )
        assert cover._wait_for_relay_feedback is True

    def test_wait_for_relay_feedback_defaults_false(self):
        cover = _create_cover_from_options(
            {
                CONF_CONTROL_MODE: CONTROL_MODE_SWITCH,
                CONF_OPEN_SWITCH_ENTITY_ID: "switch.open",
                CONF_CLOSE_SWITCH_ENTITY_ID: "switch.close",
            },
            device_id="myid",
            name="My Cover",
        )
        assert cover._wait_for_relay_feedback is False

    def test_skip_stop_when_idle_from_options(self):
        cover = _create_cover_from_options(
            {
                CONF_CONTROL_MODE: CONTROL_MODE_PULSE,
                CONF_OPEN_SWITCH_ENTITY_ID: "switch.open",
                CONF_CLOSE_SWITCH_ENTITY_ID: "switch.close",
                CONF_STOP_SWITCH_ENTITY_ID: "switch.stop",
                CONF_SKIP_STOP_WHEN_IDLE: True,
            },
            device_id="myid",
            name="My Cover",
        )
        assert cover._skip_stop_when_idle is True

    def test_skip_stop_when_idle_defaults_false(self):
        cover = _create_cover_from_options(
            {
                CONF_CONTROL_MODE: CONTROL_MODE_SWITCH,
                CONF_OPEN_SWITCH_ENTITY_ID: "switch.open",
                CONF_CLOSE_SWITCH_ENTITY_ID: "switch.close",
            },
            device_id="myid",
            name="My Cover",
        )
        assert cover._skip_stop_when_idle is False

    def test_skip_stop_when_idle_only_honoured_by_wrapped_and_pulse(self):
        """Wrapped and pulse suppress; switch/toggle/single-button do not."""
        pulse = _create_cover_from_options(
            {
                CONF_CONTROL_MODE: CONTROL_MODE_PULSE,
                CONF_OPEN_SWITCH_ENTITY_ID: "switch.open",
                CONF_CLOSE_SWITCH_ENTITY_ID: "switch.close",
                CONF_STOP_SWITCH_ENTITY_ID: "switch.stop",
            },
            device_id="p",
            name="p",
        )
        wrapped = _create_cover_from_options(
            {
                CONF_CONTROL_MODE: CONTROL_MODE_WRAPPED,
                CONF_COVER_ENTITY_ID: "cover.real",
            },
            device_id="w",
            name="w",
        )
        switch = _create_cover_from_options(
            {
                CONF_CONTROL_MODE: CONTROL_MODE_SWITCH,
                CONF_OPEN_SWITCH_ENTITY_ID: "switch.open",
                CONF_CLOSE_SWITCH_ENTITY_ID: "switch.close",
            },
            device_id="s",
            name="s",
        )
        assert pulse._suppresses_stop_when_idle() is True
        assert wrapped._suppresses_stop_when_idle() is True
        assert switch._suppresses_stop_when_idle() is False


# ===================================================================
# devices_from_config
# ===================================================================


class TestDevicesFromConfig:
    """Test YAML config parsing via devices_from_config."""

    def test_creates_switch_mode_from_yaml(self):
        config = {
            CONF_DEFAULTS: {},
            CONF_DEVICES: {
                "blind1": {
                    "name": "Living Room",
                    CONF_OPEN_SWITCH_ENTITY_ID: "switch.open",
                    CONF_CLOSE_SWITCH_ENTITY_ID: "switch.close",
                },
            },
        }
        devices = devices_from_config(config)
        assert len(devices) == 1
        assert isinstance(devices[0], SwitchModeCover)
        assert devices[0].name == "Living Room"

    def test_creates_wrapped_cover_from_yaml(self):
        config = {
            CONF_DEFAULTS: {},
            CONF_DEVICES: {
                "blind1": {
                    "name": "Bedroom",
                    CONF_COVER_ENTITY_ID: "cover.inner",
                },
            },
        }
        devices = devices_from_config(config)
        assert len(devices) == 1
        assert isinstance(devices[0], WrappedCoverTimeBased)

    def test_creates_pulse_mode_from_yaml(self):
        config = {
            CONF_DEFAULTS: {},
            CONF_DEVICES: {
                "blind1": {
                    "name": "Kitchen",
                    CONF_OPEN_SWITCH_ENTITY_ID: "switch.open",
                    CONF_CLOSE_SWITCH_ENTITY_ID: "switch.close",
                    "input_mode": "pulse",
                },
            },
        }
        devices = devices_from_config(config)
        assert isinstance(devices[0], PulseModeCover)

    def test_creates_toggle_mode_from_yaml(self):
        config = {
            CONF_DEFAULTS: {},
            CONF_DEVICES: {
                "blind1": {
                    "name": "Kitchen",
                    CONF_OPEN_SWITCH_ENTITY_ID: "switch.open",
                    CONF_CLOSE_SWITCH_ENTITY_ID: "switch.close",
                    "input_mode": "toggle",
                },
            },
        }
        devices = devices_from_config(config)
        assert isinstance(devices[0], ToggleModeCover)
        # Default: relay is trusted to report its own OFF.
        assert devices[0]._relay_reports_off is True

    def test_toggle_relay_reports_off_from_yaml(self):
        config = {
            CONF_DEFAULTS: {},
            CONF_DEVICES: {
                "blind1": {
                    "name": "Kitchen",
                    CONF_OPEN_SWITCH_ENTITY_ID: "switch.open",
                    CONF_CLOSE_SWITCH_ENTITY_ID: "switch.close",
                    "input_mode": "toggle",
                    CONF_RELAY_REPORTS_OFF: False,
                },
            },
        }
        devices = devices_from_config(config)
        assert isinstance(devices[0], ToggleModeCover)
        assert devices[0]._relay_reports_off is False

    def test_defaults_applied(self):
        """Old YAML keys in defaults are migrated to new names."""
        config = {
            CONF_DEFAULTS: {
                CONF_TRAVELLING_TIME_DOWN: 15.0,
                CONF_TRAVELLING_TIME_UP: 12.0,
                CONF_TILTING_TIME_DOWN: 3.0,
                CONF_TILTING_TIME_UP: 2.5,
            },
            CONF_DEVICES: {
                "blind1": {
                    "name": "Test",
                    CONF_OPEN_SWITCH_ENTITY_ID: "switch.open",
                    CONF_CLOSE_SWITCH_ENTITY_ID: "switch.close",
                },
            },
        }
        devices = devices_from_config(config)
        cover = devices[0]
        assert cover._travel_time_close == 15.0
        assert cover._travel_time_open == 12.0
        assert cover._tilting_time_close == 3.0
        assert cover._tilting_time_open == 2.5

    def test_device_config_overrides_defaults(self):
        config = {
            CONF_DEFAULTS: {
                CONF_TRAVELLING_TIME_DOWN: 15.0,
            },
            CONF_DEVICES: {
                "blind1": {
                    "name": "Test",
                    CONF_OPEN_SWITCH_ENTITY_ID: "switch.open",
                    CONF_CLOSE_SWITCH_ENTITY_ID: "switch.close",
                    CONF_TRAVELLING_TIME_DOWN: 25.0,
                },
            },
        }
        devices = devices_from_config(config)
        assert devices[0]._travel_time_close == 25.0

    def test_is_button_deprecated_to_pulse_mode(self):
        config = {
            CONF_DEFAULTS: {},
            CONF_DEVICES: {
                "blind1": {
                    "name": "Test",
                    CONF_OPEN_SWITCH_ENTITY_ID: "switch.open",
                    CONF_CLOSE_SWITCH_ENTITY_ID: "switch.close",
                    CONF_IS_BUTTON: True,
                },
            },
        }
        devices = devices_from_config(config)
        assert isinstance(devices[0], PulseModeCover)

    def test_input_mode_takes_precedence_over_is_button(self):
        config = {
            CONF_DEFAULTS: {},
            CONF_DEVICES: {
                "blind1": {
                    "name": "Test",
                    CONF_OPEN_SWITCH_ENTITY_ID: "switch.open",
                    CONF_CLOSE_SWITCH_ENTITY_ID: "switch.close",
                    CONF_IS_BUTTON: True,
                    "input_mode": "toggle",
                },
            },
        }
        devices = devices_from_config(config)
        assert isinstance(devices[0], ToggleModeCover)

    def test_multiple_devices(self):
        config = {
            CONF_DEFAULTS: {},
            CONF_DEVICES: {
                "blind1": {
                    "name": "Living",
                    CONF_OPEN_SWITCH_ENTITY_ID: "switch.open1",
                    CONF_CLOSE_SWITCH_ENTITY_ID: "switch.close1",
                },
                "blind2": {
                    "name": "Bedroom",
                    CONF_COVER_ENTITY_ID: "cover.inner",
                },
            },
        }
        devices = devices_from_config(config)
        assert len(devices) == 2

    def test_stop_switch_passed_through(self):
        config = {
            CONF_DEFAULTS: {},
            CONF_DEVICES: {
                "blind1": {
                    "name": "Test",
                    CONF_OPEN_SWITCH_ENTITY_ID: "switch.open",
                    CONF_CLOSE_SWITCH_ENTITY_ID: "switch.close",
                    CONF_STOP_SWITCH_ENTITY_ID: "switch.stop",
                },
            },
        }
        devices = devices_from_config(config)
        assert devices[0]._stop_switch_entity_id == "switch.stop"

    def test_all_timing_params_from_defaults(self):
        config = {
            CONF_DEFAULTS: {
                CONF_TRAVEL_DELAY_AT_END: 1.0,
                CONF_MIN_MOVEMENT_TIME: 0.5,
                CONF_TRAVEL_STARTUP_DELAY: 0.3,
                CONF_TILT_STARTUP_DELAY: 0.2,
                CONF_PULSE_TIME: 0.8,
            },
            CONF_DEVICES: {
                "blind1": {
                    "name": "Test",
                    CONF_OPEN_SWITCH_ENTITY_ID: "switch.open",
                    CONF_CLOSE_SWITCH_ENTITY_ID: "switch.close",
                    "input_mode": "pulse",
                },
            },
        }
        devices = devices_from_config(config)
        cover = devices[0]
        assert cover._endpoint_runon_time == 1.0
        assert cover._min_movement_time == 0.5
        assert cover._travel_startup_delay == 0.3
        assert cover._tilt_startup_delay == 0.2


# ===================================================================
# DEFAULTS_SCHEMA legacy key migration (B11)
# ===================================================================


class TestDefaultsSchemaLegacyEndpointRunonMigration:
    """`defaults: travel_delay_at_end` must not be silently dropped.

    DEFAULTS_SCHEMA used to give endpoint_runon_time a materialized
    default (DEFAULT_ENDPOINT_RUNON_TIME) unlike its default=None
    siblings. Because _migrate_yaml_keys only migrates when the new key
    is absent, the phantom default blocked the migration and the user's
    legacy travel_delay_at_end value was discarded in favor of 2.0.
    """

    def test_defaults_level_travel_delay_at_end_migrates(self):
        from custom_components.cover_time_based.cover import _migrate_yaml_keys

        validated = DEFAULTS_SCHEMA({CONF_TRAVEL_DELAY_AT_END: 5.0})
        _migrate_yaml_keys(validated)
        assert CONF_TRAVEL_DELAY_AT_END not in validated
        assert validated[CONF_ENDPOINT_RUNON_TIME] == 5.0

    def test_defaults_level_explicit_endpoint_runon_time_untouched(self):
        """Setting the new name directly still works (no old key present)."""
        from custom_components.cover_time_based.cover import _migrate_yaml_keys

        validated = DEFAULTS_SCHEMA({CONF_ENDPOINT_RUNON_TIME: 3.0})
        _migrate_yaml_keys(validated)
        assert validated[CONF_ENDPOINT_RUNON_TIME] == 3.0

    def test_unset_defaults_still_falls_back_to_2_0_through_full_pipeline(self):
        """Regression guard: an empty/omitted `defaults:` block must still
        produce the documented 2.0s endpoint_runon_time default for real
        YAML users, through the full PLATFORM_SCHEMA -> devices_from_config
        pipeline (not just the direct _create_cover_from_options .get()
        fallback that the unit-level factory tests exercise).
        """
        raw = {
            "platform": "cover_time_based",
            CONF_DEVICES: {
                "blind1": {
                    "name": "Test",
                    CONF_OPEN_SWITCH_ENTITY_ID: "switch.open",
                    CONF_CLOSE_SWITCH_ENTITY_ID: "switch.close",
                },
            },
        }
        validated = PLATFORM_SCHEMA(raw)
        devices = devices_from_config(validated)
        assert devices[0]._endpoint_runon_time == 2.0


# ===================================================================
# input_mode reachability in strict YAML schemas
# ===================================================================


class TestInputModeSchemaValidation:
    """`input_mode` is read by _resolve_control_mode (cover.py) to pick
    switch/pulse/toggle/toggle_opposite, but every strict YAML schema
    rejected it as an unknown key — making the override unreachable from
    real YAML (only from tests that call devices_from_config directly,
    bypassing PLATFORM_SCHEMA validation)."""

    @pytest.mark.parametrize(
        "value",
        [
            CONTROL_MODE_SWITCH,
            CONTROL_MODE_PULSE,
            CONTROL_MODE_TOGGLE,
            CONTROL_MODE_TOGGLE_OPPOSITE,
            CONTROL_MODE_TOGGLE_ANY,
        ],
    )
    def test_switch_cover_schema_accepts_input_mode(self, value):
        from custom_components.cover_time_based.cover import SWITCH_COVER_SCHEMA

        validated = vol.Schema(SWITCH_COVER_SCHEMA)(
            {
                "name": "Test",
                CONF_OPEN_SWITCH_ENTITY_ID: "switch.open",
                CONF_CLOSE_SWITCH_ENTITY_ID: "switch.close",
                "input_mode": value,
            }
        )
        assert validated["input_mode"] == value

    def test_switch_cover_schema_rejects_unknown_input_mode(self):
        from custom_components.cover_time_based.cover import SWITCH_COVER_SCHEMA

        with pytest.raises(vol.Invalid):
            vol.Schema(SWITCH_COVER_SCHEMA)(
                {
                    "name": "Test",
                    CONF_OPEN_SWITCH_ENTITY_ID: "switch.open",
                    CONF_CLOSE_SWITCH_ENTITY_ID: "switch.close",
                    "input_mode": "bogus_mode",
                }
            )

    def test_defaults_schema_accepts_input_mode(self):
        validated = DEFAULTS_SCHEMA({"input_mode": CONTROL_MODE_TOGGLE})
        assert validated["input_mode"] == CONTROL_MODE_TOGGLE

    def test_input_mode_reachable_through_full_platform_schema_pipeline(self):
        """End-to-end: a real YAML device with input_mode: toggle must
        actually produce a ToggleModeCover, not be rejected by PLATFORM_SCHEMA."""
        raw = {
            "platform": "cover_time_based",
            CONF_DEVICES: {
                "blind1": {
                    "name": "Test",
                    CONF_OPEN_SWITCH_ENTITY_ID: "switch.open",
                    CONF_CLOSE_SWITCH_ENTITY_ID: "switch.close",
                    "input_mode": CONTROL_MODE_TOGGLE,
                },
            },
        }
        validated = PLATFORM_SCHEMA(raw)
        devices = devices_from_config(validated)
        assert isinstance(devices[0], ToggleModeCover)


# ===================================================================
# async_setup_platform (deprecated YAML)
# ===================================================================


class TestAsyncSetupPlatform:
    """Test the deprecated YAML setup."""

    @pytest.mark.asyncio
    async def test_setup_platform_creates_entities(self):
        from custom_components.cover_time_based.cover import async_setup_platform

        hass = MagicMock()
        added_entities = []

        config = {
            CONF_DEFAULTS: {},
            CONF_DEVICES: {
                "blind1": {
                    "name": "Test",
                    CONF_OPEN_SWITCH_ENTITY_ID: "switch.open",
                    CONF_CLOSE_SWITCH_ENTITY_ID: "switch.close",
                },
            },
        }

        platform = MagicMock()
        with (
            patch("custom_components.cover_time_based.cover.async_create_issue"),
            patch(
                "custom_components.cover_time_based.cover.entity_platform.current_platform"
            ) as mock_platform,
        ):
            mock_platform.get.return_value = platform
            await async_setup_platform(
                hass, config, lambda entities: added_entities.extend(entities)
            )

        assert len(added_entities) == 1
        assert isinstance(added_entities[0], SwitchModeCover)
        # Should register services
        assert platform.async_register_entity_service.call_count == 3


# ===================================================================
# async_setup_entry
# ===================================================================


class TestAsyncSetupEntry:
    """Test config entry setup."""

    @pytest.mark.asyncio
    async def test_setup_entry_creates_entity(self):
        from custom_components.cover_time_based.cover import async_setup_entry

        hass = MagicMock()
        added_entities = []

        config_entry = MagicMock()
        config_entry.entry_id = "test_entry"
        config_entry.title = "My Cover"
        config_entry.options = {
            CONF_CONTROL_MODE: CONTROL_MODE_SWITCH,
            CONF_OPEN_SWITCH_ENTITY_ID: "switch.open",
            CONF_CLOSE_SWITCH_ENTITY_ID: "switch.close",
        }

        platform = MagicMock()
        with patch(
            "custom_components.cover_time_based.cover.entity_platform.current_platform"
        ) as mock_platform:
            mock_platform.get.return_value = platform
            await async_setup_entry(
                hass,
                config_entry,
                lambda entities: added_entities.extend(entities),
            )

        assert len(added_entities) == 1
        assert added_entities[0].name == "My Cover"
        assert platform.async_register_entity_service.call_count == 3


# ===================================================================
# _resolve_tilt_strategy
# ===================================================================


class TestResolveTiltStrategy:
    def test_none_when_tilt_mode_none(self):
        assert _resolve_tilt_strategy("none", 2.0, 2.0) is None

    def test_none_when_no_tilt_times(self):
        assert _resolve_tilt_strategy("sequential_close", None, None) is None

    def test_none_when_partial_tilt_times(self):
        assert _resolve_tilt_strategy("sequential_close", 2.0, None) is None

    def test_sequential_close(self):
        result = _resolve_tilt_strategy("sequential_close", 2.0, 2.0)
        assert isinstance(result, SequentialCloseTilt)
        assert result.name == "sequential_close"

    def test_sequential_open(self):
        result = _resolve_tilt_strategy("sequential_open", 2.0, 2.0)
        assert isinstance(result, SequentialOpenTilt)
        assert result.name == "sequential_open"

    def test_sequential_legacy_alias(self):
        """Legacy 'sequential' value resolves to SequentialCloseTilt."""
        result = _resolve_tilt_strategy("sequential", 2.0, 2.0)
        assert isinstance(result, SequentialCloseTilt)
        assert result.name == "sequential_close"

    def test_dual_motor_defaults(self):
        result = _resolve_tilt_strategy("dual_motor", 2.0, 2.0)
        assert isinstance(result, DualMotorTilt)
        assert result._safe_tilt_position == 100
        assert result._max_tilt_allowed_position is None

    def test_dual_motor_with_options(self):
        result = _resolve_tilt_strategy(
            "dual_motor",
            2.0,
            2.0,
            safe_tilt_position=10,
            max_tilt_allowed_position=80,
        )
        assert isinstance(result, DualMotorTilt)
        assert result._safe_tilt_position == 10
        assert result._max_tilt_allowed_position == 80

    def test_dual_motor_safe_tilt_position_zero(self):
        result = _resolve_tilt_strategy("dual_motor", 2.0, 2.0, safe_tilt_position=0)
        assert isinstance(result, DualMotorTilt)
        assert result._safe_tilt_position == 0

    def test_inline(self):
        result = _resolve_tilt_strategy("inline", 2.0, 2.0)
        assert isinstance(result, InlineTilt)

    def test_unknown_mode_defaults_to_sequential_close(self):
        result = _resolve_tilt_strategy("unknown_value", 2.0, 2.0)
        assert isinstance(result, SequentialCloseTilt)


# ===================================================================
# Legacy travel_moves_with_tilt → inline migration
# ===================================================================


class TestLegacyTravelMovesWithTiltMigration:
    """Test that legacy YAML travel_moves_with_tilt=true migrates to inline tilt mode.

    Covers cover.py line 352.
    """

    def test_travel_moves_with_tilt_migrates_to_inline(self):
        """When travel_moves_with_tilt is true and tilt_mode is not set
        (defaults to 'none'), devices_from_config should produce a cover
        with an InlineTilt strategy."""
        config = {
            CONF_DEFAULTS: {},
            CONF_DEVICES: {
                "blind1": {
                    "name": "Legacy Inline",
                    CONF_OPEN_SWITCH_ENTITY_ID: "switch.open",
                    CONF_CLOSE_SWITCH_ENTITY_ID: "switch.close",
                    CONF_TRAVEL_MOVES_WITH_TILT: True,
                    CONF_TILT_TIME_CLOSE: 2.0,
                    CONF_TILT_TIME_OPEN: 2.0,
                },
            },
        }
        devices = devices_from_config(config)
        assert len(devices) == 1
        cover = devices[0]
        assert isinstance(cover._tilt_strategy, InlineTilt)

    def test_travel_moves_with_tilt_false_stays_none(self):
        """When travel_moves_with_tilt is false, tilt_mode stays 'none'
        and no tilt strategy is created (even with tilt times set)."""
        config = {
            CONF_DEFAULTS: {},
            CONF_DEVICES: {
                "blind1": {
                    "name": "No Migration",
                    CONF_OPEN_SWITCH_ENTITY_ID: "switch.open",
                    CONF_CLOSE_SWITCH_ENTITY_ID: "switch.close",
                    CONF_TRAVEL_MOVES_WITH_TILT: False,
                    CONF_TILT_TIME_CLOSE: 2.0,
                    CONF_TILT_TIME_OPEN: 2.0,
                },
            },
        }
        devices = devices_from_config(config)
        cover = devices[0]
        assert cover._tilt_strategy is None


# ===================================================================
# YAML rejects zero travel / tilt / pulse durations
# ===================================================================


def _yaml_device(**timing):
    return {
        "platform": "cover_time_based",
        CONF_DEVICES: {
            "blind1": {
                "name": "Test",
                CONF_OPEN_SWITCH_ENTITY_ID: "switch.open",
                CONF_CLOSE_SWITCH_ENTITY_ID: "switch.close",
                **timing,
            },
        },
    }


class TestYamlRejectsZeroDurations:
    """YAML rejects a zero travel, tilt or pulse time, like the websocket schema."""

    @pytest.mark.parametrize(
        "key",
        [
            CONF_TRAVELLING_TIME_DOWN,
            CONF_TRAVELLING_TIME_UP,
            CONF_TILTING_TIME_DOWN,
            CONF_TILTING_TIME_UP,
            CONF_PULSE_TIME,
        ],
    )
    def test_device_level_zero_rejected(self, key):
        with pytest.raises(vol.Invalid):
            PLATFORM_SCHEMA(_yaml_device(**{key: 0}))

    def test_device_level_minimum_accepted(self):
        validated = PLATFORM_SCHEMA(
            _yaml_device(**{CONF_TRAVELLING_TIME_DOWN: 0.1, CONF_PULSE_TIME: 0.1})
        )
        device = validated[CONF_DEVICES]["blind1"]
        assert device[CONF_TRAVELLING_TIME_DOWN] == 0.1
        assert device[CONF_PULSE_TIME] == 0.1

    def test_zero_startup_delay_still_allowed(self):
        validated = PLATFORM_SCHEMA(_yaml_device(**{CONF_TRAVEL_STARTUP_DELAY: 0}))
        assert validated[CONF_DEVICES]["blind1"][CONF_TRAVEL_STARTUP_DELAY] == 0.0

    @pytest.mark.parametrize(
        "key",
        [
            CONF_TRAVELLING_TIME_DOWN,
            CONF_TRAVELLING_TIME_UP,
            CONF_TILTING_TIME_DOWN,
            CONF_TILTING_TIME_UP,
        ],
    )
    def test_defaults_level_zero_rejected(self, key):
        with pytest.raises(vol.Invalid):
            DEFAULTS_SCHEMA({key: 0})

    def test_defaults_level_none_accepted(self):
        assert (
            DEFAULTS_SCHEMA({CONF_TRAVELLING_TIME_UP: None})[CONF_TRAVELLING_TIME_UP]
            is None
        )


# ===================================================================
# YAML rejects oversized travel / tilt / pulse / delay durations
# ===================================================================


class TestYamlRejectsOversizedDurations:
    """YAML caps travel/tilt at 600s and pulse at 10s, like the websocket schema."""

    @pytest.mark.parametrize(
        "key",
        [
            CONF_TRAVELLING_TIME_DOWN,
            CONF_TRAVELLING_TIME_UP,
            CONF_TILTING_TIME_DOWN,
            CONF_TILTING_TIME_UP,
        ],
    )
    def test_travel_tilt_over_600_rejected(self, key):
        with pytest.raises(vol.Invalid):
            PLATFORM_SCHEMA(_yaml_device(**{key: 601}))

    def test_pulse_over_10_rejected(self):
        with pytest.raises(vol.Invalid):
            PLATFORM_SCHEMA(_yaml_device(**{CONF_PULSE_TIME: 11}))

    @pytest.mark.parametrize(
        "key",
        [
            CONF_TRAVEL_STARTUP_DELAY,
            CONF_TILT_STARTUP_DELAY,
            CONF_ENDPOINT_RUNON_TIME,
            CONF_MIN_MOVEMENT_TIME,
            CONF_TRAVEL_DELAY_AT_END,
        ],
    )
    def test_positive_delay_over_600_rejected(self, key):
        with pytest.raises(vol.Invalid):
            PLATFORM_SCHEMA(_yaml_device(**{key: 601}))

    def test_travel_600_boundary_accepted(self):
        validated = PLATFORM_SCHEMA(_yaml_device(**{CONF_TRAVELLING_TIME_DOWN: 600}))
        assert validated[CONF_DEVICES]["blind1"][CONF_TRAVELLING_TIME_DOWN] == 600

    def test_pulse_10_boundary_accepted(self):
        validated = PLATFORM_SCHEMA(_yaml_device(**{CONF_PULSE_TIME: 10}))
        assert validated[CONF_DEVICES]["blind1"][CONF_PULSE_TIME] == 10

    def test_startup_600_boundary_accepted(self):
        validated = PLATFORM_SCHEMA(_yaml_device(**{CONF_TRAVEL_STARTUP_DELAY: 600}))
        assert validated[CONF_DEVICES]["blind1"][CONF_TRAVEL_STARTUP_DELAY] == 600

    def test_defaults_travel_over_600_rejected(self):
        with pytest.raises(vol.Invalid):
            DEFAULTS_SCHEMA({CONF_TRAVELLING_TIME_DOWN: 601})

    def test_deprecated_direction_change_delay_uncapped(self):
        """direction_change_delay is accepted-and-ignored, and stays uncapped:
        an existing config that set a large value must keep loading (the value
        is never used — the reversing pause is a fixed 1.0s constant)."""
        validated = PLATFORM_SCHEMA(_yaml_device(**{CONF_DIRECTION_CHANGE_DELAY: 601}))
        assert validated[CONF_DEVICES]["blind1"][CONF_DIRECTION_CHANGE_DELAY] == 601
        assert (
            DEFAULTS_SCHEMA({CONF_DIRECTION_CHANGE_DELAY: 601})[
                CONF_DIRECTION_CHANGE_DELAY
            ]
            == 601
        )


# ===================================================================
# single_button YAML needs no dummy close switch
# ===================================================================


def _yaml_single_open(input_mode=None, in_defaults=False, **device):
    """Domain config for one device with only an open switch."""
    dev = {"name": "Test", CONF_OPEN_SWITCH_ENTITY_ID: "switch.button", **device}
    defaults = {}
    if input_mode is not None:
        (defaults if in_defaults else dev)[CONF_INPUT_MODE] = input_mode
    return {
        "platform": "cover_time_based",
        CONF_DEFAULTS: defaults,
        CONF_DEVICES: {"blind1": dev},
    }


class TestSingleButtonYamlRelayRequirement:
    """single_button needs only its one button; two-relay modes still need close."""

    def test_single_button_device_needs_only_open(self):
        config = PLATFORM_SCHEMA(
            _yaml_single_open(input_mode=CONTROL_MODE_SINGLE_BUTTON)
        )
        devices = devices_from_config(config)
        assert isinstance(devices[0], SingleButtonModeCover)

    def test_single_button_via_defaults_needs_only_open(self):
        config = PLATFORM_SCHEMA(
            _yaml_single_open(input_mode=CONTROL_MODE_SINGLE_BUTTON, in_defaults=True)
        )
        devices = devices_from_config(config)
        assert isinstance(devices[0], SingleButtonModeCover)

    @pytest.mark.parametrize(
        "mode",
        [
            CONTROL_MODE_SWITCH,
            CONTROL_MODE_TOGGLE,
            CONTROL_MODE_PULSE,
            CONTROL_MODE_TOGGLE_OPPOSITE,
            CONTROL_MODE_TOGGLE_ANY,
        ],
    )
    def test_two_relay_mode_requires_close(self, mode):
        config = PLATFORM_SCHEMA(_yaml_single_open(input_mode=mode))
        with pytest.raises(vol.Invalid):
            devices_from_config(config)

    def test_wrapped_unaffected(self):
        config = PLATFORM_SCHEMA(
            {
                "platform": "cover_time_based",
                CONF_DEVICES: {
                    "blind1": {"name": "Test", CONF_COVER_ENTITY_ID: "cover.inner"},
                },
            }
        )
        devices = devices_from_config(config)
        assert isinstance(devices[0], WrappedCoverTimeBased)


# ===================================================================
# reverse_on_opposite_command from YAML
# ===================================================================


def _yaml_reverse(device=None, defaults=None, wrapped=False):
    """Domain config for one switch (or wrapped) device, run through
    PLATFORM_SCHEMA so a key the YAML schema rejects fails the test."""
    dev = {"name": "Test"}
    if wrapped:
        dev[CONF_COVER_ENTITY_ID] = "cover.inner"
    else:
        dev[CONF_OPEN_SWITCH_ENTITY_ID] = "switch.open"
        dev[CONF_CLOSE_SWITCH_ENTITY_ID] = "switch.close"
    dev.update(device or {})
    raw = {"platform": "cover_time_based", CONF_DEVICES: {"blind1": dev}}
    if defaults is not None:
        raw[CONF_DEFAULTS] = defaults
    return PLATFORM_SCHEMA(raw)


class TestYamlReverseOnOppositeCommand:
    """Reversing is on by default, so YAML covers need the key to turn it off."""

    @pytest.mark.parametrize("wrapped", [False, True])
    def test_omitted_key_reverses(self, wrapped):
        devices = devices_from_config(_yaml_reverse(wrapped=wrapped))
        assert devices[0]._reverse_on_opposite_command is True

    @pytest.mark.parametrize("wrapped", [False, True])
    def test_device_false_turns_it_off(self, wrapped):
        devices = devices_from_config(
            _yaml_reverse(
                device={CONF_REVERSE_ON_OPPOSITE_COMMAND: False}, wrapped=wrapped
            )
        )
        assert devices[0]._reverse_on_opposite_command is False
        expected = WrappedCoverTimeBased if wrapped else SwitchModeCover
        assert isinstance(devices[0], expected)

    @pytest.mark.parametrize("wrapped", [False, True])
    def test_defaults_false_turns_it_off(self, wrapped):
        devices = devices_from_config(
            _yaml_reverse(
                defaults={CONF_REVERSE_ON_OPPOSITE_COMMAND: False}, wrapped=wrapped
            )
        )
        assert devices[0]._reverse_on_opposite_command is False

    def test_device_true_overrides_defaults_false(self):
        devices = devices_from_config(
            _yaml_reverse(
                device={CONF_REVERSE_ON_OPPOSITE_COMMAND: True},
                defaults={CONF_REVERSE_ON_OPPOSITE_COMMAND: False},
            )
        )
        assert devices[0]._reverse_on_opposite_command is True
