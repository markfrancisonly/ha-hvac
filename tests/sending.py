"""What the house sends through a virtual thermostat, against a simulated real one that can be slow, fail or not follow.

Runs with Home Assistant's own libraries, without starting Home Assistant:

    python3 tests/sending.py /path/to/custom_components
"""

import asyncio
import sys
import types

sys.path.insert(0, sys.argv[1] if len(sys.argv) > 1 else "/config/custom_components")

from homeassistant.core import Context, State  # noqa: E402
from homeassistant.exceptions import HomeAssistantError, ServiceValidationError  # noqa: E402

import hvac.climate as cm  # noqa: E402
from hvac.house import Zone  # noqa: E402
import datetime as dt  # noqa: E402

cm.CONFIRM_TIMEOUT = 0.3  # seconds, so that a thermostat that doesn't follow is noticed quickly here
cm.SEND_TIMEOUT = 0.5
failed = []


def ok(condition, text):
    print(("PASS " if condition else "FAIL ") + text)
    if not condition:
        failed.append(text)


ATTRS = {"hvac_modes": ["heat", "cool", "heat_cool", "off"], "min_temp": 50, "max_temp": 90, "supported_features": 411,
         "fan_modes": ["on", "off"], "preset_modes": ["none", "eco"]}


class Real:
    """The real thermostat and the service that reaches it."""

    def __init__(self, mode="heat", temperature=68):
        self.sent = []  # (service, data without the entity id, context)
        self.delay = {}  # mode or temperature -> seconds the service takes
        self.fails = set()  # modes the service refuses with an error
        self.ignores = set()  # modes it accepts without ever showing them
        self.shows_after = {}  # mode -> seconds until it shows
        self.virtual = None
        self.state = State("climate.real", mode, {**ATTRS, "temperature": temperature})

    def report(self, mode=None, **attributes):
        self.state = State("climate.real", mode or self.state.state, {**self.state.attributes, **attributes})
        self.virtual._real_changed(types.SimpleNamespace(data={"new_state": self.state}))

    async def call(self, domain, service, data, blocking=True, context=None):
        data = {k: v for k, v in data.items() if k != "entity_id"}
        mode = "off" if service == "turn_off" else data.get("hvac_mode")
        self.sent.append((service, data, context))
        await asyncio.sleep(self.delay.get(mode, self.delay.get(data.get("temperature"), 0)))
        if mode in self.fails:
            raise HomeAssistantError("the service said no")
        changed = {k: data[k] for k in ("temperature", "target_temp_low", "target_temp_high") if k in data}
        if mode is None or mode in self.ignores:
            self.report(None if mode is None else self.state.state, **({} if mode in self.ignores else changed))
        elif mode in self.shows_after:
            asyncio.get_running_loop().call_later(self.shows_after[mode], lambda: self.report(mode, **changed))
        else:
            self.report(mode, **changed)


def thermostat(real):
    zone = Zone("z1", "Up", "registry-id", 1, False, dt.time(22), dt.time(6), 70.0)
    # the house, as far as sending goes: nothing is ruled out by the weather or by another zone's system
    house = types.SimpleNamespace(thermostats={}, forbidden=lambda: (), against=lambda zone_id: (), async_poke=lambda: None)
    v = cm.VirtualThermostat(zone, "°F", house)
    v.hass = types.SimpleNamespace(services=types.SimpleNamespace(async_call=real.call))
    v.entity_id = "climate.up_thermostat"
    v.async_write_ha_state = lambda: None
    v._find = lambda: "climate.real"
    v._bind = lambda: None
    v._real, v._state = "climate.real", real.state
    real.virtual = v
    return v


async def ask(v, **wanted):
    """One command as the house sends it, with its own context. Returns what came of it."""
    context = Context()
    try:
        if "off" in wanted:
            await v.async_control("turn_off", context)
        elif set(wanted) == {"hvac_mode"}:
            await v.async_control("set_hvac_mode", context, **wanted)
        else:
            await v.async_control("set_temperature", context, **wanted)
    except ServiceValidationError as refused:
        return context, "refused: " + refused.translation_key
    except HomeAssistantError as error:
        return context, "error: " + (error.translation_key or str(error))
    return context, "sent"


def bare(real):
    return [d["temperature"] for s, d, c in real.sent if s == "set_temperature" and "hvac_mode" not in d]


async def together(v, *requests):
    """Requests made one right after the other, before the first has finished."""
    tasks = []
    for wanted in requests:
        tasks.append(asyncio.create_task(ask(v, **wanted)))
        await asyncio.sleep(0.01)
    return await asyncio.gather(*tasks)


