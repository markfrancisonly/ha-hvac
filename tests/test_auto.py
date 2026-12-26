"""Auto's decisions, without Home Assistant: python3 tests/test_auto.py"""

import importlib.util
import pathlib
import sys

spec = importlib.util.spec_from_file_location("auto", pathlib.Path(__file__).parents[1] / "custom_components/hvac/auto.py")
a = importlib.util.module_from_spec(spec)
sys.modules["auto"] = a
spec.loader.exec_module(a)

failed = []
NOW = 100_000.0


def ok(condition, text):
    print(("PASS " if condition else "FAIL ") + text)
    if not condition:
        failed.append(text)


def zone(name, room, cold=66.0, warm=78.0, **more):
    return a.Zone(name, room, cold, warm, **more)


def house(mode, *zones, outdoor=60.0, **more):
    return a.House(mode, list(zones), outdoor, 55.0, 2.0, 0.5, **more)


def planned(mode, outlook, *zones, cool_from=62.0, **more):
    d = a.plan(house(mode, *zones, **more), outlook, cool_from, 2.0)
    return d.mode, d.reason


# where a room stands between its limits
ok([a.needs(zone("z", r), 0.5) for r in (66.5, 66.6, 77.4, 77.5, None)] == ["heat", None, None, "cool", None],
   "1 a room needs heating half a degree before too cold, cooling half a degree before too warm, and nothing in between or without a reading")

# a temperature a person asked for
ok([a.target_side(r, 71.0, 0.5) for r in (71.5, 71.4, 70.6, 70.5, None)] == ["cool", None, None, "heat", None],
   "4 the room is on the cooling side half a degree above what was asked, on the heating side half a degree below")

# how fast a room changes: by itself, while it heats, while it cools
r = a.Rates()
for minute in range(0, 41):
    r.observe(minute * 60, 70.0 - minute * 0.01, "idle")  # nothing runs; the room loses 0.6 degrees an hour
early = a.Rates()
for minute in range(0, 25):
    early.observe(minute * 60, 70.0 - minute * 0.01, "idle")
ok(round(r.idle.rate, 2) == -0.6 and r.naturally(2400, 0.3) == "losing" and early.idle.rate is None and early.naturally(1440, 0.3) is None
   and r.heating.rate is None and r.cooling.rate is None,
   "9 a room that falls 0.6 degrees an hour while nothing runs is losing temperature by itself. That is said once there are twenty minutes of readings after the ten the rooms get to settle")
for minute in range(41, 60):
    r.observe(minute * 60, 69.6 + (minute - 41) * 0.05, "heating")  # its own system heats: three degrees an hour
kept = (round(r.idle.rate, 2), r.naturally(3540, 0.3), round(r.heating.rate, 1))
for minute in range(60, 80):
    r.observe(minute * 60, 70.5, None)  # the other floor's system runs: neither worked on nor left to itself
between = (round(r.idle.rate, 2), round(r.heating.rate, 1))
for minute in range(80, 120):
    r.observe(minute * 60, 70.5 + (minute - 80) * 0.002, "idle")  # all stopped; almost flat
for minute in range(120, 140):
    r.observe(minute * 60, 70.6 - (minute - 120) * 0.025, "cooling")
ok(kept == (-0.6, "losing", 3.0) and between == (-0.6, 3.0) and round(r.idle.rate, 2) == 0.12 and r.naturally(7140, 0.3) == "steady"
   and round(r.cooling.rate, 1) == -1.5 and round(r.heating.rate, 1) == 3.0 and r.naturally(7140 + 10801, 0.3) is None,
   "9a the three rates are kept apart: three degrees an hour while it heats, minus one and a half while it cools, and what the room does by itself. Each is measured only in its own state and stands until measured again; while another floor's system runs, none is. What a room does by itself says nothing once it is older than three hours")

# what a room does by itself, learned from its own readings, and the day's mode from that
resp = a.Response()
for difference in range(-40, 6, 2):
    resp.add(float(difference), 0.05 * difference + 0.9)  # follows the weather by 0.05 a degree; gains 0.9 an hour besides
few = a.Response()
for difference in (-3.0, -2.0, -1.0):
    few.add(difference, 0.05 * difference + 0.9)
per_degree, gain = resp.fit(12, 15.0)
ok((round(per_degree, 3), round(gain, 2)) == (0.05, 0.9) and few.fit(12, 15.0) is None and resp.fit(100, 15.0) is None,
   "9b how a room follows the weather is the straight line through its own readings; too few of them, or over too narrow a range of weather, say nothing yet")
