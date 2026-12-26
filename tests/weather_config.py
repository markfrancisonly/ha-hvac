"""Offline outdoor source tests. Run python3 tests/weather_config.py /path/to/custom_components."""

import asyncio
from datetime import UTC, datetime, time, timedelta
import sys
from types import SimpleNamespace
from unittest.mock import Mock, patch

sys.path.insert(0, sys.argv[1] if len(sys.argv) > 1 else "/config/custom_components")

from homeassistant.core import State  # noqa: E402
from homeassistant.helpers import entity_registry as er  # noqa: E402
from homeassistant.util.unit_system import METRIC_SYSTEM, US_CUSTOMARY_SYSTEM  # noqa: E402

from hvac.config_flow import HvacConfigFlow, _crossed  # noqa: E402
from hvac.const import CONF_OUTDOOR, CONF_WEATHER, DAYS_SHORT, DOMAIN, KEEP_OUTDOOR  # noqa: E402
from hvac.control import Control  # noqa: E402
from hvac.house import House  # noqa: E402

WEATHER = {CONF_WEATHER: "weather.home"}
SENSOR = {CONF_OUTDOOR: "sensor.outdoor_temperature"}
BOTH = WEATHER | SENSOR


def check_fallback(control, states):
    local, weather = SENSOR[CONF_OUTDOOR], WEATHER[CONF_WEATHER]
    start = datetime(2026, 1, 1, tzinfo=UTC)
    expires = start + timedelta(seconds=KEEP_OUTDOOR)
    minute = timedelta(minutes=1)
    unit = {"unit_of_measurement": "°C"}
    conditions = {"temperature": 10, "temperature_unit": "°C"}

    def check(now, source, temperature, forbidden=()):
        with patch("hvac.control.time") as clock:
            clock.time.return_value = now.timestamp()
            assert control.forbidden() == forbidden
        assert control.outdoor_source == source
        assert control.outdoor == temperature
        assert control.current_outdoor == (temperature if source else None)

    # An unchanged value reported again is fresh. Polling that same report doesn't renew it.
    states[weather] = State(weather, "sunny", conditions, last_reported=start)
    states[local] = State(local, "20", unit, last_updated=start - 2 * minute, last_reported=start)
    check(start, local, 68)
    states[weather] = State(weather, "sunny", conditions, last_reported=expires - minute)
    check(expires - minute, local, 68)
    check(expires + minute, weather, 50, ("cool",))
    for value in ("unavailable", "bad", "nan"):
        states[local] = State(local, value, unit, last_reported=expires + minute)
        check(expires + minute, weather, 50, ("cool",))
    print("PASS Fresh local readings take priority and stale or invalid ones fall back to weather")

    states[weather] = State(weather, "unavailable", conditions, last_reported=expires + 2 * minute)
    check(expires + 2 * minute, None, 50, ("cool",))
    later = expires + timedelta(seconds=KEEP_OUTDOOR)
    check(later, None, None)
    states[local] = State(local, "30", unit, last_reported=later)
    check(later, local, 86)  # heating is never ruled out by the weather
    print("PASS A cached reading only enforces limits until it expires and local readings resume immediately")


