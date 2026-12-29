"""Cover time based"""

import logging

import homeassistant.helpers.config_validation as cv
import voluptuous as vol
from homeassistant.components.cover import (
    ATTR_POSITION,
    ATTR_TILT_POSITION,
    PLATFORM_SCHEMA,
)
from homeassistant.config_entries import ConfigEntry
from homeassistant.const import (
    CONF_NAME,
)
from homeassistant.core import HomeAssistant, SupportsResponse
from homeassistant.exceptions import Unauthorized, UnknownUser
from homeassistant.helpers import entity_platform
from homeassistant.helpers.entity_platform import AddEntitiesCallback
from homeassistant.helpers.issue_registry import IssueSeverity, async_create_issue

from .calibration import (
    CALIBRATABLE_ATTRIBUTES,
    SERVICE_START_CALIBRATION,
    SERVICE_STOP_CALIBRATION,
)
from .const import (
    CONF_ASSUMED_STATE,
    CONF_CLOSE_INCLUDES_TILT,
    CONF_CONTROL_MODE,
    CONF_COVER_ENTITY_ID,
    CONF_DIRECTION_CHANGE_DELAY,
    CONF_ENDPOINT_RUNON_TIME,
    CONF_FORCE_ENDPOINT_REDRIVE,
    CONF_FORCE_TIME_BASED_POSITION,
    CONF_INVERT,
    CONF_MIN_MOVEMENT_TIME,
    CONF_POSITION_REPORTING,
    CONF_RECALIBRATE_BEFORE_POSITION,
    CONF_RELAY_REPORTS_OFF,
    CONF_RELEASE_RELAY_AFTER_PULSE,
    CONF_REVERSE_ON_OPPOSITE_COMMAND,
    CONF_SEND_ENDPOINT_STOP,
    CONF_SKIP_STOP_WHEN_IDLE,
    CONF_TILT_MODE,
    CONF_TILT_STARTUP_DELAY,
    CONF_TILT_TIME_CLOSE,
    CONF_TILT_TIME_OPEN,
    CONF_TOGGLE_REVERSES_LAST_DIRECTION,
    CONF_TRAVEL_STARTUP_DELAY,
    CONF_TRAVEL_TIME_CLOSE,
    CONF_TRAVEL_TIME_OPEN,
    CONF_WAIT_FOR_RELAY_FEEDBACK,
    CONTROL_MODE_PULSE,
    CONTROL_MODE_SINGLE_BUTTON,
    CONTROL_MODE_SWITCH,
    CONTROL_MODE_TOGGLE,
    CONTROL_MODE_TOGGLE_OPPOSITE,
    CONTROL_MODE_WRAPPED,
    DEFAULT_ASSUMED_STATE,
    DEFAULT_CLOSE_INCLUDES_TILT,
    DEFAULT_ENDPOINT_RUNON_TIME,
    DEFAULT_FORCE_ENDPOINT_REDRIVE,
    DEFAULT_FORCE_TIME_BASED_POSITION,
    DEFAULT_INVERT,
    DEFAULT_RECALIBRATE_BEFORE_POSITION,
    DEFAULT_RELAY_REPORTS_OFF,
    DEFAULT_RELEASE_RELAY_AFTER_PULSE,
    DEFAULT_REVERSE_ON_OPPOSITE_COMMAND,
    DEFAULT_SEND_ENDPOINT_STOP,
    DEFAULT_SKIP_STOP_WHEN_IDLE,
    DEFAULT_TOGGLE_REVERSES_LAST_DIRECTION,
    DEFAULT_WAIT_FOR_RELAY_FEEDBACK,
    RESYNC_POSITIONS,
)
from .cover_base import CoverTimeBased  # noqa: F401
from .device_link import async_link_to_source_device
from .helpers import resolve_entity
from .position_reporting import from_profile

_LOGGER = logging.getLogger(__name__)

DOMAIN = "cover_time_based"

# ---------------------------------------------------------------------------
# YAML config constants (deprecated + current)
# ---------------------------------------------------------------------------

CONF_DEVICES = "devices"
CONF_DEFAULTS = "defaults"

