"""The findings, on small hand-made histories with answers worked out by hand.

    python3 tests/test_findings.py
"""

import datetime as dt
import importlib.util
import pathlib
import sys

path = pathlib.Path(__file__).resolve().parents[1] / "custom_components/hvac/findings.py"
spec = importlib.util.spec_from_file_location("findings", path)
f = importlib.util.module_from_spec(spec)
sys.modules["findings"] = f
spec.loader.exec_module(f)

failed = []


def ok(condition, text):
    print(("PASS " if condition else "FAIL ") + text)
    if not condition:
        failed.append(text)


TZ = dt.timezone(dt.timedelta(hours=-5))
local = lambda ts: dt.datetime.fromtimestamp(ts, TZ)
at = lambda day, hour, minute=0: dt.datetime(2026, 1, day, hour, minute, tzinfo=TZ).timestamp()


def history(*pieces, mode="heat"):
    """(start, end, action) pieces with idle in between, as a thermostat's spans."""
    spans, last = [], None
    for start, end, action in pieces:
        if last is not None and start > last:
            spans.append(f.Span(last, start, mode, "idle", 68, None))
        spans.append(f.Span(start, end, mode, action, 68, None))
        last = end
    return spans


NOW = at(20, 0)

# A) one zone: 30 + 45 minutes of heating, 20 of cooling, on three different days
spans = history((at(10, 6), at(10, 6, 30), "heating"), (at(11, 6), at(11, 6, 45), "heating"),
                (at(12, 15), at(12, 15, 20), "cooling"))
room = f.Series([(at(1, 0), 70.0), (at(20, 0), 70.0)], hold=30 * f.DAY)
outdoor = f.Series([(at(1, 0), 40.0), (at(12, 14), 60.0), (at(12, 15, 10), 52.0)], hold=30 * f.DAY)
z = f.zone_findings(spans, room, outdoor, NOW, local, 55.0, 30)
ok((z["heating_hours"], z["cooling_hours"]) == (1.2, 0.3), "A1 hours of heating and cooling (75 and 20 minutes)")
ok((z["heating_runs"], z["cooling_runs"]) == (2, 1), "A2 runs counted")
ok(z["both_days"] == 0, "A3 heating and cooling on different days is not a day with both")
ok(z["cooling_cooler_outside_hours"] == 0.3, "A4 the whole cooling run was with cooler air outside")
ok(z["cooling_below_limit_hours"] == 0.2, "A5 ... and its last 10 minutes were below the cooling limit")
ok(z["by_month"] == {"2026-01": {"heating_hours": 1.2, "cooling_hours": 0.3, "cooling_below_limit_hours": 0.2}}, "A6 per month")
z = f.zone_findings(spans, room, outdoor, NOW, local, 55.0, 8)
ok((z["heating_hours"], z["cooling_hours"]) == (0.0, 0.3), "A7 only what falls in the days asked for")

# B) one system heats in the morning and cools in the afternoon of the same day, in its own auto
spans = history((at(10, 6), at(10, 6, 30), "heating"), (at(10, 15), at(10, 15, 30), "cooling"), mode="heat_cool")
z = f.zone_findings(spans, room, outdoor, NOW, local, 55.0, 30)
ok(z["both_days"] == 1, "B1 a day with both")
ok(z["own_auto_hours"] == 9.5, "B2 hours in its own auto mode (06:00 to 15:30)")
spans = history((at(10, 6), at(10, 6, 3), "heating"), (at(10, 15), at(10, 15, 30), "cooling"))
ok(f.zone_findings(spans, room, outdoor, NOW, local, 55.0, 30)["both_days"] == 0, "B3 three minutes of heating don't make it one")

# C) two zones
down = history((at(10, 6), at(10, 6, 40), "heating"), (at(11, 6), at(11, 6, 30), "heating"), (at(12, 6), at(12, 6, 30), "heating"))
up = history((at(10, 6, 30), at(10, 7), "cooling"),  # starts during the other's heating: 10 minutes together
             (at(11, 6, 50), at(11, 7, 10), "cooling"),  # 20 minutes after it
             (at(12, 8, 30), at(12, 9), "cooling"))  # two hours after it