cold_day = a.course(70.0, [35.0] * 6, 0.05, 0.9)
warm_day = a.course(72.0, [78.0] * 6, 0.05, 0.9)
ok([round(v, 2) for v in cold_day[:2]] == [69.15, 68.34] and cold_day[-1] < cold_day[0] and warm_day[-1] > 76.0,
   "9c with nothing running, a room at 70 on a day of 35 outside falls (to 69.15 after an hour, 68.34 after two); one at 72 on a day of 78 climbs past 76")
lines = lambda temps, heat_at, cool_at: [(t, heat_at, cool_at) for t in temps]
cool_first = a.day_ahead(house("heat"), {"up": lines(warm_day, 69.5, 75.5), "down": lines([72.0] * 6, 69.5, 75.5)})
heat_first = a.day_ahead(house("cool"), {"up": lines(cold_day, 69.5, 75.5)})
both = a.day_ahead(house("heat"), {"up": lines([71.0, 72.0, 75.6, 70.0], 69.5, 75.5), "down": lines([70.0, 69.4, 69.0, 69.0], 69.5, 75.5)})
ok((cool_first.mode, cool_first.reason, cool_first.details["zone"]) == ("cool", "change_predicted", "up")
   and (heat_first.mode, heat_first.details) == ("heat", {"zone": "up", "limit": "70", "hours": "1"})
   and (both.mode, both.details["zone"], both.details["hours"]) == ("heat", "down", "2")
   and a.day_ahead(house("heat"), {"up": lines([71.0] * 6, 69.5, 75.5)}) is None
   and a.day_ahead(house("heat", held_by="up"), {"up": lines(warm_day, 69.5, 75.5)}) is None,
   "9d the day's mode is what a room would need first if left alone: cooling when one would get too warm first, heating when one would get too cold first, whichever room and whichever comes sooner. None would: nothing is decided. Never against a mode a person holds")

# the outdoor limits
ok(a.allowed(house("cool", outdoor=55.0), "cool") and not a.allowed(house("cool", outdoor=54.9), "cool")
   and not a.allowed(house("heat", outdoor=56.9), "cool") and a.allowed(house("heat", outdoor=57.0), "cool"),
   "10 cooling may go on down to 55 outside, and may start again only two degrees above that")
ok(a.allowed(house("heat", outdoor=85.0), "heat") and a.allowed(house("cool", outdoor=110.0), "heat") and a.allowed(house("heat", outdoor=None), "cool"),
   "11 heating is never ruled out by the weather, however warm it is outside; with no reading nothing is ruled out")
d = a.limit(house("cool", outdoor=54.0))
ok((d.mode, d.reason, d.details) == ("heat", "change_outdoor_limit", {"outdoor": "54", "limit": "55"}) and a.limit(house("cool", outdoor=55.0)) is None
   and a.limit(house("heat", outdoor=110.0)) is None and a.limit(house("heat", outdoor=None)) is None,
   "12 below the cooling limit the house leaves cooling, at any time; nothing makes it leave heating for the weather")

# the decision for the hours until the next one
ok(planned("heat", 64.0) == ("cool", "change_forecast") and planned("heat", 63.9) == ("heat", "stay") and planned("cool", 60.0) == ("heat", "change_forecast")
   and planned("cool", 60.1) == ("cool", "stay"),
   "13 two degrees and more above the line the house cools, two degrees and more below it the house heats; closer than that it stays in the mode it is in")
ok(planned("heat", 52.0, cool_from=50.0)[0] == "cool" and planned("cool", 48.0, cool_from=50.0)[0] == "heat" and planned("cool", 70.0) == ("cool", "change_forecast"),
   "14 each decision has its own line. A forecast clearly on one side names that mode also when the house is in it already: it is where the house belongs for those hours")
ok(a.plan(house("heat"), 70.0, 62.0, 2.0).details == {"outlook": "70"}, "15 a change says what the forecast averaged")
ok(planned("heat", 70.0, held_by="b") == ("heat", "stay"), "16 a mode a person holds is not changed by a decision")
ok(planned("heat", 70.0, outdoor=50.0) == ("cool", "change_forecast") and not a.allowed(house("heat", outdoor=50.0), "cool"),
   "17 what the outdoor limit allows right now is not part of the decision: whoever carries it out waits for that")
ok(planned("heat", None, zone("a", 77.6)) == ("heat", "stay"), "18 without a forecast nothing is decided for the day")

ok([a.shown(39.128, 55.0), a.shown(54.6, 55.0), a.shown(55.4, 55.0), a.shown(85.0, 85.0), a.shown(12.34, 12.5)] == ["39", "54.6", "55.4", "85.0", "12"],
   "18a a reading is said in whole degrees (39, not 39.128), unless that would read the same as the limit beside it")
# a room crosses its threshold on the other side
def crossed(mode, *zones, **more):
    d = a.switchover(house(mode, *zones, **more))
    return d and (d.mode, d.reason, d.details)