# Deprecated YAML key names (renamed)
CONF_TRAVEL_MOVES_WITH_TILT = "travel_moves_with_tilt"
CONF_TRAVELLING_TIME_DOWN = "travelling_time_down"
CONF_TRAVELLING_TIME_UP = "travelling_time_up"
CONF_TILTING_TIME_DOWN = "tilting_time_down"
CONF_TILTING_TIME_UP = "tilting_time_up"
CONF_TRAVEL_DELAY_AT_END = "travel_delay_at_end"
CONF_IS_BUTTON = "is_button"

CONF_OPEN_SWITCH_ENTITY_ID = "open_switch_entity_id"
CONF_CLOSE_SWITCH_ENTITY_ID = "close_switch_entity_id"
CONF_STOP_SWITCH_ENTITY_ID = "stop_switch_entity_id"
CONF_SAFE_TILT_POSITION = "safe_tilt_position"
CONF_MAX_TILT_ALLOWED_POSITION = "max_tilt_allowed_position"
CONF_TILT_OPEN_SWITCH = "tilt_open_switch"
CONF_TILT_CLOSE_SWITCH = "tilt_close_switch"
CONF_TILT_STOP_SWITCH = "tilt_stop_switch"

# Explicit YAML override for control_mode, read by _resolve_control_mode().
# "wrapped" is excluded: that mode is resolved earlier from cover_entity_id
# and never consults input_mode (see _resolve_control_mode below).
CONF_INPUT_MODE = "input_mode"
INPUT_MODE_VALUES = [
    CONTROL_MODE_SWITCH,
    CONTROL_MODE_PULSE,
    CONTROL_MODE_TOGGLE,
    CONTROL_MODE_TOGGLE_OPPOSITE,
    CONTROL_MODE_SINGLE_BUTTON,
]

CONF_PULSE_TIME = "pulse_time"
DEFAULT_PULSE_TIME = 1.0

SERVICE_SET_KNOWN_POSITION = "set_known_position"
SERVICE_SET_KNOWN_TILT_POSITION = "set_known_tilt_position"
SERVICE_RESYNC = "resync"

# ---------------------------------------------------------------------------
# Schema definitions
# ---------------------------------------------------------------------------

BASE_DEVICE_SCHEMA = {
    vol.Required(CONF_NAME): cv.string,
}

# The floor and ceiling shared by the YAML and websocket schemas: a zero
# travel, tilt or pulse time makes every move "arrive" on the first tracker
# tick while the relay still fires, and an unbounded value would be tracked
# and persisted as a runaway duration. Startup delays and run-on times may
# legitimately be 0. Caps mirror websocket_api.py: travel/tilt 0.1..600,
# pulse 0.1..10, and the >=0 delays 0..600. The deprecated
# direction_change_delay is deliberately left uncapped: it is accepted and
# ignored (the reversing pause is a fixed 1.0s constant), so an existing
# config that set any value must keep loading rather than be rejected.
MIN_DURATION = 0.1
MAX_DURATION = 600
MAX_PULSE_DURATION = 10
# 0.1..600 — travel and tilt times.
TRAVEL_DURATION = vol.All(
    vol.Coerce(float), vol.Range(min=MIN_DURATION, max=MAX_DURATION)
)
# 0.1..10 — pulse time.
PULSE_DURATION = vol.All(
    vol.Coerce(float), vol.Range(min=MIN_DURATION, max=MAX_PULSE_DURATION)
)
# 0..600 — startup delays, run-on and min-movement times, which may be 0.
POSITIVE_DURATION = vol.All(vol.Coerce(float), vol.Range(min=0, max=MAX_DURATION))
NULLABLE_DURATION = vol.Any(TRAVEL_DURATION, None)

TRAVEL_TIME_SCHEMA = {
    vol.Optional(CONF_TRAVEL_MOVES_WITH_TILT): cv.boolean,
    vol.Optional(CONF_TRAVELLING_TIME_DOWN): TRAVEL_DURATION,
    vol.Optional(CONF_TRAVELLING_TIME_UP): TRAVEL_DURATION,
    vol.Optional(CONF_TILTING_TIME_DOWN): TRAVEL_DURATION,
    vol.Optional(CONF_TILTING_TIME_UP): TRAVEL_DURATION,
    vol.Optional(CONF_TRAVEL_STARTUP_DELAY): POSITIVE_DURATION,
    vol.Optional(CONF_TILT_STARTUP_DELAY): POSITIVE_DURATION,
    vol.Optional(CONF_ENDPOINT_RUNON_TIME): POSITIVE_DURATION,
    vol.Optional(CONF_TRAVEL_DELAY_AT_END): POSITIVE_DURATION,
    vol.Optional(CONF_MIN_MOVEMENT_TIME): POSITIVE_DURATION,
    # Accepted and ignored — see DIRECTION_CHANGE_DELAY in const.py. Left
    # uncapped for backward compatibility (the value is never used).
    vol.Optional(CONF_DIRECTION_CHANGE_DELAY): cv.positive_float,
}

