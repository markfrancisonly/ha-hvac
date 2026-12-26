"""Event-driven Auto with simulated sensors and an asynchronous weather provider."""

import asyncio
from unittest.mock import patch

from control import State, World, clock, ct


def indoors(**kwargs):
    world = World(**kwargs)
    entities = world.house._entities()
    entities[""] = (None, None)
    world.house._entities = lambda: entities
    return world


async def indoor_decisions():
    for start, room, goal, need in (("heat", 72, 71, "cool"), ("cool", 70, 71, "heat")):
        for initial in (room, goal):
            w = indoors(up=start, down=start, down_room=initial)
            await w.look()
            w.room("down", room)
            await w.look(600)
            await w.v["down"].async_set_temperature(temperature=goal)
            assert w.states["climate.down"].attributes["temperature"] == goal
            assert w.control.mode == need
        print(f"PASS With no weather, a flat room or one moving away from {goal} gets {need} immediately")

        w = indoors(up=start, down=start, down_room=2 * room - goal)
        await w.look()
        w.room("down", room)
        await w.look(600)
        await w.v["down"].async_set_temperature(temperature=goal)
        assert w.states["climate.down"].attributes["temperature"] == goal
        assert w.control.mode == need and len(w.modes()) == 2
        print(f"PASS A room already moving toward {goal} gets {need} immediately as well: a setting does not wait")

    w = indoors(down_room=73)
    await w.look()
    w.room("down", 72)
    await w.look(600)
    await w.v["down"].async_set_temperature(temperature=71)
    w.room("down", 71)
    await w.look(180)
    w.room("down", 72)
    await w.look(960)
    assert w.control.mode == "cool" and len(w.modes()) == 2
    print("PASS Once the room reaches its target, a one-degree bounce does not reverse the house")

    w = indoors(up="off", down="off", up_room=72)
    await w.look()
    await w.v["up"].async_set_temperature(temperature=71)
    assert w.states["climate.up"].state == "cool" and w.states["climate.up"].attributes["temperature"] == 71
    assert w.states["climate.down"].state == "off"
    print("PASS A one-degree voice target works from Off with no weather or previous readings")

    w = World(down_room=72, outdoor=60)
    await w.look()
    w.states.pop("sensor.outdoor")
    await w.look(60)
    assert w.control.outdoor == 60 and w.control.current_outdoor is None
    await w.v["down"].async_set_temperature(temperature=71)
    assert w.control.mode == "cool" and w.states["climate.down"].attributes["temperature"] == 71
    print("PASS A cached outdoor reading cannot make a flat room wait for cooling")

    w = World(down_room=72, outdoor=60)
    await w.look()
    await w.v["down"].async_set_temperature(temperature=71)
    assert w.control.mode == "cool" and w.states["climate.down"].attributes["temperature"] == 71
    w.states.pop("sensor.outdoor")
    await w.look(60)
    assert w.control.mode == "cool" and len(w.modes()) == 2
    print("PASS A one-degree request in mild weather cools at once, and losing the weather afterwards changes nothing")

    w = World(down_room=72, outdoor=54)
    await w.look()
    w.states.pop("sensor.outdoor")
    await w.look(60)
    await w.v["down"].async_set_temperature(temperature=71)
    await w.look(60)
    assert w.control.mode == "heat" and w.control.zone_reasons["down"][0] == "set_instead"  # too cold outside to cool: heat is set to 71 instead
    await w.look(ct.KEEP_OUTDOOR)
    assert w.control.mode == "heat" and w.states["climate.down"].attributes["temperature"] == 71 and not w.modes()
    print("PASS A one-degree request against the last cold reading is a temperature for heating: nothing waits for that reading to expire")

    w = indoors(up_room=70.2, up="heat", down="heat")
    w.show("down", hvac_action="heating")
    await w.look()
    assert w.control.mode == "heat" and w.control.reason == ("change_waits", {"mode": "cool", "zone": "down"})
    w.show("down", hvac_action="idle")
    await w.look(60)
    assert w.control.mode == "heat"
    await w.look(1800)
    assert w.control.mode == "cool"
    print("PASS With no weather at all the rooms decide; the change waits for a system that is running, and for the rest period after it stopped")


async def until(condition):
    """Wait for tasks started by Home Assistant callbacks, without advancing the house clock."""
    async with asyncio.timeout(2):
        while not condition():
            await asyncio.sleep(0.001)


