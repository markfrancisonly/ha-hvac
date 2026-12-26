"""Sensors: what the records say, per zone and for the house."""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass
from typing import Any

from homeassistant.components.sensor import (
    SensorDeviceClass,
    SensorEntity,
    SensorEntityDescription,
    SensorStateClass,
)
from homeassistant.const import EntityCategory, UnitOfTime
from homeassistant.core import HomeAssistant, callback
from homeassistant.helpers.device_registry import DeviceEntryType, DeviceInfo
from homeassistant.helpers.dispatcher import async_dispatcher_connect
from homeassistant.helpers.entity_platform import AddConfigEntryEntitiesCallback
from homeassistant.helpers.restore_state import RestoreEntity

from . import HvacConfigEntry
from .const import DAYS_LONG, DAYS_SHORT, DOMAIN, SIGNAL_UPDATE
from .house import House, Zone
from .reasons import HOUSE as HOUSE_REASONS, NOTE, sentence

Found = dict[int, dict[str, Any]]  # days -> findings


@dataclass(frozen=True, kw_only=True)
class Finding(SensorEntityDescription):
    """A number from the last 30 days, with the year's and more as attributes."""

    value: Callable[[Found], Any]
    more: Callable[[Found], dict[str, Any]] = lambda found: {}
    sleep: bool = False  # only for a zone where people sleep
    runs: bool = True  # needs a thermostat that says when it is heating or cooling


def _year_of_sleep(sleep: dict[str, Any] | None) -> dict[str, Any]:
    """The year's nights, once the year has been worked out with readings of the room."""
    if not sleep:
        return {}
    return {
        "last_365_days": sleep["nights_at_or_above"],
        "by_month": {m: v["nights_at_or_above"] for m, v in sleep["by_month"].items()},
    }


def _both(key: str) -> Callable[[Found], dict[str, Any]]:
    return lambda found: {"last_365_days": found[DAYS_LONG][key]}


def _hours(key: str, **kwargs: Any) -> Finding:
    return Finding(
        key=key,
        translation_key=key,
        native_unit_of_measurement=UnitOfTime.HOURS,
        device_class=SensorDeviceClass.DURATION,
        suggested_display_precision=1,
        value=lambda found: found[DAYS_SHORT][key],
        **kwargs,
    )


ZONE: tuple[Finding, ...] = (
    _hours(
        "heating_hours",
        more=lambda f: {
            "last_365_days": f[DAYS_LONG]["heating_hours"],
            "runs": f[DAYS_SHORT]["heating_runs"],
            "by_month": {m: v["heating_hours"] for m, v in f[DAYS_LONG]["by_month"].items()},
        },
    ),
    _hours(
        "cooling_hours",
        more=lambda f: {
            "last_365_days": f[DAYS_LONG]["cooling_hours"],
            "runs": f[DAYS_SHORT]["cooling_runs"],
            "by_month": {m: v["cooling_hours"] for m, v in f[DAYS_LONG]["by_month"].items()},
        },
    ),
    Finding(
        key="both_days",
        translation_key="both_days",
        value=lambda f: f[DAYS_SHORT]["both_days"],
        more=lambda f: {
            "in_the_thermostats_own_auto_mode": f[DAYS_SHORT]["both_days_in_own_auto"],
            "last_365_days": f[DAYS_LONG]["both_days"],
            "in_the_thermostats_own_auto_mode_last_365_days": f[DAYS_LONG]["both_days_in_own_auto"],
        },
    ),
    _hours("own_auto_hours", more=_both("own_auto_hours"), runs=False),
    _hours(
        "cooling_cooler_outside_hours",
        more=lambda f: {
            "last_365_days": f[DAYS_LONG]["cooling_cooler_outside_hours"],
            "below_the_cooling_limit": f[DAYS_SHORT]["cooling_below_limit_hours"],
            "below_the_cooling_limit_last_365_days": f[DAYS_LONG]["cooling_below_limit_hours"],
            "below_the_cooling_limit_by_month": {
                m: v["cooling_below_limit_hours"] for m, v in f[DAYS_LONG]["by_month"].items()
            },
            "without_an_outdoor_or_room_reading": f[DAYS_SHORT]["cooling_without_readings_hours"],
        },
    ),
    Finding(
        key="nights_at_or_above",
        translation_key="nights_at_or_above",
        sleep=True,
        runs=False,
        value=lambda f: f[DAYS_SHORT]["sleep"]["nights_at_or_above"],
        more=lambda f: {
            **{k: v for k, v in f[DAYS_SHORT]["sleep"].items() if k not in ("by_month", "nights_at_or_above")},
            **_year_of_sleep(f[DAYS_LONG].get("sleep")),
        },
    ),
    Finding(
        key="last_night_hours_at_or_above",
        translation_key="last_night_hours_at_or_above",
        native_unit_of_measurement=UnitOfTime.HOURS,
        device_class=SensorDeviceClass.DURATION,
        suggested_display_precision=1,
        sleep=True,
        runs=False,
        value=lambda f: f[DAYS_SHORT]["sleep"]["last_night_hours_at_or_above"],
    ),
)

