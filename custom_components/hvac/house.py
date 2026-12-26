"""The house: its zones, what the recorder holds about them, and the findings."""

from __future__ import annotations

import asyncio
from dataclasses import dataclass
import datetime as dt
import logging
from typing import Any

from homeassistant.components.recorder import get_instance, history, statistics
from homeassistant.config_entries import ConfigEntry
from homeassistant.const import ATTR_UNIT_OF_MEASUREMENT, STATE_UNAVAILABLE, STATE_UNKNOWN
from homeassistant.core import CALLBACK_TYPE, HomeAssistant, State, callback
from homeassistant.helpers import entity_registry as er
from homeassistant.helpers.dispatcher import async_dispatcher_send
from homeassistant.helpers.event import async_track_time_interval
from homeassistant.helpers.start import async_at_started
from homeassistant.util import dt as dt_util
from homeassistant.util.unit_conversion import TemperatureConverter
import voluptuous as vol

from .advice import advice
from . import auto
from .const import (
    CONF_COOLING_LIMIT,
    CONF_FLOOR,
    CONF_DECIDE_AT,
    CONF_OUTDOOR,
    CONF_NOTIFY,
    CONF_REST,
    CONF_SLEEP_COLD,
    CONF_SLEEP_FROM,
    CONF_SLEEP_LIMIT,
    CONF_SLEEP_TO,
    CONF_SLEEPS,
    CONF_THERMOSTAT,
    CONF_TOO_COLD,
    CONF_TOO_WARM,
    CONF_UNIT,
    CONF_WEATHER,
    CHUNK,
    DAYS_LONG,
    DAYS_SHORT,
    DEFAULT_COOLING_LIMIT,
    COOL_FROM,
    DEFAULT_DECIDE_AT,
    DEFAULT_SLEEP_COLD,
    DEFAULT_TOO_COLD,
    DEFAULT_TOO_WARM,
    DEFAULT_REST,
    DEFAULT_SLEEP_FROM,
    DEFAULT_SLEEP_LIMIT,
    DEFAULT_SLEEP_TO,
    DOMAIN,
    REFRESH,
    YEAR_EVERY,
    SIGNAL_UPDATE,
    SUBENTRY_ZONE,
)
from .findings import Series, Span, house_findings, sleep_findings, zone_findings

_LOGGER = logging.getLogger(__name__)

_GONE = (STATE_UNAVAILABLE, STATE_UNKNOWN)
PERIODS = (DAYS_SHORT, DAYS_LONG)


@dataclass(slots=True)
class Zone:
    """One real thermostat and what the house knows about it."""

    id: str
    name: str
    thermostat: str  # entity id or registry id; resolved when used, so a rename doesn't break it
    floor: int
    sleeps: bool
    sleep_from: dt.time
    sleep_to: dt.time
    sleep_limit: float  # too warm for sleeping at or above this
    sleep_too_cold: float = 60.0
    too_cold: float = 66.0  # outside sleeping hours
    too_warm: float = 78.0

    def asleep(self, clock: dt.time) -> bool:
        """Is this a time at which people sleep here?"""
        if not self.sleeps:
            return False
        if self.sleep_from > self.sleep_to:
            return clock >= self.sleep_from or clock < self.sleep_to
        return self.sleep_from <= clock < self.sleep_to

    def limits(self, clock: dt.time) -> tuple[float, float]:
        """Too cold at or below, too warm at or above, at that time of day."""
        if self.asleep(clock):
            return self.sleep_too_cold, self.sleep_limit
        return self.too_cold, self.too_warm


def _number(value: Any) -> float | None:
    try:
        number = float(value)
    except (TypeError, ValueError):
        return None
    return number if number == number and abs(number) < 1e6 else None


