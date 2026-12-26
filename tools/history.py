"""Load exported history for the offline models (no Home Assistant needed).

raw.jsonl: one JSON object per line, {"entity": id, "rows": [[iso time, state, attributes?], ...]}.
outdoor_hourly.json: {statistic id: [[start in ms, hourly mean], ...]}.
"""

from __future__ import annotations

import bisect
import datetime as dt
import json
from pathlib import Path

UTC = dt.timezone.utc


def load_raw(path: Path) -> dict[str, list]:
    """Rows per entity, in time order, without the repeats at the seams of the export."""
    out: dict[str, list] = {}
    for line in path.open():
        part = json.loads(line)
        rows = out.setdefault(part["entity"], [])
        for row in part["rows"]:
            row[0] = dt.datetime.fromisoformat(row[0]).timestamp()
            rows.append(row)
    for entity, rows in out.items():
        rows.sort(key=lambda r: r[0])
        kept = []
        for row in rows:
            if kept and row[1:] == kept[-1][1:]:
                continue
            kept.append(row)
        out[entity] = kept
    return out


def number(value) -> float | None:
    try:
        return float(value)
    except (TypeError, ValueError):
        return None


class Hourly:
    """Hourly means (outdoor readings): the value of the hour a moment falls in."""

    def __init__(self, points: list) -> None:
        self.starts = [p[0] / 1000 for p in points]
        self.values = [p[1] for p in points]

    def at(self, ts: float) -> float | None:
        i = bisect.bisect_right(self.starts, ts) - 1
        if i < 0 or ts - self.starts[i] >= 3 * 3600:
            return None
        return self.values[i]


class Steps:
    """A reading that holds until the next one (a sensor's states)."""

    def __init__(self, rows: list, hold: float = 6 * 3600) -> None:
        good = [(r[0], number(r[1])) for r in rows]
        good = [g for g in good if g[1] is not None]
        self.times = [g[0] for g in good]
        self.values = [g[1] for g in good]
        self.hold = hold

    def at(self, ts: float) -> float | None:
        i = bisect.bisect_right(self.times, ts) - 1
        if i < 0 or ts - self.times[i] > self.hold:
            return None
        return self.values[i]

    def between(self, ts: float) -> float | None:
        """Straight line between the readings on either side."""
        i = bisect.bisect_right(self.times, ts) - 1
        if i < 0 or i + 1 >= len(self.times):
            return self.at(ts)
        t0, t1 = self.times[i], self.times[i + 1]
        if t1 - t0 > self.hold:
            return None
        part = (ts - t0) / (t1 - t0)
        return self.values[i] + part * (self.values[i + 1] - self.values[i])


def spans(rows: list) -> list[tuple[float, float, str, dict]]:
    """A thermostat's history as (from, to, mode, attributes)."""
    out = []
    for row, nxt in zip(rows, rows[1:]):
        out.append((row[0], nxt[0], row[1], row[2] if len(row) > 2 else {}))
    return out


def action(span) -> str | None:
    """heating, cooling, idle, or None when the thermostat said nothing."""
    if span[2] in ("unavailable", "unknown"):
        return None
    return span[3].get("hvac_action")
