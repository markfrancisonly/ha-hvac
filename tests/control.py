"""The supervisor on simulated thermostats: the house's mode, what persons ask, what goes wrong.

Runs with Home Assistant's own libraries, without starting Home Assistant:

    python3 tests/control.py /path/to/custom_components
"""

import asyncio
import datetime as dt
import sys
import types

sys.path.insert(0, sys.argv[1] if len(sys.argv) > 1 else "/config/custom_components")

from homeassistant.components.climate import ClimateEntityFeature, HVACMode  # noqa: E402
from homeassistant.core import Context, State  # noqa: E402
from homeassistant.exceptions import HomeAssistantError, ServiceValidationError  # noqa: E402

import hvac.climate as cm  # noqa: E402
import hvac.control as ct  # noqa: E402
from hvac.house import Zone  # noqa: E402

cm.CONFIRM_TIMEOUT = 0.2
cm.SEND_TIMEOUT = 0.5
ct.async_dispatcher_send = lambda *a: None
ct.async_call_later = lambda *a: (lambda: None)  # the tests look when they want to
failed = []
clock = types.SimpleNamespace(t=1_000_000.0, local=dt.datetime(2026, 12, 24, 23, 0))  # 23:00: people sleep upstairs
ct.time = types.SimpleNamespace(time=lambda: clock.t)
ct.dt_util = types.SimpleNamespace(now=lambda: clock.local, utcnow=lambda: clock.local)


def ok(condition, text):
    print(("PASS " if condition else "FAIL ") + text)
    if not condition:
        failed.append(text)


ATTRS = {"hvac_modes": ["heat", "cool", "heat_cool", "off"], "min_temp": 50, "max_temp": 90, "supported_features": 411}


class World:
    """Two real thermostats with their rooms, the weather, and the service that reaches them."""

    def __init__(self, up="heat", down="heat", up_set=67, down_set=70, up_room=68.0, down_room=70.0, outdoor=60.0, hour=23):
        clock.local = dt.datetime(2026, 12, 24, hour, 0)  # 23:00 unless told otherwise: people sleep upstairs
        self.weather = None  # the weather entity that is configured, if one is
        self.sent = []  # (zone, service, data) in the order they reached a thermostat
        self.ignores = set()  # (zone, mode) the thermostat accepts but never shows
        self.slow = {}  # (zone, mode) -> seconds the service takes
        self.late = {}  # (zone, mode) -> seconds after which the thermostat shows it, though the service answered at once
        self.fails = set()  # (zone, service) that the thermostat's service answers with an error
        self.callers = []  # (zone, who asked) in the order the commands reached a thermostat
        self.holds = set()  # (zone, mode) whose effect the thermostat shows only when the test lets it
        self.held = []  # those effects, waiting
        self.own = {"up": {"heat": up_set, "cool": 69}, "down": {"heat": down_set, "cool": 75}}  # its own temperature per mode
        self.states = {
            "climate.up": State("climate.up", up, {**ATTRS, "temperature": up_set, "hvac_action": "idle", "current_temperature": up_room}),
            "climate.down": State("climate.down", down, {**ATTRS, "temperature": down_set, "hvac_action": "idle", "current_temperature": down_room}),
            "sensor.up": State("sensor.up", str(up_room), {"unit_of_measurement": "°F"}),
            "sensor.down": State("sensor.down", str(down_room), {"unit_of_measurement": "°F"}),
            "sensor.outdoor": State("sensor.outdoor", str(outdoor), {"unit_of_measurement": "°F"}),
        }
        zones = {
            "up": Zone("up", "Upstairs", "id-up", 2, True, dt.time(22), dt.time(6), 70.0, 66.0, 67.0, 76.0),
            "down": Zone("down", "Downstairs", "id-down", 1, False, dt.time(22), dt.time(6), 70.0, 60.0, 66.0, 78.0),
        }
        self.house = types.SimpleNamespace(
            zones=zones, unit="°F", cooling_limit=55.0, rest=1800.0,
            points=(dt.time(9),), cool_from=(50.0,),  # the mode for the day is decided at 09:00
            entry=types.SimpleNamespace(entry_id="e"),
            _entities=lambda: {"up": ("climate.up", "sensor.up"), "down": ("climate.down", "sensor.down"), "": (self.weather, "sensor.outdoor")},
        )
        self.hass = types.SimpleNamespace(
            states=types.SimpleNamespace(get=lambda e: self.states.get(e)),
            services=types.SimpleNamespace(async_call=self.call),
            async_create_task=lambda coro, **kwargs: asyncio.get_running_loop().create_task(coro, **kwargs),
            data={},
        )
        self.control = ct.Control(self.hass, self.house)
        self.control._remember = self._nothing
        self.told = []  # the notifications Auto sent
        self.control._tell = self.told.append
        self.v = {}
        for zid in zones:
            v = cm.VirtualThermostat(zones[zid], "°F", self.control, "e")
            v.hass, v.entity_id = self.hass, f"climate.{zid}_thermostat"
            v.async_write_ha_state = lambda: None
            v._find = lambda zid=zid: f"climate.{zid}"
            v._bind = lambda: None
            v._real, v._state = f"climate.{zid}", self.states[f"climate.{zid}"]
            self.control.thermostats[zid] = v
            self.v[zid] = v

    async def _nothing(self, *a):
        return None

    async def stands(self, seconds=61.0):
        """What was just done at a thermostat is left to stand, and the house looks again."""
        await self.look()
        await self.look(seconds)

    def show(self, zid, mode=None, **attributes):
        """The real thermostat reports something (a person at the wall, or its own doing)."""
        old = self.states[f"climate.{zid}"]
        self.states[f"climate.{zid}"] = new = State(old.entity_id, mode or old.state, {**old.attributes, **attributes})
        self.v[zid]._real_changed(types.SimpleNamespace(data={"new_state": new}))

    def room(self, zid, value):
        self.states[f"sensor.{zid}"] = State(f"sensor.{zid}", str(value), {"unit_of_measurement": "°F"})
        old = self.states[f"climate.{zid}"]
        if "current_temperature" in old.attributes:  # the thermostat reads the same room, and says nothing new otherwise
            self.states[f"climate.{zid}"] = self.v[zid]._state = State(old.entity_id, old.state, {**old.attributes, "current_temperature": value})

    async def call(self, domain, service, data, blocking=True, context=None, return_response=False):
        zid = data["entity_id"].split(".")[1]
        data = {k: v for k, v in data.items() if k != "entity_id"}
        self.sent.append((zid, service, data))
        self.callers.append((zid, context))
        mode = "off" if service == "turn_off" else data.get("hvac_mode")
        if (zid, service) in self.fails:
            raise HomeAssistantError("the thermostat's service is down")
        await asyncio.sleep(self.slow.get((zid, mode), 0))
        if (zid, mode) in self.ignores:
            return
        changed = {k: data[k] for k in ("temperature",) if k in data}
        if mode in ("heat", "cool") and "temperature" not in data:
            changed["temperature"] = self.own[zid][mode]  # a thermostat shows its own temperature for the mode it enters
        if (zid, mode) in self.late:
            asyncio.get_running_loop().call_later(self.late[(zid, mode)], lambda: self.show(zid, mode, **changed))
            return
        if (zid, mode) in self.holds:
            self.held.append(lambda: self.show(zid, mode, **changed))
            return
        self.show(zid, mode, **changed)

    async def look_once(self):
        await self.control.async_evaluate()

    async def look(self, seconds=0.0):
        clock.t += seconds
        clock.local += dt.timedelta(seconds=seconds)
        await self.control.async_evaluate()
        await asyncio.sleep(0.01)
        await self.control.async_evaluate()

    def modes(self):
        return [(z, d.get("hvac_mode")) for z, s, d in self.sent if s == "set_hvac_mode"]

    def shows(self, zid, mode, *, held=None):
        """The card shows the real thermostat's mode, and says separately who chose it."""
        entity = self.v[zid]
        attrs = entity.extra_state_attributes
        return (
            entity.hvac_mode == mode == self.states[f"climate.{zid}"].state
            and self.control.held(zid) == attrs["held_mode"] == held
            and attrs["automatic"] is (held is None and mode != HVACMode.OFF)
        )

    async def decision(self, outlook=None):
        """09:00 comes. outlook: the forecast average for the day ahead; None: no weather source and no forecast."""
        day = clock.local + dt.timedelta(days=1) if clock.local.hour >= 9 else clock.local
        then = clock.local
        clock.local = day.replace(hour=9, minute=0, second=30, microsecond=0)
        clock.t += (clock.local - then).total_seconds()  # the hours until then pass: a rest after a run is long over
        self.weather = None if outlook is None else "weather.test"
        self.forecast(outlook)
        await self.look()

    def forecast(self, *hours):
        """The forecast from this hour on: one temperature for all of them, or one for each hour."""
        hours = [] if hours == (None,) else list(hours) * 30 if len(hours) == 1 else list(hours)
        into = (clock.local - clock.local.replace(minute=0, second=0, microsecond=0)).total_seconds()  # of the hour on the wall clock
        self.control._forecast = [(clock.t - into + n * 3600, value) for n, value in enumerate(hours) if value is not None]

    def temps(self, zid):
        return [d["temperature"] for z, s, d in self.sent if (z, s) == (zid, "set_temperature")]

    def set(self, zid):
        return self.states[f"climate.{zid}"].attributes["temperature"]

    def notes(self):
        return [n[2] for n in self.control.notes]

    def outdoors(self, value):
        self.states["sensor.outdoor"] = State("sensor.outdoor", str(value), {"unit_of_measurement": "°F"})


