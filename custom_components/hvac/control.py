"""Control: the one writer of a real thermostat's mode and temperature.

A simple supervisor. The house's mode is decided once a day, in the morning, from the forecast for the
day ahead. After that it changes only when a room crosses its threshold on the other side, when a
person asks for something, and for the outdoor limits. Each look puts every thermostat in the house's
mode and sets the temperature a person asked for on a virtual thermostat. Otherwise the thermostats
run by themselves, on their own schedules.

A real thermostat is always written in the same order: its mode, wait until it shows that mode, then
its temperature. A thermostat drops its temperature when its mode changes. What is done at a
thermostat itself is left alone, except its mode: Heat or Cool chosen there is a person's choice for
the house, and its own auto is replaced by the house's mode.
"""

from __future__ import annotations

import asyncio
from collections import deque
import datetime as dt
import logging
import time
from typing import TYPE_CHECKING, Any

from homeassistant.const import STATE_UNAVAILABLE, STATE_UNKNOWN
from homeassistant.core import CALLBACK_TYPE, Event, HomeAssistant, State, callback
from homeassistant.exceptions import HomeAssistantError, ServiceValidationError
from homeassistant.helpers.dispatcher import async_dispatcher_send
from homeassistant.helpers.event import async_call_later, async_track_state_change_event, async_track_time_interval
from homeassistant.helpers.storage import Store
from homeassistant.util import dt as dt_util
from homeassistant.util.unit_conversion import TemperatureConverter

from . import auto
from .const import (
    BACK_IN,
    CONTROL_EVERY,
    DEFAULT_SLEEP_FROM,
    DEFAULT_SLEEP_TO,
    DECIDE_WITHIN,
    EDGE,
    FORECAST_WAIT,
    DOMAIN,
    ECHO_WITHIN,
    FORECAST_EVERY,
    FORECAST_RETRY,
    HOLD_AT_MOST,
    HOLD_FOR,
    KEEP_OUTDOOR,
    LOAD_WITHIN,
    LEAST_DRIFT,
    LEAST_READINGS,
    LEAST_WEATHER,
    LONGEST_PAUSE,
    MARGIN,
    MAX_COMMANDS_PER_HOUR,
    OUTLOOK_HOURS,
    ROOM_CHANGES_A_DAY,
    SETTLE,
    OWN_AFTER_MODE,
    PASSES,
    RETRY_AFTER,
    SIGNAL_UPDATE,
    STEP,
)
from .guard import OFF, SET_MODE, SET_TEMPERATURE
from .reasons import NOTE, sentence

if TYPE_CHECKING:
    from .climate import VirtualThermostat
    from .house import House, Zone

_LOGGER = logging.getLogger(__name__)

_GONE = (STATE_UNAVAILABLE, STATE_UNKNOWN)
ON_ITS_OWN = ("eco", "away")  # a thermostat's own states in which it looks after itself
OWN_AUTO = ("heat_cool", "auto")  # a thermostat's own auto: never left standing on a zone that is handed over
FORECASTS_KEPT = 400 * 24  # hourly records of what the forecast said, for judging it later


def _number(value: Any) -> float | None:
    try:
        number = float(value)
    except (TypeError, ValueError):
        return None
    return number if number == number and abs(number) < 1e6 else None


