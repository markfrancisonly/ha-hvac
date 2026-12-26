"""The virtual thermostat: one per zone, the thermostat people use.

For a managed zone, selecting Auto asks the house to choose heating or cooling.
The state reports the confirmed mode of the real thermostat. A zone without
control mirrors its thermostat and passes commands through the guard.
"""

from __future__ import annotations

import asyncio
from dataclasses import replace
import datetime as dt
import logging
from typing import Any

from homeassistant.components.climate import (
    ATTR_FAN_MODES,
    ATTR_HVAC_ACTION,
    ATTR_HVAC_MODES,
    ATTR_MAX_TEMP,
    ATTR_MIN_TEMP,
    ATTR_PRESET_MODES,
    ATTR_TARGET_TEMP_STEP,
    DOMAIN as CLIMATE,
    ClimateEntity,
    ClimateEntityFeature,
    HVACAction,
    HVACMode,
)
from homeassistant.const import ATTR_ENTITY_ID, ATTR_SUPPORTED_FEATURES, STATE_UNAVAILABLE, STATE_UNKNOWN
from homeassistant.core import CALLBACK_TYPE, Context, Event, EventStateChangedData, HomeAssistant, State, callback
from homeassistant.exceptions import HomeAssistantError, ServiceValidationError
from homeassistant.helpers import config_validation as cv, entity_platform, entity_registry as er
from homeassistant.helpers.device_registry import DeviceInfo
from homeassistant.helpers.entity_platform import AddConfigEntryEntitiesCallback
from homeassistant.helpers.dispatcher import async_dispatcher_connect
from homeassistant.helpers.event import (
    async_call_later,
    async_track_entity_registry_updated_event,
    async_track_state_change_event,
)
from homeassistant.helpers.restore_state import RestoreEntity
from homeassistant.util import dt as dt_util
import voluptuous as vol

from . import HvacConfigEntry
from .const import CONFIRM_TIMEOUT, DEFAULT_LIMITS, DOMAIN, SEND_TIMEOUT, SIGNAL_UPDATE
from .control import Control
from .guard import (
    FAN_TIMER,
    HIGH,
    LOW,
    OFF,
    SET_FAN,
    SET_MODE,
    SET_PRESET,
    SET_TEMPERATURE,
    TURN_OFF,
    Refused,
    Thermostat,
    check,
    fan_time,
)
from .house import Zone
from .reasons import sentence

_LOGGER = logging.getLogger(__name__)

# What a virtual thermostat passes on. Anything else the real one can do stays on the real one.
PASSED_ON = (
    ClimateEntityFeature.TARGET_TEMPERATURE
    | ClimateEntityFeature.TARGET_TEMPERATURE_RANGE
    | ClimateEntityFeature.FAN_MODE
    | ClimateEntityFeature.PRESET_MODE
    | ClimateEntityFeature.TURN_ON
    | ClimateEntityFeature.TURN_OFF
)


async def async_setup_entry(
    hass: HomeAssistant, entry: HvacConfigEntry, async_add_entities: AddConfigEntryEntitiesCallback
) -> None:
    """One virtual thermostat per zone."""
    house = entry.runtime_data
    for zone in house.zones.values():
        async_add_entities(
            [VirtualThermostat(zone, house.unit, house.control, entry.entry_id)], config_subentry_id=zone.id
        )
    # The fan on for a time: hvac.set_fan_timer on a virtual thermostat.
    entity_platform.async_get_current_platform().async_register_entity_service(
        FAN_TIMER, {vol.Required("duration"): cv.positive_time_period}, "async_set_fan_timer"
    )


def _number(value: Any) -> float | None:
    return float(value) if isinstance(value, (int, float)) and not isinstance(value, bool) else None


FAN_ON, FAN_OFF = "on", "off"
FAN_SHOWS_WITHIN = 120  # seconds a thermostat has to show its fan on after it was asked; after that it didn't take it
FAN_OFF_AGAIN_AFTER = 300  # seconds until a fan that could not be switched off when its time was up is asked again
# Integrations whose thermostats keep a fan's time themselves, with the service that sets it. Any other thermostat's
# fan is switched on here and off again from here when the time is up.
OWN_FAN_TIMER = {"nest": ("nest", "set_fan_timer")}
OWN_AUTO = ("heat_cool", "auto")  # a real thermostat's own auto, as thermostats call it: never used for a zone that is handed over