async def main():
    states = {
        "weather.home": State("weather.home", "sunny", {"temperature": 50, "temperature_unit": "°F"}),
        "sensor.outdoor_temperature": State("sensor.outdoor_temperature", "61", {"unit_of_measurement": "°F"}),
    }
    items = {name: SimpleNamespace(entity_id=name, id=f"{i:032x}") for i, name in enumerate(states, 1)}
    by_id = {item.id: item for item in items.values()}
    registry = SimpleNamespace(async_get=items.get, entities=SimpleNamespace(get_entry=by_id.get))
    hass = Mock(data={er.DATA_REGISTRY: registry}, config=SimpleNamespace(units=US_CUSTOMARY_SYSTEM))
    hass.states.get.side_effect = states.get

    def check(entry, sources, temperature):
        house = House(hass, entry)
        entities = house._entities()
        assert entities[""] == (sources.get(CONF_WEATHER), sources.get(CONF_OUTDOOR))
        control = Control(hass, house)
        assert control.forbidden() == (("cool",) if temperature == 50 else ())
        assert control.outdoor == temperature

    cases = [(BOTH, 61), (WEATHER, 50), (SENSOR, 61), ({}, None)]
    for sources, temperature in cases:
        flow = HvacConfigFlow()
        flow.hass, flow.handler = hass, DOMAIN
        schema = (await flow.async_step_user())["data_schema"]
        result = await flow.async_step_user(schema(sources))
        assert result["data"] == {key: items[name].id for key, name in sources.items()}
        entry = SimpleNamespace(entry_id="house", data=result["data"], options={}, subentries={})
        check(entry, sources, temperature)
    print("PASS Setup accepts neither source, an outdoor sensor only, weather only, or both")

    # An existing entry can store both sources by registry id. Settings must override that data.
    original = {key: items[name].id for key, name in BOTH.items()}
    entry = SimpleNamespace(entry_id="house", data=original, options={}, subentries={})
    hass.config_entries.async_get_known_entry.return_value = entry
    previous = BOTH
    def settings():
        options = HvacConfigFlow.async_get_options_flow(entry)
        options.hass, options.handler = hass, entry.entry_id
        return options

    async def save(*clear, **changed):
        """Open the settings and save them with these fields emptied and these values changed. What they showed, and what was kept."""
        options = settings()
        form = await options.async_step_init()
        shown = {k.schema: k.description["suggested_value"] for k in form["data_schema"].schema if k.description}
        entered = {key: value for key, value in shown.items() if key not in clear} | changed
        result = await options.async_step_init(form["data_schema"](entered))
        entry.options = result["data"]
        return shown

    form = await settings().async_step_init()
    assert form["type"] == "form" and form["step_id"] == "init", form
    assert [(k.schema, type(k).__name__) for k in form["data_schema"].schema] == [
        (key, "Optional") for key in ("outdoor_sensor", "weather", "cooling_limit", "decide_at", "rest_minutes", "notify_service")
    ], form["data_schema"].schema
    for sources, temperature in [*cases, (BOTH, 61), ({}, None)]:
        shown = await save(*BOTH, **sources)
        assert {key: shown[key] for key in BOTH if key in shown} == previous
        assert {key: entry.options[key] for key in BOTH if key in entry.options} == {key: original[key] for key in sources}
        check(entry, sources, temperature)
        previous = sources
    print("PASS The settings are one page of six, none of which has to be filled in; it reopens with the saved sources and allows either or both to be removed")

    # Only what differs from what a setting is anyway is kept; a field left empty is that setting's own value again.
    assert entry.options == {"unit": "°F"}, entry.options
    shown = await save(**BOTH, cooling_limit=58, rest_minutes=45, notify_service="notify.phone")
    house = House(hass, entry)
    assert shown == {"cooling_limit": 55, "decide_at": "09:00:00", "rest_minutes": 30}, shown
    assert entry.options == {**original, "cooling_limit": 58, "rest_minutes": 45, "notify_service": "notify.phone", "unit": "°F"}, entry.options
    assert (house.cooling_limit, house.rest, house.notify, house.points) == (58, 45 * 60.0, "notify.phone", (time(9),)), house.points
    shown = await save("cooling_limit", "rest_minutes", notify_service="", decide_at="07:30:00")
    house = House(hass, entry)
    assert shown["cooling_limit"] == 58 and entry.options == {**original, "decide_at": "07:30:00", "unit": "°F"}, entry.options
    assert (house.cooling_limit, house.rest, house.notify, house.points) == (55, 30 * 60.0, None, (time(7, 30),)), house.points
    assert (await save("decide_at")) == {**BOTH, "cooling_limit": 55, "decide_at": "07:30:00", "rest_minutes": 30} and entry.options == {**original, "unit": "°F"}
    print("PASS Only what differs from a setting's own value is kept; a field left empty goes back to it, and the page shows it again")

    # What was saved by an earlier version for settings that are none any more is not used, and goes at the next save.
    entry.options = {**original, "unit": "°F", "cooling_limit": 58, "heating_limit": 70, "cool_from": 40, "advanced": {"margin": 2.0, "highest_sent": 60}}
    house = House(hass, entry)
    assert (house.cooling_limit, house.cool_from) == (58, (60,)) and not hasattr(house, "advanced") and not hasattr(house, "heating_limit")
    await save()
    assert entry.options == {**original, "cooling_limit": 58, "unit": "°F"}, entry.options
    print("PASS What an earlier version saved for settings that are none any more is not used, and is gone after the next save")

    # The unit system was changed since the settings were saved: they show, and are saved, in the new unit.
    hass.config.units = METRIC_SYSTEM
    shown = await save()
    assert shown["cooling_limit"] == 14.4 and (entry.options["unit"], entry.options["cooling_limit"]) == ("°C", 14.4), entry.options
    assert House(hass, entry).cooling_limit == 14.4
    hass.config.units = US_CUSTOMARY_SYSTEM
    entry.options = {"unit": "°F"}
    print("PASS After a change of unit system the settings show and are saved in the new unit")

    # A zone's limits: an empty field is what it is anyway (66 to 78, asleep 60 to 67), and a lower one must stay below its upper one.
    assert not _crossed({}, "°F") and not _crossed({"too_cold": 68, "too_warm": 75, "sleep_too_cold": 66, "sleep_limit": 70}, "°F")
    assert _crossed({"sleep_too_cold": 68}, "°F") and _crossed({"too_cold": 78}, "°F") and _crossed({"too_warm": 66}, "°F") and _crossed({"sleep_limit": 60}, "°F")
    assert not _crossed({"sleep_too_cold": 68, "sleep_limit": 71}, "°F") and _crossed({"too_cold": 26}, "°C") and not _crossed({"too_cold": 20}, "°C")
    print("PASS A zone's limits that would stand crossed, with an empty field taken as its default, are found")

    empty = House(hass, entry)
    with patch("hvac.house.history.get_significant_states") as query:
        empty._work(empty._entities(), (DAYS_SHORT,), datetime.now(UTC))
        query.assert_not_called()
    print("PASS No recorder history query without zones or outdoor sources")
    entry.options = {}
    check_fallback(Control(hass, House(hass, entry)), states)


if __name__ == "__main__":
    asyncio.run(main())