HOUSE: tuple[Finding, ...] = (
    Finding(
        key="opposing_minutes",
        translation_key="opposing_minutes",
        native_unit_of_measurement=UnitOfTime.MINUTES,
        device_class=SensorDeviceClass.DURATION,
        value=lambda f: f[DAYS_LONG]["opposing_minutes"],
        more=lambda f: {
            "last_30_days": f[DAYS_SHORT]["opposing_minutes"],
            "runs_started_during_or_right_after_the_opposite": f[DAYS_LONG]["opposing_starts"],
            "runs_started_within_three_hours_of_the_opposite": f[DAYS_LONG]["opposing_starts_3h"],
            "runs": f[DAYS_LONG]["runs"],
        },
    ),
    Finding(
        key="house_both_days",
        translation_key="house_both_days",
        value=lambda f: f[DAYS_SHORT]["both_days"],
        more=_both("both_days"),
    ),
    Finding(
        key="days_of_records",
        translation_key="days_of_records",
        entity_category=EntityCategory.DIAGNOSTIC,
        value=lambda f: f[DAYS_LONG]["days_of_records"],
    ),
)


async def async_setup_entry(
    hass: HomeAssistant, entry: HvacConfigEntry, async_add_entities: AddConfigEntryEntitiesCallback
) -> None:
    """One set of sensors for the house, and one per zone."""
    house = entry.runtime_data
    async_add_entities([HouseSensor(house, d) for d in HOUSE] + [Recommendations(house), HouseMode(house)])
    for zone in house.zones.values():
        async_add_entities(
            [ZoneSensor(house, zone, d) for d in ZONE if zone.sleeps or not d.sleep],
            config_subentry_id=zone.id,
        )


class _Sensor(SensorEntity):
    _attr_has_entity_name = True
    _attr_should_poll = False

    def __init__(self, house: House) -> None:
        self._house = house

    async def async_added_to_hass(self) -> None:
        self.async_on_remove(
            async_dispatcher_connect(
                self.hass, SIGNAL_UPDATE.format(self._house.entry.entry_id), self._updated
            )
        )

    @callback
    def _updated(self) -> None:
        self.async_write_ha_state()

    @property
    def available(self) -> bool:
        return bool(self._house.findings)


def _house_device(house: House) -> DeviceInfo:
    return DeviceInfo(
        identifiers={(DOMAIN, house.entry.entry_id)},
        name=house.entry.title,
        entry_type=DeviceEntryType.SERVICE,
    )


class _FindingSensor(_Sensor):
    entity_description: Finding
    _attr_state_class = SensorStateClass.MEASUREMENT

    def _found(self) -> Found:
        raise NotImplementedError

    @property
    def native_value(self) -> Any:
        return self.entity_description.value(self._found())

    @property
    def extra_state_attributes(self) -> dict[str, Any]:
        return self.entity_description.more(self._found())