h = f.house_findings({"up": up, "down": down}, NOW, local, 1800.0, 30)
ok(h["opposing_minutes"] == 10, "C1 minutes of heating and cooling at the same moment")
ok(h["opposing_starts"] == 2, "C2 runs started during or within the rest period of the opposite")
ok(h["opposing_starts_3h"] == 3, "C3 ... and within three hours")
ok(h["both_days"] == 3 and h["runs"] == 6, "C4 days on which the house did both")
ok(f.house_findings({"up": up}, NOW, local, 1800.0, 30)["opposing_starts_3h"] == 0, "C5 one zone alone has nothing to oppose")

# D) sleep: 22:00 to 06:00, limit 70
points = [(at(1, 0), 68.0), (at(10, 20), 68.0)]  # 68 until the evening of the 10th
points += [(at(10, 21), 72.0), (at(10, 23), 72.0), (at(11, 1), 68.0)]  # that night: 72, falling through 70 at midnight
points += [(at(12, 12), 68.0)]  # the night of the 11th: 68
room = f.Series(points, hold=30 * f.DAY)
s = f.sleep_findings(room, [], at(12, 12), local, dt.time(22), dt.time(6), 70.0, 3)
ok(s["nights"] == 3, "D1 three whole nights in three days")
ok(s["nights_at_or_above"] == 1 and s["hours_at_or_above"] == 2.0, "D2 one night at or above the limit, from 22:00 until it fell under 70 at midnight: two hours")
ok(s["at_sleep_start_on_those_nights"] == 72.0 and s["hours_until_under"] == 2.0, "D3 72 at sleep start, under the limit after two hours")
ok(s["last_night_hours_at_or_above"] == 0.0, "D4 last night was fine")
ok(s["by_month"]["2026-01"]["nights_at_or_above"] == 1, "D5 per month")
s = f.sleep_findings(room, [], at(12, 12), local, dt.time(22), dt.time(6), 73.0, 3)
ok(s["nights_at_or_above"] == 0 and s["at_sleep_start_on_those_nights"] is None and s["hours_until_under"] is None, "D6 with a limit of 73 no night counts")
day = f.sleep_findings(room, [], at(12, 12), local, dt.time(13), dt.time(15), 70.0, 3)
ok(day["nights"] == 3 and day["nights_at_or_above"] == 0, "D7 sleeping hours within one day work too")
gone = f.Series([(at(1, 0), 68.0), (at(9, 12), None), (at(12, 11), 68.0)], hold=30 * f.DAY)
ok(f.sleep_findings(gone, [], at(12, 12), local, dt.time(22), dt.time(6), 70.0, 3)["nights"] == 0, "D8 nights during which the sensor was unavailable are not counted either way")

# E) what a second reader found (2026-12-24)
both = history((at(10, 6), at(10, 6, 30), "heating"))
both.append(f.Span(at(10, 6, 30), at(10, 7), "cool", "cooling", None, 72))  # heating ends and cooling starts in the same second
try:
    h = f.house_findings({"a": both}, NOW, local, 1800.0, 30)
    ok(h["opposing_minutes"] == 0, "E1 one zone going straight from heating to cooling is no crash and no opposing work")
except TypeError as err:
    ok(False, f"E1 one zone going straight from heating to cooling: {err}")
a_zone = history((at(10, 6), at(10, 6, 30), "heating"))
b_zone = history((at(10, 6), at(10, 6, 20), "cooling"))
h = f.house_findings({"a": a_zone, "b": b_zone}, NOW, local, 1800.0, 30)
ok(h["opposing_minutes"] == 20 and h["opposing_starts"] == 2, "E2 two zones starting opposite work in the same second: 20 minutes together, and both starts count")

