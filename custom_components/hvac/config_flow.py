"""Setup: one entry for the house, one subentry per zone."""

from __future__ import annotations

from typing import Any

from homeassistant.config_entries import (
    ConfigEntry,
    ConfigFlow,
    ConfigFlowResult,
    ConfigSubentryFlow,
    OptionsFlow,
    SubentryFlowResult,
)
from homeassistant.core import HomeAssistant, callback
from homeassistant.helpers import area_registry as ar, device_registry as dr, entity_registry as er, floor_registry as fr
from homeassistant.helpers.selector import (
    BooleanSelector,
    EntitySelector,
    EntitySelectorConfig,
    NumberSelector,
    NumberSelectorConfig,
    NumberSelectorMode,
    TextSelector,
    TimeSelector,
)
from homeassistant.util.unit_conversion import TemperatureConverter
import voluptuous as vol

from .const import (
    CONF_DECIDE_AT,
    CONF_COOLING_LIMIT,
    CONF_FLOOR,
    CONF_NAME,
    CONF_NOTIFY,
    CONF_REST,
    CONF_OUTDOOR,
    CONF_SLEEP_COLD,
    CONF_TOO_COLD,
    CONF_TOO_WARM,
    DEFAULT_DECIDE_AT,
    DEFAULT_REST,
    DEFAULT_SLEEP_COLD,
    DEFAULT_TOO_COLD,
    DEFAULT_TOO_WARM,
    CONF_SLEEP_FROM,
    CONF_SLEEP_LIMIT,
    CONF_SLEEP_TO,
    CONF_SLEEPS,
    CONF_THERMOSTAT,
    CONF_UNIT,
    CONF_WEATHER,
    DEFAULT_COOLING_LIMIT,
    DEFAULT_SLEEP_FROM,
    DEFAULT_SLEEP_LIMIT,
    DEFAULT_SLEEP_TO,
    DOMAIN,
    SUBENTRY_ZONE,
)

_OUTDOOR = EntitySelector(EntitySelectorConfig(domain="sensor", device_class="temperature"))


_ENTITIES = (CONF_WEATHER, CONF_OUTDOOR)


def _kept(hass: HomeAssistant, given: dict[str, Any]) -> dict[str, Any]:
    """Entities as they are kept: by registry id, so that renaming one doesn't lose it."""
    registry = er.async_get(hass)
    out = dict(given)
    for key in _ENTITIES:
        if out.get(key) and (registered := registry.async_get(out[key])):
            out[key] = registered.id
    if any(key in out for key in _TEMPERATURES):
        out[CONF_UNIT] = hass.config.units.temperature_unit  # what its temperatures are in
    return out


def _shown(hass: HomeAssistant, kept: dict[str, Any]) -> dict[str, Any]:
    """And back to entity ids for a form; one that no longer exists is left out."""
    registry = er.async_get(hass)
    out = dict(kept)
    for key in _ENTITIES:
        if out.get(key):
            try:
                out[key] = er.async_validate_entity_id(registry, out[key])
            except vol.Invalid:
                out.pop(key)
    saved_in, unit = out.pop(CONF_UNIT, None), hass.config.units.temperature_unit
    if saved_in and saved_in != unit and saved_in in TemperatureConverter.VALID_UNITS:
        for key in _TEMPERATURES:  # the unit system was changed since
            if key in out:
                out[key] = round(TemperatureConverter.convert(out[key], saved_in, unit), 1)
    return out


_TEMPERATURES = (
    CONF_COOLING_LIMIT,
    CONF_SLEEP_LIMIT, CONF_SLEEP_COLD, CONF_TOO_COLD, CONF_TOO_WARM,
)


def _minutes(lowest: int = 0) -> NumberSelector:
    return NumberSelector(
        NumberSelectorConfig(min=lowest, max=240, step=5, unit_of_measurement="min", mode=NumberSelectorMode.BOX)
    )


def _degrees(unit: str) -> NumberSelector:
    return NumberSelector(
        NumberSelectorConfig(
            min=-40, max=120, step=0.5, unit_of_measurement=unit, mode=NumberSelectorMode.BOX
        )
    )


# The house's settings, and what each is when nothing was set. One without a value here has none then.
_SETTINGS: dict[str, object] = {
    CONF_WEATHER: None,
    CONF_OUTDOOR: None,
    CONF_COOLING_LIMIT: DEFAULT_COOLING_LIMIT,
    CONF_DECIDE_AT: DEFAULT_DECIDE_AT,
    CONF_REST: DEFAULT_REST,
    CONF_NOTIFY: None,
}


