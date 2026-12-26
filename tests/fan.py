"""The fan on for a time, on the simulated thermostats of tests/control.py.

    python3 tests/fan.py /path/to/custom_components
"""

import asyncio
import datetime as dt
import os
import sys
import types

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

from homeassistant.core import State  # noqa: E402
from homeassistant.util import dt as real_dt  # noqa: E402

from control import World, clock, cm, failed, ok, refused  # noqa: E402  (tests/control.py: the simulator)

later = []  # (when, what) that the thermostat asked to be called back for


def call_later(hass, seconds, what):
    entry = (clock.t + seconds, what)
    later.append(entry)
    return lambda: later.remove(entry) if entry in later else None


cm.async_call_later = call_later
cm.dt_util = types.SimpleNamespace(
    utcnow=lambda: dt.datetime.fromtimestamp(clock.t, tz=dt.UTC),
    utc_from_timestamp=real_dt.utc_from_timestamp,
    parse_datetime=real_dt.parse_datetime,
)


async def passes(seconds):
    """Time passes: what was to be called back by then is."""
    until = clock.t + seconds
    while (due := sorted((e for e in later if e[0] <= until), key=lambda e: e[0])) and due:
        later.remove(due[0])
        clock.t = due[0][0]
        await due[0][1](None)
    clock.t = until


def house(own_timer):
    """A house whose upstairs thermostat has a fan. own_timer: its integration keeps a fan's time itself."""
    later.clear()
    w = World(hour=14)
    w.domains = []
    sends = w.hass.services.async_call

    async def call(domain, service, data, **more):
        w.domains.append(domain)
        return await sends(domain, service, data, **more)

    w.hass.services.async_call = call
    w.v["up"]._own_fan_timer = lambda: ("nest", "set_fan_timer") if own_timer else None
    w.show("up", fan_modes=["on", "off"], fan_mode="off")
    return w


def until(w):
    return w.v["up"].extra_state_attributes["fan_until"]


async def main():
    # a thermostat that keeps the time itself
    w = house(own_timer=True)
    start = clock.t
    await w.v["up"].async_set_fan_timer(dt.timedelta(minutes=30))
    asked = (list(w.sent), list(w.domains), until(w))
    w.show("up", fan_mode="on")
    await passes(1700)
    running = until(w)
    w.show("up", fan_mode="off")  # its own time is up
    await passes(600)
    ok(asked == ([("up", "set_fan_timer", {"duration": 1800})], ["nest"], real_dt.utc_from_timestamp(start + 1800).isoformat())
       and running == asked[2] and until(w) is None and len(w.sent) == 1,
       "1 half an hour of fan on a thermostat that keeps the time itself: it is given the 1800 seconds through its own service, the card is told when that is over, and nothing more is sent, not at the end either")

    # any other thermostat
    w = house(own_timer=False)
    await w.v["up"].async_set_fan_timer(dt.timedelta(hours=1))
    w.show("up", fan_mode="on")
    await passes(3590)
    before = (list(w.sent), until(w) is not None)
    await passes(20)
    ok(before == ([("up", "set_fan_mode", {"fan_mode": "on"})], True) and w.sent[1:] == [("up", "set_fan_mode", {"fan_mode": "off"})] and until(w) is None
       and w.domains == ["climate", "climate"],
       "2 an hour of fan on any other thermostat: its fan is switched on, and switched off again from here when the hour is up")

    w = house(own_timer=False)
    await w.v["up"].async_set_fan_timer(dt.timedelta(hours=1))
    w.show("up", fan_mode="on")
    await passes(600)
    w.show("up", fan_mode="off")  # somebody switches it off at the thermostat
    gone = until(w)
    await passes(4000)
    ok(gone is None and len(w.sent) == 1, "3 switched off at the thermostat before the hour is up: no time counts any more, and nothing is sent when the hour would have been up")

    w = house(own_timer=False)
    await w.v["up"].async_set_fan_timer(dt.timedelta(hours=4))
    w.show("up", fan_mode="on")
    await w.v["up"].async_set_fan_mode("on")  # then plainly on, without a time
    plain = until(w)
    await passes(15000)
    ok(plain is None and [s for _, s, _ in w.sent] == ["set_fan_mode", "set_fan_mode"] and w.sent[-1][2] == {"fan_mode": "on"},
       "4 a fan switched on without a time after one with a time stays on: nothing switches it off")

    w = house(own_timer=False)
    too_long = await refused(w.v["up"].async_set_fan_timer(dt.timedelta(hours=13)))
    none = await refused(w.v["up"].async_set_fan_timer(dt.timedelta(0)))
    w2 = house(own_timer=True)
    too_long_own = await refused(w2.v["up"].async_set_fan_timer(dt.timedelta(hours=13)))
    w2.show("up", fan_modes=[])
    no_fan = await refused(w2.v["up"].async_set_fan_timer(dt.timedelta(minutes=30)))
    ok((too_long, none, too_long_own, no_fan) == ("fan_time_not_allowed", "fan_time_not_allowed", "fan_time_not_allowed", "fan_mode_not_offered")
       and w.sent == [] and w2.sent == [] and until(w) is None and until(w2) is None,
       "5 more than twelve hours, no time at all, or a thermostat without a fan: refused, with nothing sent and no time counted")

    w = house(own_timer=False)
    await w.v["up"].async_set_fan_timer(dt.timedelta(minutes=30))
    w.show("up", fan_mode="on")
    await passes(1700)
    here = w.states["climate.up"]
    w.states["climate.up"] = w.v["up"]._state = State("climate.up", "unavailable", {})  # out of reach when the time is up
    await passes(200)
    waiting = (len(w.sent), until(w) is not None)
    w.states["climate.up"] = w.v["up"]._state = here
    await passes(300)
    ok(waiting == (1, True) and w.sent[-1] == ("up", "set_fan_mode", {"fan_mode": "off"}) and until(w) is None,
       "6 the thermostat is out of reach when the time is up: its fan is switched off five minutes later, once it is back")

    w = house(own_timer=True)
    await w.v["up"].async_set_fan_timer(dt.timedelta(minutes=30))
    w.room("up", 68.4)  # it reports something else first, its fan still showing off
    w.show("up", current_temperature=68.4)
    early = until(w) is not None
    await passes(200)
    w.show("up", current_temperature=68.5)  # and never shows its fan on
    ok(early and until(w) is None, "7 a thermostat that doesn't show its fan on within two minutes didn't take it: no time is shown for it")

    w = house(own_timer=False)
    w.show("up", fan_modes=["auto", "on"], fan_mode="auto")  # a fan that can be switched on, and not off
    no_off = await refused(w.v["up"].async_set_fan_timer(dt.timedelta(minutes=30)))
    ok(no_off == "fan_mode_not_offered" and w.sent == [] and until(w) is None,
       "8 a thermostat whose fan has no off: it is not switched on for a time, since nothing from here could switch it off again")

    print("ALL PASS" if not failed else f"{len(failed)} FAILED")
    sys.exit(bool(failed))


if __name__ == "__main__":
    asyncio.run(main())