class VirtualThermostat(ClimateEntity, RestoreEntity):
    """A zone's thermostat. It shows what the real one shows and passes commands on.

    It measures nothing: the temperature it shows is the real thermostat's reading.
    """

    _attr_has_entity_name = True
    _attr_translation_key = "thermostat"
    _attr_should_poll = False

    def __init__(self, zone: Zone, unit: str, control: Control, entry_id: str = "") -> None:
        self._zone = zone
        self._control = control  # the house: it decides the mode, and what a person asks here goes to it
        self._entry_id = entry_id
        self._last_auto_request: str | None = None
        self._kept = zone.thermostat  # the real thermostat's registry id: it survives a rename
        self._limits = DEFAULT_LIMITS[unit]
        self._real: str | None = None
        self._state: State | None = None
        self._watching: list[CALLBACK_TYPE] = []
        self._sending = asyncio.Lock()  # one command at a time, in the order they were asked
        self._reported = asyncio.Event()  # the real thermostat said something new
        self._asked = 0  # commands so far, in the order they were asked
        self._void = 0  # temperatures asked up to this one counted on a change of mode that failed
        self._gone = False
        self._fan_until: float | None = None  # when a fan that was asked for a time is over
        self._fan_since: float = 0.0  # when it was asked
        self._fan_shown = False  # the real thermostat has shown that fan on
        self._fan_ends: CALLBACK_TYPE | None = None
        self._attr_native_temperature_unit = unit  # a thermostat's attributes are in the house's unit
        self._attr_unique_id = f"{zone.id}_thermostat"
        self._attr_device_info = DeviceInfo(identifiers={(DOMAIN, zone.id)}, name=zone.name)

    async def async_added_to_hass(self) -> None:
        self._gone = False  # Home Assistant adds the same object again after a rename
        self._bind()
        self._control.thermostats[self._zone.id] = self
        last = await self.async_get_last_state()
        if last is not None and last.state != OFF:
            kept = last.attributes
            # a room temperature a person asked for is kept for heating and cooling alike
            target = kept.get("asked_heat_to") if kept.get("asked_heat_to") == kept.get("asked_cool_to") else None
            self._control.restore(self._zone.id, target, kept.get("held_mode"), kept.get("held_since"))
        self.async_on_remove(async_dispatcher_connect(self.hass, SIGNAL_UPDATE.format(self._entry_id), self._decided))
        if last is not None:
            # a fan that was running for a time when Home Assistant stopped: its end is kept
            until = dt_util.parse_datetime(str(last.attributes.get("fan_until")))
            if until is not None:
                self._fan_time(until.timestamp())
        self._control.async_poke()
        if self._real is None:
            _LOGGER.warning("%s: its real thermostat is not in Home Assistant", self.entity_id)

    async def async_will_remove_from_hass(self) -> None:
        self._gone = True  # whatever still waits to be sent is dropped
        # Removed, or disabled by a person: the house has no thermostat for this zone any more and leaves it alone.
        if self._control.thermostats.get(self._zone.id) is self:
            del self._control.thermostats[self._zone.id]
            self._control.async_poke()
        if self._fan_ends is not None:
            self._fan_ends()
            self._fan_ends = None
        self._unwatch()

    # ---------------------------------------------------- the real thermostat

    def _find(self) -> str | None:
        """The real thermostat's entity id as it is now. Never this entity itself."""
        try:
            real = er.async_validate_entity_id(er.async_get(self.hass), self._kept)
        except vol.Invalid:
            return None
        return None if real == self.entity_id else real

    def _unwatch(self) -> None:
        while self._watching:
            self._watching.pop()()

    @callback
    def _bind(self) -> None:
        """Follow the real thermostat under the name it has now."""
        self._unwatch()
        self._real = self._find()
        self._state = self.hass.states.get(self._real) if self._real else None
        if self._real:
            self._watching = [
                async_track_state_change_event(self.hass, [self._real], self._real_changed),
                async_track_entity_registry_updated_event(self.hass, [self._real], self._real_renamed),
            ]

    @callback
    def _real_changed(self, event: Event[EventStateChangedData]) -> None:
        self._state = event.data["new_state"]
        self._reported.set()
        if self._fan_until is not None:
            fan = self._shown("fan_mode")  # nothing is concluded from a thermostat that shows none (out of reach)
            if fan == FAN_ON:
                self._fan_shown = True
            elif fan == FAN_OFF and (self._fan_shown or dt_util.utcnow().timestamp() - self._fan_since > FAN_SHOWS_WITHIN):
                self._fan_time(None)  # its fan is off again: its own time is up, somebody switched it off, or it never took it
        self._control.async_poke()
        self.async_write_ha_state()

    @callback
    def _decided(self) -> None:
        self.async_write_ha_state()

    @property
    def real_state(self) -> State | None:
        return self._state

    @property
    def _in_auto(self) -> bool:
        """The house chooses heating or cooling for this zone: it is in reach and switched on."""
        return self.available and self._state.state != OFF

    @callback
    def _real_renamed(self, event: Event[er.EventEntityRegistryUpdatedData]) -> None:
        if event.data["action"] == "remove" or "old_entity_id" in event.data:
            self._bind()
            self.async_write_ha_state()

    # ------------------------------------------------- what the real one shows

    def _shown(self, key: str) -> Any:
        return self._state.attributes.get(key) if self._state else None

    def _offered(self, key: str) -> list[str]:
        return [str(v) for v in self._shown(key) or []]

    @property
    def available(self) -> bool:
        return self._state is not None and self._state.state not in (STATE_UNAVAILABLE, STATE_UNKNOWN)

    @property
    def supported_features(self) -> ClimateEntityFeature:
        features = ClimateEntityFeature(int(self._shown(ATTR_SUPPORTED_FEATURES) or 0)) & PASSED_ON
        # one temperature: the real thermostat is only ever in heat or in cool
        return features & ~ClimateEntityFeature.TARGET_TEMPERATURE_RANGE

    @property
    def hvac_mode(self) -> HVACMode | None:
        """Report the device's mode, including during a hold or a change of mode."""
        if self._state is None:
            return None
        if self._state.state not in (HVACMode.HEAT, HVACMode.COOL, HVACMode.OFF):
            # During a wall change the device can briefly show its own Auto range.
            # There is no confirmed single-target mode to report yet.
            return None
        try:
            return HVACMode(self._state.state)
        except ValueError:
            return None

    @property
    def hvac_modes(self) -> list[HVACMode]:
        offered = [HVACMode(m) for m in self._offered(ATTR_HVAC_MODES) if m in HVACMode]
        # Keep Auto selectable so dashboards and voice assistants can release a hold.
        return [HVACMode.AUTO, *(m for m in offered if m in (HVACMode.HEAT, HVACMode.COOL, HVACMode.OFF))]

    @property
    def extra_state_attributes(self) -> dict[str, Any]:
        supervised = self._in_auto
        reason = self._control.zone_reasons.get(self._zone.id) if supervised else None
        names = {zone.id: zone.name for zone in self._control.house.zones.values()}
        asked = (self._control.asked(self._zone.id) if supervised else None) or (None, None)
        held = self._control.held(self._zone.id) if supervised else None
        low, high = self._control.comfort.get(self._zone.id, (None, None))
        rates = self._control.rates.get(self._zone.id)
        per_hour = lambda rate: round(rate.rate, 1) if rates and rate.rate is not None else None  # noqa: E731
        return {
            "automatic": supervised and held is None,
            "last_auto_request": self._last_auto_request,
            # while a fan runs that was asked for a time: when that is over
            "fan_until": dt_util.utc_from_timestamp(self._fan_until).isoformat() if self._fan_until is not None else None,
            # with nothing to report there is no sentence: where the room sits between its limits is on the card's dial
            "reason": sentence(*reason, names) if reason and reason[0] != "fine" else None,
            "comfort_low": low,  # between these the room is left alone; past one, the house changes mode for it
            "comfort_high": high,
            # what the room does by itself while nothing runs (gaining, losing, steady; None while not known), and
            # how fast it changes, in degrees an hour: by itself, while it heats, while it cools
            "naturally": self._control.naturally(self._zone.id),
            "rate_idle": per_hour(rates.idle) if rates else None,
            "rate_heating": per_hour(rates.heating) if rates else None,
            "rate_cooling": per_hour(rates.cooling) if rates else None,
            # the rest is kept over a restart
            "asked_heat_to": asked[0],  # the room temperature a person asked for, until the schedule's next step
            "asked_cool_to": asked[1],
            "held_mode": held,
            "held_since": self._control.held_since(self._zone.id) if held else None,
        }

    @property
    def hvac_action(self) -> HVACAction | None:
        action = self._shown(ATTR_HVAC_ACTION)
        return HVACAction(action) if action in HVACAction else None

    @property
    def native_current_temperature(self) -> float | None:
        return _number(self._shown("current_temperature"))

    @property
    def current_humidity(self) -> float | None:
        return _number(self._shown("current_humidity"))

    @property
    def native_target_temperature(self) -> float | None:
        return _number(self._shown("temperature"))

    @property
    def native_target_temperature_low(self) -> float | None:
        return _number(self._shown(LOW))

    @property
    def native_target_temperature_high(self) -> float | None:
        return _number(self._shown(HIGH))

    @property
    def target_temperature_step(self) -> float | None:
        return _number(self._shown(ATTR_TARGET_TEMP_STEP))

    @property
    def min_temp(self) -> float:
        lowest = _number(self._shown(ATTR_MIN_TEMP))
        return super().min_temp if lowest is None else max(lowest, self._limits[0])

    @property
    def max_temp(self) -> float:
        highest = _number(self._shown(ATTR_MAX_TEMP))
        return super().max_temp if highest is None else min(highest, self._limits[1])

    @property
    def fan_mode(self) -> str | None:
        return self._shown("fan_mode")

    @property
    def fan_modes(self) -> list[str] | None:
        return self._offered(ATTR_FAN_MODES) or None

    @property
    def preset_mode(self) -> str | None:
        return self._shown("preset_mode")

    @property
    def preset_modes(self) -> list[str] | None:
        return self._offered(ATTR_PRESET_MODES) or None

    # ------------------------------------------------------ commands, passed on

    def _accepts(self) -> Thermostat:
        """What the real thermostat accepts right now; its range never wider than the house's limits."""
        lowest, highest = _number(self._shown(ATTR_MIN_TEMP)), _number(self._shown(ATTR_MAX_TEMP))
        floor, ceiling = self._limits
        modes = self._offered(ATTR_HVAC_MODES)
        modes = [m for m in modes if m not in OWN_AUTO]  # its own auto is never sent, whoever asks
        return Thermostat(
            tuple(modes),
            tuple(self._offered(ATTR_FAN_MODES)),
            tuple(self._offered(ATTR_PRESET_MODES)),
            floor if lowest is None else max(lowest, floor),
            ceiling if highest is None else min(highest, ceiling),
            self._state.state if self._state else None,
            _number(self._shown(LOW)),
            _number(self._shown(HIGH)),
            self._control.forbidden(),  # the outdoor limit, for anyone
            self._control.against(self._zone.id),  # ... and nothing against a running system that the house can't switch
            _number(self._shown("current_temperature")),
        )

    def _refuse(self, reason: str, **details: str) -> ServiceValidationError:
        return ServiceValidationError(
            translation_domain=DOMAIN, translation_key=reason, translation_placeholders=details
        )

    async def async_control(self, service: str, context: Context | None = None, **data: Any) -> None:
        """A command from the house's own control: the same way as anyone's, in its own name or the asker's."""
        await self._send(service, _context=context or Context(), **data)

    async def _send(self, service: str, _context: Context | None = None, _domain: str = CLIMATE, **data: Any) -> None:
        """Through the guard, then to the real thermostat. A refusal is told to whoever asked."""
        context = _context or self._context  # who asked, noted before any waiting
        self._asked += 1
        mine = self._asked
        mode = OFF if service == TURN_OFF else data.get("hvac_mode")  # the mode this command asks for, if any
        async with self._sending:
            if self._gone:
                return
            if service == SET_TEMPERATURE and mode is None and mine <= self._void:
                # asked while a change of mode was on its way, and that change failed:
                # sent now, it would be taken for the mode the thermostat is still in
                raise self._refuse("mode_change_failed")
            try:
                # everything is looked at here, as it is now and not as it was when this was asked
                if self._find() != self._real:
                    self._bind()
                    self.async_write_ha_state()
                if self._real is None or not self.available:
                    raise self._refuse("thermostat_unavailable")
                try:
                    check(self._accepts(), service, data)
                except Refused as refused:
                    raise self._refuse(refused.reason, **refused.details) from refused
                try:
                    async with asyncio.timeout(SEND_TIMEOUT):
                        await self.hass.services.async_call(
                            _domain, service, {ATTR_ENTITY_ID: self._real, **data}, blocking=True, context=context
                        )
                except TimeoutError as slow:
                    raise HomeAssistantError(
                        translation_domain=DOMAIN, translation_key="no_answer", translation_placeholders={"seconds": str(SEND_TIMEOUT)}
                    ) from slow
                # A new mode has to show on the real thermostat before anything else is sent: a thermostat drops
                # its temperature when its mode changes, so the temperature comes after it.
                if mode is not None and not await self._shows(mode):
                    raise HomeAssistantError(
                        translation_domain=DOMAIN,
                        translation_key="not_confirmed",
                        translation_placeholders={"mode": mode, "seconds": str(CONFIRM_TIMEOUT)},
                    )
            except Exception:
                if mode is not None:  # refused, failed or not confirmed: either way the mode didn't change
                    self._void = self._asked  # what was asked behind this change of mode counted on it
                raise

    async def _shows(self, mode: str) -> bool:
        """Wait until the real thermostat reports this mode. False if it doesn't in time."""
        try:
            async with asyncio.timeout(CONFIRM_TIMEOUT):
                while not (self._state is not None and self._state.state == mode):
                    self._reported.clear()
                    await self._reported.wait()
        except TimeoutError:
            return False
        return True

    # What a person asks here goes to the house (control.py), which decides the mode.

    async def _auto(self) -> None:
        """Auto chosen: a command. The card goes on showing the mode the house is in."""
        await self._control.async_asked_auto(self._zone.id, self._context)
        # Lovelace selects Auto locally until it receives a state change: acknowledge a repeated request too.
        self._last_auto_request = dt_util.utcnow().isoformat()
        self.async_write_ha_state()
        await self._control.async_evaluate_now()

    async def _off(self, service: str, **data: Any) -> None:
        """Switched off by a person: nothing is asked for this zone any more."""
        await self._send(service, **data)
        self._control.switched_off(self._zone.id)
        self.async_write_ha_state()
        self._control.async_poke()

    async def async_set_hvac_mode(self, hvac_mode: HVACMode) -> None:
        if hvac_mode == HVACMode.AUTO:
            await self._auto()
        elif hvac_mode in (HVACMode.HEAT, HVACMode.COOL):
            try:
                await self._control.async_asked_mode(self._zone.id, str(hvac_mode), self._context)
            finally:
                self.async_write_ha_state()
        else:
            await self._off(SET_MODE, hvac_mode=str(hvac_mode))

    async def async_set_temperature(self, **kwargs: Any) -> None:
        wanted = {k: v for k, v in kwargs.items() if k not in cv.ENTITY_SERVICE_FIELDS and v is not None}
        mode, context = wanted.get("hvac_mode"), self._context
        if mode not in (None, HVACMode.AUTO, HVACMode.HEAT, HVACMode.COOL) or "temperature" not in wanted:
            if mode is not None:
                wanted["hvac_mode"] = str(mode)
            await self._send(SET_TEMPERATURE, **wanted)  # not a room temperature: the guard says what is wrong with it
            return
        # A temperature is where the person wants the room. What can't be a temperature for this thermostat is
        # refused before anything is changed for it.
        if self._real is None or not self.available:
            raise self._refuse("thermostat_unavailable")
        try:
            check(replace(self._accepts(), mode="heat", forbidden=(), against=()), SET_TEMPERATURE, {"temperature": wanted["temperature"]})
        except Refused as refused:
            raise self._refuse(refused.reason, **refused.details) from refused
        try:
            with_mode = mode in (HVACMode.HEAT, HVACMode.COOL)
            if with_mode:  # that mode is chosen, and the temperature that came with it is for it
                await self._control.async_asked_mode(self._zone.id, str(mode), context)
            elif mode == HVACMode.AUTO:  # with Auto: a hold is given up, and the house decides for the temperature
                await self._control.async_asked_auto(self._zone.id, context)
            await self._control.async_asked_temperature(self._zone.id, wanted["temperature"], context, with_mode)
        finally:
            self.async_write_ha_state()

    async def async_set_fan_mode(self, fan_mode: str) -> None:
        await self._send(SET_FAN, fan_mode=fan_mode)
        self._fan_time(None)  # switched on or off without a time: no time counts any more
        self.async_write_ha_state()

    def _own_fan_timer(self) -> tuple[str, str] | None:
        """The service with which the real thermostat keeps a fan's time itself, if its integration has one."""
        entry = er.async_get(self.hass).async_get(self._real) if self._real else None
        service = OWN_FAN_TIMER.get(entry.platform) if entry else None
        return service if service and self.hass.services.has_service(*service) else None

    async def async_set_fan_timer(self, duration: dt.timedelta) -> None:
        """The fan on for a time. A thermostat that keeps the time itself is given it; any other is switched off from here."""
        seconds = int(duration.total_seconds())
        try:
            fan_time(seconds)
        except Refused as refused:
            raise self._refuse(refused.reason, **refused.details) from refused
        if (own := self._own_fan_timer()) is not None:
            await self._send(FAN_TIMER, _domain=own[0], duration=seconds)
        else:
            if FAN_OFF not in self._offered(ATTR_FAN_MODES):  # it could be switched on, and never off again from here
                raise self._refuse("fan_mode_not_offered", value=FAN_OFF)
            await self._send(SET_FAN, fan_mode=FAN_ON)
        self._fan_time(dt_util.utcnow().timestamp() + seconds)
        self.async_write_ha_state()

    @callback
    def _fan_time(self, until: float | None, shown: bool = False) -> None:
        """Note when a fan that was asked for a time is over (None: no time counts), and come back then."""
        if self._fan_ends is not None:
            self._fan_ends()
            self._fan_ends = None
        self._fan_until, self._fan_shown, self._fan_since = until, shown, dt_util.utcnow().timestamp()
        if until is not None:
            self._fan_ends = async_call_later(self.hass, max(0.0, until - self._fan_since), self._fan_over)

    async def _fan_over(self, _now: Any = None) -> None:
        """The time is up. A thermostat that kept it has stopped its fan itself; any other is switched off now."""
        self._fan_ends = None
        try:
            if self._own_fan_timer() is None:
                if not self.available:
                    raise HomeAssistantError("the thermostat is out of reach")
                if self._shown("fan_mode") == FAN_ON:
                    await self._send(SET_FAN, fan_mode=FAN_OFF)
        except HomeAssistantError as error:
            # it was switched on from here, so it is switched off from here: asked again until that is done
            _LOGGER.warning("%s: its fan's time is up and it could not be switched off yet: %s", self.entity_id, error)
            if not self._gone:
                self._fan_ends = async_call_later(self.hass, FAN_OFF_AGAIN_AFTER, self._fan_over)
            return
        self._fan_until = None
        self.async_write_ha_state()

    async def async_set_preset_mode(self, preset_mode: str) -> None:
        await self._send(SET_PRESET, preset_mode=preset_mode)

    async def async_turn_on(self) -> None:
        await self._auto()  # "on" would be the real thermostat's choice, which may be its own auto

    async def async_turn_off(self) -> None:
        await self._off(TURN_OFF)