class HouseSensor(_FindingSensor):
    """A finding about all zones together."""

    def __init__(self, house: House, description: Finding) -> None:
        super().__init__(house)
        self.entity_description = description
        self._attr_unique_id = f"{house.entry.entry_id}_{description.key}"
        self._attr_device_info = _house_device(house)

    def _found(self) -> Found:
        return self._house.findings["house"]


class ZoneSensor(_FindingSensor):
    """A finding about one zone."""

    def __init__(self, house: House, zone: Zone, description: Finding) -> None:
        super().__init__(house)
        self.entity_description = description
        self._zone = zone
        self._attr_unique_id = f"{zone.id}_{description.key}"
        self._attr_device_info = DeviceInfo(
            identifiers={(DOMAIN, zone.id)},
            name=zone.name,
        )

    def _found(self) -> Found:
        return self._house.findings["zones"][self._zone.id]

    @property
    def available(self) -> bool:
        if not super().available:
            return False
        found = self._found()[DAYS_SHORT]
        if self.entity_description.runs and not found["reports_action"]:
            return False
        return not self.entity_description.sleep or "sleep" in found


class HouseMode(_Sensor, RestoreEntity):
    """What the house is in, heating or cooling, with the reason and what was put right."""

    _unrecorded_attributes = frozenset({"kept"})  # kept over a restart, not written to the history
    _attr_translation_key = "house_mode"
    _attr_device_class = SensorDeviceClass.ENUM
    _attr_options = ["heat", "cool"]

    def __init__(self, house: House) -> None:
        super().__init__(house)
        self._attr_unique_id = f"{house.entry.entry_id}_house_mode"
        self._attr_device_info = _house_device(house)

    async def async_added_to_hass(self) -> None:
        await super().async_added_to_hass()
        # What keeps heat and cool from taking turns must not be forgotten by a restart or by saving the settings.
        if (last := await self.async_get_last_state()) is not None:
            self._house.control.restore_kept(last.attributes.get("kept"))

    @property
    def available(self) -> bool:
        return self._house.control.active

    @property
    def native_value(self) -> str | None:
        return self._house.control.mode

    @property
    def extra_state_attributes(self) -> dict[str, Any]:
        control = self._house.control
        names = {zone.id: zone.name for zone in self._house.zones.values()}
        key, details = control.reason
        return {
            "reason": sentence(key, {"mode": control.mode or "", **details}, names, HOUSE_REASONS),
            "since": control.since,
            "last_change": sentence(*control.changed_for, names, HOUSE_REASONS) if control.changed_for else None,
            "last_decision": control.decided,
            "next_decision": control.next_decision,
            "forecast_average": None if control.outlook is None else round(control.outlook, 1),
            # what the day's mode was last decided from, and what the house has learned of its rooms
            "decided_from": control.decided_from,
            "kept": control.kept(),
            "predicted": {names.get(z, z): [round(low, 1), round(high, 1)] for z, (low, high) in control.predicted.items()} or None,
            "learned": control.learned(names),
            "outdoor_source": control.outdoor_source or ("last_reading" if control.outdoor is not None else None),
            "forecast_available": control.forecast_available,
            "notes": [
                f"{when:%Y-%m-%d %H:%M} {sentence(what, {'zone': zone, **details}, {}, NOTE)}"
                for when, zone, what, details in control.notes
            ],
        }


class Recommendations(_Sensor):
    """How many recommendations there are; the sentences are in the attributes."""

    _attr_translation_key = "recommendations"
    _attr_state_class = SensorStateClass.MEASUREMENT

    def __init__(self, house: House) -> None:
        super().__init__(house)
        self._attr_unique_id = f"{house.entry.entry_id}_recommendations"
        self._attr_device_info = _house_device(house)

    @property
    def native_value(self) -> int:
        return len(self._house.findings["advice"])

    @property
    def extra_state_attributes(self) -> dict[str, Any]:
        return {"recommendations": self._house.findings["advice"], "worked_out": self._house.updated}
