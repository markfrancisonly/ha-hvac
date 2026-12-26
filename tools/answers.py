"""Answers from the model, for deciding behaviors.

    python3 tools/answers.py <folder> <time zone> <bedroom zone> <too cold at or below> <too warm at or above> <bedtime hour>
"""

from __future__ import annotations

import collections
import datetime as dt
import pathlib
import statistics
import sys
from zoneinfo import ZoneInfo

import numpy as np

sys.path.insert(0, str(pathlib.Path(__file__).parent))
from model import design, fit, hourly_frame, load  # noqa: E402

folder, tz, zone = pathlib.Path(sys.argv[1]), ZoneInfo(sys.argv[2]), sys.argv[3]
cold, warm, bedtime = float(sys.argv[4]), float(sys.argv[5]), int(sys.argv[6])
zones, d = load(folder)
h = hourly_frame(zones, d, tz)
other = next(z for z in zones if z != zone)
names, X = design(h, zone, other)
y = h[f"d_{zone}"]
beta, se, keep = fit(X, y)
col = {n: i for i, n in enumerate(names)}
local = [dt.datetime.fromtimestamp(t, tz) for t in h["t"]]
by_day = collections.defaultdict(dict)
for i, m in enumerate(local):
    by_day[m.date()][m.hour] = i


def cooled_from(day: dict[int, int], start: int) -> float | None:
    """The room at bedtime if its cooling ran without a break from that hour on, all else as it was."""
    if start not in day or any(k not in day for k in range(start, bedtime)):
        return None
    T = h[f"T_{zone}"][day[start]]
    if not np.isfinite(T):
        return None
    before = h[f"cooling_{zone}"][day[start] - 1]
    for hour in range(start, bedtime):
        i = day[hour]
        row = X[i].copy()
        if not np.isfinite(row).all():
            return None
        gap = h["out"][i] - T
        row[col["toward outdoors"]] = gap
        row[col["toward outdoors, with wind"]] = gap * h["wind"][i] / 10
        row[col["toward the other floor"]] = h[f"T_{other}"][i] - T
        row[col["own heating"]] = row[col["own heating, 1 h before"]] = 0.0
        row[col["own cooling"]] = 1.0
        row[col["own cooling, per 10 degrees hotter outside"]] = (h["out"][i] - 80) / 10
        row[col["own cooling, 1 h before"]] = before
        T += float(row @ beta)
        before = 1.0
    return T


print(f"When does the {zone} cooling have to start for the room to be under {warm:g} at {bedtime}:00?")
print("  month    days  under at bedtime   latest start that gets it under (median, and on the hottest tenth)   ran 12:00 to bedtime: as it was / if started then   not reachable from noon")
target = warm - 0.3  # under the limit with a little to spare
rows = collections.defaultdict(list)
for day, hours in sorted(by_day.items()):
    if bedtime not in hours or not np.isfinite(h[f"T_{zone}"][hours[bedtime]]):
        continue
    month = day.strftime("%Y-%m")
    actual = h[f"T_{zone}"][hours[bedtime]]
    ran = sum(h[f"cooling_{zone}"][hours[k]] for k in range(12, bedtime) if k in hours)
    latest = None
    for start in range(bedtime - 1, 11, -1):
        end = cooled_from(hours, start)
        if end is not None and end < target:
            latest = start
            break
    need = None
    if h[f"T_{zone}"][hours.get(bedtime - 1, hours[bedtime])] < target and actual < warm:
        need = 0.0  # it was under anyway
    elif latest is not None:
        need = float(bedtime - latest)
    rows[month].append((actual, latest, ran, need, h["out"][hours.get(17, hours[bedtime])]))
for month, days in sorted(rows.items()):
    hot = [x for x in days if x[0] >= warm or (x[1] is not None and x[1] < bedtime - 1)]
    under = sum(x[0] < warm for x in days)
    starts = sorted(x[1] for x in days if x[1] is not None and x[0] >= warm - 1.0)
    unreachable = sum(1 for x in days if x[1] is None and x[0] >= warm)
    if not starts:
        print(f"  {month}  {len(days):4d}  {under:4d}             -")
        continue
    median = statistics.median(starts)
    early = starts[max(0, len(starts) // 10 - 1)] if len(starts) >= 10 else starts[0]
    was = statistics.mean(x[2] for x in days)
    would = statistics.mean(max(x[2], x[3] or 0.0) for x in days)
    print(f"  {month}  {len(days):4d}  {under:4d}             {int(median):02d}:00, {early:02d}:00 on the hottest days ({len(starts)} warm evenings)                         {was:4.1f} h / {would:4.1f} h              {unreachable}")

print(f"\nNights (bedtime to 06:00) on which the {zone} room was both too cold (at or below {cold:g}) and too warm (at or above {warm:g}):")
both = collections.Counter()
nights = collections.defaultdict(lambda: [False, False])
for i, m in enumerate(local):
    if m.hour >= bedtime or m.hour < 6:
        T = h[f"T_{zone}"][i]
        if np.isfinite(T):
            key = (m - dt.timedelta(hours=6)).date()
            nights[key][0] |= T <= cold
            nights[key][1] |= T >= warm
print("  ", sum(a and b for a, b in nights.values()), "of", len(nights))

print(f"\nWith nothing running at night, how fast does the {zone} room move? (degrees per hour, from the model)")
for label, out, own, oth in (("a cold night, 30 outside", 30, 68, 68), ("a cool night, 45 outside", 45, 68, 69), ("a mild night, 60 outside", 60, 68, 70), ("a warm night, 75 outside", 75, 69, 72)):
    drift = beta[col["toward outdoors"]] * (out - own) + beta[col["toward outdoors, with wind"]] * (out - own) * 0.5 + beta[col["toward the other floor"]] * (oth - own) + beta[col["always"]] + beta[col["time of day (cos)"]] * 1.0
    print(f"   {label}, room at {own}, the other floor at {oth}: {drift:+.2f}")
