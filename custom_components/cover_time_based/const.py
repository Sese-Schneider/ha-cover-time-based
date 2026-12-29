"""Constants for the cover_time_based integration."""

from homeassistant.const import STATE_CLOSED, STATE_OPEN

DOMAIN = "cover_time_based"

# The resync service's known-position domain: the states a user can resync a
# cover to, and the position each re-anchors to (0=closed, 100=open). Shared
# by cover.py's RESYNC_SCHEMA validator and CoverTimeBased.async_resync so the
# accepted values and their meaning are defined exactly once.
RESYNC_POSITIONS = {STATE_CLOSED: 0, STATE_OPEN: 100}

CONF_COVER_ENTITY_ID = "cover_entity_id"

CONF_CONTROL_MODE = "control_mode"
CONTROL_MODE_WRAPPED = "wrapped"
CONTROL_MODE_SWITCH = "switch"
CONTROL_MODE_PULSE = "pulse"
CONTROL_MODE_TOGGLE = "toggle"
CONTROL_MODE_TOGGLE_OPPOSITE = "toggle_opposite"
CONTROL_MODE_SINGLE_BUTTON = "single_button"

CONF_TILT_MODE = "tilt_mode"
CONF_TRAVEL_TIME_CLOSE = "travel_time_close"
CONF_TRAVEL_TIME_OPEN = "travel_time_open"
CONF_TILT_TIME_CLOSE = "tilt_time_close"
CONF_TILT_TIME_OPEN = "tilt_time_open"
CONF_TRAVEL_STARTUP_DELAY = "travel_startup_delay"
CONF_TILT_STARTUP_DELAY = "tilt_startup_delay"
CONF_ENDPOINT_RUNON_TIME = "endpoint_runon_time"
CONF_MIN_MOVEMENT_TIME = "min_movement_time"
DEFAULT_ENDPOINT_RUNON_TIME = 2.0

# Retained only so configs written while the gap was briefly configurable keep
# loading — the key is accepted and ignored. See DIRECTION_CHANGE_DELAY.
CONF_DIRECTION_CHANGE_DELAY = "direction_change_delay"
# Gap between stopping a motor and driving it the other way, so it comes to
# rest first. Fixed, and equal to the value every release has used.
#
# It was briefly per-cover configurable (4.9.0 release candidates only, never a
# promoted release) on the theory that 1.0s was too short for some motors. That
# did not survive the reporter's own hardware: it reverses correctly at 1.0s,
# the value earlier versions already used. The knob's only demonstrated effect
# was allowing values *below* 1.0s, which desync the cover — and in
# toggle-opposite mode the desync is amplified, because a "stop" there is a
# pulse of the opposite relay, which on an already-stopped motor is a movement
# command that runs the cover to its endpoint (issue #153).
#
# 1.0s also dominates any legitimate relay pulse window: momentary-relay
# firmware is documented to hold for well under a second, so whether a rapid
# re-pulse fails because the relay has not released or because the motor has
# not settled, this gap covers both.
DIRECTION_CHANGE_DELAY = 1.0

CONF_CLOSE_INCLUDES_TILT = "close_includes_tilt"
DEFAULT_CLOSE_INCLUDES_TILT = True

CONF_FORCE_TIME_BASED_POSITION = "force_time_based_position"
DEFAULT_FORCE_TIME_BASED_POSITION = False

CONF_POSITION_REPORTING = "position_reporting"
POSITION_REPORTING_RELIABLE = "reliable"
POSITION_REPORTING_UNKNOWN_IS_STOP = "unknown_is_stop"
POSITION_REPORTING_UNRELIABLE = "unreliable"
POSITION_REPORTING_NO_ENDPOINTS = "no_endpoints"
POSITION_REPORTING_COMMAND_ECHO = "command_echo"
POSITION_REPORTING_IGNORE_ALL = "ignore_all"
POSITION_REPORTING_VALUES = (
    POSITION_REPORTING_RELIABLE,
    POSITION_REPORTING_UNKNOWN_IS_STOP,
    POSITION_REPORTING_UNRELIABLE,
    POSITION_REPORTING_NO_ENDPOINTS,
    POSITION_REPORTING_COMMAND_ECHO,
    POSITION_REPORTING_IGNORE_ALL,
)
DEFAULT_POSITION_REPORTING = POSITION_REPORTING_RELIABLE

CONF_INVERT = "invert"
DEFAULT_INVERT = False

CONF_ASSUMED_STATE = "assumed_state"
DEFAULT_ASSUMED_STATE = True

# Toggle mode only. When True (default) the relay is trusted to report its own
# OFF, so a relay still reporting ON is driven OFF first to force a clean edge.
# When False (hardware-managed pulse modules that self-release but never report
# the OFF, e.g. Aqara T2 — see issue #105), toggle mode only ever sends turn_on
# and never turn_off, since a turn_off is itself an activation pulse there.
CONF_RELAY_REPORTS_OFF = "relay_reports_off"
DEFAULT_RELAY_REPORTS_OFF = True

# Toggle modes only. Off by default: a toggle relay is expected to release
# itself after its own brief pulse, so only a turn_on is sent. When True the
# relay is an ordinary one that stays on until told otherwise, and the cover
# turns it off again after the pulse time, as pulse mode does. Needs a relay
# that reports its OFF (relay_reports_off), since the release is a turn_off.
CONF_RELEASE_RELAY_AFTER_PULSE = "release_relay_after_pulse"
DEFAULT_RELEASE_RELAY_AFTER_PULSE = False