def _default(key: str, unit: str) -> object:
    value = _SETTINGS[key]
    return value[unit] if isinstance(value, dict) else value


class HvacConfigFlow(ConfigFlow, domain=DOMAIN):
    """The house."""

    VERSION = 1

    async def async_step_user(self, user_input: dict[str, Any] | None = None) -> ConfigFlowResult:
        """Where the outdoor temperature and the forecast come from."""
        if user_input is not None:
            return self.async_create_entry(title="HVAC", data=_kept(self.hass, user_input))
        return self.async_show_form(
            step_id="user",
            data_schema=vol.Schema(
                {
                    vol.Optional(CONF_OUTDOOR): _OUTDOOR,
                    vol.Optional(CONF_WEATHER): EntitySelector(EntitySelectorConfig(domain="weather")),
                }
            ),
        )

    @staticmethod
    @callback
    def async_get_options_flow(config_entry: ConfigEntry) -> HvacOptionsFlow:
        return HvacOptionsFlow()

    @classmethod
    @callback
    def async_get_supported_subentry_types(cls, config_entry: ConfigEntry) -> dict[str, type[ConfigSubentryFlow]]:
        return {SUBENTRY_ZONE: ZoneFlow}


class HvacOptionsFlow(OptionsFlow):
    """The house's settings."""

    async def async_step_init(self, user_input: dict[str, Any] | None = None) -> ConfigFlowResult:
        """Only what differs from what a setting is anyway is kept. A field that is left empty is such a setting again."""
        unit = self.hass.config.units.temperature_unit
        if user_input is not None:
            kept = {
                key: value
                for key in _SETTINGS
                if (value := user_input.get(key)) not in (None, "") and value != _default(key, unit)
            }
            return self.async_create_entry(data={**_kept(self.hass, kept), CONF_UNIT: unit})
        saved = _shown(self.hass, dict(self.config_entry.options or self.config_entry.data))
        schema = vol.Schema(
            {
                vol.Optional(CONF_OUTDOOR): _OUTDOOR,
                vol.Optional(CONF_WEATHER): EntitySelector(EntitySelectorConfig(domain="weather")),
                vol.Optional(CONF_COOLING_LIMIT): _degrees(unit),
                vol.Optional(CONF_DECIDE_AT): TimeSelector(),
                vol.Optional(CONF_REST): _minutes(),
                vol.Optional(CONF_NOTIFY): TextSelector(),
            }
        )
        shown = {key: value for key in _SETTINGS if (value := saved.get(key, _default(key, unit))) is not None}
        return self.async_show_form(step_id="init", data_schema=self.add_suggested_values_to_schema(schema, shown))


def _crossed(given: dict[str, Any], unit: str) -> bool:
    """A zone's limits as they would stand, an empty one as what it is anyway: is a lower one not below its upper one?"""

    def stands(key: str, default: dict[str, float]) -> float:
        return given[key] if given.get(key) is not None else default[unit]

    return (
        stands(CONF_TOO_COLD, DEFAULT_TOO_COLD) >= stands(CONF_TOO_WARM, DEFAULT_TOO_WARM)
        or stands(CONF_SLEEP_COLD, DEFAULT_SLEEP_COLD) >= stands(CONF_SLEEP_LIMIT, DEFAULT_SLEEP_LIMIT)
    )