SWITCH_COVER_SCHEMA = {
    **BASE_DEVICE_SCHEMA,
    vol.Required(CONF_OPEN_SWITCH_ENTITY_ID): cv.entity_id,
    # Optional here (not Required): input_mode may come from the defaults block,
    # so single_button (one button, no close relay) can't be told apart from the
    # two-relay modes at schema time. devices_from_config enforces the real
    # per-mode relay requirement once the mode is resolved.
    vol.Optional(CONF_CLOSE_SWITCH_ENTITY_ID, default=None): vol.Any(
        cv.entity_id, None
    ),
    vol.Optional(CONF_STOP_SWITCH_ENTITY_ID, default=None): vol.Any(cv.entity_id, None),
    vol.Optional(CONF_IS_BUTTON, default=False): cv.boolean,
    vol.Optional(CONF_INPUT_MODE): vol.In(INPUT_MODE_VALUES),
    vol.Optional(CONF_PULSE_TIME): PULSE_DURATION,
    vol.Optional(CONF_RELAY_REPORTS_OFF): cv.boolean,
    vol.Optional(CONF_SEND_ENDPOINT_STOP): cv.boolean,
    vol.Optional(CONF_REVERSE_ON_OPPOSITE_COMMAND): cv.boolean,
    vol.Optional(CONF_TOGGLE_REVERSES_LAST_DIRECTION): cv.boolean,
    **TRAVEL_TIME_SCHEMA,
}

ENTITY_COVER_SCHEMA = {
    **BASE_DEVICE_SCHEMA,
    vol.Required(CONF_COVER_ENTITY_ID): cv.entity_id,
    vol.Optional(CONF_REVERSE_ON_OPPOSITE_COMMAND): cv.boolean,
    vol.Optional(CONF_TOGGLE_REVERSES_LAST_DIRECTION): cv.boolean,
    **TRAVEL_TIME_SCHEMA,
}

DEFAULTS_SCHEMA = vol.Schema(
    {
        vol.Optional(CONF_TRAVEL_MOVES_WITH_TILT, default=False): cv.boolean,
        vol.Optional(CONF_INPUT_MODE): vol.In(INPUT_MODE_VALUES),
        # No default=: an absent key must fall through to
        # DEFAULT_REVERSE_ON_OPPOSITE_COMMAND in devices_from_config.
        vol.Optional(CONF_REVERSE_ON_OPPOSITE_COMMAND): cv.boolean,
        vol.Optional(CONF_TOGGLE_REVERSES_LAST_DIRECTION): cv.boolean,
        vol.Optional(CONF_TRAVELLING_TIME_DOWN, default=None): NULLABLE_DURATION,
        vol.Optional(CONF_TRAVELLING_TIME_UP, default=None): NULLABLE_DURATION,
        vol.Optional(CONF_TILTING_TIME_DOWN, default=None): NULLABLE_DURATION,
        vol.Optional(CONF_TILTING_TIME_UP, default=None): NULLABLE_DURATION,
        vol.Optional(CONF_TRAVEL_STARTUP_DELAY, default=None): vol.Any(
            POSITIVE_DURATION, None
        ),
        vol.Optional(CONF_TILT_STARTUP_DELAY, default=None): vol.Any(
            POSITIVE_DURATION, None
        ),
        # No materialized default here (unlike a naive default=None): voluptuous
        # would still pre-populate the key with None, which is indistinguishable
        # from "the user explicitly cleared it" and blocks _migrate_yaml_keys'
        # "only if new key absent" guard for the legacy travel_delay_at_end name.
        # Leaving the key genuinely absent when unset lets the migration run,
        # and _TIMING_DEFAULTS still supplies the DEFAULT_ENDPOINT_RUNON_TIME
        # (2.0s) fallback further down the pipeline.
        vol.Optional(CONF_ENDPOINT_RUNON_TIME): vol.Any(POSITIVE_DURATION, None),
        vol.Optional(CONF_TRAVEL_DELAY_AT_END): POSITIVE_DURATION,
        vol.Optional(CONF_MIN_MOVEMENT_TIME, default=None): vol.Any(
            POSITIVE_DURATION, None
        ),
        # Accepted and ignored: keeps configs written against the 4.9.0
        # release candidates loading (strict schema would reject the key).
        # Uncapped for backward compatibility (the value is never used).
        vol.Optional(CONF_DIRECTION_CHANGE_DELAY): vol.Any(cv.positive_float, None),
    }
)