# Pulse mode only. When True (default) the integration sends the dedicated stop
# pulse when the cover reaches an endpoint (0%/100%) — required by latching
# controllers that keep running until they receive a stop (issue #129).
# When False, the endpoint stop is skipped: for auto-stop controllers that have
# already halted at their limit switch, a stop pulse received "while stopped"
# triggers a go-to-favourite reposition (classic Somfy "my" behaviour, issue
# #133), so the stop must not be sent at all.
CONF_SEND_ENDPOINT_STOP = "send_endpoint_stop"
DEFAULT_SEND_ENDPOINT_STOP = True

# All modes. When True, an open_cover / close_cover commanded while the tracker
# already believes it is settled at that endpoint is re-driven for the full
# travel time (modeled from the opposite endpoint) instead of being skipped as a
# no-op / short resync. For covers with no position feedback that are also moved
# by an external remote (issue #167), HA's belief is untrustworthy, so the
# endpoint command must actually reach the underlying device.
CONF_FORCE_ENDPOINT_REDRIVE = "force_endpoint_redrive"
DEFAULT_FORCE_ENDPOINT_REDRIVE = False

# All modes, on by default. When True, open_cover / close_cover commanded while
# the cover is travelling the *other* way reverses it (stop, settle, drive) the
# way set_cover_position already does, instead of only stopping it. A command in
# the direction already travelled keeps the move going. Some voice-assistant
# bridges send "set to 0%/100%" as a plain open/close, where an in-motion stop
# is not what the user asked for.
CONF_REVERSE_ON_OPPOSITE_COMMAND = "reverse_on_opposite_command"
DEFAULT_REVERSE_ON_OPPOSITE_COMMAND = True

# All modes, off by default. When True, cover.toggle stops the cover if it is
# moving, moves away from the limit if settled at 0% or 100%, and otherwise
# moves in the opposite direction of its last recorded travel (surviving
# restarts via PositionStore). When False, cover.toggle uses Home Assistant's
# default behaviour (close whenever not closed).
CONF_TOGGLE_REVERSES_LAST_DIRECTION = "toggle_reverses_last_direction"
DEFAULT_TOGGLE_REVERSES_LAST_DIRECTION = False

# When True, movement commands wait for the underlying relay to confirm its state
# change before proceeding. Behaviour is implemented elsewhere; this constant is
# the plumbed per-cover config option.
CONF_WAIT_FOR_RELAY_FEEDBACK = "wait_for_relay_feedback"
DEFAULT_WAIT_FOR_RELAY_FEEDBACK = False

# How long a feedback-gated move (wait_for_relay_feedback) waits for its
# relay's ON confirmation before the command is taken as lost (issue #231).
# Also how long that ON is expected as our own echo: a late report must still
# confirm the move, and none may be expected once the wait has given up.
RELAY_FEEDBACK_TIMEOUT = 12.0

# Default safety window for a relay's own state-change echoes: after it, an
# unmatched pending count is dropped so a stale count can never swallow a
# genuine external press. Sized for a promptly-reporting relay; the feedback
# (issue #231) and pulse paths widen it.
ECHO_PENDING_WINDOW = 5.0

# Slack added past the hold duration when an output is held ON for a while
# and then released: its own OFF echo arrives after the hold, so the pending
# window must outlast hold + round-trip or the echo is read as an external
# change.
PULSE_ECHO_MARGIN = 2.0

# All modes. When True, a set_cover_position command first drives the cover
# fully open — a physical datum, since the motor stalls against its limit — and
# only then moves to the requested position. For a cover with no position
# feedback that an external remote may also have moved (issue #179), the
# believed position is untrustworthy, so a timed move from it lands anywhere;
# the reporter's case is a shutter that must never be driven into an
# obstruction below it. Every move costs a full open plus the run back down
# to the target — between one and two times the cover's full travel time,
# however small the change — which is why it is off by default.
#
# Endpoint targets (0/100) have no separate leg to arm: forcing the drive
# straight to that endpoint (modeled from the opposite one, like
# CONF_FORCE_ENDPOINT_REDRIVE) already recalibrates it, so it just runs once
# instead of a leg A + leg B pair. That carve-out is asymmetric for tilt —
# see CoverTimeBased._recalibration_plan.
CONF_RECALIBRATE_BEFORE_POSITION = "recalibrate_before_position"
DEFAULT_RECALIBRATE_BEFORE_POSITION = False

# Wrapped/pulse modes. A stop issued from HA while the cover is already stopped
# is normally still forwarded to the hardware. On a shutter with a hardware
# "my"/favourite preset (Somfy RTS and similar) that redundant stop drives the
# shutter to its favourite (issue #251). When True, the stop is withheld while
# the cover is believed idle, so the shutter stays put. Off by default, so the
# existing behaviour is unchanged. Honoured only by wrapped and pulse covers
# (see CoverTimeBased._suppresses_stop_when_idle); switch, toggle and single-
# button covers need the stop and ignore it.
CONF_SKIP_STOP_WHEN_IDLE = "skip_stop_when_idle"
DEFAULT_SKIP_STOP_WHEN_IDLE = False

# Show a wrapped cover on the device page of the cover it wraps (issue #304).
# Off by default: on HA 2025.8+ HA then puts the device's name in front of the
# cover's name, so turning it on for existing covers would rename them.
CONF_LINK_TO_DEVICE = "link_to_device"
DEFAULT_LINK_TO_DEVICE = False