async def refused(asked):
    """The key of what a request was refused with, or None when it went through."""
    try:
        await asked
    except HomeAssistantError as error:
        return error.translation_key
    return None


async def main():
    from collections import deque

    r = World(hour=14, down_room=72.0)
    await r.look()
    unknown = (r.v["down"].extra_state_attributes["naturally"], r.v["down"].extra_state_attributes["rate_idle"])
    for minute in range(1, 46):  # nothing runs for three quarters of an hour; downstairs loses a little all the time
        r.room("down", 72.0 - minute * 0.01)
        await r.look(60)
    idle = {k: r.v["down"].extra_state_attributes[k] for k in ("naturally", "rate_idle", "rate_heating", "rate_cooling")}
    r.show("down", hvac_action="heating", temperature=74)
    for minute in range(1, 21):  # then its own system heats it for twenty minutes
        r.room("down", 71.55 + minute * 0.05)
        await r.look(60)
    heated = {k: r.v["down"].extra_state_attributes[k] for k in ("naturally", "rate_idle", "rate_heating")}
    ok(unknown == (None, None) and idle == {"naturally": "losing", "rate_idle": -0.6, "rate_heating": None, "rate_cooling": None}
       and heated == {"naturally": "losing", "rate_idle": -0.6, "rate_heating": 3.0} and r.v["up"].extra_state_attributes["rate_heating"] is None
       and r.sent == [],
       "2b each thermostat reports what its room does by itself and how fast it changes: 0.6 degrees an hour down while nothing runs, three up while its own system heats. Upstairs, which only sees downstairs heat, measures nothing meanwhile. Reading this sends nothing")

    # 1) nothing to do, and what the card shows
    w = World()
    await w.look()
    ok(w.control.mode == "heat" and w.sent == [], "1 both thermostats in heat, both rooms fine: the house is in heat and nothing is sent")
    ok(w.shows("up", HVACMode.HEAT) and HVACMode.AUTO in w.v["up"].hvac_modes and HVACMode.HEAT_COOL not in w.v["up"].hvac_modes
       and not w.v["up"].supported_features & ClimateEntityFeature.TARGET_TEMPERATURE_RANGE,
       "2 the card shows the mode the thermostat is really in, offers Auto as a command, none of the thermostat's own auto, and one temperature")
    night = [(v.extra_state_attributes["comfort_low"], v.extra_state_attributes["comfort_high"], v.extra_state_attributes["reason"]) for v in (w.v["up"], w.v["down"])]
    w2 = World(hour=14, down_room=77.6, outdoor=41.0)  # too warm downstairs, and too cold outside to cool
    await w2.look()
    by_day = (w2.v["up"].extra_state_attributes["comfort_low"], w2.v["up"].extra_state_attributes["comfort_high"])
    said = w2.v["down"].extra_state_attributes["reason"]
    ok(night == [(66.0, 70.0, None), (66.0, 78.0, None)] and by_day == (67.0, 76.0)
       and w2.control.zone_reasons["down"][0] == "waits_outdoor_limit" and isinstance(said, str) and "41" in said and "55" in said,
       "2a each thermostat reports its zone's comfort limits for the time of day (the sleeping ones at night). A room that is fine has no sentence; one with something to report has it")


    # 2) the mode for the day is decided at 09:00, from the forecast for the day ahead
    await w.decision(60.0)  # two degrees and more above 50: the house cools
    cooled = (w.control.mode, w.modes(), w.temps("up") + w.temps("down"), w.control.changed_for, (w.set("up"), w.set("down")))
    w.forecast(40.0)  # the forecast changes an hour later
    await w.look(3600)
    once = (w.control.mode, len(w.sent))
    await w.decision(51.0)  # the next morning: within two degrees of 50
    edge = (w.control.mode, len(w.sent))
    await w.decision(48.0)  # and the one after: two degrees under
    ok(cooled == ("cool", [("up", "cool"), ("down", "cool")], [], ("change_forecast", {"outlook": "60", "mode": "cool"}), (69, 75))
       and once == ("cool", 2) and edge == ("cool", 2) and w.control.mode == "heat" and w.modes()[2:] == [("up", "heat"), ("down", "heat")],
       "3 at 09:00 the forecast for the day ahead averages 60: the house goes to cooling, and each thermostat keeps its own temperature for it. A forecast that changes an hour later changes nothing: it is decided once a day. With 51 the next morning the forecast is within two degrees of the line, and the house stays as it is. With 48 it goes to heating")
    w = World()
    w.weather = "weather.test"
    w.forecast(70.0)
    await w.look()
    for _ in range(9):
        await w.look(3600)  # 23:00 to 08:00
    night = (w.control.mode, list(w.sent))
    await w.look(3660)
    ok(night == ("heat", []) and w.control.mode == "cool",
       "4 nothing is decided from a forecast at any other time: not when Home Assistant starts at 23:00, and not through the night. At 09:00 it is")
    w = World(hour=13)
    w.weather = "weather.test"
    w.forecast(70.0)
    await w.look()
    ok(w.control.mode == "heat" and w.sent == [], "4a Home Assistant starts at 13:00: the day's decision is long past, and none is made until tomorrow morning")
    w = World(hour=10)
    w.weather = "weather.test"
    w.forecast(70.0)
    await w.look()
    w2 = World(hour=9)
    clock.local = clock.local.replace(minute=20)
    w2.weather = "weather.test"
    w2.forecast(70.0)
    await w2.look()
    ok(w.control.mode == "heat" and w.sent == [] and w2.control.mode == "cool",
       "4a2 a restart at 10:00 doesn't make the 09:00 decision again; one at 09:20, within half an hour of its time, still makes it")
    w = World(outdoor=50.0)
    await w.look()
    await w.decision(60.0)
    cold = (w.control.mode, list(w.sent), w.control.reason[0])
    w.outdoors(56.0)
    await w.look(3600)
    near = w.control.mode
    w.outdoors(57.0)
    await w.look(3600)
    ok(cold == ("heat", [], "change_waits_weather") and near == "heat" and w.control.mode == "cool",
       "4b what is decided waits for the outdoor limit: with 60 ahead but 50 outside now, the house is not put in cooling. It goes there once it is two degrees above the limit, without a new decision")
    w = World(up="cool", down="cool", up_set=69, down_set=75, outdoor=54.0, hour=9)
    w.weather = "weather.test"
    w.forecast(66.8)
    await w.look()
    forced = (w.control.mode, w.control.changed_for[0], w.control.reason[0])
    w.outdoors(64.0)
    await w.look(3600)
    back = (w.control.mode, w.control.changed_for[0])
    w.outdoors(54.0)
    await w.look(3600)
    again = w.control.mode
    w.outdoors(64.0)
    await w.look(3600)
    ok(forced == ("heat", "change_outdoor_limit", "change_waits_weather") and back == ("cool", "change_forecast") and again == "heat" and w.control.mode == "heat",
       "4c the house is in cooling at 09:00 with 54 outside and a warm day ahead: the outdoor limit takes it to heating first, and the decision is then made for the house as it is: cooling, once the limit allows it. If the limit takes it away a second time that day, it stays: no going back and forth")
    w = World(up="cool", down="cool", up_set=69, down_set=75, hour=9)
    w.weather = "weather.test"
    w.forecast(56.0)  # clearly cooling, and the house is in cooling already
    await w.look()
    await w.look(13 * 3600)
    w.outdoors(54.0)  # 22:00: the outdoor limit takes the house to heating
    await w.look(60)
    forced = w.control.mode
    w.outdoors(57.0)  # 03:00: cooling would be allowed again
    await w.look(5 * 3600)
    ok(forced == "heat" and w.control.mode == "heat" and w.modes() == [("up", "heat"), ("down", "heat")],
       "4c2 the house was in cooling already when cooling was decided at 09:00, so nothing was left to do. When the outdoor limit takes it to heating at 22:00, it is not put back at 03:00 for the forecast: at night the house changes for a room, or not at all")
    w = World(outdoor=50.0)
    await w.look()
    await w.decision(60.0)  # cooling decided, and it waits for the outdoor limit all day
    await w.look(14 * 3600)
    w.outdoors(60.0)  # 23:00: now it would be allowed
    await w.look(60)
    ok(w.control.mode == "heat" and w.sent == [],
       "4c3 a decision that still waits when people go to sleep is given up: it is not carried out at night")
    w = World(up="cool", down="cool", up_set=69, down_set=75, outdoor=59.0, hour=9)
    w.weather = "weather.test"
    w.forecast(50.0)  # on the edge: the house stays as it is
    await w.look()
    for outside in (54.0, 58.0, 54.0, 58.0):
        w.outdoors(outside)
        await w.look(1800)
    ok(w.control.mode == "heat" and w.modes() == [("up", "heat"), ("down", "heat")],
       "4d with the forecast on the edge the decision is to stay as it is, and that asks for nothing later either: when the outdoor limit takes the house out of cooling, it is not put back as the outdoor temperature goes up and down around the limit")
    w = World()
    await w.look()
    clock.local = clock.local.replace(hour=9, minute=0, second=30, microsecond=250000) + dt.timedelta(days=1)
    w.weather = "weather.test"
    w.forecast(*[46.0] * 12, None, *[60.0] * 11, 99.0, 99.0)  # no temperature for one hour; beyond the day ahead it is 99
    await w.look()
    ok(round(w.control.outlook, 1) == 52.7 and w.control.mode == "cool",
       "4e the day ahead is averaged, and nothing beyond it. An hour with no temperature is left out, and the others count at their own times")
    w = World()
    await w.look()
    clock.local = clock.local.replace(hour=9, minute=0, second=30, microsecond=0) + dt.timedelta(days=1)
    w.weather = "weather.test"
    w.forecast(*[70.0] * 18, *[None] * 6, *[70.0] * 6)  # six of the day's 24 hours have no temperature
    await w.look()
    await w.look(1000)
    ok(w.control.outlook is None and w.control.mode == "heat" and w.sent == [],
       "4e2 with a quarter of the day's hours missing there is too little to go by: nothing is decided")
    w = World()
    w.show("down", hvac_action="heating")
    await w.look()
    await w.decision(60.0)
    waits = (list(w.sent), w.control.reason)
    w.show("down", hvac_action="idle")
    await w.look(600)
    ok(waits == ([], ("change_waits", {"mode": "cool", "zone": "down"})) and w.control.mode == "cool",
       "4f what is decided waits for a system that is running: downstairs finishes its heating first, and then the house changes")
    w = World()
    await w.look()
    await w.v["down"].async_set_hvac_mode(HVACMode.HEAT)
    await w.decision(60.0)
    ok(w.control.mode == "heat" and w.sent == [] and w.control.held("down") == "heat", "4g a mode a person holds stands through the day's decision")
    w = World(down_room=66.5, down_set=67)
    await w.look()
    await w.v["down"].async_set_temperature(temperature=68)
    await w.decision(60.0)
    short = (w.control.mode, w.modes())
    w.room("down", 68.0)
    await w.look(600)
    reached = w.control.mode
    await w.decision(60.0)
    ok(short == ("heat", []) and reached == "heat" and w.control.mode == "cool" and w.set("down") == 68,
       "4h the day's decision never takes the mode away from a room that is still short of a temperature a person asked for: at 66.5 with 68 asked, the house stays in heat through a warm forecast. It was decided once, so it stays there after the room has reached 68; the next morning's decision changes the house, and the 68 goes along")
    w = World()
    await w.look()
    clock.local = clock.local.replace(hour=9, minute=0, second=10) + dt.timedelta(days=1)
    w.weather = "weather.test"  # a weather source is configured, and its forecast hasn't come
    await w.look()
    await w.look(600)
    w.forecast(60.0)  # ... and here it comes, ten minutes late
    await w.look(60)
    late = (w.control.mode, w.control.changed_for[0])
    w = World()
    await w.look()
    clock.local = clock.local.replace(hour=9, minute=0, second=10) + dt.timedelta(days=1)
    w.weather = "weather.test"
    await w.look()
    await w.look(1000)
    w.forecast(60.0)  # this one comes after the quarter of an hour
    await w.look(60)
    ok(late == ("cool", "change_forecast") and w.control.mode == "heat" and w.sent == [],
       "4i the day's decision waits a quarter of an hour for a forecast that should come. If it comes, the decision is made on it; if not, nothing is decided that day")

    # 2a) where the house has learned what its rooms do by themselves, the day is decided from that
    def knows(world, per_degree=0.05, gain=0.9):
        """The records have taught the house: each room follows the weather by per_degree, and gains gain an hour besides."""
        learned = {}
        for zid in ("up", "down"):
            learned[zid] = ct.auto.Response()
            for difference in range(-40, 12, 1):
                for _ in range(5):
                    learned[zid].add(float(difference), per_degree * difference + gain)
        world.house.findings = {"response": learned}

    w = World(up_room=70.0, down_room=70.0, up_set=68, down_set=68)
    knows(w)
    await w.decision(40.0)  # a day of 40: left alone both rooms would fall below what their thermostats hold
    cold = (w.control.mode, list(w.sent), w.control.decided_from, {z: [round(v) for v in p] for z, p in w.control.predicted.items()})
    w = World(up_room=70.0, down_room=70.0, up_set=68, down_set=68)
    knows(w)
    await w.decision(64.0)  # a day of 64: with what the rooms gain by themselves, they would pass 76
    warm = (w.control.mode, w.modes(), w.control.decided_from, w.control.changed_for[0], w.control.changed_for[1].get("zone"))
    w = World(up_room=70.0, down_room=70.0, up_set=68, down_set=68)
    knows(w)
    await w.decision(50.0)  # a day on which they would settle at 68: above what the thermostats hold, below every limit
    between = (w.control.mode, list(w.sent), w.control.decided_from)
    w = World(up_room=70.0, down_room=70.0, up_set=68, down_set=68)
    await w.decision(64.0)  # nothing learned yet: the forecast average decides, against the line of 50
    unlearned = (w.control.mode, w.control.decided_from)
    ok(cold[:3] == ("heat", [], "rooms") and cold[3]["up"][0] < 68 and warm[:4] == ("cool", [("up", "cool"), ("down", "cool")], "rooms", "change_predicted")
       and between == ("heat", [], "rooms") and unlearned == ("cool", "forecast average"),
       "4j the day's mode from what the rooms would do by themselves: on a day of 40 they would fall below what their thermostats hold, and the house stays in heat; on a day of 64 they would climb past their limit, and it goes to cooling; on a day on which they would stay in between, nothing changes. A house that hasn't learned its rooms yet decides from the forecast average")

    # 2b) after that the mode changes only when a room crosses its threshold on the other side
    w = World(hour=14, up_room=75.6)
    await w.look()
    ok(w.control.mode == "cool" and w.modes() == [("up", "cool"), ("down", "cool")] and w.control.changed_for == ("change_needed", {"zone": "up", "mode": "cool"}),
       "5 upstairs is in heat and reaches 76 by day, its threshold: the house changes to cooling")
    w = World(hour=14, up_room=75.6, down_room=66.0, down_set=66)
    await w.look()
    idle = (w.control.mode, w.modes())
    w = World(hour=14, up_room=75.6, down_room=65.4, down_set=66)
    await w.look()
    ok(idle == ("cool", [("up", "cool"), ("down", "cool")]) and w.control.mode == "heat" and w.sent == [],
       "5a1 downstairs sits at 66 with its thermostat heating to 66: heating does nothing for it, so it doesn't keep the house from cooling upstairs at 76. Below what its thermostat heats to, it does")
    w = World()
    await w.look()
    w.room("up", 69.6)
    await w.look()
    turned = (w.control.mode, w.temps("up") + w.temps("down"))
    w.room("up", 68.0)
    w.room("down", 66.4)
    await w.look(600)
    rests = (w.control.mode, w.control.zone_reasons["down"])
    await w.look(1300)
    ok(turned == ("cool", []) and rests == ("cool", ("waits_turn", {"mode": "heat", "minutes": "20"})) and w.control.mode == "heat",
       "5a the bedroom reaches its sleeping threshold at night: the house changes to cooling, at any time of day. A room that then needs heating waits out the rest period after that change, half an hour, before the house changes again")
    w = World(up_room=69.6)
    w.show("down", hvac_action="heating")
    await w.look()
    ok(w.sent == [] and w.control.zone_reasons["up"] == ("waits_running", {"mode": "cool", "zone": "down"}) and w.control.reason == ("change_waits", {"mode": "cool", "zone": "down"}),
       "5b ... and not while downstairs is heating: a running system is never cut off for another room")
    w = World(up_room=69.6, down_room=66.4)
    await w.look()
    ok(w.control.mode == "heat" and w.sent == [] and w.control.zone_reasons["up"] == ("waits_other_past_limit", {"mode": "cool", "zone": "down"}),
       "5c one room too warm and one too cold: the house stays as it is")
    w = World(up_room=69.6)
    await w.look()
    await w.decision(40.0)  # the bedroom is still at its threshold; by day its threshold is 76, and it isn't near that
    by_day = w.control.mode
    w = World(hour=14, up_room=75.6)
    await w.look()
    clock.local = clock.local.replace(hour=9, minute=0, second=30) + dt.timedelta(days=1)
    w.weather = "weather.test"
    w.forecast(40.0)
    await w.look()
    ok(by_day == "heat" and w.control.mode == "cool" and w.modes() == [("up", "cool"), ("down", "cool")],
       "5d the day's decision doesn't take the mode away from a room that needs it: with upstairs at its threshold and cooling, a cold forecast doesn't put the house in heat")
    w = World(up_room=69.6)
    w.ignores.add(("down", "cool"))
    await w.look()
    stopped = (w.control.mode, w.modes(), w.notes(), w.states["climate.up"].state)
    await w.look(60)
    waited = len(w.sent)
    w.ignores.clear()
    await w.look(300)
    ok(stopped == ("heat", [("up", "cool"), ("down", "cool"), ("up", "heat"), ("down", "heat")], ["did_not_follow"], "heat") and waited == 4 and w.control.mode == "cool",
       "6 downstairs doesn't show cool in time: the change stops there, upstairs, which had changed, goes back, and downstairs is sent heat again in case it took the cool after all. It is not tried again a minute later, but after five it is, and then it works")
    w = World(up_room=69.6)
    w.ignores.add(("down", "cool"))
    for _ in range(26):
        await w.look(300)  # over two hours of a thermostat that never follows
    asked = [(z, m) for z, m in w.modes()]
    ok(asked[:4] == [("up", "cool"), ("down", "cool"), ("up", "heat"), ("down", "heat")] and asked[4:] == [("down", "cool"), ("down", "heat")] * 4 and w.control.mode == "heat",
       "6a a thermostat that never follows is asked again after five minutes, then ten, twenty and forty more, and an hour from there on: five times in over two hours. It is asked first from then on, so the one that does follow is switched there and back only once")
    w = World(up_room=69.6)
    w.late[("down", "cool")] = 0.5  # downstairs shows Cool only after Auto has given up waiting for it
    await w.look()
    gave_up = (w.control.mode, w.modes())
    await asyncio.sleep(0.6)
    await w.look()
    await w.look(31)
    unheld = (w.control.mode, w.control.held("down"), "chosen_at_thermostat" in w.notes(), len(w.sent), w.control.reason)
    w.late.clear()
    await w.look(300)
    ok(gave_up == ("heat", [("up", "cool"), ("down", "cool"), ("up", "heat"), ("down", "heat")])
       and unheld == ("heat", None, False, 5, ("change_failed", {"zone": "down", "mode": "cool"})) and w.modes()[4] == ("down", "heat")
       and w.control.mode == "cool" and {w.states[f"climate.{z}"].state for z in ("up", "down")} == {"cool"},
       "6b a Cool that Auto asked for and gave up on shows on the thermostat after all: that is not somebody choosing Cool at the wall. The house says what went wrong, and the change is made five minutes later")
    w = World(up="cool", down="cool", up_set=69, down_set=75, up_room=72.0)
    w.show("up", hvac_action="cooling")
    await w.look()
    w.outdoors(54.0)
    await w.look()
    ok(w.control.mode == "heat" and w.modes() == [("up", "heat"), ("down", "heat")] and w.control.changed_for[0] == "change_outdoor_limit",
       "7 it drops to 54 outside while the bedroom cools: the outdoor limit waits for nothing. The house leaves cooling at once, the thermostat that is running first")

    # 3) at the thermostat itself
    w = World()
    await w.look()
    w.show("up", "heat_cool", temperature=None, target_temp_low=66, target_temp_high=72)
    await w.look(10)
    waiting = (list(w.sent), w.control.zone_reasons["up"])
    await w.look(30)
    ok(waiting == ([], ("waits_settling", {})) and w.sent == [("up", "set_hvac_mode", {"hvac_mode": "heat"}), ("up", "set_temperature", {"temperature": 66})]
       and w.notes() == ["put_back"],
       "10 its own auto chosen at the wall with 66 to 72: not at once, but once it has stood half a minute the thermostat is put in the house's mode, and then given the heating end of its range")
    w.show("down", "off")
    await w.look()
    off = (w.sent[2:], w.notes()[-1], w.shows("down", HVACMode.OFF))
    await w.v["down"].async_set_hvac_mode(HVACMode.AUTO)
    ok(off == ([], "turned_off", True) and w.sent[2:] == [("down", "set_hvac_mode", {"hvac_mode": "heat"})] and w.shows("down", HVACMode.HEAT),
       "11 a thermostat switched off at the wall is left off. Auto chosen on its card is a command: it comes on in the house's mode, and the card shows Heat")
    w = World()
    await w.look()
    w.show("up", "cool", temperature=69)
    await w.stands()
    followed = (w.control.mode, w.modes(), w.shows("up", HVACMode.COOL), "chosen_at_thermostat" in w.notes())
    w.room("down", 66.4)
    await w.look(600)
    rests = (w.control.mode, w.control.zone_reasons["down"][0])
    await w.look(1300)
    ok(followed == ("cool", [("down", "cool")], True, True) and rests == ("cool", "waits_turn") and w.control.mode == "heat",
       "12 Cool chosen at the wall: once it has stood the house follows. Nothing is held by it: holds are only made on the virtual thermostat. Downstairs, too cold later, turns the house back once the rest period has passed")
    w = World()
    await w.look()
    w.show("up", "off")
    await w.look()
    w.show("up", "cool", temperature=72)  # switched off at the wall, and later to Cool there
    await w.stands()
    ok(w.control.mode == "cool" and w.shows("up", HVACMode.COOL) and w.set("up") == 72 and ("up", "heat") not in w.modes(),
       "12b a thermostat switched off at the wall and then to Cool there: that is a person's choice like any other, and the house follows. It is not put into heat")
    w = World(outdoor=54.0)
    await w.look()
    w.show("up", "cool", temperature=69)
    await w.stands()
    ok(w.control.mode == "heat" and w.sent == [("up", "set_hvac_mode", {"hvac_mode": "heat"})] and w.notes() == ["put_back"] and w.control.held("up") is None,
       "13 Cool chosen at the wall at 54 outside: the house can't follow, so that thermostat is put back in heat, and that is noted")
    w = World(down_room=71.0, down_set=71, outdoor=76.0)
    await w.look()
    w.show("down", temperature=69)
    await w.stands()
    left = (list(w.sent), w.control.mode, w.control.asked("down"), w.set("down"))
    await w.decision(80.0)
    ok(left == ([], "heat", None, 69) and w.shows("down", HVACMode.COOL) and w.set("down") == 75 and w.temps("down") == [],
       "14 in Heat at 71, turning the thermostat itself down to 69 changes its heating temperature and nothing else: no mode is decided. When the house later goes to Cool, downstairs loads its own 75")

    # 4) a temperature asked on the virtual thermostat: the room is wanted there, and the mode is decided now
    w = World(down_room=71.0, down_set=71, outdoor=76.0)
    await w.look()
    await w.v["down"].async_set_temperature(temperature=69)
    await w.look()
    ok(w.shows("down", HVACMode.COOL) and w.control.asked("down") == (69, 69) and w.set("down") == 69
       and [(s, d) for z, s, d in w.sent if z == "down"] == [("set_hvac_mode", {"hvac_mode": "cool"}), ("set_temperature", {"temperature": 69})],
       "15 the same 69 asked on the virtual thermostat selects Cool: first the mode, and once the thermostat shows it (and has loaded its own 75), the 69")
    w = World(down_room=72.0, outdoor=40.0)
    await w.look()
    await w.v["down"].async_set_temperature(temperature=71)
    await w.look(60)
    ok(w.control.mode == "heat" and w.sent == [("down", "set_temperature", {"temperature": 71})]
       and w.control.zone_reasons["down"] == ("set_instead", {"mode": "cool", "set": "71", "outdoor": "40", "limit": "55"}),
       "16 71 for a room at 72 while it is 40 outside: the house stays in heat and the thermostat heats to 71, and the zone says so: too cold outside for cooling, heat is set to 71 instead")
    w = World(hour=14, down_room=72.0, outdoor=41.0)
    await w.look()
    await w.v["down"].async_set_temperature(temperature=70)
    await w.look(60)
    asked = (w.control.mode, list(w.sent), w.control.zone_reasons["down"], w.v["down"].extra_state_attributes["reason"],
             (w.v["down"].extra_state_attributes["comfort_low"], w.v["down"].extra_state_attributes["comfort_high"]))
    w.room("down", 74.0)  # the sun warms the room further: still nothing of cooling, it is 41 outside
    for _ in range(30):
        await w.look(60)
    cold_day = (w.control.mode, len(w.sent), w.control.zone_reasons["down"])
    w.outdoors(60.0)  # the afternoon turns mild: cooling would be possible now
    for _ in range(30):
        await w.look(60)
    mild = (w.control.mode, len(w.sent))
    w.room("down", 77.6)  # only its comfort limit changes the house
    await w.look(60)
    ok(asked[:2] == ("heat", [("down", "set_temperature", {"temperature": 70})]) and asked[2][0] == "set_instead" and asked[3].startswith("It's too cold outside for cooling")
       and asked[4] == (66.0, 78.0) and cold_day == ("heat", 1, ("set_instead", {"mode": "cool", "set": "70", "outdoor": "41", "limit": "55"}))
       and mild == ("heat", 1) and w.control.mode == "cool" and w.temps("down")[-1] == 70,
       "16b 70 for a room at 72 while it is 41 outside, below the 55 limit for cooling: it is a temperature for heating and nothing more. It makes no limits of its own: nothing happens at 74, and nothing when the day turns mild. Only the room's comfort limit of 78 changes the house, which then cools to the 70")
    w = World(hour=14, down_room=72.0, outdoor=60.0)
    await w.look()
    await w.v["down"].async_set_temperature(temperature=71)
    at_once = (w.control.mode, w.modes(), w.set("down"))
    for _ in range(20):
        await w.look(60)
    ok(at_once == ("cool", [("up", "cool"), ("down", "cool")], 71) and w.control.mode == "cool" and len(w.modes()) == 2,
       "16a 71 for a room at 72 while it is 60 outside: a setting doesn't wait. The house goes to cooling at once, the asker's thermostat last, and cools to 71")
    w = World(down_room=72.0, outdoor=75.0)
    await w.look()
    await w.v["down"].async_set_temperature(temperature=71)
    ok(w.control.mode == "cool" and w.sent[-1] == ("down", "set_temperature", {"temperature": 71}) and w.modes() == [("up", "cool"), ("down", "cool")],
       "17 the same while it is 75 outside: the room can only get there by cooling, so the house changes at once, the asker's thermostat last")
    w = World(up_room=68.0, down_room=72.0)
    await w.look()
    await w.v["up"].async_set_temperature(temperature=68)
    await w.v["down"].async_set_temperature(temperature=72)
    in_heat = (w.control.mode, w.set("up"), w.set("down"))
    await w.decision(70.0)
    ok(in_heat == ("heat", 68, 72) and w.control.mode == "cool" and (w.set("up"), w.set("down")) == (68, 72)
       and w.control.asked("up") == (68, 68) and w.control.asked("down") == (72, 72),
       "18 68 upstairs and 72 downstairs at the same time. When the house goes to cooling at the next decision, each floor keeps its own temperature in the new mode")
    w = World(up="cool", down="cool", up_set=69, down_set=75, up_room=69.6, down_room=66.5)
    await w.look()
    await w.v["down"].async_set_temperature(temperature=68)
    asked = (w.control.mode, w.set("down"), w.modes())
    for _ in range(6):
        await w.look(600)
    ok(asked == ("heat", 68, [("up", "heat"), ("down", "heat")]) and w.control.mode == "heat"
       and w.control.zone_reasons["up"] == ("waits_other_past_limit", {"mode": "cool", "zone": "down"}),
       "19 the house is in cooling; 68 is asked downstairs for a room at 66.5, which needs heating: the house changes at once. The bedroom, at its threshold, doesn't turn it back an hour later: downstairs is still short of what was asked there")
    w = World(up_room=69.0, up_set=69)
    await w.look()
    await w.v["up"].async_set_temperature(temperature=68)  # a degree under the room: the house cools at once
    first = (w.control.mode, w.modes())
    await w.v["down"].async_set_temperature(temperature=72)  # the newer request, and it needs heating: at once as well
    w.show("down", hvac_action="heating")
    second = (w.control.mode, w.modes()[2:])
    w.room("up", 70.0)  # heat from downstairs: upstairs is two degrees over its 68 now
    for _ in range(3):
        await w.look(600)
    ok(first == ("cool", [("down", "cool"), ("up", "cool")]) and second == ("heat", [("up", "heat"), ("down", "heat")])
       and w.control.mode == "heat" and len(w.modes()) == 4 and w.set("down") == 72,
       "19b 68 asked upstairs for a room at 69: the house cools at once. Then 72 asked downstairs, which needs heating: the house heats at once. When upstairs warms to 70 after that, the older 68 doesn't turn the house back to cooling: it gives way to the room that is still short of what was asked there")
    w = World(up_room=69.0, up_set=69, down_room=68.0)
    w.show("down", hvac_action="heating")
    await w.look()
    await w.v["up"].async_set_temperature(temperature=68)  # a degree under the room, while downstairs is heating
    ok(w.control.mode == "cool" and w.modes() == [("down", "cool"), ("up", "cool")] and w.set("up") == 68,
       "19b2 ... and a setting doesn't wait for a system that is running either: downstairs, which was heating, is taken to cooling first, and upstairs last")
    w = World(up_room=68.0)
    await w.look()
    await w.v["up"].async_set_temperature(hvac_mode=HVACMode.HEAT, temperature=68)  # Heat is held from upstairs
    w.show("down", "cool", temperature=75)  # and then Cool is chosen at the downstairs thermostat
    await w.stands()
    followed = (w.control.mode, w.control.held("up"), w.v["up"].extra_state_attributes["held_mode"])
    w.room("up", 65.0)
    await w.look(2100)
    ok(followed == ("cool", None, None) and w.control.mode == "heat" and w.control.changed_for == ("change_needed", {"zone": "up", "mode": "heat"}),
       "19d Heat is held from the upstairs card; then Cool is chosen at the downstairs thermostat and the house follows. The hold on Heat is over with that: when upstairs is at 65 later, it gets its heat and doesn't wait for a hold of its own")
    w = World(down_room=72.0, outdoor=54.0)
    await w.look()
    await w.v["down"].async_set_hvac_mode(HVACMode.HEAT)
    await w.v["down"].async_set_temperature(temperature=68)  # cooler by four degrees, and no cooling at 54 outside
    await w.look()
    waits = (w.control.mode, w.control.held("down"), w.control.zone_reasons["down"][0])
    w.outdoors(60.0)
    await w.look(600)
    ok(waits == ("heat", "heat", "set_instead") and w.control.mode == "heat" and w.set("down") == 68 and w.modes() == [],
       "19c Heat is held downstairs; then 68 is asked there for a room at 72, at 54 outside. At 54 outside it is a temperature for heating and changes nothing else: the hold stands, nothing is said of cooling, and it is not taken up again when it is 60 outside later")
    w = World(up="off", down="off", up_room=72.0, outdoor=80.0, hour=14)
    await w.look()
    before = (w.control.mode, list(w.sent))
    await w.v["up"].async_set_temperature(temperature=71)  # as a voice assistant sends it: a temperature and nothing else
    ok(before == ("cool", []) and w.shows("up", HVACMode.COOL) and w.set("up") == 71 and w.states["climate.down"].state == "off"
       and w.sent == [("up", "set_hvac_mode", {"hvac_mode": "cool"}), ("up", "set_temperature", {"temperature": 71})],
       "20 both thermostats off, 80 outside, rooms within their limits: the house has a mode all the same, and nothing is sent. A temperature and nothing else asked upstairs: that zone comes on in cooling and cools to 71. The other one stays off")
    for label, ask in (("On", lambda: w.v["up"].async_turn_on()), ("Auto", lambda: w.v["up"].async_set_hvac_mode(HVACMode.AUTO)),
                       ("73", lambda: w.v["up"].async_set_temperature(temperature=73))):
        w = World(up="off", down="off", up_room=68.0, outdoor=50.0, hour=14)
        await w.look()
        w.ignores.add(("up", "heat"))
        told = await refused(ask())
        w.ignores.clear()
        for _ in range(12):
            await w.look(60)
        ok(told == "house_did_not_follow" and w.states["climate.up"].state == "off" and w.modes() == [("up", "heat")] and w.control.mode == "heat"
           and w.control.asked("up") is None,
           f"21 {label} asked for a thermostat that is off and doesn't come on: it fails and says so. Nothing of it is kept, and the thermostat is not switched on later")
    w = World(up_room=68.0)
    await w.look()
    await w.v["up"].async_set_temperature(temperature=69)
    await w.look()
    w.ignores.add(("up", "cool"))
    told = await refused(w.v["up"].async_set_temperature(temperature=64))
    ok(told == "house_did_not_follow" and w.control.mode == "heat" and w.states["climate.down"].state == "heat" and w.control.asked("up") == (69, 69)
       and w.temps("up") == [69] and w.modes() == [("down", "cool"), ("up", "cool"), ("down", "heat"), ("up", "heat")],
       "22 64 asked, which needs cooling, and the asker's own thermostat doesn't show cool: refused, downstairs goes back to heat, the asker's is sent heat again, the 69 asked before stands again, and the 64 is never sent into heat")
    told = await refused(w.v["up"].async_set_temperature(temperature=40))
    ok(told == "too_low" and w.control.asked("up") == (69, 69), "23 40 is refused as too low before anything is changed for it")

    # 5) late and out-of-order reports
    w = World()
    await w.look()
    w.holds.add(("up", None))  # the thermostat shows a temperature it was sent only when the test lets it
    await w.v["up"].async_set_temperature(temperature=69)
    await w.look(2)
    once = w.temps("up")
    w.holds.clear()
    await w.v["up"].async_set_temperature(temperature=72)
    await w.look(2)
    w.held.pop()()  # ... and now the 69 from before shows, after the 72
    await w.stands()
    ok(once == [69] and not w.held and w.control.asked("up") == (72, 72) and w.set("up") == 72,
       "24 69 asked, sent once, and then 72; the thermostat shows the 72 and afterwards the 69 it was sent before. That is not somebody at the wall: the 72 stands and is set again")
    for label, between in (("two minutes apart", 120), ("one right behind the other", 0)):
        w = World()
        await w.look()
        await w.v["up"].async_set_temperature(temperature=69)
        if between:
            await w.look(between)
        await w.v["up"].async_set_temperature(temperature=72)
        await w.look(120)
        before = len(w.sent)
        w.show("up", temperature=69)  # somebody turns the thermostat itself back to 69, or its schedule does
        await w.stands()
        for _ in range(11):
            await w.look(60)
        ok(w.set("up") == 69 and w.sent[before:] == [] and w.control.asked("up") is None,
           f"25 69 asked and then 72, {label}, and both shown; then the thermostat is set back to 69 by another hand. That is left alone: what was asked ends there, and the 72 is not written over it")
    w = World(up_room=68.0, up_set=67, outdoor=70.0)
    w.own["up"]["cool"] = None  # the thermostat reports its new mode before its temperature for it
    await w.look()
    w.room("up", 72.0)
    await w.v["up"].async_set_temperature(temperature=68)
    await w.look(2)
    w.show("up", temperature=75)
    await w.stands()
    ok(w.states["climate.up"].state == "cool" and w.set("up") == 68 and w.control.asked("up") == (68, 68),
       "26 Cool first shows no temperature, then the thermostat's remembered 75, after the 68 that was asked: the 68 still stands and is sent again")
    w = World(up_room=68.0, up_set=68, outdoor=75.0)
    w.own["up"]["cool"] = 68
    await w.look()
    w.room("up", 72.0)
    await w.v["up"].async_set_temperature(temperature=69)
    await w.look(120)
    before = len(w.sent)
    w.show("up", temperature=67)  # somebody at the wall, a few minutes after the mode changed
    await w.stands()
    ok(w.set("up") == 67 and w.sent[before:] == [] and w.control.asked("up") is None,
       "27 ... but where Cool came with a temperature and the 69 that was asked has shown, a 67 set at the wall minutes later is that person's and is left alone")
    w = World(up_room=68.0, up_set=67, outdoor=70.0)
    w.own["up"]["cool"] = None
    await w.look()
    w.room("up", 72.0)
    await w.v["up"].async_set_temperature(temperature=69)
    await w.look(2)
    await w.look(300)
    before = len(w.sent)
    w.show("up", temperature=67)  # the dial, five minutes after the 69 had shown
    await w.stands()
    ok(w.set("up") == 67 and w.sent[before:] == [] and w.control.asked("up") is None,
       "27b ... also where Cool came with no temperature: once what was asked has shown, the thermostat's own can only follow right behind it. A 67 five minutes later is somebody's")
    w = World()
    w.fails.add(("up", "set_temperature"))
    await w.look()
    w.room("up", 72.0)
    try:
        await w.v["up"].async_set_temperature(temperature=65)
        told = False
    except HomeAssistantError:
        told = True
    kept = (told, w.control.mode, w.control.asked("up"), w.set("up"), w.notes())
    w.fails.clear()
    await w.look(400)
    ok(kept == (True, "cool", (65, 65), 69, ["temperature_not_taken"]) and w.set("up") == 65,
       "27c the mode changes for a 65 that was asked, but the thermostat doesn't take the temperature behind it: whoever asked is told, it is noted, the 65 is kept, and it is sent again once the thermostat answers")
    w = World(up="cool", down="cool", up_set=69, down_set=75, up_room=72.0, outdoor=80.0)
    await w.look()
    w.show("up", temperature=70)
    await w.look(10)
    await w.v["up"].async_set_temperature(temperature=68)
    for _ in range(3):
        await w.look(60)
    ok(w.set("up") == 68 and w.control.asked("up") == (68, 68) and w.temps("up") == [68],
       "28 70 set at the wall and ten seconds later 68 asked by voice: the 68 is the newer one and stands")
    w = World(down_room=72.0)
    w.own["down"]["heat"] = 67
    await w.look()
    await w.v["down"].async_set_temperature(temperature=69)
    cooled = w.control.mode
    w.outdoors(54.0)
    await w.look(60)
    await w.look(1860)
    turned = (w.control.mode, w.set("down"), w.temps("down"), w.control.asked("down"))
    w.show("down", temperature=67)  # its own evening step
    await w.stands()
    ok(cooled == "cool" and turned == ("heat", 69, [69, 69], (69, 69)) and w.control.asked("down") is None and w.set("down") == 67 and w.temps("down") == [69, 69],
       "29 69 asked and cooled to; then the weather turns the house to heating. The room is still wanted at 69, so the thermostat is set to 69 in heat as well. Its schedule's next step ends that, and the 67 it set is left alone")

    # 6) Heat or Cool chosen by a person is a hold
    w = World()
    w.own["up"]["cool"] = 72
    await w.look()
    one = Context()
    w.v["up"].async_set_context(one)
    await w.v["up"].async_set_hvac_mode(HVACMode.COOL)
    await w.look()
    w.room("down", 66.4)
    await w.look(1900)
    held = (w.control.mode, w.shows("up", HVACMode.COOL, held="cool"), w.control.zone_reasons["down"][0], w.modes(), [c for z, c in w.callers if z == "up"] == [one])
    w.show("up", temperature=69)  # the thermostat's own next step
    await w.stands()
    ok(held == ("cool", True, "waits_hold", [("down", "cool"), ("up", "cool")], True) and w.control.held("up") is None and "hold_ended" in w.notes()
       and w.control.mode == "heat" and w.shows("up", HVACMode.HEAT),
       "30 Cool chosen on the card: the house changes, the asker's thermostat last and in their name, and is held in it. The thermostat's next temperature from another hand ends the hold, and the room that was waiting for heat gets it")
    w = World(up="cool", down="cool", up_set=69, down_set=75, down_room=70.0, outdoor=80.0)
    w.control.restore("down", None, "cool", clock.t - 600)
    await w.look()
    await w.v["down"].async_set_temperature(hvac_mode=HVACMode.AUTO, temperature=67)
    ok(w.control.held("down") is None and w.set("down") == 67 and w.control.mode == "cool",
       "30b Auto with 67: the hold is given up, and the 67 is a room temperature for the house to decide on")
    w = World(down_room=72.0)
    await w.look()
    await w.v["down"].async_set_temperature(hvac_mode=HVACMode.HEAT, temperature=68)
    ok(w.control.mode == "heat" and w.shows("down", HVACMode.HEAT, held="heat") and w.sent == [("down", "set_temperature", {"temperature": 68})],
       "31 Heat with 68 for a room at 72: under a mode a person chose the temperature is for that mode, and the house is not turned to cooling for it")
    await w.v["up"].async_set_hvac_mode(HVACMode.AUTO)
    other = w.control.held("down")
    await w.v["down"].async_set_hvac_mode(HVACMode.AUTO)
    ok(other == "heat" and w.shows("down", HVACMode.HEAT) and w.control.held("down") is None and w.set("down") == 68 and w.control.mode == "heat" and w.modes() == [],
       "32 Auto chosen on the other card leaves the hold alone. Chosen there it gives the hold up, and that is all: the 68 was a temperature for heating when it was set, and the house stays in heat")
    w = World(down_room=72.0, outdoor=65.0)
    await w.look()
    await w.v["down"].async_set_hvac_mode(HVACMode.HEAT)
    await w.look(3600)
    await w.v["down"].async_set_temperature(temperature=68)  # an hour later, a temperature and nothing else
    ok(w.control.mode == "cool" and w.control.held("down") is None and w.set("down") == 68,
       "32b Heat chosen, and an hour later 68 asked by itself for a room at 72: that is a room temperature like any other. It needs cooling, and as the newer request it ends the hold")
    w = World(up="cool", down="cool", up_set=69, down_set=75, down_room=66.4)
    w.control.restore("up", None, "cool", clock.t - 86000)
    await w.look()
    kept = (w.control.mode, w.control.held("up"))
    await w.look(500)
    ok(kept == ("cool", "cool") and w.control.held("up") is None and "hold_over" in w.notes(),
       "33 a hold kept over a restart still stands, and ends after a day at the latest")
    w = World(up_room=69.0, down_room=69.0)
    await w.look()
    w.slow[("up", "cool")] = 0.05
    up_cool = asyncio.create_task(w.v["up"].async_set_hvac_mode(HVACMode.COOL))
    await asyncio.sleep(0.01)
    down_heat = asyncio.create_task(w.v["down"].async_set_hvac_mode(HVACMode.HEAT))
    results = await asyncio.gather(up_cool, down_heat, return_exceptions=True)
    await w.look()
    ok(results == [None, None] and w.control.mode == "heat" and w.shows("down", HVACMode.HEAT, held="heat") and w.shows("up", HVACMode.HEAT),
       "34 Cool asked upstairs and, before its thermostat has answered, Heat asked downstairs: one after the other for the whole house. They don't end up set against each other; the last choice counts")
    w = World(up_room=69.6)
    w.show("down", hvac_action="heating")
    await w.look()
    await w.v["up"].async_set_hvac_mode(HVACMode.COOL)
    ok(w.modes() == [("down", "cool"), ("up", "cool")] and w.control.mode == "cool",
       "35 what Auto waits for, a person doesn't: Cool chosen while downstairs heats switches the running thermostat first, then the asker's")
    told = await refused(World(outdoor=54.0).v["up"].async_set_hvac_mode(HVACMode.COOL))
    ok(told == "outdoor_limit", "36 Cool chosen at 54 outside is refused for the weather")
    for mode in (HVACMode.HEAT, HVACMode.COOL):
        w = World(up=mode, down=mode, up_set=68, down_set=72)
        await w.look()
        card = w.v["up"]
        before = card.extra_state_attributes
        await card.async_set_hvac_mode(HVACMode.AUTO)
        first = card.extra_state_attributes
        clock.local += dt.timedelta(seconds=1)
        await card.async_set_hvac_mode(HVACMode.AUTO)
        second = card.extra_state_attributes
        await w.look(60)
        ok(before["last_auto_request"] is None and first["last_auto_request"] and first != second and card.extra_state_attributes == second
           and w.v["down"].extra_state_attributes["last_auto_request"] is None and w.shows("up", mode) and not w.sent,
           f"37 Auto twice while already in {mode} refreshes just that card each time and sends no thermostat command")

    # 7) what stands above everything, and what goes wrong
    w = World()
    await w.look()
    w.control._sent["up"] = deque([clock.t] * 12)  # its twelve commands of the hour are used
    told = await refused(w.v["up"].async_set_temperature(temperature=69))
    kept = (told, list(w.sent), w.control.asked("up"))
    await w.look(3700)
    ok(kept == ("too_many_commands", [], (69, 69)) and w.temps("up") == [69],
       "38 a thermostat that has had its twelve commands in the hour gets no more: whoever asked is told, the 69 is kept, and it is sent when the hour allows")
    w = World(up_room=68.0)
    await w.look()
    w.control._sent["up"] = deque([clock.t] * 12)
    told = await refused(w.v["up"].async_set_hvac_mode(HVACMode.COOL))
    ok(told == "command_limit_reached" and w.control.mode == "heat" and w.states["climate.down"].state == "heat",
       "39 ... and a Cool that can't be finished for that reason is refused, with the other thermostat back in heat")
    w = World()
    await w.v["down"].async_will_remove_from_hass()  # its HVAC thermostat is disabled: Auto doesn't write it
    w.show("down", hvac_action="heating")
    await w.look()
    await w.decision(70.0)
    told = await refused(w.v["up"].async_set_hvac_mode(HVACMode.COOL))
    ok(w.sent == [] and w.control.mode == "heat" and w.control.reason == ("change_waits", {"mode": "cool", "zone": "down"}) and told == "other_zone_working",
       "40 a zone whose HVAC thermostat is disabled is heating: the house doesn't change to cooling against it, for a decision or for a person")
    w = World()
    w.show("down", hvac_action="heating")
    await w.look()
    await w.decision(70.0)  # cooling is decided, and waits for downstairs, which is heating
    gone = State("climate.down", "unavailable", {})
    w.states["climate.down"] = w.v["down"]._state = gone
    await w.look(60)
    blocked = (list(w.sent), w.control.zone_reasons["down"], w.control.reason[0])
    await w.look(3600)
    ok(blocked == ([], ("unavailable", {}), "change_waits") and w.control.mode == "cool" and w.modes() == [("up", "cool")],
       "41 a thermostat that was heating drops out of reach: for an hour it counts as still heating, and then it no longer holds the other floor back")
    w = World(up="cool", up_set=75)
    w.show("up", preset_mode="eco")
    await w.look()
    ok(w.sent == [] and w.control.zone_reasons["up"] == ("on_its_own", {}), "42 a thermostat in its own eco state is left alone, and says so")
    w = World(up="heat", down="cool", up_set=67, down_set=75, outdoor=50.0)
    await w.look()
    ok(w.control.mode == "heat" and w.sent == [("down", "set_hvac_mode", {"hvac_mode": "heat"})],
       "43 found with one thermostat in heat and one in cool: the house starts in what the weather calls for, and the other one is brought into it")
    w = World(up_set=72)
    w.control.restore("up", 72.0)
    await w.look()
    stood = w.control.asked("up")
    w = World()
    w.control.restore("up", 72.0)  # asked before a restart; meanwhile its schedule has set 67
    await w.look()
    ok(stood == (72, 72) and w.control.asked("up") is None and w.sent == [],
       "44 after a restart what a person had asked for stands if the thermostat still shows it, and is given up when the thermostat has moved on")

    # 8) a thermostat that is switched off: the wrong mode like any other, which it may stay in for a while
    w = World(hour=14)
    await w.look()
    w.show("down", "off")
    await w.stands()
    for _ in range(30):
        await w.look(60)
    stays = (list(w.sent), list(w.told), w.states["climate.down"].state)
    w.room("down", 66.4)  # its own room reaches the limit that the house's mode serves
    await w.look(60)
    ok(stays == ([], [], "off") and w.modes() == [("down", "heat")] and len(w.told) == 1 and "Downstairs" in w.told[0],
       "45 a thermostat that is switched off is left off: half an hour later nothing has been sent. When its own room gets too cold, with the house in heat, it is switched on in heat, and that is told")
    w = World(hour=14, outdoor=60.0)
    await w.look()
    w.show("down", "off")
    await w.stands()
    w.room("down", 77.6)  # too warm there, and nobody needs heating
    await w.look(60)
    ok(w.control.mode == "cool" and sorted(w.modes()) == [("down", "cool"), ("up", "cool")] and len(w.told) == 1,
       "46 its room gets too warm instead: the house changes to cooling for it as for any room, and the thermostat that was off comes with the house; that is told")
    w = World()
    await w.look()
    w.show("down", "off")
    await w.stands()
    await w.decision(70.0)
    ok(w.control.mode == "cool" and w.modes() == [("up", "cool"), ("down", "cool")] and len(w.told) == 1 and w.states["climate.down"].state == "cool",
       "47 the house changes mode for another reason, here the day's decision: a thermostat that was off comes with it, last, and that is told")
    w = World(hour=14)
    await w.look()
    w.show("down", "off")
    await w.stands()
    await w.v["down"].async_set_temperature(temperature=71)
    ok(w.states["climate.down"].state == "heat" and w.set("down") == 71 and w.told == [],
       "48 a temperature set on a thermostat that is off switches it on. That is the person's own doing: nothing is told")
    w = World(hour=14, outdoor=60.0)
    await w.look()
    await w.v["down"].async_will_remove_from_hass()  # its HVAC thermostat is disabled in Home Assistant
    w.room("down", 77.6)
    w.room("up", 75.6)
    await w.look(60)
    for _ in range(5):
        await w.look(60)
    ok(w.control.mode == "cool" and w.modes() == [("up", "cool")] and w.told == [] and "down" not in w.control.thermostats,
       "49 a zone whose HVAC thermostat is disabled is left alone altogether: the house goes to cooling for upstairs, and nothing is sent downstairs, whatever its room does")

    # 9) heat and cool never take turns: the worst case, where heating brings on cooling and cooling brings on heating
    w = World(hour=14, outdoor=60.0, up_room=70.0, down_room=66.4, down_set=72)
    w.show("down", hvac_action="heating")  # downstairs heats, and its heat rises
    await w.look()
    w.room("down", 72.0)
    w.room("up", 75.6)  # upstairs is at its limit while downstairs is still heating
    await w.look(60)
    while_heating = (w.control.mode, list(w.sent))
    w.show("down", hvac_action="idle")
    await w.look(60)
    just_after = (w.control.mode, list(w.sent), w.control.zone_reasons["up"][0])
    await w.look(1800)  # still too warm half an hour after the heating stopped: then it is not the heating
    first = (w.control.mode, w.modes())
    w.room("up", 72.0)
    w.room("down", 66.4)  # downstairs, left without heat, gets too cold
    await w.look(1900)
    second = (w.control.mode, w.modes()[2:])
    w.show("down", hvac_action="heating")
    await w.look(60)
    w.room("down", 72.0)
    w.room("up", 75.6)  # and its heat warms upstairs to its limit again
    w.show("down", hvac_action="idle")
    await w.look(60)
    await w.look(3600)
    await w.look(3600)
    third = (w.control.mode, len(w.modes()), w.control.zone_reasons["up"])
    await w.decision(None)  # the next morning, with no forecast: the day begins again
    await w.look(60)
    ok(while_heating == ("heat", []) and just_after == ("heat", [], "waits_turn") and first == ("cool", [("up", "cool"), ("down", "cool")])
       and second == ("heat", [("up", "heat"), ("down", "heat")]) and third == ("heat", 4, ("waits_day", {"mode": "cool"}))
       and w.control.mode == "cool" and len(w.modes()) == 6,
       "51 downstairs heats and its heat brings upstairs to its limit: nothing changes while it heats, nor in the half hour after. Still too warm then, the house cools. Downstairs then gets too cold and the house heats, once. When that heating brings upstairs to its limit again, the house does not cool a second time that day: heat and cool do not take turns. The next day begins anew")

    # 9b) the rules that keep heat and cool apart hold over a restart, and a room for which the other mode would do nothing doesn't ask for it
    w = World(hour=14, outdoor=60.0, up_room=75.6)
    await w.look()  # upstairs at its limit: the house cools, once today
    kept = w.control.kept()
    again = ct.Control(w.hass, w.house)  # Home Assistant restarts, or the settings are saved
    empty = again.kept()
    again.restore_kept(kept)
    ok(w.control.mode == "cool" and kept["turned"] == {"cool": [kept["turned"]["cool"][0], 1]} and kept["changed_at"] is not None
       and empty == {"changed_at": None, "worked_at": None, "turned": {}} and again.kept() == kept,
       "53 when the mode last changed, when a system last ran and how often the house changed for a room today are kept over a restart and over saving the settings: the rest period and the once-a-day rule go on counting")

    # 9b) the night has its own count: a change for a room in the afternoon does not cost the bedroom its cooling at night
    w = World(hour=14, outdoor=60.0, up_room=75.6, down_room=70.0)  # an afternoon: upstairs reaches its limit of 76
    await w.look()
    afternoon = (w.control.mode, len(w.modes()))
    w.room("up", 72.0)
    w.room("down", 66.4)  # the evening: downstairs is at its lower limit
    await w.look(4 * 3600)
    evening = (w.control.mode, len(w.modes()))
    w.room("down", 68.0)
    w.room("up", 70.2)  # bedtime has passed: the bedroom is above the 70 it is to sleep under
    await w.look(5 * 3600)  # 23:00
    night = (w.control.mode, len(w.modes()), clock.local.hour)
    w.room("up", 68.0)
    w.room("down", 66.4)
    await w.look(2400)
    back = (w.control.mode, len(w.modes()))
    w.room("down", 68.0)
    w.room("up", 70.2)  # the bedroom is warm a second time in the same night
    await w.look(2400)
    ok(afternoon == ("cool", 2) and evening == ("heat", 4) and night == ("cool", 6, 23) and back == ("heat", 8)
       and w.control.mode == "heat" and len(w.modes()) == 8 and w.control.zone_reasons["up"] == ("waits_day", {"mode": "cool"}),
       "61 the house cooled for a room in the afternoon and heated for one in the evening. At night the bedroom is above 70: it gets its cooling, because the night counts for itself. Within the night the house still changes once each way and no more")

    # 10) the virtual thermostat's range, and what the card is given
    w = World()
    await w.look()
    own_range = (w.v["up"].min_temp, w.v["up"].max_temp)
    w.show("up", min_temp=40, max_temp=99)
    ok(own_range == (50, 90) and (w.v["up"].min_temp, w.v["up"].max_temp) == (45.0, 95.0)
       and not {"fan_minutes", "send_after"} & set(w.v["up"].extra_state_attributes),
       "52 the virtual thermostat's range is its thermostat's own, and never wider than what may be sent: 45 to 95. Nothing for the card comes from the house: its fan times and its send delay are the card's own")

    # 11) from the review of the final code
    w = World(hour=14, up_room=73.0)
    await w.look()
    w.control._sent["down"] = deque([clock.t] * 11)  # downstairs has one command left this hour
    told = await refused(w.v["up"].async_set_temperature(temperature=70))  # needs cooling: both thermostats would have to change
    ok(told == "command_limit_reached" and w.sent == [] and w.control.mode == "heat"
       and (w.states["climate.up"].state, w.states["climate.down"].state) == ("heat", "heat"),
       "56 a change of the house that one thermostat could not finish within its commands for the hour is not begun: nothing is sent to either, and they stay in the same mode")

    w = World(hour=14, outdoor=45.0, up_room=74.0)
    w.show("down", hvac_action="heating")
    await w.look()
    await w.v["up"].async_set_temperature(temperature=70)  # too cold outside to cool: a temperature for heating, sent and shown
    await w.look(60)
    w.show("up", "cool", temperature=72, hvac_action="cooling")  # Cool chosen at the wall, against the weather and against downstairs
    await w.look()
    await w.look(31)
    ok(w.states["climate.up"].state == "heat" and w.modes() == [("up", "heat")] and w.control.mode == "heat",
       "57 Cool chosen at the wall below the cooling limit, a minute after a temperature was set there: it is put back as soon as it has stood half a minute. A temperature that was just sent holds that back no longer")

    w = World(hour=14)
    await w.look()
    w.fails.add(("up", "set_temperature"))
    await refused(w.v["up"].async_set_temperature(temperature=72))  # the thermostat's service is down for this one call
    w.fails.clear()
    await w.look(60)
    w.show("up", temperature=66)  # and a minute later somebody sets 66 at the wall
    for _ in range(8):
        await w.look(60)
    ok(w.set("up") == 66 and w.control.asked("up") is None and w.temps("up") == [72],
       "58 a temperature the thermostat never took, and then one set at the wall: the wall's stands, and what was asked before is not sent again over it")

    w = World(hour=14, outdoor=60.0, up_room=72.0)
    await w.look()
    await w.v["down"].async_will_remove_from_hass()  # its HVAC thermostat is disabled in Home Assistant
    old = w.states["climate.down"]
    w.states["climate.down"] = State(old.entity_id, "heat", {**old.attributes, "hvac_action": "heating"})  # and its system heats
    for _ in range(62):
        await w.look(60)
    told = await refused(w.v["up"].async_set_temperature(temperature=68))  # upstairs would need cooling
    ok(told in ("other_zone_working", "would_work_against") and w.sent == [] and w.control.mode == "heat",
       "59 a zone whose HVAC thermostat is disabled is left alone, but its system is still seen, an hour later too: nothing is started against it")

    w = World(up="off", down="off", up_room=64.0, outdoor=42.0, hour=14)
    await w.look()
    ok(w.control.mode == "heat" and w.states["climate.up"].state == "heat" and w.states["climate.down"].state == "off" and len(w.told) == 1,
       "60 both thermostats switched off, and one room falls below its limit: its thermostat is switched on, and that is told. The other stays off")

    w = World()
    calls = []

    async def record(domain, service, data, **more):
        calls.append((domain, service, data["message"]))

    w.hass.services = types.SimpleNamespace(has_service=lambda domain, service: (domain, service) == ("notify", "phone"), async_call=record)
    w.house.notify = "notify.phone"
    ct.Control._tell(w.control, "to the phone")
    w.house.notify = "notify.gone"  # a service that isn't there (any more)
    ct.Control._tell(w.control, "nowhere to send")
    w.house.notify = None
    ct.Control._tell(w.control, "none set")
    await asyncio.sleep(0.01)
    ok(calls == [("notify", "phone", "to the phone"), ("persistent_notification", "create", "nowhere to send"), ("persistent_notification", "create", "none set")],
       "50 what Auto tells goes to the notify service that is set; where none is set, or it isn't there, it is a notification in Home Assistant")

    print("ALL PASS" if not failed else f"{len(failed)} FAILED")
    sys.exit(bool(failed))


if __name__ == "__main__":
    asyncio.run(main())