PLATFORM_SCHEMA = PLATFORM_SCHEMA.extend(
    {
        vol.Optional(CONF_DEFAULTS, default={}): DEFAULTS_SCHEMA,
        vol.Optional(CONF_DEVICES, default={}): vol.Schema(
            {cv.string: vol.Schema(vol.Any(SWITCH_COVER_SCHEMA, ENTITY_COVER_SCHEMA))}
        ),
    }
)

# HA's own ATTR_POSITION range, shared with the tilt-limit percentages in the
# websocket schema; anything above 100 would be tracked and persisted as a
# position the calculator then travels *from*.
PERCENT = vol.All(vol.Coerce(int), vol.Range(min=0, max=100))

# No explicit entity_id key: make_entity_service_schema supplies the optional
# entity, device, area, floor and label targets and requires one.
POSITION_SCHEMA = cv.make_entity_service_schema({vol.Required(ATTR_POSITION): PERCENT})
TILT_POSITION_SCHEMA = cv.make_entity_service_schema(
    {vol.Required(ATTR_TILT_POSITION): PERCENT}
)
RESYNC_SCHEMA = {vol.Required("state"): vol.In(list(RESYNC_POSITIONS))}

# ---------------------------------------------------------------------------
# YAML migration helpers
# ---------------------------------------------------------------------------

_YAML_KEY_RENAMES = {
    CONF_TRAVEL_DELAY_AT_END: CONF_ENDPOINT_RUNON_TIME,
    CONF_TRAVELLING_TIME_DOWN: CONF_TRAVEL_TIME_CLOSE,
    CONF_TRAVELLING_TIME_UP: CONF_TRAVEL_TIME_OPEN,
    CONF_TILTING_TIME_DOWN: CONF_TILT_TIME_CLOSE,
    CONF_TILTING_TIME_UP: CONF_TILT_TIME_OPEN,
}


def _migrate_yaml_keys(config):
    """Migrate deprecated YAML key names to current names."""
    for old_key, new_key in _YAML_KEY_RENAMES.items():
        if old_key in config:
            if new_key not in config:
                config[new_key] = config[old_key]
            config.pop(old_key)


_TIMING_DEFAULTS = {
    CONF_TILT_MODE: "none",
    CONF_TRAVEL_TIME_CLOSE: None,
    CONF_TRAVEL_TIME_OPEN: None,
    CONF_TILT_TIME_CLOSE: None,
    CONF_TILT_TIME_OPEN: None,
    CONF_TRAVEL_STARTUP_DELAY: None,
    CONF_TILT_STARTUP_DELAY: None,
    CONF_ENDPOINT_RUNON_TIME: DEFAULT_ENDPOINT_RUNON_TIME,
    CONF_MIN_MOVEMENT_TIME: None,
}


def _get_value(key, device_config, defaults_config, schema_default=None):
    """Get config value with priority: device config > defaults > schema default."""
    if key in device_config:
        return device_config[key]
    if key in defaults_config:
        return defaults_config[key]
    return schema_default


def _resolve_control_mode(config, defaults, has_cover_entity):
    """Resolve control mode from config, handling legacy keys."""
    if has_cover_entity:
        config.pop(CONF_IS_BUTTON, None)
        return CONTROL_MODE_WRAPPED

    # Explicit input_mode takes precedence
    explicit = config.pop(CONF_INPUT_MODE, None) or defaults.get(CONF_INPUT_MODE)
    if explicit:
        config.pop(CONF_IS_BUTTON, None)
        return explicit

    # Legacy is_button → pulse mode
    is_button = config.pop(CONF_IS_BUTTON, False)
    if is_button:
        return CONTROL_MODE_PULSE

    return CONTROL_MODE_SWITCH