async def main():
    # 1) order and who asked
    real = Real()
    real.delay[68] = 0.1
    v = thermostat(real)
    results = await together(v, {"temperature": 68}, {"temperature": 75, "hvac_mode": "cool"}, {"temperature": 74})
    ok([r[1] for r in results] == ["sent"] * 3 and [d for s, d, c in real.sent] == [{"temperature": 68}, {"temperature": 75, "hvac_mode": "cool"}, {"temperature": 74}],
       "1 three requests, the middle one with a new mode: all three are passed on, in the order they were asked")
    ok([c for s, d, c in real.sent] == [r[0] for r in results], "2 each is passed on in the name of whoever asked it")
    ok(real.state.state == "cool" and real.state.attributes["temperature"] == 74, "3 the thermostat ends in cool at 74")

    # 2) a new mode that shows late
    real = Real()
    real.shows_after["cool"] = 0.15
    v = thermostat(real)
    results = await together(v, {"temperature": 75, "hvac_mode": "cool"}, {"temperature": 74})
    ok([r[1] for r in results] == ["sent", "sent"] and real.state.state == "cool" and real.state.attributes["temperature"] == 74,
       "4 a mode that shows after a moment is waited for, and the temperature behind it is then for that mode")

    # 3) a new mode that never shows
    real = Real()
    real.ignores.add("cool")
    v = thermostat(real)
    results = await together(v, {"temperature": 75, "hvac_mode": "cool"}, {"temperature": 74})
    ok([r[1] for r in results] == ["error: not_confirmed", "refused: mode_change_failed"],
       "5 the thermostat doesn't follow into cool: that is said, and the temperature asked behind it is refused")
    ok(bare(real) == [] and real.state.state == "heat" and real.state.attributes["temperature"] == 68,
       "6 ... so no 74 reaches a thermostat that is still heating: it stays at 68")
    ok((await ask(v, temperature=70))[1] == "sent" and bare(real) == [70], "7 a temperature asked after that, knowing it is in heat, is passed on")

    # 4) a new mode that the service refuses
    real = Real()
    real.fails.add("cool")
    real.delay["cool"] = 0.1
    v = thermostat(real)
    results = await together(v, {"hvac_mode": "cool"}, {"temperature": 74}, {"off": True})
    ok(results[0][1].startswith("error") and results[1][1] == "refused: mode_change_failed" and bare(real) == [],
       "8 the same when the service fails the change of mode: no 74 in heat")
    ok(results[2][1] == "sent" and real.state.state == "off", "9 ... and switching off still works right behind it")
    ok((await ask(v, temperature=72, hvac_mode="heat"))[1] == "sent" and real.state.state == "heat",
       "10 a request that names its mode works after a failure too")

    # 4b) a new mode that the guard refuses (40 degrees is below what the thermostat accepts)
    real = Real()
    real.delay[68] = 0.1
    v = thermostat(real)
    results = await together(v, {"temperature": 68}, {"temperature": 40, "hvac_mode": "cool"}, {"temperature": 74})
    ok([r[1] for r in results] == ["sent", "refused: too_low", "refused: mode_change_failed"] and bare(real) == [68],
       "10b the same when the change of mode is refused before it is sent: the 74 behind it stays unsent")

    # 5) a service that doesn't answer
    real = Real()
    real.delay[72] = 5
    v = thermostat(real)
    results = await together(v, {"temperature": 72}, {"temperature": 71})
    ok([r[1] for r in results] == ["error: no_answer", "sent"], "11 a request the thermostat doesn't answer gives up after its time, and the next one goes on")

    # 6) the real thermostat is unavailable, or gone
    real = Real()
    v = thermostat(real)
    real.report("unavailable")
    ok((await ask(v, temperature=70))[1] == "refused: thermostat_unavailable" and real.sent == [], "12 nothing is passed on to a thermostat that is unavailable")
    real.report("heat")
    v._find = lambda: None
    v._bind = lambda: setattr(v, "_real", None)
    ok((await ask(v, temperature=70))[1] == "refused: thermostat_unavailable" and real.sent == [], "13 ... or that is no longer in Home Assistant")

    # 7) removed while a request waits
    real = Real()
    real.delay[68] = 0.1
    v = thermostat(real)
    first = asyncio.create_task(ask(v, temperature=69, hvac_mode="heat"))
    real.delay["heat"] = 0.1
    await asyncio.sleep(0.01)
    second = asyncio.create_task(ask(v, temperature=71))
    await asyncio.sleep(0.01)
    await v.async_will_remove_from_hass()
    await asyncio.gather(first, second)
    ok(bare(real) == [], "14 what still waits when the virtual thermostat is removed is not sent")

    print("ALL PASS" if not failed else f"{len(failed)} FAILED")
    sys.exit(bool(failed))


asyncio.run(main())