class Control:
    """Carries out Auto for the zones that are handed to it, and watches all of them."""

    def __init__(self, hass: HomeAssistant, house: House) -> None:
        self.hass = hass
        self.house = house
        self.thermostats: dict[str, VirtualThermostat] = {}  # the virtual thermostats, by zone
        self.mode: str | None = None  # the one mode the house is in
        self.since: dt.datetime | None = None
        self.reason: tuple[str, dict[str, str]] = ("starting", {})
        self.zone_reasons: dict[str, tuple[str, dict[str, str]]] = {}
        # between which temperatures each zone's room is left alone: its comfort limits at this time of day
        self.comfort: dict[str, tuple[float, float]] = {}
        self.rates: dict[str, auto.Rates] = {}  # how fast each zone's room changes: heating, cooling, and by itself
        self.decided_from: str | None = None  # what the day's mode was last decided from: the rooms, or the forecast average
        self.predicted: dict[str, tuple[float, float]] = {}  # then: the lowest and highest each room would reach by itself
        self.changed_for: tuple[str, dict[str, str]] | None = None  # why the house was last changed
        self.notes: deque[tuple[dt.datetime, str, str, dict[str, str]]] = deque(maxlen=20)  # when, zone, what, details
        self.decided: dt.datetime | None = None  # the last time a look went through without a fault
        self.outdoor: float | None = None  # the best value known
        self.outdoor_source: str | None = None  # the entity that reports it now
        self._outdoor_at = 0.0
        # What a person asked for on a virtual thermostat: the room temperature wanted, per zone.
        self._target: dict[str, float] = {}
        self._confirmed: set[str] = set()  # zones whose thermostat has shown it
        self._superseded: dict[str, tuple[float, float]] = {}  # one sent before it that hadn't shown yet, and when
        self._loading: dict[str, float] = {}  # until when a thermostat's own temperature for a new mode may still show
        self._refused: tuple[str, HomeAssistantError] | None = None  # a temperature a thermostat didn't take behind its mode
        self._held: tuple[str, str, float] | None = None  # the mode a person chose, at which zone, and when
        self._held_at: float | None = None  # what that zone's thermostat was set to then
        self._showed: dict[str, str] = {}  # the mode each thermostat showed at the last look
        self._asked: dict[str, dict[str, float]] = {}  # the modes Auto asked of each thermostat, and when it asked for each
        self._wall: dict[str, tuple[str, float]] = {}  # a mode set at a thermostat itself, and since when it stands
        self._retry: dict[str, float] = {}  # per thermostat ("" for the house): after a command that failed, nothing more is asked before this
        self._shows_by: dict[str, float] = {}  # a temperature that was sent has until then to show, before it is sent again
        self._from: dict[str, float | None] = {}  # what each thermostat showed when the temperature asked for was last sent to it
        self._fails: dict[str, int] = {}  # commands in a row that a thermostat didn't take: each pause is twice the last
        self._failed: dict[str, str] = {}  # the change of the house's mode that failed last: which zone, into what
        self._seen: dict[str, tuple[str | None, float]] = {}  # what each system was last seen doing, and when
        self._decided_for: str | None = None  # the decision point that has been dealt with
        self._plan: auto.Decision | None = None  # what was decided there, for the hours until the next one
        self._changed_at: float | None = None  # when the house's mode last changed
        self._worked_at: float | None = None  # when a system in the house was last heating or cooling
        self._turned: dict[str, tuple[str, int]] = {}  # for each mode: the part of the day, and how often the house changed to it for a room in it
        self._carried = False  # the house has been changed for it: that happens once in those hours
        self._began: float | None = None  # the first look
        self.next_decision: dt.datetime | None = None
        self.outlook: float | None = None  # the forecast average the last decision was made on
        self._sent: dict[str, deque[float]] = {}  # commands per thermostat in the last hour
        self._why: HomeAssistantError | None = None  # why the last command wasn't carried out
        self._forecast: list[tuple[float, float]] = []  # the hours ahead: when each begins, and its temperature
        self._weather: str | None = None
        self._forecast_due = 0.0
        self._forecast_task: asyncio.Task[None] | None = None
        self._forecasts: Store | None = None
        self._record: list[list[Any]] | None = None
        self._inputs: set[str] = set()
        self._unsubscribe_inputs: CALLBACK_TYPE | None = None
        self._lock = asyncio.Lock()
        self._again = False
        self._stopped = False
        self._unsubs: list[CALLBACK_TYPE] = []

    # -------------------------------------------------------- what others ask

    @property
    def active(self) -> bool:
        return bool(self.house.zones)

    @property
    def current_outdoor(self) -> float | None:
        """Only a reading that is current says whether a room will warm or cool by itself."""
        return self.outdoor if self.outdoor_source else None

    @property
    def forecast_available(self) -> bool:
        return bool(self._forecast)

    def learned(self, names: dict[str, str]) -> dict[str, dict[str, float | int | None]] | None:
        """What the records say each room does by itself: how fast it follows the weather (per degree of
        difference, an hour) and what it gains besides (degrees an hour). None for a room not yet known."""
        found = (getattr(self.house, "findings", None) or {}).get("response") or {}
        out: dict[str, dict[str, float | int | None]] = {}
        for zone_id, response in found.items():
            fit = response.fit(LEAST_READINGS, LEAST_WEATHER[self.house.unit])
            out[names.get(zone_id, zone_id)] = {
                "readings": response.count,
                "per_degree": round(fit[0], 4) if fit else None,
                "gain": round(fit[1], 2) if fit else None,
            }
        return out or None

    def kept(self) -> dict[str, Any]:
        """What keeps heat and cool from taking turns, to be kept over a restart: when the mode last changed, when a
        system last ran (to five minutes), and how often the house changed for a room today."""
        ran = None if self._worked_at is None else self._worked_at // 300 * 300
        return {"changed_at": self._changed_at, "worked_at": ran, "turned": {mode: list(day) for mode, day in self._turned.items()}}

    def restore_kept(self, kept: Any) -> None:
        """After a restart, or after the settings were saved: what was kept stands again, where nothing newer is known."""
        if not isinstance(kept, dict):
            return
        now = time.time()
        for name in ("changed_at", "worked_at"):
            value = kept.get(name)
            if isinstance(value, (int, float)) and not isinstance(value, bool) and 0 < value <= now and getattr(self, f"_{name}") is None:
                setattr(self, f"_{name}", float(value))
        for mode, day in (kept.get("turned") or {}).items():
            if mode in auto.OTHER and mode not in self._turned and isinstance(day, (list, tuple)) and len(day) == 2:
                self._turned[mode] = (str(day[0]), int(day[1]))

    def naturally(self, zone_id: str) -> str | None:
        """What a zone's room does by itself while nothing runs: gaining, losing or steady. None while not known."""
        rates = self.rates.get(zone_id)
        return rates.naturally(time.time(), LEAST_DRIFT[self.house.unit]) if rates else None

    def forbidden(self) -> tuple[str, ...]:
        """Modes that the outdoor limit rules out right now, for anyone: cooling when it is too cold outdoors for it."""
        self._read_outdoor(self.house._entities(), time.time())  # noqa: SLF001
        if self.outdoor is None:
            return ()
        return (auto.COOL,) if self.outdoor < self.house.cooling_limit else ()

    def working(self, zone_id: str) -> str | None:
        """The mode a zone's system is working in right now. One out of reach counts as going on for an hour."""
        state = self._state(zone_id)
        if self._usable(state):
            doing = self._doing(state, _number(state.attributes.get("current_temperature")))
        else:
            doing, at = self._seen.get(zone_id, (None, 0.0))
            doing = doing if time.time() - at < HOLD_FOR else None
        return {auto.HEATING: auto.HEAT, auto.COOLING: auto.COOL}.get(doing)

    def against(self, zone_id: str) -> tuple[tuple[str, str], ...]:
        """Modes ruled out for this zone: a system that Auto can't switch is running the other way."""
        unprotected = self.forbidden()  # a system that may not run at all in this weather is not protected
        return tuple(
            (auto.OTHER[mode], other.name)
            for other in self.house.zones.values()
            if other.id != zone_id and not self._managed(other) and (mode := self.working(other.id)) and mode not in unprotected
        )

    def asked(self, zone_id: str) -> tuple[float, float] | None:
        """The room temperature a person asked for in this zone: what it is heated to, and cooled to."""
        target = self._target.get(zone_id)
        return None if target is None else (target, target)

    def held(self, zone_id: str) -> str | None:
        """The mode a person chose at this zone and the house is held in."""
        return self._held[0] if self._held is not None and self._held[1] == zone_id else None

    def held_since(self, zone_id: str) -> float | None:
        return self._held[2] if self.held(zone_id) is not None else None

    @callback
    def restore(self, zone_id: str, target: Any, held: Any = None, since: Any = None) -> None:
        """After a restart: what a person had asked for stands again, if the thermostat still shows it."""
        if (value := _number(target)) is not None:
            self._target[zone_id] = value
            self._confirmed.add(zone_id)  # it had shown it: if it shows something else now, that has moved on
        if held in auto.OTHER:
            try:
                self._held = (held, zone_id, float(since))
            except (TypeError, ValueError):
                self._held = (held, zone_id, time.time())

    @callback
    def switched_off(self, zone_id: str) -> None:
        """A person switched this zone off: nothing is asked for it any more, and it holds the house in nothing."""
        self._forget(zone_id)
        if self.held(zone_id) is not None:
            self._held = None

    def _forget(self, zone_id: str) -> None:
        for kept in (self._target, self._superseded, self._loading, self._shows_by, self._from):
            kept.pop(zone_id, None)
        self._confirmed.discard(zone_id)

    # ------------------------------------------------- what a person asks for
    #
    # One request at a time for the whole house. A request that can't be carried out raises, and nothing of
    # it is kept or tried again later.

    async def async_asked_temperature(self, zone_id: str, value: float, context: Any = None, with_mode: bool = False) -> None:
        """A temperature set on the virtual thermostat: the room is wanted there, and the mode is decided now.

        with_mode: it came together with Heat or Cool, which was just chosen: then it is for that mode.
        """
        async with self._lock:
            zone, state, now = self.house.zones[zone_id], self._ready(zone_id), time.time()
            unit = self.house.unit
            room = self._room(zone, state, self.house._entities())  # noqa: SLF001
            forbidden = self.forbidden()
            # A setting doesn't wait: below the room it needs cooling, above it heating, right then.
            wants = auto.target_side(room, value, MARGIN[self.house.unit])
            if with_mode:
                wants = None
            old, shown = self._target.get(zone_id), _number(state.attributes.get("temperature"))
            was = (old, zone_id in self._confirmed)
            if old is not None and not self._close(old, value) and not self._close(shown, old):
                self._superseded[zone_id] = (old, now)  # still on its way: it may show after this one
            self._target[zone_id] = value
            self._from[zone_id] = shown
            self._confirmed.discard(zone_id)
            refused = self._refused = None
            held = self._held
            if wants is not None and wants != self.mode and wants not in forbidden:
                self._held = None  # the newer request counts
            if wants is not None and wants != self.mode and wants not in forbidden:
                moved = self._blocked(wants) is None and await self._switch(wants, "change_asked", {"zone": zone_id}, zone_id, context)
                if moved:
                    self._plan = None  # what a person asks comes before what was decided for these hours
            elif state.state != self.mode:  # it was off: the mode first, then the temperature
                moved = await self._into_mode(zone_id, context)
            else:
                moved = True
                if (refused := await self._send(zone_id, SET_TEMPERATURE, context, temperature=value)) is None:
                    self._shows_by[zone_id] = now + RETRY_AFTER  # sent: it gets its time to show before it is sent again
            if not moved:
                self._held = held
                self._forget(zone_id)
                if was[0] is not None:  # what had been asked before stands again
                    self._target[zone_id] = was[0]
                    if was[1]:
                        self._confirmed.add(zone_id)
                raise self._cant(zone_id, wants or self.mode)
            if refused is not None:
                self._note(zone, "temperature_not_taken")
            elif self._refused is not None and self._refused[0] == zone_id:
                refused = self._refused[1]  # its mode changed, but it didn't take the temperature behind it
            if refused is not None:
                raise refused  # the thermostat didn't take the temperature: it is kept, and sent again
        await self.async_evaluate()

    async def async_asked_mode(self, zone_id: str, mode: str, context: Any = None) -> None:
        """Heat or Cool chosen on the virtual thermostat: the house changes to it and is held in it."""
        async with self._lock:
            self._ready(zone_id)
            if not await self._chosen(zone_id, mode, context):
                raise self._cant(zone_id, mode)
        await self.async_evaluate()

    async def async_asked_auto(self, zone_id: str, context: Any = None) -> None:
        """Auto chosen: a command, not a mode. The house chooses again, and a thermostat that was off comes on."""
        async with self._lock:
            state = self._ready(zone_id)
            if self.held(zone_id) is not None:
                self._held = None
            if state.state != self.mode and not await self._into_mode(zone_id, context):
                raise self._cant(zone_id, self.mode)

    def _ready(self, zone_id: str) -> State:
        """This zone's thermostat, reachable, with a mode for the house to be in."""
        state = self._state(zone_id)
        if not self._usable(state):
            raise ServiceValidationError(translation_domain=DOMAIN, translation_key="thermostat_unavailable")
        if self.mode is None:
            self._start_in([self.house.zones[zone_id]])
        return state

    async def _chosen(self, zone_id: str, mode: str, context: Any = None, hold: bool = True) -> bool:
        """A person chose this mode. False, with the house as it was, if it can't be.

        hold: chosen on the virtual thermostat (a card, a voice assistant): then the house is held in it,
        for a while. Chosen at the thermostat itself, the house follows, and nothing is held.
        """
        if mode in self.forbidden() or self._blocked(mode) is not None:
            return False
        if mode != self.mode:
            if not await self._switch(mode, "change_asked", {"zone": zone_id}, zone_id, context):
                return False
        elif self._state(zone_id).state != mode and not await self._into_mode(zone_id, context):
            return False
        if hold:
            self._held, self._held_at = (mode, zone_id, time.time()), None
        self._plan = None  # what a person chooses comes before what was decided for the day
        return True

    def _cant(self, zone_id: str, mode: str | None) -> HomeAssistantError:
        """Why the house couldn't do what a person asked, for whoever asked."""
        details = {"mode": mode or ""}
        if mode in self.forbidden():
            return ServiceValidationError(translation_domain=DOMAIN, translation_key="outdoor_limit", translation_placeholders=details)
        if mode and (running := self._blocked(mode)) is not None:
            details["zone"] = running.name
            return ServiceValidationError(translation_domain=DOMAIN, translation_key="other_zone_working", translation_placeholders=details)
        if getattr(self._why, "translation_key", None) == "command_limit_reached":
            return self._why
        failed = self.reason[1].get("zone", zone_id) if self.reason[0] == "change_failed" else zone_id
        details["zone"] = self.house.zones[failed].name
        return HomeAssistantError(translation_domain=DOMAIN, translation_key="house_did_not_follow", translation_placeholders=details)

    # ------------------------------------------------------------- lifecycle

    @callback
    def async_start(self) -> None:
        if not self.active:
            return
        self._unsubs.append(async_track_time_interval(self.hass, self.async_evaluate, CONTROL_EVERY))
        self.async_poke()

    @callback
    def async_stop(self) -> None:
        self._stopped = True
        self._cancel_forecast()
        if self._unsubscribe_inputs:
            self._unsubscribe_inputs()
            self._unsubscribe_inputs = None
        while self._unsubs:
            self._unsubs.pop()()

    @callback
    def async_poke(self) -> None:
        """Something changed: look again soon. Not before every thermostat has registered."""
        if self._unsubs and not self._stopped:
            self.hass.async_create_task(self.async_evaluate())

    @callback
    def _input_changed(self, _event: Event) -> None:
        self.async_poke()

    async def async_evaluate(self, _now: dt.datetime | None = None) -> None:
        """Read the house, ask Auto, carry it out. One at a time; a fault sends nothing more."""
        if self._stopped or not self.active:
            return
        if self._lock.locked():
            self._again = True
            return
        async with self._lock:
            for _ in range(PASSES):
                if self._stopped:
                    break
                self._again = False
                try:
                    await self._evaluate()
                    self.decided = dt_util.utcnow()
                except Exception:  # noqa: BLE001 - a fault here must leave the thermostats as they are
                    _LOGGER.exception("Auto could not be carried out; the thermostats stay as they are")
                    self.reason = ("failed", {})
                if not self._again:
                    break
        async_dispatcher_send(self.hass, SIGNAL_UPDATE.format(self.house.entry.entry_id))

    async def async_evaluate_now(self) -> None:
        """The same, and not back before a whole look has been made after this was asked."""
        await self.async_evaluate()
        async with self._lock:
            pass

    # ---------------------------------------------------------------- reading

    def _state(self, zone_id: str) -> State | None:
        thermostat = self.thermostats.get(zone_id)
        if thermostat is not None:
            return thermostat.real_state
        # Its virtual thermostat is disabled: the zone is left alone, but what its system does is still seen, so
        # that nothing is started against it.
        real = self.house._entities().get(zone_id, (None, None))[0]  # noqa: SLF001
        return self.hass.states.get(real) if real else None

    def _usable(self, state: State | None) -> bool:
        return state is not None and state.state not in _GONE

    def _managed(self, zone: Zone) -> bool:
        """Auto writes this zone's thermostat: its virtual thermostat is there, and it is in reach, switched on and not looking after itself."""
        state = self._state(zone.id)
        return (
            zone.id in self.thermostats and self._usable(state)
            and state.state != OFF and state.attributes.get("preset_mode") not in ON_ITS_OWN
        )

    def _is_off(self, zone: Zone) -> bool:
        """Its thermostat is switched off: the wrong mode like any other, which it may stay in for a while. It is
        switched on again when a temperature is set there, when its own room reaches a limit, or when the house
        changes mode."""
        state = self._state(zone.id)
        return (
            zone.id in self.thermostats and self._usable(state)
            and state.state == OFF and state.attributes.get("preset_mode") not in ON_ITS_OWN
        )

    def _woke(self, zone: Zone, mode: str) -> None:
        """Auto switched a thermostat on that had been switched off. That is never done quietly: it is noted and told."""
        self._note(zone, "switched_on", mode=mode)
        self._tell(sentence("switched_on", {"zone": zone.name, "mode": mode}, {}, NOTE))

    def _tell(self, text: str) -> None:
        """A notification: to the notify service that is set, else as a notification in Home Assistant."""
        domain, _, service = (self.house.notify or "").partition(".")

        async def send() -> None:
            try:
                if service and self.hass.services.has_service(domain, service):
                    await self.hass.services.async_call(domain, service, {"title": "HVAC", "message": text})
                else:
                    await self.hass.services.async_call("persistent_notification", "create", {"title": "HVAC", "message": text})
            except Exception:  # noqa: BLE001 - telling must never disturb what Auto does
                _LOGGER.exception("A notification could not be sent: %s", text)

        self.hass.async_create_task(send())

    def _close(self, a: float | None, b: float | None) -> bool:
        """The same temperature, also when a thermostat rounds what it was sent."""
        return a is not None and b is not None and abs(a - b) < 0.6 * STEP[self.house.unit]

    def _doing(self, state: State, room: float | None) -> str | None:
        """What a system is doing. One that doesn't say is taken to work whenever its room calls for it."""
        action = state.attributes.get("hvac_action")
        if state.state == OFF or (action, state.state) in ((auto.HEATING, auto.COOL), (auto.COOLING, auto.HEAT)):
            return None  # it has left that mode and its report hasn't caught up
        if action is not None:
            return action
        target = _number(state.attributes.get("temperature"))
        if room is None or target is None:
            return None
        if state.state == auto.HEAT and room < target:
            return auto.HEATING
        return auto.COOLING if state.state == auto.COOL and room > target else None

    def _room(self, zone: Zone, state: State | None, sensors: dict[str, tuple[str | None, str | None]]) -> float | None:
        """The room's temperature: its thermostat's device sensor, else what the thermostat shows."""
        if not self._usable(state):
            return None
        sensor = sensors.get(zone.id, (None, None))[1]
        reading = self.hass.states.get(sensor) if sensor else None
        if self._usable(reading) and (value := _number(reading.state)) is not None:
            return self._converted(value, reading.attributes.get("unit_of_measurement"))
        return _number(state.attributes.get("current_temperature"))

    def _converted(self, value: float, unit: str | None) -> float:
        if unit and unit != self.house.unit and unit in TemperatureConverter.VALID_UNITS:
            return TemperatureConverter.convert(value, unit, self.house.unit)
        return value

    def _read_outdoor(self, sensors: dict[str, tuple[str | None, str | None]], now: float) -> None:
        """The local sensor first, else the weather entity. A recent reading still serves the outdoor limits."""
        weather, sensor = sensors.get("", (None, None))
        for entity_id in (sensor, weather):
            reading = self.hass.states.get(entity_id) if entity_id else None
            if not self._usable(reading):
                continue
            reported = min(now, reading.last_reported_timestamp)  # looking again doesn't renew an old observation
            if now - reported > KEEP_OUTDOOR:
                continue
            if entity_id == sensor:
                value, unit = reading.state, reading.attributes.get("unit_of_measurement")
            else:
                value, unit = reading.attributes.get("temperature"), reading.attributes.get("temperature_unit")
            if (number := _number(value)) is not None:
                self.outdoor = self._converted(number, unit)
                self.outdoor_source, self._outdoor_at = entity_id, reported
                return
        self.outdoor_source = None
        if now - self._outdoor_at > KEEP_OUTDOOR:
            self.outdoor = None

    @callback
    def _watch_inputs(self, sensors: dict[str, tuple[str | None, str | None]], now: float) -> None:
        """Look again when a room sensor or the weather changes, and read the forecast twice an hour."""
        weather = sensors[""][0]
        inputs = {sensor for _, sensor in sensors.values() if sensor} | ({weather} if weather else set())
        if inputs != self._inputs:
            if self._unsubscribe_inputs:
                self._unsubscribe_inputs()
            self._unsubscribe_inputs = async_track_state_change_event(self.hass, inputs, self._input_changed)
            self._inputs = inputs
        if weather and not self._usable(self.hass.states.get(weather)):
            weather = None
        if weather != self._weather:
            self._cancel_forecast()
            self._weather, self._forecast, self._forecast_due = weather, [], now
        if weather and now >= self._forecast_due and self._forecast_task is None:
            self._forecast_due = now + FORECAST_EVERY
            self._forecast_task = self.hass.async_create_task(self._refresh_forecast(weather, now), eager_start=False)

    def _cancel_forecast(self) -> None:
        if self._forecast_task is not None:
            self._forecast_task.cancel()
            self._forecast_task = None

    async def _refresh_forecast(self, weather: str, now: float) -> None:
        """The hours ahead, read in the background: nothing waits for it, and only a new result asks for a look."""
        try:
            try:
                async with asyncio.timeout(20):
                    answer = await self.hass.services.async_call(
                        "weather", "get_forecasts", {"entity_id": weather, "type": "hourly"}, blocking=True, return_response=True
                    )
                state = self.hass.states.get(weather)
                unit = state.attributes.get("temperature_unit") if state else None
                hours: list[tuple[float, float]] = []
                for index, hour in enumerate((answer or {}).get(weather, {}).get("forecast", [])[:30]):
                    begins = dt_util.parse_datetime(str(hour["datetime"])) if hour.get("datetime") else None
                    if (value := _number(hour.get("temperature"))) is None:
                        if begins is None:
                            break  # without times, a later hour can't be told from the missing one
                        continue  # an hour with no temperature is left out; the others keep their own times
                    hours.append((begins.timestamp() if begins else now - now % 3600 + index * 3600, self._converted(value, unit)))
            except Exception:  # noqa: BLE001 - without a forecast the rooms decide
                _LOGGER.debug("No forecast from %s", weather, exc_info=True)
                hours = []
            if self._stopped or weather != self._weather:
                return
            if len(hours) < 3:
                hours = []
                self._forecast_due = min(self._forecast_due, time.time() + FORECAST_RETRY)  # asked again soon
            if hours != self._forecast:
                self._forecast = hours
                self.async_poke()
            if hours:
                try:
                    await self._remember(now, [temperature for _, temperature in hours[:6]])
                except Exception:  # noqa: BLE001 - the record of forecasts is optional
                    _LOGGER.warning("Could not save the hourly forecast", exc_info=True)
        finally:
            if self._forecast_task is asyncio.current_task():
                self._forecast_task = None

    async def _remember(self, now: float, hours: list[float]) -> None:
        """Keep what the forecast said, once an hour: later it shows how well it could have been known."""
        if self._forecasts is None:
            self._forecasts = Store(self.hass, 1, f"{DOMAIN}.forecasts")
        if self._record is None:
            self._record = await self._forecasts.async_load() or []
        if self._record and now - self._record[-1][0] < 3300:
            return
        self._record.append([round(now), [round(v, 1) for v in hours]])
        del self._record[:-FORECASTS_KEPT]
        self._forecasts.async_delay_save(lambda: self._record or [], 60)

    # --------------------------------------------------------------- the look

    async def _evaluate(self) -> None:
        now, clock, unit = time.time(), dt_util.now().time(), self.house.unit
        sensors = self.house._entities()  # noqa: SLF001 - the same lookup the findings use
        if self._unsubs:
            self._watch_inputs(sensors, now)
        self._read_outdoor(sensors, now)
        zones = self.house.zones
        self.comfort = {zone.id: zone.limits(clock) for zone in zones.values()}
        states = {zid: self._state(zid) for zid in zones}
        rooms: dict[str, float | None] = {}
        doing: dict[str, str | None] = {}
        said: dict[str, tuple[str, dict[str, str]]] = {}  # what is said here about a zone comes before what Auto says
        for zone in zones.values():
            state = states[zone.id]
            rooms[zone.id] = self._room(zone, state, sensors)
            if self._usable(state):
                doing[zone.id] = self._doing(state, rooms[zone.id])
                self._seen[zone.id] = (doing[zone.id], now)
            else:
                last, at = self._seen.setdefault(zone.id, (None, now))
                doing[zone.id] = last if now - at < HOLD_FOR else None
                if zone.id in self.thermostats:
                    said[zone.id] = ("unavailable", {})
                continue
            if zone.id not in self.thermostats:
                continue  # its virtual thermostat is disabled: the zone is only seen
            if state.state == OFF:  # switched off, by a person: out of everything
                self.switched_off(zone.id)
                if self._showed.get(zone.id) not in (None, OFF):
                    self._note(zone, "turned_off")
                self._showed[zone.id] = OFF  # known to be off: a mode it shows later was chosen at the thermostat
            elif not self._managed(zone):
                said[zone.id] = ("on_its_own", {})
        # How fast each room changes: while its own system heats or cools it, and by itself while nothing in the
        # house runs. Read at every look, whatever is decided.
        working = any(what in (auto.HEATING, auto.COOLING) for what in doing.values())
        if working:
            self._worked_at = now
        for zone in zones.values():
            own = doing.get(zone.id)
            state_of = own if own in (auto.HEATING, auto.COOLING) else None if working else auto.IDLE
            self.rates.setdefault(zone.id, auto.Rates()).observe(now, rooms[zone.id], state_of)
        managed = [zone for zone in zones.values() if self._managed(zone)]
        switched_off = [zone for zone in zones.values() if self._is_off(zone)]
        self._hold_ends(managed, states, now)
        if not managed and not switched_off:  # nobody to choose for: when a zone comes back, the mode is read from the thermostats again
            self.mode = self.since = None
            self.reason, self.zone_reasons = ("nothing_to_do", {}), said
            return
        if self.mode is None:
            self._start_in(managed or switched_off)  # all switched off: there is a house's mode all the same, for the room that reaches a limit

        for zone in managed:
            state = states[zone.id]
            shown, before = state.state, self._showed.get(zone.id)
            self._showed[zone.id] = shown
            late = now - self._asked.get(zone.id, {}).get(shown, 0.0) < ECHO_WITHIN  # a mode Auto asked for itself, shown only now
            if before is not None and shown != before and shown != self.mode:
                # It reports a mode that is not the house's: it is dealt with at this look, not after the pause that
                # follows a command it did not take. A put-back that fails is paused for like any other.
                self._retry.pop(zone.id, None)
                if not late:
                    self._wall[zone.id] = (shown, now)  # its mode was changed at the thermostat itself
                    async_call_later(self.hass, SETTLE, self.async_evaluate)
            elif zone.id in self._wall and self._wall[zone.id][0] != shown:
                del self._wall[zone.id]
            if (wall := self._wall.get(zone.id)) is not None:
                if now - wall[1] < SETTLE:  # it counts once it has stood for half a minute
                    said[zone.id] = ("waits_settling", {})
                    continue
                del self._wall[zone.id]
                # Heat or Cool chosen there is a person's choice: the house follows. Nothing is held by it: holds
                # are only made on the virtual thermostat.
                if shown in auto.OTHER and await self._chosen(zone.id, shown, hold=False):
                    self._note(zone, "chosen_at_thermostat", mode=shown)
                    self._again = True
                    return
            if shown != self.mode:  # its own auto, or a mode the house can't follow: into the house's mode
                if now < self._retry.get(zone.id, 0.0):
                    said[zone.id] = ("not_following", {})
                elif await self._into_mode(zone.id):
                    self._note(zone, "put_back", was=shown, mode=self.mode)
                    self._again = True
                    return
                continue
            if (wrong := await self._keep_target(zone.id, state, now)) is not None:
                said[zone.id] = wrong

        margin = MARGIN[self.house.unit]
        forbidden = self.forbidden()
        point, ago, until, cool_from, self.next_decision = self._point()
        seen = []
        sets: dict[str, float | None] = {}  # what each thermostat is set to now
        for zone in managed:
            if zone.id in self._wall:
                continue  # just changed at the thermostat: nothing is said of it until that has stood
            # The room's comfort limits at this time of day, and nothing else: a temperature a person set acts when
            # it is set, and makes no limits of its own afterwards.
            cold, warm = zone.limits(clock)
            room = rooms[zone.id]
            # In the house's mode: would its thermostat, set as it is, run for this room? If not, that mode does nothing for it.
            set_to = _number(states[zone.id].attributes.get("temperature"))
            idle_in = None
            if room is not None and set_to is not None and (room >= set_to if self.mode == auto.HEAT else room <= set_to):
                idle_in = self.mode
            # Set, in the house's mode, to hold the room at or past the limit on the other side: then that is where a
            # person wanted it, and reaching that limit asks for nothing.
            set_past = None
            if set_to is not None and self.mode == auto.HEAT and set_to >= warm - margin:
                set_past = auto.COOL
            elif set_to is not None and self.mode == auto.COOL and set_to <= cold + margin:
                set_past = auto.HEAT
            sets[zone.id] = set_to
            seen.append(auto.Zone(zone.id, room, cold, warm, idle_in, self.naturally(zone.id), set_past))
        # A thermostat that is switched off stays off until something calls for it. Its room is looked at with the
        # others: at a limit that the house's mode serves, it is switched on; at the other one, the house changes
        # for it as for any room, and it comes with the house.
        for zone in (zone for zone in zones.values() if self._is_off(zone)):
            cold, warm = zone.limits(clock)
            its = auto.Zone(zone.id, rooms[zone.id], cold, warm, None, self.naturally(zone.id))
            seen.append(its)
            if (
                auto.needs(its, margin) == self.mode and self.mode not in forbidden
                and now >= self._retry.get(zone.id, 0.0) and self._left(zone.id) >= 2
            ):
                if await self._into_mode(zone.id):
                    self._woke(zone, self.mode)
                    self._again = True
                    return
        house = auto.House(
            self.mode, seen, self.outdoor, self.house.cooling_limit, BACK_IN[self.house.unit], margin,
            self._held[1] if self._held is not None else None,
        )
        self._began = self._began or now
        # a room that is still short of a temperature a person asked for needs the mode the house is in
        short = next(
            (zone for zone in managed if zone.id in self._target and auto.target_side(rooms[zone.id], self._target[zone.id], margin) == self.mode),
            None,
        )

        served = next((z for z in seen if auto.needs(z, margin) == self.mode), None)  # a room that needs this mode
        # The rest period runs from the last change of mode and from the last time a system heated or cooled: a
        # room that is too warm right after heating, or too cold right after cooling, is not a reason to turn round.
        # (While one is still running, the change waits for it and says so: see below.)
        since = max((at for at in (self._changed_at, None if working else self._worked_at) if at is not None), default=None)
        stood = None if since is None else now - since
        resting = stood is not None and stood < self.house.rest

        # Night: the sleep hours of the zones where people sleep; the usual hours where nobody set any.
        if any(zone.sleeps for zone in zones.values()):
            asleep = any(zone.asleep(clock) for zone in zones.values())
        else:
            asleep = clock >= dt.time.fromisoformat(DEFAULT_SLEEP_FROM) or clock < dt.time.fromisoformat(DEFAULT_SLEEP_TO)
        # The part of the day a change for a room is counted in: it begins at the day's decision, at bedtime and at
        # waking. So the night has its own count, and a change made in the afternoon never costs the bedroom its cooling.
        part = f"{point} {'night' if asleep else 'day'}"
        # 1. The outdoor limits hold all the time.
        change, asker = auto.limit(house), None
        forced = change is not None
        # 2. A room has crossed its threshold on the other side: the house changes for it, at any time of day. Not
        #    within the rest period after the last change, so that the house doesn't go back and forth.
        #    And once each way in a part of the day at most: heat and cool never take turns, whatever the rooms do.
        crossed = again = False
        if change is None and short is None and not resting:
            change = auto.switchover(house)
            counted, times = self._turned.get(change.mode, ("", 0)) if change is not None else ("", 0)
            if change is not None and counted == part and times >= ROOM_CHANGES_A_DAY:
                change, again = None, True  # the house has changed to that mode for a room as often as it may in this part of the day
            crossed = change is not None
        # 3. The day's decision: once a day, from the forecast for the day ahead. A forecast that should come is
        #    waited for, for a quarter of an hour. A change the outdoor limit calls for at that time is made
        #    first, so that the decision is made for the house as it then is.
        if self._decided_for != point:
            self._plan = None  # what was decided for the day before is over
        if self._decided_for != point and ago >= DECIDE_WITHIN:
            self._decided_for = point  # its time is long past (Home Assistant was down): there is none for this day
        if self._decided_for != point and not forced:
            outlook = self._outlook(now)
            expected = sensors.get("", (None, None))[0] is not None
            if outlook is not None or not expected or now - max(self._began, now - ago) >= FORECAST_WAIT:
                self._decided_for, self.outlook = point, outlook
                # From what the rooms would do by themselves today, where the house has learned that; from the
                # forecast average until then.
                courses = self._courses(managed, rooms, states, now)
                self.decided_from = "rooms" if courses else "forecast average"
                if courses:
                    self._plan = auto.day_ahead(house, courses) or auto.Decision(self.mode)
                else:
                    self._plan = auto.plan(house, outlook, cool_from, EDGE[self.house.unit])
                self._carried = self._plan.mode == self.mode  # the house is there already: nothing is left to do
        # What was decided is carried out once: at that time, or later that day when a running system has finished
        # or the outdoor limit allows it. If the house is in that mode already there is nothing to do, then or
        # later: when the outdoor limit takes the house out of it, a room brings it back, not the forecast. A
        # decision never takes the mode away from a room that needs it, and one that still waits when people go
        # to sleep is given up.
        if self._plan is not None and (
            self._plan.reason == "stay" or self._held is not None or short is not None or served is not None or crossed
            or (asleep and ago > FORECAST_WAIT)  # what still waited in the evening is given up: nothing changes at night for a forecast
        ):
            self._plan = None
        decided = change is None and self._plan is not None and self._plan.mode != self.mode and not self._carried
        if decided:
            change = self._plan

        other = auto.OTHER[self.mode]
        running = next((zone for zone in managed if doing[zone.id] == auto.WORK[self.mode]), None)
        # What is said of each room comes from the same pass that decides: a room that is left alone is never left
        # without a reason. Only a room that is where it should be, with its thermostat doing what it shows, says nothing.
        asks = auto.asked(house)
        weather = not auto.allowed(house, other)  # the other mode is ruled out, or not yet far enough behind its limit
        # the outdoor temperature from which cooling is allowed again, for the sentence
        limit = self.house.cooling_limit + (0 if self.outdoor is None or self.outdoor < self.house.cooling_limit else BACK_IN[self.house.unit])
        for_zone = (self.changed_for[1].get("zone") if self.changed_for else None)  # the zone the house was last changed for
        self.reason, self.zone_reasons = ("stay", {}), {}
        for zone in seen:
            wants = auto.needs(zone, margin)
            target, set_to = self._target.get(zone.id), sets.get(zone.id)
            state = states.get(zone.id)
            reads = _number(state.attributes.get("current_temperature")) if state is not None else None  # what its thermostat shows
            # Its thermostat is idle with the room, as it shows it, short of what it is set to: it starts by itself.
            waits = (
                doing.get(zone.id) == auto.IDLE and set_to is not None and reads is not None
                and (reads < set_to if self.mode == auto.HEAT else reads > set_to)
            )
            if zone.room is None:
                why = ("no_reading", {})
            elif target is not None and auto.target_side(zone.room, target, margin) == other:
                # a temperature a person asked for here needs the other mode
                if weather:
                    why = ("set_instead", {"mode": other, "set": f"{target:g}", "outdoor": auto.shown(self.outdoor, limit), "limit": f"{limit:g}"})
                elif for_zone and for_zone != zone.id:
                    why = ("waits_house_mode_for", {"mode": other, "house": self.mode, "zone": for_zone, "set": f"{target:g}"})
                else:
                    why = ("waits_house_mode", {"mode": other, "house": self.mode, "set": f"{target:g}"})
            elif wants in (self.mode, None):
                if waits:
                    why = ("thermostat_waits", {"mode": self.mode, "set": f"{set_to:g}", "room": f"{zone.room:.1f}"})
                else:
                    why = ("served", {"mode": self.mode}) if wants == self.mode else ("fine", {})
            elif asks.get(zone.id) == "set_there":
                why = ("set_there", {"set": f"{set_to:g}" if set_to is not None else ""})
            elif weather:
                why = ("waits_outdoor_limit", {"mode": other, "outdoor": auto.shown(self.outdoor, limit), "limit": f"{limit:g}"})
            elif asks.get(zone.id) == "going_back":
                why = ("waits_going_back", {"mode": other})
            elif self._held is not None:
                why = ("waits_hold", {"mode": other, "zone": self._held[1]})
            elif served is not None or short is not None:  # rooms pull both ways: the house stays as it is
                why = ("waits_other_past_limit", {"mode": other, "zone": (served or short).id})
            elif running is not None:
                why = ("waits_running", {"mode": other, "zone": running.id})
            elif again:
                why = ("waits_day", {"mode": other})
            elif resting:
                why = ("waits_turn", {"mode": other, "minutes": f"{(self.house.rest - stood) / 60:.0f}"})
            elif now < self._retry.get("", 0.0) and self._failed.get("zone"):
                why = ("change_failed", {"mode": other, "zone": self._failed["zone"]})
            else:
                why = ("fine", {})
            self.zone_reasons[zone.id] = why
        self.zone_reasons.update(said)
        if change is None:
            return
        if not auto.allowed(house, change.mode):  # decided, and carried out when the outdoor limit allows it
            if decided:
                self.reason = ("change_waits_weather", {"mode": change.mode, "outdoor": auto.shown(self.outdoor, limit), "limit": f"{limit:g}"})
            return
        # Every change made here waits for a running system to finish, also one for a temperature that was asked a
        # while ago. Only the outdoor limit doesn't.
        blocker = (None if forced else running) or self._blocked(change.mode, forced)
        if blocker is not None:
            self.reason = ("change_waits", {"mode": change.mode, "zone": blocker.id})
        elif now < self._retry.get("", 0.0):  # a change that just failed is not tried again at once
            self.reason = ("change_failed", self._failed)
        elif await self._switch(change.mode, change.reason, change.details, asker):
            self._again = True
            if crossed:
                counted, times = self._turned.get(change.mode, ("", 0))
                self._turned[change.mode] = (part, times + 1 if counted == part else 1)
            if decided:
                self._carried = True
            elif not forced:
                self._plan = None  # a person's request and a room's need come before what was decided for the day
        else:  # tried again when the thermostat that didn't follow is
            self._failed = self.reason[1]
            self._retry[""] = max(now + RETRY_AFTER, self._retry.get(self._failed.get("zone", ""), 0.0))

    def _point(self) -> tuple[str, float, float, float, dt.datetime]:
        """The decision point this moment belongs to: which, how long ago, how long until the next, its line, and when the next is.

        Worked out from the clock on the wall, so that a decision keeps its time of day across a change of
        the clocks, and to the exact second: the hour that begins at the next decision belongs to that one.
        """
        local = dt_util.now()
        found = []
        for index, at in enumerate(self.house.points):
            last = local.replace(hour=at.hour, minute=at.minute, second=at.second, microsecond=0)
            if last > local:
                last -= dt.timedelta(days=1)
            found.append((local.timestamp() - last.timestamp(), index, last, last + dt.timedelta(days=1)))
        ago, index, last, _ = min(found)
        following = min(found, key=lambda point: point[3].timestamp())[3]
        return f"{last.date()} {index}", ago, following.timestamp() - local.timestamp(), self.house.cool_from[index], following

    def _courses(
        self, managed: list[Zone], rooms: dict[str, float | None], states: dict[str, State | None], now: float
    ) -> dict[str, list[tuple[float, float, float]]]:
        """Where each room would go today with nothing running, hour by hour, with the temperatures at which it
        would need heating and cooling. Empty while the house hasn't learned what its rooms do by themselves, or
        without an hourly forecast for the day.

        A room needs the mode the house is in when it passes what its thermostat is set to: that is what the
        thermostat holds it at. It needs the other mode at its comfort limit on that side.
        """
        learned = (getattr(self.house, "findings", None) or {}).get("response") or {}
        horizon = OUTLOOK_HOURS
        ahead = [temperature for begins, temperature in self._forecast if now - 3600 < begins <= now + (horizon - 1) * 3600]
        unit, self.predicted = self.house.unit, {}
        if len(ahead) <= 0.75 * horizon:
            return {}
        margin, local = MARGIN[self.house.unit], dt_util.now()
        courses: dict[str, list[tuple[float, float, float]]] = {}
        for zone in managed:
            fit = learned[zone.id].fit(LEAST_READINGS, LEAST_WEATHER[self.house.unit]) if zone.id in learned else None
            room, state = rooms.get(zone.id), states.get(zone.id)
            if fit is None or room is None or state is None:
                continue
            set_to = _number(state.attributes.get("temperature"))
            hours = []
            for hour, temperature in enumerate(auto.course(room, ahead, *fit)):
                cold, warm = zone.limits((local + dt.timedelta(hours=hour + 1)).time())
                heat_at, cool_at = cold + margin, warm - margin
                if set_to is not None and self.mode == auto.HEAT:
                    heat_at = set_to - margin
                elif set_to is not None and self.mode == auto.COOL:
                    cool_at = set_to + margin
                hours.append((temperature, heat_at, cool_at))
            courses[zone.id] = hours
            self.predicted[zone.id] = (min(h[0] for h in hours), max(h[0] for h in hours))
        return courses

    def _outlook(self, now: float) -> float | None:
        """The forecast outdoor temperature averaged over the day ahead.

        The hours that have a temperature count, each at its own time. None when a quarter or more of them
        are missing: then there is too little to go by.
        """
        horizon = OUTLOOK_HOURS
        hours = [temperature for begins, temperature in self._forecast if now - 3600 < begins <= now + (horizon - 1) * 3600]
        return sum(hours) / len(hours) if len(hours) > 0.75 * horizon else None

    def _hold_ends(self, managed: list[Zone], states: dict[str, State | None], now: float) -> None:
        """A mode a person chose holds the house until that thermostat's temperature is next set by another hand.

        That is its schedule's next step, or somebody at the thermostat. Also when it is switched off, when
        the weather rules the mode out, and after a day at the latest.
        """
        if self._held is None:
            return
        mode, zone_id, since = self._held
        state = states.get(zone_id)
        if mode in self.forbidden() or (self._usable(state) and self.house.zones.get(zone_id) not in managed):
            self._held = None
        elif self.mode is not None and mode != self.mode:
            self._held = None  # the house has left that mode since (a mode chosen at a thermostat, the outdoor limit)
        elif now - since >= HOLD_AT_MOST:
            self._held = None
            self._note(self.house.zones[zone_id], "hold_over")
        elif self._usable(state) and (shown := _number(state.attributes.get("temperature"))) is not None:
            if self._held_at is None or zone_id in self._loading or self._close(shown, self._target.get(zone_id)):
                self._held_at = shown  # what it had then, its own for the mode shown late, or what a person asked for here
            elif not self._close(shown, self._held_at):
                self._held = None
                self._note(self.house.zones[zone_id], "hold_ended")

    async def _keep_target(self, zone_id: str, state: State, now: float) -> tuple[str, dict[str, str]] | None:
        """The temperature a person asked for, on a thermostat that is in the house's mode. What is wrong, if it didn't take it."""
        if now > self._loading.get(zone_id, now):
            del self._loading[zone_id]  # its own temperature for the mode isn't coming any more
        if (target := self._target.get(zone_id)) is None:
            return None
        shown = _number(state.attributes.get("temperature"))
        if self._close(shown, target):
            if zone_id not in self._confirmed and zone_id in self._loading:
                # what was asked has shown: its own for the mode can only follow right behind it now
                self._loading[zone_id] = min(self._loading[zone_id], now + LOAD_WITHIN)
            self._confirmed.add(zone_id)
            return None
        before = self._superseded.get(zone_id)
        if before is not None and now - before[1] >= ECHO_WITHIN:
            before = None  # too long ago to be that one
            del self._superseded[zone_id]
        if before is not None and self._close(shown, before[0]):
            del self._superseded[zone_id]  # one Auto sent before this one, shown only now
        elif shown is not None and zone_id in self._loading:
            del self._loading[zone_id]  # its own temperature for the mode it was put in, shown only now
        elif shown is not None and zone_id in self._confirmed:
            self._forget(zone_id)  # it showed what was asked and shows something else now: its schedule, or somebody at it
            return None
        elif shown is not None and self._from.get(zone_id) is not None and not self._close(shown, self._from[zone_id]):
            # It never showed what was asked, and no longer shows what it did when that was sent: it was set
            # since, at the thermostat or by its schedule. That stands.
            self._forget(zone_id)
            return None
        elif now < max(self._retry.get(zone_id, 0.0), self._shows_by.get(zone_id, 0.0)):
            return None  # sent, and not shown yet: it gets its time. One that failed is left alone for a while.
        self._confirmed.discard(zone_id)
        self._from[zone_id] = shown
        if await self._send(zone_id, SET_TEMPERATURE, temperature=target) is None:
            self._shows_by[zone_id] = now + RETRY_AFTER
            return None
        self._note(self.house.zones[zone_id], "temperature_not_taken")
        return ("too_many_commands" if getattr(self._why, "translation_key", "") == "too_many_commands" else "temperature_not_taken", {})

    def _start_in(self, zones: list[Zone]) -> None:
        """The mode to begin with: one that is held, never against a running system, else what the thermostats show."""
        running = {mode for zone in self.house.zones.values() if (mode := self.working(zone.id))}
        shown = {s.state for zone in zones if (s := self._state(zone.id)) is not None and s.state in auto.OTHER}
        middles = [sum(zone.limits(dt_util.now().time())) / 2 for zone in zones]
        self.forbidden()  # reads the outdoor temperature as it is now
        if self._held is not None:
            self.mode = self._held[0]
        elif len(running) == 1:
            self.mode = running.pop()
        elif len(shown) == 1:
            self.mode = shown.pop()
        elif self.outdoor is not None and (
            self.outdoor_source or self.outdoor < self.house.cooling_limit
        ):
            self.mode = auto.COOL if self.outdoor >= sum(middles) / len(middles) else auto.HEAT
        else:  # no weather to go by: the side the rooms are on
            sensors, now = self.house._entities(), time.time()  # noqa: SLF001
            rooms = [self._room(zone, self._state(zone.id), sensors) for zone in zones]
            off = sum(room - middle for room, middle in zip(rooms, middles, strict=True) if room is not None)
            self.mode = auto.COOL if off > 0 else auto.HEAT
        self.since = dt_util.utcnow()

    # ---------------------------------------------------------- carrying out

    def _blocked(self, new: str, forced: bool = False) -> Zone | None:
        """A system Auto can't switch that is running the other way: the house doesn't change against it.

        One that is only out of reach doesn't hold back a change the outdoor limit calls for.
        """
        unprotected = self.forbidden()  # a system that may not run at all in this weather holds nothing back
        for zone in self.house.zones.values():
            if self._managed(zone) or self.working(zone.id) != auto.OTHER[new] or auto.OTHER[new] in unprotected:
                continue
            if not (forced and not self._usable(self._state(zone.id))):
                return zone
        return None

    async def _switch(self, new: str, reason: str, details: dict[str, str], last: str | None = None, context: Any = None) -> bool:
        """The house into the other mode, one thermostat at a time.

        A thermostat whose system is running goes first, so that nothing is started against it; the one a
        person asked at goes last, in their name. If one doesn't follow, the change stops there and those
        that had changed go back: the house stays as it was, with no two thermostats set against each other.
        """
        was, done = self.mode, []
        zones = [zone.id for zone in self.house.zones.values() if self._managed(zone) or zone.id == last]
        off = [zone for zone in self.house.zones.values() if self._is_off(zone) and zone.id != last]
        # Not begun unless every thermostat that has to change can still be sent its mode and its temperature this
        # hour: a change that stops half way for that would leave them set against each other.
        full = next((zid for zid in zones if self._state(zid).state != new and self._left(zid) < 2), None)
        if full is not None:
            self._why = HomeAssistantError(
                translation_domain=DOMAIN,
                translation_key="command_limit_reached",
                translation_placeholders={"zone": self.house.zones[full].name},
            )
            self._note(self.house.zones[full], "did_not_follow", mode=new)
            self.reason = ("change_failed", {"zone": full, "mode": new})
            return False
        self.mode = new
        # One that didn't follow lately goes first of all: if it fails again, nothing else has been touched.
        for zone_id in sorted(zones, key=lambda zid: (zid not in self._fails, self.working(zid) != was, zid == last)):
            if self._state(zone_id).state == new:
                continue  # it is there already
            if await self._into_mode(zone_id, context if zone_id == last else None):
                done.append(zone_id)
                continue
            self._note(self.house.zones[zone_id], "did_not_follow", mode=new)
            self.mode, why = was, self._why
            for back in done:
                await self._into_mode(back, back=True)
            # One that gave no answer, or did not show the mode in time, may have taken it all the same: it is sent
            # the old mode again, and nothing else (what was asked of it for the new mode is not for the old one).
            if was is not None and getattr(why, "translation_key", None) in ("not_confirmed", "no_answer"):
                self._asked.setdefault(zone_id, {})[was] = time.time()
                await self._send(zone_id, SET_MODE, back=True, hvac_mode=was)
            self.reason, self._why = ("change_failed", {"zone": zone_id, "mode": new}), why
            return False
        self.since, self._changed_at = dt_util.utcnow(), time.time()
        self.changed_for = (reason, {**details, "mode": new})
        # A thermostat that was switched off comes with the house, last of all: one that doesn't follow stays off
        # and holds nothing back. Only one that has commands left this hour and is not being left alone.
        for zone in off:
            if self._left(zone.id) >= 2 and time.time() >= self._retry.get(zone.id, 0.0) and await self._into_mode(zone.id):
                self._woke(zone, new)
        return True

    async def _into_mode(self, zone_id: str, context: Any = None, back: bool = False) -> bool:
        """One thermostat into the house's mode: its mode, and once it shows that, its temperature.

        The temperature is what a person asked for in this zone. Coming out of its own auto with nothing
        asked, it is the end of its range on the house's side. Otherwise the thermostat keeps its own.
        back: it is put back after a change of the house that stopped half way; that isn't held up by the
        commands an hour, so that no two thermostats are left set against each other.
        """
        state, own = self._state(zone_id), None
        if state is not None and state.state in OWN_AUTO:
            own = _number(state.attributes.get("target_temp_low" if self.mode == auto.HEAT else "target_temp_high"))
        self._asked.setdefault(zone_id, {})[self.mode] = time.time()
        if await self._send(zone_id, SET_MODE, context, back=back, hvac_mode=self.mode) is not None:
            return False
        self._showed[zone_id] = self.mode
        self._wall.pop(zone_id, None)
        state = self._state(zone_id)
        if state is not None and _number(state.attributes.get("temperature")) is None:
            self._loading[zone_id] = time.time() + OWN_AFTER_MODE  # the temperature it remembers for this mode hasn't shown yet
        else:
            self._loading.pop(zone_id, None)
        if (temperature := self._target.get(zone_id, own)) is not None:
            self._confirmed.discard(zone_id)
            self._from.pop(zone_id, None)  # behind a change of mode its own temperature for the mode may still show: that is no person
            if (refused := await self._send(zone_id, SET_TEMPERATURE, context, back=back, temperature=temperature)) is None:
                self._shows_by[zone_id] = time.time() + RETRY_AFTER
            else:
                self._refused = (zone_id, refused)  # the mode is as wanted; the temperature is sent again later
                self._note(self.house.zones[zone_id], "temperature_not_taken")
        return True

    def _left(self, zone_id: str) -> int:
        """How many more commands this thermostat may be sent this hour."""
        now = time.time()
        return MAX_COMMANDS_PER_HOUR - sum(1 for at in self._sent.get(zone_id, ()) if now - at <= 3600)

    async def _send(self, zone_id: str, service: str, context: Any = None, *, back: bool = False, **data: Any) -> HomeAssistantError | None:
        """One command to one thermostat, through its virtual thermostat and so through the guard.

        A mode is waited for until the thermostat shows it. At most twelve commands an hour to a thermostat,
        except to put one back (back) after a change of the house that stopped half way.
        Gives what was wrong when it wasn't carried out; that thermostat is then left alone for a while.
        """
        sent, now = self._sent.setdefault(zone_id, deque()), time.time()
        while sent and now - sent[0] > 3600:
            sent.popleft()
        self._why = None
        if len(sent) >= MAX_COMMANDS_PER_HOUR and not back:
            self._why = HomeAssistantError(
                translation_domain=DOMAIN,
                # a temperature is kept and sent again later; a change of mode is not
                translation_key="too_many_commands" if service == SET_TEMPERATURE else "command_limit_reached",
                translation_placeholders={"zone": self.house.zones[zone_id].name},
            )
        else:
            sent.append(now)
            try:
                await self.thermostats[zone_id].async_control(service, context, **data)
            except HomeAssistantError as refused:
                if isinstance(refused, ServiceValidationError):
                    sent.pop()  # refused before anything was sent
                self._why = refused
        if self._why is None:
            if not back:  # putting one back says nothing about whether it follows: its pauses go on growing
                self._fails.pop(zone_id, None)
        else:
            why = getattr(self._why, "translation_key", None) or self._why
            _LOGGER.warning("%s: %s was not carried out: %s", self.house.zones[zone_id].name, service, why)
            # left alone for five minutes, then ten, twenty, forty, and an hour from there on
            self._fails[zone_id] = self._fails.get(zone_id, 0) + 1
            self._retry[zone_id] = now + min(RETRY_AFTER * 2 ** (self._fails[zone_id] - 1), LONGEST_PAUSE)
        return self._why

    def _note(self, zone: Zone, what: str, **details: str) -> None:
        self.notes.append((dt_util.now(), zone.name, what, details))