night = history((at(10, 23, 50), at(11, 0, 30), "heating"), (at(11, 15), at(11, 15, 30), "cooling"))
z = f.zone_findings(night, room, outdoor, NOW, local, 55.0, 30)
ok(z["both_days"] == 1, "E3 a run across midnight counts on both days: 30 minutes of it on the day that also cooled")
month_end = history((dt.datetime(2026, 1, 31, 23, 30, tzinfo=TZ).timestamp(), dt.datetime(2026, 2, 1, 0, 30, tzinfo=TZ).timestamp(), "heating"))
z = f.zone_findings(month_end, room, outdoor, dt.datetime(2026, 2, 5, tzinfo=TZ).timestamp(), local, 55.0, 30)
ok({m: v["heating_hours"] for m, v in z["by_month"].items()} == {"2026-01": 0.5, "2026-02": 0.5}, "E3b ... and in both months")

early = history((at(10, 5), at(10, 7), "heating"), (at(10, 9), at(10, 9, 30), "heating"))  # the period starts at 06:00
z = f.zone_findings(early, room, outdoor, at(11, 6), local, 55.0, 1)
ok(z["heating_hours"] == 1.5 and z["heating_runs"] == 1, "E4 a run already going when the period starts: its hours inside count, the run itself doesn't")
before = history((at(10, 5), at(10, 5, 50), "heating"))  # ends 10 minutes before the period
after = history((at(10, 6, 10), at(10, 6, 30), "cooling"))  # starts 10 minutes into it
h = f.house_findings({"a": before, "b": after}, at(11, 6), local, 1800.0, 1)
ok(h["opposing_starts"] == 1, "E5 a run right after the opposite counts, also when the opposite ended just before the period")

silent = [f.Span(at(10, 6), at(10, 7), "heat", None, 68, None), f.Span(at(10, 7), at(10, 8), "cool", None, None, 74)]
z = f.zone_findings(silent, room, outdoor, NOW, local, 55.0, 30)
ok(z["reports_action"] is False and f.zone_findings(night, room, outdoor, NOW, local, 55.0, 30)["reports_action"] is True,
   "E6 a thermostat that never says whether it is heating or cooling is told apart from one that never ran")

auto = history((at(10, 6), at(10, 6, 30), "heating"), (at(10, 15), at(10, 15, 30), "cooling"), mode="heat_cool")
plain = history((at(11, 6), at(11, 6, 30), "heating"))
plain.append(f.Span(at(11, 6, 30), at(11, 15), "cool", "idle", None, 72))
plain.append(f.Span(at(11, 15), at(11, 15, 30), "cool", "cooling", None, 72))  # a person switched it to cool that day
z = f.zone_findings(auto + plain, room, outdoor, NOW, local, 55.0, 30)
ok((z["both_days"], z["both_days_in_own_auto"]) == (2, 1), "E7 of two days with both, the one that happened in the thermostat's own auto mode is counted apart")

blind = f.Series([(at(1, 0), 40.0), (at(12, 15, 10), None)], hold=30 * f.DAY)  # the outdoor sensor drops out mid-run
spans = history((at(12, 15), at(12, 15, 20), "cooling"))
z = f.zone_findings(spans, f.Series([(at(1, 0), 70.0)], hold=30 * f.DAY), blind, NOW, local, 55.0, 30)
ok((z["cooling_cooler_outside_hours"], z["cooling_without_readings_hours"]) == (0.2, 0.2), "E8 cooling during which a reading was missing is said so, not passed over")

steady = f.Series([(at(9, 20), 68.0), (at(10, 16), 68.0), (at(11, 1), 68.0), (at(11, 20), 68.0), (at(12, 12), 68.0)])  # 9 to 20 hours without a change
ok(f.sleep_findings(steady, [], at(12, 12), local, dt.time(22), dt.time(6), 70.0, 3)["nights"] == 3, "E9 a room that held its temperature all night is not a night without readings")