# ---------------------------------------------------------------------------
# Entity factory
# ---------------------------------------------------------------------------


def _resolve_tilt_strategy(tilt_mode_str, tilt_time_close, tilt_time_open, **kwargs):
    """Map tilt_mode config string to a TiltStrategy instance (or None)."""
    from .tilt_strategies import (
        DualMotorTilt,
        InlineTilt,
        SequentialCloseTilt,
        SequentialOpenTilt,
    )

    if tilt_mode_str == "none":
        return None

    has_tilt_times = tilt_time_close is not None and tilt_time_open is not None
    if not has_tilt_times:
        return None

    if tilt_mode_str == "dual_motor":
        return DualMotorTilt(
            safe_tilt_position=kwargs.get("safe_tilt_position", 100),
            max_tilt_allowed_position=kwargs.get("max_tilt_allowed_position"),
        )
    if tilt_mode_str == "inline":
        return InlineTilt()
    if tilt_mode_str == "sequential_open":
        return SequentialOpenTilt()
    if tilt_mode_str in ("sequential_close", "sequential"):
        # "sequential" is the legacy value; it resolves to sequential_close behavior.
        return SequentialCloseTilt()
    # Unknown value → default to sequential_close for backward compatibility.
    return SequentialCloseTilt()


def _create_cover_from_options(options, device_id="", name=""):
    """Create the appropriate cover subclass based on options."""
    from .cover_pulse_mode import PulseModeCover
    from .cover_single_button_mode import SingleButtonModeCover
    from .cover_switch_mode import SwitchModeCover
    from .cover_toggle_mode import ToggleModeCover
    from .cover_toggle_opposite_mode import ToggleOppositeModeCover
    from .cover_wrapped import WrappedCoverTimeBased

    control_mode = options.get(CONF_CONTROL_MODE, CONTROL_MODE_SWITCH)

    tilt_mode_str = options.get(CONF_TILT_MODE, "none")
    tilt_strategy = _resolve_tilt_strategy(
        tilt_mode_str,
        options.get(CONF_TILT_TIME_CLOSE),
        options.get(CONF_TILT_TIME_OPEN),
        safe_tilt_position=options.get(CONF_SAFE_TILT_POSITION, 100),
        max_tilt_allowed_position=options.get(CONF_MAX_TILT_ALLOWED_POSITION),
    )

    # Common params for all subclasses
    common = {
        "device_id": device_id,
        "name": name,
        "tilt_strategy": tilt_strategy,
        "tilt_mode_str": tilt_mode_str,
        "travel_time_close": options.get(CONF_TRAVEL_TIME_CLOSE),
        "travel_time_open": options.get(CONF_TRAVEL_TIME_OPEN),
        "tilt_time_close": options.get(CONF_TILT_TIME_CLOSE),
        "tilt_time_open": options.get(CONF_TILT_TIME_OPEN),
        "travel_startup_delay": options.get(CONF_TRAVEL_STARTUP_DELAY),
        "tilt_startup_delay": options.get(CONF_TILT_STARTUP_DELAY),
        "endpoint_runon_time": options.get(
            CONF_ENDPOINT_RUNON_TIME, DEFAULT_ENDPOINT_RUNON_TIME
        ),
        "min_movement_time": options.get(CONF_MIN_MOVEMENT_TIME),
        "tilt_open_switch": options.get(CONF_TILT_OPEN_SWITCH),
        "tilt_close_switch": options.get(CONF_TILT_CLOSE_SWITCH),
        "tilt_stop_switch": options.get(CONF_TILT_STOP_SWITCH),
        "close_includes_tilt": options.get(
            CONF_CLOSE_INCLUDES_TILT, DEFAULT_CLOSE_INCLUDES_TILT
        ),
        "assumed_state": options.get(CONF_ASSUMED_STATE, DEFAULT_ASSUMED_STATE),
        "force_endpoint_redrive": options.get(
            CONF_FORCE_ENDPOINT_REDRIVE, DEFAULT_FORCE_ENDPOINT_REDRIVE
        ),
        "wait_for_relay_feedback": options.get(
            CONF_WAIT_FOR_RELAY_FEEDBACK, DEFAULT_WAIT_FOR_RELAY_FEEDBACK
        ),
        "recalibrate_before_position": options.get(
            CONF_RECALIBRATE_BEFORE_POSITION, DEFAULT_RECALIBRATE_BEFORE_POSITION
        ),
        "skip_stop_when_idle": options.get(
            CONF_SKIP_STOP_WHEN_IDLE, DEFAULT_SKIP_STOP_WHEN_IDLE
        ),
        "reverse_on_opposite_command": options.get(
            CONF_REVERSE_ON_OPPOSITE_COMMAND, DEFAULT_REVERSE_ON_OPPOSITE_COMMAND
        ),
        "toggle_reverses_last_direction": options.get(
            CONF_TOGGLE_REVERSES_LAST_DIRECTION,
            DEFAULT_TOGGLE_REVERSES_LAST_DIRECTION,
        ),
    }

    if control_mode == CONTROL_MODE_WRAPPED:
        return WrappedCoverTimeBased(
            cover_entity_id=options.get(CONF_COVER_ENTITY_ID, ""),
            reporting=from_profile(options.get(CONF_POSITION_REPORTING)),
            force_time_based_position=options.get(
                CONF_FORCE_TIME_BASED_POSITION, DEFAULT_FORCE_TIME_BASED_POSITION
            ),
            invert=options.get(CONF_INVERT, DEFAULT_INVERT),
            **common,
        )

    switch_args = dict(
        open_switch_entity_id=options.get(CONF_OPEN_SWITCH_ENTITY_ID, ""),
        close_switch_entity_id=options.get(CONF_CLOSE_SWITCH_ENTITY_ID, ""),
        stop_switch_entity_id=options.get(CONF_STOP_SWITCH_ENTITY_ID),
        **common,
    )

    pulse_time = options.get(CONF_PULSE_TIME, DEFAULT_PULSE_TIME)

    if control_mode == CONTROL_MODE_PULSE:
        return PulseModeCover(
            pulse_time=pulse_time,
            send_endpoint_stop=options.get(
                CONF_SEND_ENDPOINT_STOP, DEFAULT_SEND_ENDPOINT_STOP
            ),
            **switch_args,
        )
    elif control_mode == CONTROL_MODE_TOGGLE:
        return ToggleModeCover(
            relay_reports_off=options.get(
                CONF_RELAY_REPORTS_OFF, DEFAULT_RELAY_REPORTS_OFF
            ),
            release_relay_after_pulse=options.get(
                CONF_RELEASE_RELAY_AFTER_PULSE, DEFAULT_RELEASE_RELAY_AFTER_PULSE
            ),
            pulse_time=pulse_time,
            **switch_args,
        )
    elif control_mode == CONTROL_MODE_TOGGLE_OPPOSITE:
        return ToggleOppositeModeCover(
            relay_reports_off=options.get(
                CONF_RELAY_REPORTS_OFF, DEFAULT_RELAY_REPORTS_OFF
            ),
            release_relay_after_pulse=options.get(
                CONF_RELEASE_RELAY_AFTER_PULSE, DEFAULT_RELEASE_RELAY_AFTER_PULSE
            ),
            pulse_time=pulse_time,
            **switch_args,
        )
    elif control_mode == CONTROL_MODE_SINGLE_BUTTON:
        sb_args = dict(switch_args)
        sb_args["tilt_strategy"] = None  # tilt unsupported in this mode
        return SingleButtonModeCover(
            pulse_time=pulse_time,
            relay_reports_off=options.get(
                CONF_RELAY_REPORTS_OFF, DEFAULT_RELAY_REPORTS_OFF
            ),
            **sb_args,
        )
    else:
        return SwitchModeCover(**switch_args)


