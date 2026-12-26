"""What led up to a bedroom at or above its sleep limit: straight from the records.

    python3 tools/sleep_answers.py <folder> <time zone> <bedroom zone> <other zone> <sleep limit>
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

folder, tz, bedroom, other, limit = Path(sys.argv[1]), ZoneInfo(sys.argv[2]), sys.argv[3], sys.argv[4], float(sys.argv[5])
raw = load_raw(folder / "raw.jsonl")
outdoor = Hourly(next(v for k, v in json.load((folder / "outdoor_hourly.json").open()).items() if k.endswith("temperature")))
room = Steps(raw[f"sensor.{bedroom}_temperature"])
own, others = spans(raw[f"climate.{bedroom}"]), spans(raw[f"climate.{other}"])
starts = {id(s): [x[0] for x in s] for s in (own, others)}


def span_at(history, ts):
    i = bisect.bisect_right(starts[id(history)], ts) - 1
    return history[i] if i >= 0 and history[i][1] > ts else None


def ran(history, what, since, until):
    """Hours of heating or cooling between two moments."""
    i = max(0, bisect.bisect_right(starts[id(history)], since) - 1)
    total = 0.0
    while i < len(history) and history[i][0] < until:
        s = history[i]
        if action(s) == what:
            total += max(0.0, min(s[1], until) - max(s[0], since))
        i += 1
    return total / 3600


per = collections.defaultdict(lambda: collections.defaultdict(list))
t = room.times[0] - room.times[0] % 600
while t < room.times[-1]:
    moment = dt.datetime.fromtimestamp(t, tz)
    if moment.hour >= 22 or moment.hour < 6:
        value, s = room.between(t), span_at(own, t)
        if value is not None and value >= limit and s is not None:
            p = per[(moment - dt.timedelta(hours=6)).strftime("%Y-%m")]
            a = s[3]
            p["n"].append(1)
            p["mode"].append(s[2])
            p["cooling now"].append(action(s) == "cooling")
            p["own heat, 2 h before"].append(ran(own, "heating", t - 7200, t) > 0.05)
            p["other heat, 3 h before"].append(ran(others, "heating", t - 10800, t) > 0.05)
            top = a.get("target_temp_high") if s[2] == "heat_cool" else a.get("temperature") if s[2] == "cool" else None
            low = a.get("target_temp_low") if s[2] == "heat_cool" else a.get("temperature") if s[2] == "heat" else None
            if top is not None:
                p["cool to"].append(top)
            if low is not None:
                p["heat to"].append(low)
            o = outdoor.at(t)
            if o is not None:
                p["outdoor"].append(o)
    t += 600
share = lambda xs: f"{100 * sum(xs) / len(xs):3.0f}%" if xs else "  - "
mid = lambda xs: f"{statistics.median(xs):5.1f}" if xs else "   - "
print(f"While the {bedroom} room was at or above {limit:g} at night:")
print("  month    hours  cooling  own heat   other heat   mode mostly   cool to  heat to  outdoor")
print("                  running  2 h before 3 h before                 (median) (median) (median)")
for m, p in sorted(per.items()):
    modes = collections.Counter(p["mode"]).most_common(1)[0][0]
    print(f"  {m}  {len(p['n']) / 6:5.0f}  {share(p['cooling now'])}     {share(p['own heat, 2 h before'])}       {share(p['other heat, 3 h before'])}       {modes:10s}   {mid(p['cool to'])}    {mid(p['heat to'])}    {mid(p['outdoor'])}")

# summer evenings: when does the room get under the limit, and how fast does the cooling pull it down?
print("Evenings: the room at 20:00, 22:00 and midnight, the time it first went under the limit after 20:00, and the cooling's pull")
by = collections.defaultdict(lambda: collections.defaultdict(list))
day = dt.datetime.fromtimestamp(room.times[0], tz).date()
end = dt.datetime.fromtimestamp(room.times[-1], tz).date()
while day < end:
    at = lambda h, m=0: dt.datetime.combine(day, dt.time(h % 24, m), tz).timestamp() + (86400 if h >= 24 else 0)
    v20, v22, v24 = room.between(at(20)), room.between(at(22)), room.between(at(24))
    b = by[day.strftime("%Y-%m")]
    if None not in (v20, v22, v24):
        b["20"].append(v20); b["22"].append(v22); b["24"].append(v24)
        under = next((k for k in range(0, 10 * 6) if (room.between(at(20) + k * 600) or 99) < limit), None)
        b["under"].append(under / 6 if under is not None else None)
        hours = ran(own, "cooling", at(20), at(24))
        b["cooling h"].append(hours)
        if hours >= 3.0:  # the cooling ran three of the four hours: its pull with the evening's heat against it
            b["pull"].append((v20 - v24) / 4)
    day += dt.timedelta(days=1)
print("  month    at 20:00  at 22:00  at 0:00   under the limit by (median)   nights never under by 06:00   cooling 20-24 h   pull, degrees per hour")
for m, b in sorted(by.items()):
    if not b["20"]:
        continue
    reached = [u for u in b["under"] if u is not None]
    clock = "      -" if not reached else (lambda h: f"{int(20 + h) % 24:02d}:{int(h % 1 * 60):02d}")(statistics.median(reached))
    print(f"  {m}   {statistics.mean(b['20']):5.1f}    {statistics.mean(b['22']):5.1f}    {statistics.mean(b['24']):5.1f}     {clock:>8s}                    {sum(u is None for u in b['under']):3d} of {len(b['under']):2d}              {statistics.mean(b['cooling h']):4.1f}          {mid(b['pull'])} ({len(b['pull'])} evenings)")