late = f.Series([(at(9, 12), None), (at(11, 1), 72.0), (at(11, 12), 72.0), (at(12, 12), 72.0)], hold=30 * f.DAY)
s = f.sleep_findings(late, [], at(12, 12), local, dt.time(22), dt.time(6), 70.0, 3)
ok(s["nights"] == 1 and s["nights_at_or_above"] == 1, "E10 a night known only from 01:00 on (five of its eight hours) is too thin to count")
late = f.Series([(at(9, 12), None), (at(10, 23, 55), 72.0), (at(11, 12), 72.0), (at(12, 12), 72.0)], hold=30 * f.DAY)
s = f.sleep_findings(late, [], at(12, 12), local, dt.time(22), dt.time(6), 70.0, 3)
ok(s["nights_at_or_above"] == 2 and s["nights_started_at_or_above"] == 1 and s["at_sleep_start_on_those_nights"] == 72.0,
   "E10b a night known from 23:55 on counts, but a reading taken at 23:55 is not passed off as its temperature at 22:00")

rising = f.Series([(at(1, 0), 68.0), (at(10, 23), 68.0), (at(11, 0), 72.0), (at(11, 2), 72.0), (at(11, 3), 68.0), (at(12, 12), 68.0)], hold=30 * f.DAY)
s = f.sleep_findings(rising, [], at(12, 12), local, dt.time(22), dt.time(6), 70.0, 3)
ok(s["nights_at_or_above"] == 1 and s["nights_started_at_or_above"] == 0 and s["hours_until_under"] is None,
   "E11 a night that started under the limit and warmed up later says nothing about how long cooling down takes")

s = f.sleep_findings(room, [], at(12, 4, 15), local, dt.time(22), dt.time(6), 70.0, 3)
ok(s["nights"] == 2 and s["last_night_hours_at_or_above"] == 2.0, "E12 at 04:15 the night in progress is not counted yet: last night is the one before")

warm = f.Series([(at(1, 0), 72.0), (at(12, 12), 72.0)], hold=30 * f.DAY)
ran = history((at(10, 20), at(10, 21, 30), "heating"), (at(11, 0), at(11, 6), "cooling"))  # heating until 21:30, cooling from midnight
s = f.sleep_findings(warm, ran, at(11, 12), local, dt.time(22), dt.time(6), 70.0, 1)
ok((s["hours_at_or_above"], s["hours_at_or_above_while_cooling"], s["hours_at_or_above_after_heating"]) == (8.0, 6.0, 1.5),
   "E13 of eight warm hours, six had the cooling running and the first hour and a half followed its own heating")

# F) what the first reader found on the fixed code (2026-12-24)
heat = [f.Span(at(10, 6), at(10, 6, 30), "heat", "heating", 68, None), f.Span(at(10, 6, 30), at(10, 6, 31), "heat", "idle", 68, None),
        f.Span(at(10, 6, 31), at(10, 7), "heat", "heating", 68, None)]
cool = history((at(10, 6, 30), at(10, 6, 31), "cooling"))  # another zone cools during exactly that idle minute
h = f.house_findings({"a": heat, "b": cool}, NOW, local, 1800.0, 30)
ok(h["opposing_minutes"] == 0, "F1 a minute in which the thermostat said it was idle is not heating, so nothing opposed the cooling")
blip = [f.Span(at(10, 6), at(10, 6, 30), "heat", "heating", 68, None), f.Span(at(10, 6, 30), at(10, 6, 30) + 30, None, None, None, None),
        f.Span(at(10, 6, 30) + 30, at(10, 7), "heat", "heating", 68, None)]
z = f.zone_findings(blip, room, outdoor, NOW, local, 55.0, 30)
ok(z["heating_runs"] == 1 and z["heating_hours"] == 1.0, "F2 a thermostat out of reach for half a minute did not start a second run")
long_rest = f.house_findings({"a": history((at(10, 6), at(10, 6, 30), "heating")), "b": history((at(10, 10), at(10, 10, 30), "cooling"))},
                             NOW, local, 240 * 60.0, 30)