def devices_from_config(domain_config):
    """Parse configuration and add cover devices."""
    devices = []
    defaults = domain_config.get(CONF_DEFAULTS, {})

    _migrate_yaml_keys(defaults)

    for device_id, config in domain_config[CONF_DEVICES].items():
        name = config.pop(CONF_NAME)

        _migrate_yaml_keys(config)

        # Extract timing values with defaults, then remove from config
        options = {}
        for key, schema_default in _TIMING_DEFAULTS.items():
            options[key] = _get_value(key, config, defaults, schema_default)
            config.pop(key, None)

        # Legacy travel_moves_with_tilt → inline tilt mode
        travel_moves = _get_value(CONF_TRAVEL_MOVES_WITH_TILT, config, defaults, False)
        config.pop(CONF_TRAVEL_MOVES_WITH_TILT, None)
        if travel_moves and options.get(CONF_TILT_MODE) == "none":
            options[CONF_TILT_MODE] = "inline"

        # Entity IDs
        open_switch = config.pop(CONF_OPEN_SWITCH_ENTITY_ID, None)
        close_switch = config.pop(CONF_CLOSE_SWITCH_ENTITY_ID, None)
        stop_switch = config.pop(CONF_STOP_SWITCH_ENTITY_ID, None)
        cover_entity_id = config.pop(CONF_COVER_ENTITY_ID, None)

        # Control mode (handles is_button deprecation)
        control_mode = _resolve_control_mode(config, defaults, bool(cover_entity_id))

        # Per-mode entity requirement lives here, not in SWITCH_COVER_SCHEMA:
        # input_mode may arrive from the defaults block, so the mode is unknown
        # at schema-validation time. wrapped's cover_entity_id is already
        # enforced by ENTITY_COVER_SCHEMA.
        if control_mode == CONTROL_MODE_SINGLE_BUTTON:
            if not open_switch:
                raise vol.Invalid(
                    f"open_switch_entity_id required for {control_mode} cover "
                    f"'{device_id}'"
                )
        elif control_mode != CONTROL_MODE_WRAPPED and not (
            open_switch and close_switch
        ):
            raise vol.Invalid(
                f"open_switch_entity_id and close_switch_entity_id required for "
                f"{control_mode} cover '{device_id}'"
            )

        pulse_time = _get_value(CONF_PULSE_TIME, config, defaults, DEFAULT_PULSE_TIME)
        config.pop(CONF_PULSE_TIME, None)
        relay_reports_off = _get_value(
            CONF_RELAY_REPORTS_OFF, config, defaults, DEFAULT_RELAY_REPORTS_OFF
        )
        config.pop(CONF_RELAY_REPORTS_OFF, None)
        send_endpoint_stop = _get_value(
            CONF_SEND_ENDPOINT_STOP, config, defaults, DEFAULT_SEND_ENDPOINT_STOP
        )
        config.pop(CONF_SEND_ENDPOINT_STOP, None)
        reverse_on_opposite_command = _get_value(
            CONF_REVERSE_ON_OPPOSITE_COMMAND,
            config,
            defaults,
            DEFAULT_REVERSE_ON_OPPOSITE_COMMAND,
        )
        config.pop(CONF_REVERSE_ON_OPPOSITE_COMMAND, None)
        toggle_reverses_last_direction = _get_value(
            CONF_TOGGLE_REVERSES_LAST_DIRECTION,
            config,
            defaults,
            DEFAULT_TOGGLE_REVERSES_LAST_DIRECTION,
        )
        config.pop(CONF_TOGGLE_REVERSES_LAST_DIRECTION, None)

        options[CONF_CONTROL_MODE] = control_mode
        options[CONF_PULSE_TIME] = pulse_time
        options[CONF_RELAY_REPORTS_OFF] = relay_reports_off
        options[CONF_SEND_ENDPOINT_STOP] = send_endpoint_stop
        options[CONF_REVERSE_ON_OPPOSITE_COMMAND] = reverse_on_opposite_command
        options[CONF_TOGGLE_REVERSES_LAST_DIRECTION] = toggle_reverses_last_direction

        if open_switch:
            options[CONF_OPEN_SWITCH_ENTITY_ID] = open_switch
            options[CONF_CLOSE_SWITCH_ENTITY_ID] = close_switch
            options[CONF_STOP_SWITCH_ENTITY_ID] = stop_switch
        if cover_entity_id:
            options[CONF_COVER_ENTITY_ID] = cover_entity_id

        devices.append(
            _create_cover_from_options(options, device_id=device_id, name=name)
        )
    return devices