async def main():
    await indoor_decisions()
    listeners = {}

    def listen(_hass, ids, callback):
        assert not listeners
        listeners.update(dict.fromkeys(ids, callback))
        return listeners.clear

    def reading(world, entity_id, value):
        world.states[entity_id] = State(entity_id, str(value), {"unit_of_measurement": "°F"})
        listeners[entity_id](None)

    with (
        patch.object(ct, "async_track_state_change_event", listen),
        patch.object(ct, "async_track_time_interval", return_value=lambda: None),
    ):
        w = World(up="heat_cool", outdoor=78)
        down = w.control.thermostats.pop("down")
        w.show("up", temperature=None, target_temp_low=68, target_temp_high=74)
        w.control.async_poke()
        await asyncio.sleep(0.02)
        assert not w.sent and w.control.decided is None
        w.control.thermostats["down"] = down
        w.show("down", hvac_action="heating")
        w.control.async_start()
        await until(lambda: w.control.decided)
        assert w.control.mode == "heat" and w.modes() == [("up", "heat")]
        assert all(zid == "up" for zid, _, _ in w.sent)
        w.control.async_stop()
        print("PASS Startup sees Downstairs heating before choosing a mode for Upstairs only")

        w = indoors()
        w.control.async_start()
        await until(lambda: w.control.decided)
        assert set(listeners) == {"sensor.up", "sensor.down"}
        assert not w.control.forecast_available and w.control._forecast_task is None
        reading(w, "sensor.up", 70)
        await until(lambda: w.control.mode == "cool")
        w.control.async_stop()
        print("PASS A room crossing its threshold switches the house as its sensor reports, with no weather provider")

        w = World(up="cool", down="cool", up_set=69, down_set=75)
        w.control.async_start()
        await until(lambda: w.control.decided)
        assert set(listeners) == {"sensor.up", "sensor.down", "sensor.outdoor"}
        assert w.control.mode == "cool"
        reading(w, "sensor.outdoor", 54)
        await until(lambda: w.control.mode == "heat")
        assert w.control.changed_for[0] == "change_outdoor_limit"
        print("PASS The outdoor limit takes effect on the sensor event")
        entities = w.house._entities()
        entities["up"] = ("climate.up", "sensor.renamed")
        w.house._entities = lambda: entities
        await w.look(60)
        assert "sensor.renamed" in listeners and "sensor.up" not in listeners
        w.control.async_stop()
        assert not listeners
        print("PASS Listeners follow a sensor rename and are removed on unload")

        for direct in (False, True):
            w = World(down_room=66.5, down_set=67, outdoor=60, hour=9)
            entities = w.house._entities()
            entities[""] = ("weather.test", "sensor.outdoor")
            w.house._entities = lambda: entities
            w.states["weather.test"] = State("weather.test", "cloudy", {"temperature_unit": "°C"})
            release = asyncio.Event()
            calls = []

            async def service(domain, name, data, **kwargs):
                if domain != "weather":
                    return await w.call(domain, name, data, **kwargs)
                assert name == "get_forecasts" and data["type"] == "hourly"
                calls.append(data)
                await release.wait()
                temps = (25,) * 24
                return {"weather.test": {"forecast": [{"temperature": t} for t in temps]}}

            w.hass.services.async_call = service
            w.control.async_start()
            await until(lambda: calls and w.control.decided)
            assert w.control.mode == "heat"
            if direct:
                async with asyncio.timeout(1):
                    await w.v["down"].async_set_temperature(temperature=68)
                assert w.states["climate.down"].attributes["temperature"] == 68
                print("PASS A slow weather provider does not delay the temperature request")
            else:
                w.room("down", 68)
            release.set()
            await until(lambda: w.control._forecast_task is None)
            assert [round(t) for _, t in w.control._forecast] == [77] * 24 and len(calls) == 1
            if direct:
                await w.look(60)
                assert w.control.mode == "heat" and w.modes() == []
                print("PASS The day's decision on a warm forecast doesn't take heating away from a room that is still short of the temperature asked for")
            else:
                await until(lambda: w.control.mode == "cool")
                assert w.control.changed_for[0] == "change_forecast"
                print("PASS The day's decision, waiting for the forecast at 09:00, is made as soon as it arrives")

            release.clear()
            await w.look(ct.FORECAST_EVERY)
            await until(lambda: len(calls) == 2)
            pending = w.control._forecast_task
            w.control.async_stop()
            await asyncio.gather(pending, return_exceptions=True)
            assert pending.cancelled() and not listeners
        print("PASS Unloading cancels the pending forecast and removes its listeners")

        w = World()
        entities = w.house._entities()
        entities[""] = ("weather.test", "sensor.outdoor")
        w.house._entities = lambda: entities
        w.states["weather.test"] = State("weather.test", "sunny", {"temperature_unit": "°F"})
        responses = [None, [78, 80, 82], [82, None, 79, 79]]

        async def cached(domain, name, data, **kwargs):
            if domain != "weather":
                return await w.call(domain, name, data, **kwargs)
            if (values := responses.pop(0)) is None:
                raise TimeoutError
            return {"weather.test": {"forecast": [{"temperature": t} for t in values]}}

        w.hass.services.async_call = cached
        w.control.async_start()
        await until(lambda: len(responses) == 2 and w.control._forecast_task is None)
        assert not w.control.forecast_available and w.control.outdoor == 60
        await w.look(ct.FORECAST_EVERY)
        assert [t for _, t in w.control._forecast] == [78, 80, 82]
        await w.look(ct.FORECAST_EVERY)
        assert not responses and not w.control.forecast_available and w.control.outdoor == 60
        w.control.async_stop()
        print("PASS Forecast refresh recovers after an error, and hours with a gap in them are not used")


if __name__ == "__main__":
    asyncio.run(main())