class House:
    """All zones of one config entry."""

    def __init__(self, hass: HomeAssistant, entry: ConfigEntry) -> None:
        self.hass = hass
        self.entry = entry
        # the settings form holds everything, so once it has been saved it stands alone
        settings = dict(entry.options or entry.data)
        self.unit: str = hass.config.units.temperature_unit
        self.weather: str | None = settings.get(CONF_WEATHER)
        self.outdoor: str | None = settings.get(CONF_OUTDOOR)
        self.cooling_limit: float = self._saved(settings, CONF_COOLING_LIMIT, DEFAULT_COOLING_LIMIT)
        self.rest: float = settings.get(CONF_REST, DEFAULT_REST) * 60.0
        self.notify: str | None = settings.get(CONF_NOTIFY) or None
        # Auto decides the mode for the day once, at this time, from the forecast average at which the house cools
        self.points: tuple[dt.time, ...] = (dt.time.fromisoformat(settings.get(CONF_DECIDE_AT, DEFAULT_DECIDE_AT)),)
        self.cool_from: tuple[float, ...] = (COOL_FROM[self.unit],)
        self.zones: dict[str, Zone] = {
            sid: Zone(
                sid,
                sub.title,
                sub.data[CONF_THERMOSTAT],
                int(sub.data.get(CONF_FLOOR, 0)),
                bool(sub.data.get(CONF_SLEEPS)),
                dt.time.fromisoformat(sub.data.get(CONF_SLEEP_FROM, DEFAULT_SLEEP_FROM)),
                dt.time.fromisoformat(sub.data.get(CONF_SLEEP_TO, DEFAULT_SLEEP_TO)),
                self._saved(sub.data, CONF_SLEEP_LIMIT, DEFAULT_SLEEP_LIMIT),
                self._saved(sub.data, CONF_SLEEP_COLD, DEFAULT_SLEEP_COLD),
                self._saved(sub.data, CONF_TOO_COLD, DEFAULT_TOO_COLD),
                self._saved(sub.data, CONF_TOO_WARM, DEFAULT_TOO_WARM),
            )
            for sid, sub in entry.subentries.items()
            if sub.subentry_type == SUBENTRY_ZONE
        }
        # {"house": {days: ...}, "zones": {zone id: {days: ...}}, "advice": [...]}
        self.findings: dict[str, Any] = {}
        self.updated: dt.datetime | None = None
        self._year_done: dt.datetime | None = None
        self._stopped = False
        self._unsubs: list[CALLBACK_TYPE] = []
        self.control: Any = None  # control.Control, set at setup

    def _saved(self, settings: Any, key: str, default: dict[str, float]) -> float:
        """A saved temperature in the house's unit, also after the unit system was changed."""
        if key not in settings:
            return default[self.unit]
        value, unit = float(settings[key]), settings.get(CONF_UNIT)
        if unit and unit != self.unit and unit in TemperatureConverter.VALID_UNITS:
            return round(TemperatureConverter.convert(value, unit, self.unit), 1)
        return value

    # ------------------------------------------------------------- lifecycle

    @callback
    def async_start(self) -> None:
        """Work out the findings once Home Assistant is up, then every few hours."""

        async def first(_hass: HomeAssistant) -> None:
            await self.async_refresh()

        self._unsubs.append(async_at_started(self.hass, first))
        self._unsubs.append(async_track_time_interval(self.hass, self.async_refresh, REFRESH))

    @callback
    def async_stop(self) -> None:
        self._stopped = True
        while self._unsubs:
            self._unsubs.pop()()

    # -------------------------------------------------------------- findings

    async def async_refresh(self, _now: dt.datetime | None = None) -> None:
        """Read the records and work the findings out again. A failure keeps the old ones.

        The last 30 days every time; the whole year at the start and then once a day.
        """
        if not self.zones:
            return
        # one reading of the recorder at a time, also across a reload of the entry
        async with self.hass.data.setdefault(DOMAIN, asyncio.Lock()):
            if self._stopped:
                return
            now = dt_util.utcnow()
            year = self._year_done is None or now - self._year_done >= YEAR_EVERY
            periods = PERIODS if year else (DAYS_SHORT,)
            try:
                found = await get_instance(self.hass).async_add_executor_job(
                    self._work, self._entities(), periods, now
                )
            except Exception:  # noqa: BLE001 - counting must never disturb Home Assistant
                _LOGGER.exception("The findings could not be worked out; the last ones stay")
                return
        if self._stopped:
            return
        if year:
            self.findings = found
            self._year_done = now
        else:
            for days in periods:
                self.findings["house"][days] = found["house"][days]
                for zone_id, zone in found["zones"].items():
                    self.findings["zones"][zone_id][days] = zone[days]
            self.findings["advice"] = found["advice"]
        self.updated = now
        async_dispatcher_send(self.hass, SIGNAL_UPDATE.format(self.entry.entry_id))

    def _entities(self) -> dict[str, tuple[str | None, str | None]]:
        """Per zone: its thermostat and that device's own temperature sensor, as they are now ("": outdoors).

        A zone's temperature always comes from the real thermostat's own device, never from
        anywhere else and never from the virtual thermostat, which measures nothing.
        """
        registry = er.async_get(self.hass)

        def own_sensor(thermostat: str | None) -> str | None:
            """The temperature sensor of the same device, which reads finer than the thermostat shows."""
            entry = registry.async_get(thermostat) if thermostat else None
            if entry is None or entry.device_id is None:
                return None
            for other in er.async_entries_for_device(registry, entry.device_id):
                if (
                    other.domain == "sensor"
                    and other.disabled_by is None
                    and other.platform != DOMAIN
                    and (other.device_class or other.original_device_class) == "temperature"
                ):
                    return other.entity_id
            return None

        def current(stored: str | None) -> str | None:
            if not stored:
                return None
            try:
                return er.async_validate_entity_id(registry, stored)
            except vol.Invalid:
                return None

        out = {}
        for zone in self.zones.values():
            thermostat = current(zone.thermostat)
            out[zone.id] = (thermostat, own_sensor(thermostat))
        out[""] = (current(self.weather), current(self.outdoor))
        return out

    def _in_house_unit(self, state: State, value: float, unit_key: str = ATTR_UNIT_OF_MEASUREMENT) -> float:
        """A recorded temperature in the house's unit, by the unit it was recorded with."""
        unit = state.attributes.get(unit_key)
        if unit and unit != self.unit and unit in TemperatureConverter.VALID_UNITS:
            return TemperatureConverter.convert(value, unit, self.unit)
        return value

    def _readings(self, rows: list[State]) -> Series:
        """A sensor's states as readings; unavailable is a reading of None, so it isn't bridged."""
        return Series(
            [
                (s.last_updated_timestamp, None if (v := _number(s.state)) is None else self._in_house_unit(s, v))
                for s in rows
            ]
        )

    def _work(
        self, entities: dict[str, tuple[str | None, str | None]], periods: tuple[int, ...], now: dt.datetime
    ) -> dict[str, Any]:
        """In the recorder's executor: read the records and count."""
        start = now - dt.timedelta(days=max(periods), hours=6)
        weather, outdoor_sensor = entities[""]
        wanted = [e for zone_id, pair in entities.items() if zone_id for e in pair if e]
        # an outdoor sensor's hourly means are enough; its single readings are read only without them
        hourly = (
            statistics.statistics_during_period(
                self.hass, start, None, {outdoor_sensor}, "hour", {"temperature": self.unit}, {"mean"}
            ).get(outdoor_sensor)
            if outdoor_sensor
            else None
        )
        if not hourly and (outdoor_sensor or weather):
            wanted.append(outdoor_sensor or weather)
        states: dict[str, list[State]] = {e: [] for e in wanted}
        begin = start
        # An empty entity list can mean all entities to the recorder.
        while wanted and begin < now:
            end = min(now, begin + CHUNK)
            piece = history.get_significant_states(
                self.hass, begin, end, wanted, significant_changes_only=False,
                include_start_time_state=begin == start,
            )
            for entity_id, rows in piece.items():
                states[entity_id].extend(rows)
            begin = end
        if hourly:  # the mean of an hour stands for that hour, and for the next where one is missing
            outdoor = Series([(r["start"], r.get("mean")) for r in hourly], hold=2 * 3600)
        elif outdoor_sensor:
            outdoor = self._readings(states[outdoor_sensor])
        else:
            outdoor = self._weather(states.get(weather or "", []))
        stamp = now.timestamp()
        local = lambda ts: dt_util.as_local(dt_util.utc_from_timestamp(ts))  # noqa: E731

        spans: dict[str, list[Span]] = {}
        rooms: dict[str, Series] = {}
        for zone in self.zones.values():
            thermostat, sensor = entities[zone.id]
            rows: list[State] = states.get(thermostat, []) if thermostat else []
            spans[zone.id] = _spans(rows, stamp)
            room = self._readings(states.get(sensor, [])) if sensor else Series([])
            if not room:  # the device has no such sensor, or it never gave a number: what the thermostat shows
                room = Series(
                    [(s.last_updated_timestamp, _number(s.attributes.get("current_temperature"))) for s in rows]
                )
            rooms[zone.id] = room

        found: dict[str, Any] = {"house": {}, "zones": {z: {} for z in self.zones}}
        if max(periods) == DAYS_LONG:  # how each room follows the weather by itself, from the whole year
            found["response"] = auto.learned(spans, rooms, outdoor, start.timestamp(), stamp)
        for days in periods:
            found["house"][days] = house_findings(spans, stamp, local, self.rest, days)
            for zone in self.zones.values():
                result = zone_findings(
                    spans[zone.id], rooms[zone.id], outdoor, stamp, local, self.cooling_limit, days
                )
                if zone.sleeps and rooms[zone.id]:
                    result["sleep"] = sleep_findings(
                        rooms[zone.id], spans[zone.id], stamp, local, zone.sleep_from, zone.sleep_to,
                        zone.sleep_limit, days,
                    ) | {"limit": zone.sleep_limit}
                found["zones"][zone.id][days] = result
        found["advice"] = advice(
            found["house"][DAYS_SHORT],
            [(zone.name, found["zones"][zone.id][DAYS_SHORT]) for zone in self.zones.values()],
            self.unit,
            self.cooling_limit,
            DAYS_SHORT,
        )
        return found

    def _weather(self, rows: list[State]) -> Series:
        """Without an outdoor sensor: the temperature the weather entity showed."""
        return Series(
            [
                (
                    s.last_updated_timestamp,
                    None
                    if (v := _number(s.attributes.get("temperature"))) is None
                    else self._in_house_unit(s, v, "temperature_unit"),
                )
                for s in rows
            ]
        )


def _spans(rows: list[State], now: float) -> list[Span]:
    """A thermostat's recorded states as spans; the last one runs until now."""
    out = []
    for i, state in enumerate(rows):
        end = rows[i + 1].last_updated_timestamp if i + 1 < len(rows) else now
        if state.state in _GONE:
            out.append(Span(state.last_updated_timestamp, end, None, None, None, None))
            continue
        a = state.attributes
        single = _number(a.get("temperature"))
        both = state.state == "heat_cool"
        out.append(
            Span(
                state.last_updated_timestamp,
                end,
                state.state,
                a.get("hvac_action"),
                _number(a.get("target_temp_low")) if both else single if state.state == "heat" else None,
                _number(a.get("target_temp_high")) if both else single if state.state == "cool" else None,
            )
        )
    return out