# ---------------------------------------------------------------------------
# Platform setup
# ---------------------------------------------------------------------------


async def async_setup_platform(hass, config, async_add_entities, _discovery_info=None):
    """Set up the cover platform."""
    _LOGGER.warning(
        "Configuration of Cover Time Based via YAML is deprecated and "
        "will be removed in a future version. Please use the UI to "
        "configure your covers (Settings > Devices & Services > Helpers)"
    )
    async_create_issue(
        hass,
        DOMAIN,
        "deprecated_yaml",
        is_fixable=False,
        severity=IssueSeverity.WARNING,
        translation_key="deprecated_yaml",
    )
    async_add_entities(devices_from_config(config))

    platform = entity_platform.current_platform.get()
    _register_services(platform)


async def async_setup_entry(
    hass: HomeAssistant,
    config_entry: ConfigEntry,
    async_add_entities: AddEntitiesCallback,
) -> None:
    """Set up a single cover entity from a config entry."""
    entity = _create_cover_from_options(
        config_entry.options,
        device_id=config_entry.entry_id,
        name=config_entry.title,
    )
    entity._config_entry_id = config_entry.entry_id
    async_link_to_source_device(hass, entity, config_entry)
    async_add_entities([entity])

    platform = entity_platform.current_platform.get()
    _register_services(platform)


