"""First answers straight from the records: no model, nothing assumed.

    python3 tools/first_answers.py <folder with raw.jsonl and outdoor_hourly.json> <time zone> <bedroom zone> <sleep limit>
"""

from __future__ import annotations

import collections
import datetime as dt
import json
import sys
from pathlib import Path
from zoneinfo import ZoneInfo

from history import Hourly, Steps, action, load_raw, spans

folder, tz, bedroom, limit = Path(sys.argv[1]), ZoneInfo(sys.argv[2]), sys.argv[3], float(sys.argv[4])
raw = load_raw(folder / "raw.jsonl")
outdoor = Hourly(next(v for k, v in json.load((folder / "outdoor_hourly.json").open()).items() if k.endswith("temperature")))
zones = sorted(e.split(".")[1] for e in raw if e.startswith("climate."))
history = {z: spans(raw[f"climate.{z}"]) for z in zones}
local = lambda ts: dt.datetime.fromtimestamp(ts, tz)
month = lambda ts: local(ts).strftime("%Y-%m")

# 1. what each system did, per month
hours = collections.defaultdict(float)
modes = collections.defaultdict(float)
for z in zones:
    for span in history[z]:
        length = (span[1] - span[0]) / 3600
        if length > 24:
            continue  # a gap in the records
        modes[(z, span[2])] += length
        if action(span) in ("heating", "cooling"):
            hours[(month(span[0]), z, action(span))] += length
print("Hours per month (heating / cooling):")
print("  month    " + "".join(f"{z:>22}" for z in zones))
for m in sorted({k[0] for k in hours}):
    print(f"  {m}  " + "".join(f"{hours[(m, z, 'heating')]:10.0f} /{hours[(m, z, 'cooling')]:6.0f}    " for z in zones))
print("Hours in each mode over the year:", {f"{z} {m}": round(h) for (z, m), h in sorted(modes.items()) if h >= 1})

# 2. opposing work: at the same moment, and one after the other
events = sorted((t, z, i, edge) for z in zones for i, s in enumerate(history[z]) for t, edge in ((s[0], 1), (s[1], 0)))
now = {z: None for z in zones}
both = collections.defaultdict(float)
last = None
for t, z, i, edge in events:
    if last is not None and t > last:
        acts = {now[x] for x in zones}
        if {"heating", "cooling"} <= acts and t - last < 6 * 3600:
            both[month(last)] += (t - last) / 60
    if edge:
        now[z] = action(history[z][i])
    last = t
print("Minutes with one floor heating while the other cooled:", {m: round(v) for m, v in sorted(both.items())} or "none")

runs = {z: [] for z in zones}  # (start, end, what)
for z in zones:
    cur = None
    for s in history[z]:
        a = action(s)
        if cur and (a != cur[2] or s[0] - cur[1] > 60):
            runs[z].append(tuple(cur))
            cur = None
        if a in ("heating", "cooling"):
            cur = [s[0], s[1], a] if cur is None else [cur[0], s[1], a]
    if cur:
        runs[z].append(tuple(cur))
print("Runs over the year:", {f"{z} {a}": sum(1 for r in runs[z] if r[2] == a) for z in zones for a in ("heating", "cooling")})
after = collections.Counter()
for z in zones:
    others = [r for o in zones if o != z for r in runs[o]]
    for start, end, what in runs[z]:
        opposite = "heating" if what == "cooling" else "cooling"
        gaps = [start - r[1] for r in others if r[2] == opposite and r[1] <= start and start - r[1] <= 3 * 3600]
        overlap = any(r[2] == opposite and r[0] < start < r[1] for r in others)
        for label, top in (("within 30 min", 1800), ("within 1 h", 3600), ("within 3 h", 10800)):
            if overlap or (gaps and min(gaps) <= top):
                after[(z, what, label)] += 1
print("Runs that started while, or soon after, the other floor did the opposite:")
for (z, what, label), n in sorted(after.items()):
    print(f"  {z} {what} {label}: {n}")

days = collections.defaultdict(lambda: collections.defaultdict(float))
for z in zones:
    for start, end, what in runs[z]:
        days[local(start).date()][(z, what)] += (end - start) / 3600
mixed = collections.Counter()
own = collections.Counter()
for day, d in days.items():
    heat = sum(v for (z, w), v in d.items() if w == "heating")
    cool = sum(v for (z, w), v in d.items() if w == "cooling")
    if heat >= 0.1 and cool >= 0.1:
        mixed[day.strftime("%Y-%m")] += 1
    for z in zones:
        if d[(z, "heating")] >= 0.1 and d[(z, "cooling")] >= 0.1:
            own[z] += 1
print("Days on which the house both heated and cooled, per month:", dict(sorted(mixed.items())), "total", sum(mixed.values()))
print("Days on which one floor's own system did both:", dict(own))

# 3. cooling while it was cold outside
cold = collections.defaultdict(float)
for z in zones:
    for start, end, what in runs[z]:
        if what != "cooling":
            continue
        t = start
        while t < end:
            step = min(300, end - t)
            o = outdoor.at(t)
            if o is not None:
                for top in (55, 60, 65):
                    if o < top:
                        cold[(z, top)] += step / 3600
            t += step
print("Hours of cooling while it was colder outside than 55 / 60 / 65:", {z: [round(cold[(z, top)], 1) for top in (55, 60, 65)] for z in zones})

# 4. sleep: the bedroom at or above its limit between 22:00 and 06:00
room = Steps(raw[f"sensor.{bedroom}_temperature"])
nights = collections.defaultdict(lambda: [0.0, 0.0, None, 0.0])  # hours at or above, longest stretch, at 22:00, hours known
t = room.times[0] - room.times[0] % 300
stretch = 0.0
while t < room.times[-1]:
    moment = local(t)
    if moment.hour >= 22 or moment.hour < 6:
        night = (moment - dt.timedelta(hours=6)).date()
        value = room.between(t)
        if value is not None:
            n = nights[night]
            n[3] += 1 / 12
            if moment.hour == 22 and moment.minute == 0:
                n[2] = value
            if value >= limit:
                n[0] += 1 / 12
                stretch += 1 / 12
                n[1] = max(n[1], stretch)
            else:
                stretch = 0.0
    else:
        stretch = 0.0
    t += 300
print(f"Nights (22:00 to 06:00) with the {bedroom} room at or above {limit:g}:")
per = collections.defaultdict(lambda: [0, 0, 0.0, 0.0, 0])
for night, (above, longest, at22, known) in nights.items():
    if known < 6:
        continue
    p = per[night.strftime("%Y-%m")]
    p[0] += 1
    p[1] += above >= 0.5
    p[2] += above
    if at22 is not None:
        p[3] += at22
        p[4] += 1
print("  month    nights  with 30 min or more   hours in all   at 22:00 on average")
for m, (n, bad, hrs, s22, n22) in sorted(per.items()):
    print(f"  {m}  {n:5d}  {bad:12d}  {hrs:16.0f}  {s22 / n22 if n22 else float('nan'):16.1f}")