ok(crossed("heat", zone("a", 77.5), zone("b", 70.0)) == ("cool", "change_needed", {"zone": "a"}) and crossed("heat", zone("a", 77.4), zone("b", 70.0)) is None
   and crossed("cool", zone("a", 66.5), zone("b", 70.0)) == ("heat", "change_needed", {"zone": "a"}),
   "19 a room at its threshold on the other side changes the house, and names itself; one that isn't there yet changes nothing")
ok(crossed("heat", zone("a", 77.6), zone("b", 66.4)) is None and crossed("heat", zone("a", 77.6), zone("b", 70.0), held_by="b") is None
   and crossed("heat", zone("a", None)) is None and crossed("heat") is None,
   "20 not while another room needs the mode the house is in, nor against a mode a person holds; a room without a reading asks for nothing")
ok(crossed("heat", zone("a", 77.6), zone("b", 66.0, idle_in="heat")) == ("cool", "change_needed", {"zone": "a"})
   and crossed("cool", zone("a", 66.4), zone("b", 78.0, idle_in="cool")) == ("heat", "change_needed", {"zone": "a"})
   and crossed("cool", zone("b", 66.0, idle_in="cool")) == ("heat", "change_needed", {"zone": "b"}),
   "20a a room whose thermostat, as it is set, wouldn't run for it in the house's mode doesn't need that mode: it keeps nobody from the other one. What it needs on the other side still counts")

# heat and cool never take turns, whatever is or isn't known about what the rooms do by themselves
import itertools

places = (60.0, 66.5, 67.0, 71.0, 75.0, 75.5, 82.0)  # from far too cold, over each limit of 66 and 76, to far too warm
says = (None, "gaining", "losing", "steady")
turns = enabled = stays = 0
for mode, r1, r2, n1, n2 in itertools.product(("heat", "cool"), places, places, says, says):
    known = crossed(mode, zone("a", r1, 66.0, 76.0, naturally=n1), zone("b", r2, 66.0, 76.0, naturally=n2))
    plain = crossed(mode, zone("a", r1, 66.0, 76.0), zone("b", r2, 66.0, 76.0))
    if known is not None and plain is None:
        enabled += 1  # what is known of the rooms made a change that the limits alone would not make
    if known is not None:
        back = crossed(known[0], zone("a", r1, 66.0, 76.0, naturally=n1), zone("b", r2, 66.0, 76.0, naturally=n2))
        back_plain = crossed(known[0], zone("a", r1, 66.0, 76.0), zone("b", r2, 66.0, 76.0))
        turns += back is not None or back_plain is not None  # the same readings would turn the house straight back
    if 66.5 < r1 < 75.5 and 66.5 < r2 < 75.5 and known is not None:
        stays += 1  # a change with every room inside its limits
ok((turns, enabled, stays) == (0, 0, 0),
   "22 gone through for every place two rooms can be in and everything that can be said of what they do by themselves, true or false: the same readings never call for a change and for the change back; what is said of the rooms never causes a change the limits alone would not; and with the rooms inside their limits there is no change at all")
ok(crossed("heat", zone("a", 77.6, naturally="losing"), zone("b", 70.0)) is None and crossed("cool", zone("a", 66.4, naturally="gaining")) is None
   and crossed("heat", zone("a", 77.6, naturally="gaining"), zone("b", 70.0)) == ("cool", "change_needed", {"zone": "a"})
   and crossed("heat", zone("a", 77.6, set_past="cool"), zone("b", 70.0)) is None
   and crossed("heat", zone("a", 77.6, naturally="losing"), zone("b", 77.6)) == ("cool", "change_needed", {"zone": "b"})
   and crossed("heat", zone("a", 77.6), zone("b", 66.4, naturally="gaining")) is None,
   "23 a room that is too warm and coming down by itself, or too cold and coming up, is left to it; one that its own thermostat holds past the limit asks for nothing. Another room at its limit still changes the house. A room that needs the mode the house is in keeps it there, whatever is said of what it does by itself")

going = a.House("heat", [zone("back", 78.4, naturally="losing"), zone("asks", 78.0, naturally="gaining"), zone("unknown", 79.3),
                         zone("set", 78.4, set_past="cool"), zone("fine", 72.0)], 60.0, 55.0, 2.0, 0.5)
ok(a.asked(going) == {"back": "going_back", "asks": "asks", "unknown": "asks", "set": "set_there"},
   "24 every room at its limit on the other side is told apart in one pass: it asks for the change, or it is going back by itself, or is set there")

print("ALL PASS" if not failed else f"{len(failed)} FAILED")
sys.exit(bool(failed))
