"""Days with heating in the morning and cooling in the evening: was the morning's heat an avoidable cost?

    python3 tools/heat_then_cool.py <folder with raw.jsonl and outdoor_hourly.json> <time zone>

Straight from the records, nothing assumed. For each zone: its heating between 6 am and noon, where the
room stood when it started, and whether cooling ran in the house that evening. Kept apart: what is seen
afterwards (cooling that evening) and what was known that morning (cooling the evening before). Mornings
without heating in the same weather show what the room does by itself. Middle values with the middle half.
"""

from __future__ import annotations

import bisect
import collections
import datetime as dt
import json
import statistics
import sys
from pathlib import Path
from zoneinfo import ZoneInfo

from history import Hourly, Steps, action, load_raw, spans

RAN = 0.05  # hours that count as having run at all
LOWS = ((-40, 32), (32, 40), (40, 50), (50, 65))
HIGHS = ((-40, 60), (60, 65), (65, 70), (70, 75), (75, 130))

folder, tz = Path(sys.argv[1]), ZoneInfo(sys.argv[2])
raw = load_raw(folder / "raw.jsonl")
outdoor = Hourly(next(v for k, v in json.load((folder / "outdoor_hourly.json").open()).items() if k.endswith("temperature")))
zones = sorted(e.split(".")[1] for e in raw if e.startswith("climate."))
history = {z: spans(raw[f"climate.{z}"]) for z in zones}
starts = {z: [s[0] for s in history[z]] for z in zones}
rooms = {z: Steps(raw[f"sensor.{z}_temperature"], hold=3 * 3600) for z in zones}


def runs(zone: str, a: float, b: float, what: str) -> list[tuple[float, float, tuple]]:
    out, k = [], max(bisect.bisect_right(starts[zone], a) - 1, 0)
    while k < len(history[zone]) and history[zone][k][0] < b:
        span = history[zone][k]
        if action(span) == what and span[1] - span[0] < 24 * 3600:
            x, y = max(span[0], a), min(span[1], b)
            if y > x:
                out.append((x, y, span))
        k += 1
    return out


def hours(zone: str, a: float, b: float, what: str) -> float:
    return sum(y - x for x, y, _ in runs(zone, a, b, what)) / 3600


def at(day: dt.date, hour: float) -> float:
    return dt.datetime(day.year, day.month, day.day, tzinfo=tz).timestamp() + hour * 3600


def middle(values: list) -> str:
    values = sorted(v for v in values if v is not None)
    if not values:
        return "no reading"
    if len(values) < 4:
        return f"{statistics.median(values):.1f}"
    q = statistics.quantiles(values, n=4)
    return f"{statistics.median(values):.1f} ({q[0]:.1f} to {q[2]:.1f})"


first = min(s[0][0] for s in history.values())
last = max(s[-1][1] for s in history.values())
day = dt.datetime.fromtimestamp(first, tz).date() + dt.timedelta(days=1)
days = []
while at(day, 30) < last:
    readings = [v for t in range(int(at(day, 0)), int(at(day, 24)), 3600) if (v := outdoor.at(t)) is not None]
    row = {"day": day, "low": min(readings, default=None), "high": max(readings, default=None)}
    row["cooled_evening"] = sum(hours(z, at(day, 15), at(day, 30), "cooling") for z in zones)
    row["cooled_before"] = sum(hours(z, at(day, -9), at(day, 6), "cooling") for z in zones)
    for z in zones:
        morning = runs(z, at(day, 6), at(day, 12), "heating")
        to = [s[3].get("temperature") if s[2] == "heat" else s[3].get("target_temp_low") for _, _, s in morning]
        row[z] = {
            "heat": sum(y - x for x, y, _ in morning) / 3600,
            "to": max((t for t in to if t is not None), default=None),
            "room": rooms[z].between(morning[0][0]) if morning else None,
            "lowest": min((v for t in range(int(at(day, 6)), int(at(day, 12)), 900) if (v := rooms[z].between(t)) is not None), default=None),
            "noon": rooms[z].between(at(day, 12)),
            "cool_later": hours(z, at(day, 12), at(day, 30), "cooling"),
            "at_22": rooms[z].between(at(day, 22)),
        }
    days.append(row)
    day += dt.timedelta(days=1)

print(f"{len(days)} days, {days[0]['day']} to {days[-1]['day']}. Heating counts from 6 am to noon, cooling 'that evening' from 3 pm to 6 am.\n")
for z in zones:
    heated = [r for r in days if r[z]["heat"] >= RAN]
    if not heated:
        print(f"{z}: no heating between 6 am and noon\n")
        continue
    after = [r for r in heated if r["cooled_evening"] >= RAN]
    before = [r for r in heated if r["cooled_before"] >= RAN]
    same = [r for r in heated if r[z]["cool_later"] >= RAN]
    print(f"{z}: heating between 6 am and noon on {len(heated)} days, {sum(r[z]['heat'] for r in heated):.0f} hours in all, {middle([r[z]['heat'] for r in heated])} a day")
    print(f"  heated to: {', '.join(f'{t:g} on {n} days' for t, n in collections.Counter(r[z]['to'] for r in heated if r[z]['to'] is not None).most_common(4))}")
    print(f"  the room when it started: {middle([r[z]['room'] for r in heated])}")
    print(f"  seen afterwards: cooling ran in the house that evening on {len(after)} of them"
          f" ({sum(r[z]['heat'] for r in after):.0f} h of this heat, {sum(r['cooled_evening'] for r in after):.0f} h of cooling);"
          f" this zone itself cooled later that day on {len(same)}")
    print(f"  known that morning: cooling had run the evening before on {len(before)} of them"
          f" ({sum(r[z]['heat'] for r in before):.0f} h of this heat); the room's lowest those mornings: {middle([r[z]['lowest'] for r in before])};"
          f" both on {len({r['day'] for r in after} & {r['day'] for r in before})}")
    print("  by the day's outdoor low:  with this heat                                      | without it (what the room does by itself)")
    for low in LOWS:
        w = [r for r in heated if r["low"] is not None and low[0] <= r["low"] < low[1]]
        n = [r for r in days if r[z]["heat"] < RAN and r["low"] is not None and low[0] <= r["low"] < low[1] and r[z]["lowest"] is not None]
        if w or n:
            left = f"{len(w):3d} days, room at start {middle([r[z]['room'] for r in w])}, at noon {middle([r[z]['noon'] for r in w])}" if w else "  0 days"
            right = f"{len(n):3d} days, lowest {middle([r[z]['lowest'] for r in n])}, at noon {middle([r[z]['noon'] for r in n])}" if n else "  0 days"
            print(f"    {max(low[0], 0):2d} to {low[1]:2d}: {left:70} | {right}")
    print()

both = [r for r in days if any(r[z]["heat"] >= RAN for z in zones) and r["cooled_evening"] >= RAN and r["high"] is not None]
print(f"Days with heating in the morning and cooling that evening: {len(both)}. The evening's cooling, by the day's outdoor high:")
for high in HIGHS:
    v = [r for r in both if high[0] <= r["high"] < high[1]]
    if v:
        print(f"  {max(high[0], 0):2d} to {min(high[1], 99):2d}: {len(v):3d} days, cooling {middle([r['cooled_evening'] for r in v])} h,"
              f" morning heat {middle([sum(r[z]['heat'] for z in zones) for r in v])} h")