ok(long_rest["opposing_starts"] == 1, "F3 with a rest period of four hours, a start three and a half hours after the opposite counts")
h = f.house_findings({"a": history((at(10, 6), at(10, 6, 30), "heating")), "b": []}, NOW, local, 1800.0, 30)
ok(h["opposing_minutes"] is None and h["opposing_starts"] is None and h["days_of_records"] == 0,
   "F4 with no records at all for one zone, whether the zones opposed each other is unknown, not zero")
h = f.house_findings({"a": history((at(10, 6), at(10, 6, 30), "heating")), "b": history((at(15, 6), at(15, 6, 30), "heating"))}, NOW, local, 1800.0, 30)
ok(h["days_of_records"] == 5, "F4b the house's records go back as far as the zone with the shortest history: five days")

broken = f.Series([(at(1, 0), 72.0), (at(10, 23), None), (at(11, 0), 72.0), (at(12, 12), 72.0)], hold=30 * f.DAY)
s = f.sleep_findings(broken, [], at(11, 12), local, dt.time(22), dt.time(6), 70.0, 1)
ok((s["hours_at_or_above"], s["longest_hours"]) == (7.0, 6.0), "F5 an hour without readings breaks a warm stretch: seven warm hours, the longest six")

from zoneinfo import ZoneInfo
NY = ZoneInfo("America/New_York")
ny = lambda ts: dt.datetime.fromtimestamp(ts, NY)
spring = lambda day, hour: dt.datetime(2026, 3, day, hour, tzinfo=NY).timestamp()
clocks = f.Series([(spring(1, 0), 72.0), (spring(8, 4) - 600, 72.0), (spring(8, 4), 68.0), (spring(9, 12), 68.0)], hold=30 * f.DAY)
s = f.sleep_findings(clocks, [], spring(8, 12), ny, dt.time(22), dt.time(6), 70.0, 1)
ok(s["hours_until_under"] == 4.9 and s["hours_at_or_above"] == 4.9,
   "F6 the night the clocks go forward: from 22:00 to just before 04:00 is five hours, though the clock's face says six")
hot = f.Series([(at(1, 0), 72.0), (at(12, 12), 72.0)], hold=30 * f.DAY)
day_and_night = [f.Span(at(10, 0) + i * 3600, at(10, 0) + (i + 1) * 3600, "cool", "cooling", None, 69) for i in range(36)]  # 36 hours on end
s = f.sleep_findings(hot, day_and_night, at(11, 12), local, dt.time(22), dt.time(6), 70.0, 1)
ok(s["hours_at_or_above_while_cooling"] == 8.0, "F7 a cooling run of a day and a half covers the whole night")

# G) the sentences
spec = importlib.util.spec_from_file_location("advice", path.with_name("advice.py"))
a = importlib.util.module_from_spec(spec)
spec.loader.exec_module(a)
quiet = {"reports_action": True, "both_days": 0, "both_days_in_own_auto": 0, "own_auto_hours": 0.0,
         "cooling_below_limit_hours": 0.0, "cooling_cooler_outside_hours": 0.0}
none = {"opposing_minutes": 0, "opposing_starts": 0}
ok(a.advice(none, [("Up", quiet), ("Down", quiet)], "°F", 55.0, 30) == [], "G1 nothing to say about a house with nothing in its records")
lines = a.advice(none, [("Bedroom", quiet | {"both_days": 4, "both_days_in_own_auto": 3}), ("Bedroom", quiet | {"both_days": 2})], "°F", 55.0, 30)
ok(len(lines) == 2 and " 3 " in lines[0] and " 2 " in lines[1], "G2 two zones with the same name both get their sentence, and the first says how many of its days were in the thermostat's own auto")
lines = a.advice(none, [("Hall", quiet | {"reports_action": False})], "°F", 55.0, 30)
ok(len(lines) == 1 and "Hall" in lines[0], "G3 a thermostat that doesn't say when it runs is named")
ok(a.advice({"opposing_minutes": None, "opposing_starts": None}, [("Up", quiet)], "°F", 55.0, 30) == [], "G4 unknown is not advice")

print("ALL PASS" if not failed else f"{len(failed)} FAILED")
sys.exit(bool(failed))
