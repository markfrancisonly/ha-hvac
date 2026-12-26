"""How a room responded to its cooling, by outdoor temperature and humidity. Straight from the records.

    python3 tools/cooling_response.py <folder with raw.jsonl and outdoor_hourly.json> <time zone>

Clock hours are compared: one in which the zone's cooling ran throughout, against one in which nothing
ran in it (nor in the hour before, so that it isn't still coasting). Hours are grouped by the outdoor
temperature, and within that by one thing at a time: the outdoor dew point (how much moisture the air
carries), the part of the day, where the room stood when the hour began, and whether another zone's
cooling ran. What is shown is the change of the room's temperature over the hour: the middle value, the
middle half, and how many hours it rests on. A group with fewer than MIN hours is left open.
"""

from __future__ import annotations

import collections
import datetime as dt
import json
import statistics
import sys
from pathlib import Path
from zoneinfo import ZoneInfo

from history import Hourly, Steps, action, load_raw, spans

MIN = 12  # hours a group needs before anything is said about it
OUTDOOR = ((60, 70), (70, 80), (80, 90), (90, 120))
DEW = ((0, 60, "dry"), (60, 68, "humid"), (68, 100, "very humid"))
PARTS = ((0, 8, "night"), (8, 12, "morning"), (12, 18, "afternoon"), (18, 24, "evening"))
ROOM = ((0, 71, "room under 71"), (71, 74, "room 71 to 74"), (74, 120, "room 74 and up"))

folder, tz = Path(sys.argv[1]), ZoneInfo(sys.argv[2])
raw = load_raw(folder / "raw.jsonl")
weather = json.load((folder / "outdoor_hourly.json").open())
outdoor = Hourly(next(v for k, v in weather.items() if k.endswith("temperature")))
dew = Hourly(next(v for k, v in weather.items() if k.endswith("dew_point")))
zones = sorted(e.split(".")[1] for e in raw if e.startswith("climate."))
history = {z: spans(raw[f"climate.{z}"]) for z in zones}
rooms = {z: Steps(raw[f"sensor.{z}_temperature"], hold=3 * 3600) for z in zones}
damp = {z: Steps(raw[f"sensor.{z}_humidity"]) for z in zones if f"sensor.{z}_humidity" in raw}


def ran(zone: str) -> dict[int, dict[str, float]]:
    """Per clock hour (its start, in seconds): the part of it the zone's system heated, cooled, or said nothing."""
    out: dict[int, dict[str, float]] = collections.defaultdict(lambda: collections.defaultdict(float))
    for start, end, *_ in (s for s in history[zone]):
        what = action((start, end, _[0], _[1])) or "unknown"
        if end - start > 24 * 3600:
            what = "unknown"  # a gap in the records
        t = start
        while t < end:
            hour = int(t // 3600) * 3600
            upto = min(end, hour + 3600)
            out[hour][what] += (upto - t) / 3600
            t = upto
    return out


def group(value: float | None, table) -> tuple | None:
    return next((row for row in table if value is not None and row[0] <= value < row[1]), None)


def middle(values: list[float]) -> str:
    if len(values) < MIN:
        return f"   too few ({len(values):3d} h)      "
    q = statistics.quantiles(values, n=4)
    return f"{statistics.median(values):+5.2f} ({q[0]:+5.2f} to {q[2]:+5.2f}, {len(values):4d} h)"


work = {z: ran(z) for z in zones}
print("Change of the room's temperature over one hour, in degrees: middle value (middle half, hours).")
print("'cooling' = its cooling ran the whole hour. 'idle' = nothing ran in it, in that hour or the one before.\n")
for z in zones:
    other = [o for o in zones if o != z]
    rows = collections.defaultdict(lambda: {"cooling": [], "idle": []})
    moist = collections.defaultdict(lambda: {"cooling": [], "idle": []})
    for hour, parts in sorted(work[z].items()):
        before = work[z].get(hour - 3600, {})
        if parts.get("unknown", 0) > 0.02 or parts.get("heating", 0) > 0 or sum(parts.values()) < 0.98:
            continue
        if parts.get("cooling", 0) >= 0.95:
            kind = "cooling"
        elif parts.get("cooling", 0) == 0 and before.get("cooling", 0) == 0 and before.get("heating", 0) == 0 and sum(before.values()) >= 0.98:
            kind = "idle"
        else:
            continue
        a, b = rooms[z].between(hour), rooms[z].between(hour + 3600)
        out, wet = group(outdoor.at(hour), OUTDOOR), group(dew.at(hour), DEW)
        part, stood = group(dt.datetime.fromtimestamp(hour, tz).hour, PARTS), group(a, ROOM)
        if None in (a, b, out, wet, part, stood):
            continue
        beside = "another zone cooling" if any(work[o].get(hour, {}).get("cooling", 0) >= 0.5 for o in other) else "no other cooling"
        for label in ("all", wet[2], part[2], stood[2], beside):
            rows[(out, label)][kind].append(b - a)
        if z in damp and (h0 := damp[z].at(hour)) is not None and (h1 := damp[z].at(hour + 3600)) is not None:
            moist[wet[2]][kind].append(h1 - h0)
    print(f"{z}")
    print(f"  {'outdoor':8} {'hours with':21} {'cooling':32} {'idle':32} difference")
    for out in OUTDOOR:
        for label in ("all", *(d[2] for d in DEW), *(p[2] for p in PARTS), *(r[2] for r in ROOM), "no other cooling", "another zone cooling"):
            got = rows.get((out, label))
            if got is None:
                continue
            c, i = got["cooling"], got["idle"]
            if len(c) < MIN and len(i) < MIN:
                continue
            gap = f"{statistics.median(c) - statistics.median(i):+5.2f}" if len(c) >= MIN and len(i) >= MIN else "  open"
            print(f"  {out[0]:3d}-{min(out[1], 99):<4d} {label:21} {middle(c)} {middle(i)} {gap}")
    if moist:
        print("  indoor humidity, change over the hour in % points, by outdoor air:")
        for _, _, wet in DEW:
            c, i = moist[wet]["cooling"], moist[wet]["idle"]
            print(f"    {wet:11} cooling {middle(c)}   idle {middle(i)}")
    print()
