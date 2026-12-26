"""The guard: every command to a real thermostat passes through here.

It knows nothing about weather or comfort. It only refuses what must never be sent,
whoever asked. No Home Assistant in here.
"""

from __future__ import annotations

from dataclasses import dataclass
import math
from typing import Any

SET_MODE = "set_hvac_mode"
SET_TEMPERATURE = "set_temperature"
SET_FAN = "set_fan_mode"
FAN_TIMER = "set_fan_timer"  # the fan on for a time, where the thermostat keeps that time itself
LONGEST_FAN = 43200  # seconds a fan is run for at most in one go: twelve hours
SET_PRESET = "set_preset_mode"
TURN_ON = "turn_on"
TURN_OFF = "turn_off"

SINGLE = "temperature"
LOW, HIGH = "target_temp_low", "target_temp_high"
# what each command consists of: (must have one of, may also have)
_FIELDS: dict[str, tuple[tuple[str, ...], tuple[str, ...]]] = {
    SET_MODE: (("hvac_mode",), ()),
    SET_FAN: (("fan_mode",), ()),
    FAN_TIMER: (("duration",), ()),
    SET_PRESET: (("preset_mode",), ()),
    SET_TEMPERATURE: ((SINGLE, LOW, HIGH), ("hvac_mode",)),
    TURN_ON: ((), ()),
    TURN_OFF: ((), ()),
}
OFF = "off"
RANGE_ONLY = ("heat_cool",)  # in these modes a thermostat takes a range
SINGLE_ONLY = ("heat", "cool")  # and in these one temperature


@dataclass(frozen=True, slots=True)
class Thermostat:
    """What a real thermostat accepts, and where it stands now."""

    modes: tuple[str, ...]
    fan_modes: tuple[str, ...]
    presets: tuple[str, ...]
    lowest: float  # the narrower of its own range and the house's limits
    highest: float
    mode: str | None = None
    low: float | None = None  # what it heats to and cools to in a mode with a range
    high: float | None = None
    forbidden: tuple[str, ...] = ()  # modes the outdoor limits rule out right now
    against: tuple[tuple[str, str], ...] = ()  # modes that would work against a running system: (mode, the zone that runs)
    room: float | None = None  # the room's temperature as the thermostat reads it


class Refused(Exception):
    """A command that is not sent. reason is a key for the text; details fill it in."""

    def __init__(self, reason: str, **details: Any) -> None:
        super().__init__(reason)
        self.reason = reason
        self.details = {k: str(v) for k, v in details.items()}


def fan_time(seconds: Any, longest: float = LONGEST_FAN) -> None:
    """Raise Refused unless a fan may be run for this long. longest: the house's own limit, never above twelve hours."""
    longest = min(longest, LONGEST_FAN)
    if isinstance(seconds, bool) or not isinstance(seconds, (int, float)) or not 0 < seconds <= longest:
        raise Refused("fan_time_not_allowed", value=seconds, hours=f"{longest / 3600:g}")


def check(thermostat: Thermostat, service: str, data: dict[str, Any]) -> None:
    """Raise Refused unless this command may be sent to this thermostat."""
    if service not in _FIELDS:
        raise Refused("unknown_command", command=service)
    needed, also = _FIELDS[service]
    for field in data:
        if field not in needed and field not in also:
            raise Refused("unknown_field", command=service, field=field)
    if needed and not any(field in data for field in needed):
        raise Refused("no_temperature" if service == SET_TEMPERATURE else "missing_field", field=needed[0])
    if "hvac_mode" in data:
        _offered(data["hvac_mode"], thermostat.modes, "mode_not_offered")
        if data["hvac_mode"] in thermostat.forbidden:
            raise Refused("outdoor_limit", mode=data["hvac_mode"])
        for mode, zone in thermostat.against:
            if data["hvac_mode"] == mode:
                raise Refused("other_zone_working", mode=mode, zone=zone)
    if service == SET_FAN:
        _offered(data["fan_mode"], thermostat.fan_modes, "fan_mode_not_offered")
    if service == FAN_TIMER:
        _offered("on", thermostat.fan_modes, "fan_mode_not_offered")
        fan_time(data["duration"])
    if service == SET_PRESET:
        _offered(data["preset_mode"], thermostat.presets, "preset_not_offered")
    if service != SET_TEMPERATURE:
        return

    for field in (SINGLE, LOW, HIGH):
        if field not in data:
            continue
        value = data[field]
        if isinstance(value, bool) or not isinstance(value, (int, float)) or not math.isfinite(value):
            raise Refused("not_a_temperature", value=value)
        if value < thermostat.lowest:
            raise Refused("too_low", value=value, limit=thermostat.lowest)
        if value > thermostat.highest:
            raise Refused("too_high", value=value, limit=thermostat.highest)
    ranged = LOW in data or HIGH in data
    if SINGLE in data and ranged:
        raise Refused("single_and_range")
    mode = data.get("hvac_mode", thermostat.mode)
    if mode == OFF:  # switched off with this command, or off already: it takes no temperature
        raise Refused("off_with_temperature")
    if mode in RANGE_ONLY and not ranged:
        raise Refused("needs_a_range", mode=mode)
    if mode in SINGLE_ONLY and ranged:
        raise Refused("needs_one_temperature", mode=mode)
    # in a mode that may not run right now it can sit idle, but it takes no temperature that would start it
    barred = None
    if mode in thermostat.forbidden:
        barred = ("outdoor_limit", {})
    elif (opposed := next((zone for against, zone in thermostat.against if against == mode), None)) is not None:
        barred = ("would_work_against", {"zone": opposed})
    if barred is not None and SINGLE in data:
        room, value = thermostat.room, data[SINGLE]
        if room is None or (value <= room if mode == "cool" else value >= room):
            raise Refused(barred[0], mode=mode, **barred[1])
    if ranged:  # an end that isn't given stays where it is
        low, high = data.get(LOW, thermostat.low), data.get(HIGH, thermostat.high)
        if low is not None and high is not None and low > high:
            raise Refused("low_above_high", low=low, high=high)


def _offered(value: Any, offered: tuple[str, ...], reason: str) -> None:
    if value not in offered:
        raise Refused(reason, value=value)