def _admin_only(hass, handler):
    """Wrap a service handler so only an administrator reaches it.

    An internal call carries no user and passes straight through, matching HA's
    own ``async_register_admin_service`` — which cannot be used here because on
    our minimum supported HA it has no ``supports_response`` parameter, and
    stop_calibration returns a response.
    """

    async def wrapped(call):
        if call.context.user_id:
            user = await hass.auth.async_get_user(call.context.user_id)
            if user is None:
                raise UnknownUser(context=call.context)
            if not user.is_admin:
                raise Unauthorized(context=call.context)
        return await handler(call)

    return wrapped


def _register_services(platform):
    """Register entity services on the given platform."""
    platform.async_register_entity_service(
        SERVICE_SET_KNOWN_POSITION, POSITION_SCHEMA, "set_known_position"
    )
    platform.async_register_entity_service(
        SERVICE_SET_KNOWN_TILT_POSITION, TILT_POSITION_SCHEMA, "set_known_tilt_position"
    )
    platform.async_register_entity_service(
        SERVICE_RESYNC, RESYNC_SCHEMA, "async_resync"
    )

    hass = platform.hass

    # The calibration services drive relays and rewrite the config entry's
    # options, so both go through _admin_only, like the websocket commands. The
    # entity services above get their permission check from HA's entity-service
    # machinery; these plain services would have none.
    if not hass.services.has_service(DOMAIN, SERVICE_START_CALIBRATION):

        async def _handle_start_calibration(call):
            entity_id = call.data["entity_id"]
            entity = resolve_entity(hass, entity_id)
            data = {k: v for k, v in call.data.items() if k != "entity_id"}
            await entity.start_calibration(**data)

        hass.services.async_register(
            DOMAIN,
            SERVICE_START_CALIBRATION,
            _admin_only(hass, _handle_start_calibration),
            schema=vol.Schema(
                {
                    vol.Required("entity_id"): cv.entity_id,
                    vol.Required("attribute"): vol.In(CALIBRATABLE_ATTRIBUTES),
                    vol.Required("timeout"): vol.All(
                        vol.Coerce(float), vol.Range(min=1, max=600)
                    ),
                    vol.Optional("direction"): vol.In(["open", "close"]),
                }
            ),
        )

    if not hass.services.has_service(DOMAIN, SERVICE_STOP_CALIBRATION):

        async def _handle_stop_calibration(call):
            entity_id = call.data["entity_id"]
            entity = resolve_entity(hass, entity_id)
            data = {k: v for k, v in call.data.items() if k != "entity_id"}
            return await entity.stop_calibration(**data)

        hass.services.async_register(
            DOMAIN,
            SERVICE_STOP_CALIBRATION,
            _admin_only(hass, _handle_stop_calibration),
            schema=vol.Schema(
                {
                    vol.Required("entity_id"): cv.entity_id,
                    vol.Optional("cancel", default=False): cv.boolean,
                }
            ),
            supports_response=SupportsResponse.OPTIONAL,
        )