class ZoneFlow(ConfigSubentryFlow):
    """A zone: one real thermostat and what the house should know about it."""

    _thermostat: str  # registry id, or the entity id where it has none

    async def async_step_user(self, user_input: dict[str, Any] | None = None) -> SubentryFlowResult:
        """Which thermostat."""
        if user_input is not None:
            entity_id = user_input[CONF_THERMOSTAT]
            registered = er.async_get(self.hass).async_get(entity_id)
            self._thermostat = registered.id if registered else entity_id
            if any(s.unique_id == self._thermostat for s in self._get_entry().subentries.values()):
                return self.async_abort(reason="already_configured")
            return await self.async_step_details()
        taken = [e.entity_id for e in er.async_entries_for_config_entry(er.async_get(self.hass), self._entry_id)]
        return self.async_show_form(
            step_id="user",
            data_schema=vol.Schema(
                {
                    vol.Required(CONF_THERMOSTAT): EntitySelector(
                        EntitySelectorConfig(domain="climate", exclude_entities=taken)
                    )
                }
            ),
        )

    async def async_step_details(self, user_input: dict[str, Any] | None = None) -> SubentryFlowResult:
        """Its name, floor and sleeping hours, filled in from what Home Assistant knows."""
        if user_input is not None and not _crossed(user_input, self.hass.config.units.temperature_unit):
            name = user_input.pop(CONF_NAME)
            return self.async_create_entry(
                title=name,
                data={CONF_THERMOSTAT: self._thermostat, **_kept(self.hass, user_input)},
                unique_id=self._thermostat,
            )
        if user_input is not None:  # not saved: what was entered stays on the form
            return self._details("details", user_input, {"base": "limits_crossed"})
        return self._details("details", self._known(self._thermostat))

    async def async_step_reconfigure(self, user_input: dict[str, Any] | None = None) -> SubentryFlowResult:
        """Change a zone. Its thermostat stays."""
        zone = self._get_reconfigure_subentry()
        if user_input is not None and _crossed(user_input, self.hass.config.units.temperature_unit):
            return self._details("reconfigure", user_input, {"base": "limits_crossed"})  # not saved: what was entered stays
        if user_input is not None:
            name = user_input.pop(CONF_NAME)
            return self.async_update_and_abort(
                self._get_entry(),
                zone,
                title=name,
                data={CONF_THERMOSTAT: zone.data[CONF_THERMOSTAT], **_kept(self.hass, user_input)},
            )
        shown = {k: v for k, v in _shown(self.hass, zone.data).items() if k not in (CONF_THERMOSTAT, "room_sensor")}
        return self._details("reconfigure", {**shown, CONF_NAME: zone.title})

    def _details(self, step: str, shown: dict[str, Any], errors: dict[str, str] | None = None) -> SubentryFlowResult:
        """The zone's form. A field that is left empty is not kept: the zone then has what that setting is anyway."""
        unit = self.hass.config.units.temperature_unit
        schema = vol.Schema(
            {
                vol.Required(CONF_NAME): TextSelector(),
                vol.Optional(CONF_FLOOR): NumberSelector(
                    NumberSelectorConfig(min=-5, max=50, step=1, mode=NumberSelectorMode.BOX)
                ),
                vol.Optional(CONF_TOO_COLD): _degrees(unit),
                vol.Optional(CONF_TOO_WARM): _degrees(unit),
                vol.Required(CONF_SLEEPS): BooleanSelector(),
                vol.Optional(CONF_SLEEP_FROM): TimeSelector(),
                vol.Optional(CONF_SLEEP_TO): TimeSelector(),
                vol.Optional(CONF_SLEEP_COLD): _degrees(unit),
                vol.Optional(CONF_SLEEP_LIMIT): _degrees(unit),
            }
        )
        defaults = {
            CONF_FLOOR: 0,
            CONF_SLEEPS: False,
            CONF_SLEEP_FROM: DEFAULT_SLEEP_FROM,
            CONF_SLEEP_TO: DEFAULT_SLEEP_TO,
            CONF_SLEEP_LIMIT: DEFAULT_SLEEP_LIMIT[unit],
            CONF_SLEEP_COLD: DEFAULT_SLEEP_COLD[unit],
            CONF_TOO_COLD: DEFAULT_TOO_COLD[unit],
            CONF_TOO_WARM: DEFAULT_TOO_WARM[unit],
        }
        if errors:  # what was entered is shown as it was entered, the empty fields empty
            defaults = {}
        return self.async_show_form(
            step_id=step, data_schema=self.add_suggested_values_to_schema(schema, {**defaults, **shown}), errors=errors
        )

    def _known(self, thermostat: str) -> dict[str, Any]:
        """What Home Assistant already knows about a thermostat: its name and its floor."""
        entities = er.async_get(self.hass)
        try:
            entity_id = er.async_validate_entity_id(entities, thermostat)
        except vol.Invalid:
            return {}
        known: dict[str, Any] = {}
        state = self.hass.states.get(entity_id)
        entry = entities.async_get(entity_id)
        if state is not None:
            known[CONF_NAME] = state.name
        if entry is None:
            return known
        device = dr.async_get(self.hass).async_get(entry.device_id) if entry.device_id else None
        area_id = entry.area_id or (device.area_id if device else None)
        area = ar.async_get(self.hass).async_get_area(area_id) if area_id else None
        floor = fr.async_get(self.hass).async_get_floor(area.floor_id) if area and area.floor_id else None
        if floor is not None and floor.level is not None:
            known[CONF_FLOOR] = floor.level
        return known
