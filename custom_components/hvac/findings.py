"""What the records say: plain counting, nothing assumed.

No Home Assistant in here. Times are seconds since the epoch; temperatures are in
whatever unit the caller uses throughout.

Home Assistant records a reading when it changes. So a long stretch without a new
reading means that nothing changed, not that nothing was known: a sensor that was
unavailable is in the records as such, and is given here as a reading of None.
"""

from __future__ import annotations

import bisect
from collections import defaultdict
from collections.abc import Callable, Iterator
from dataclasses import dataclass
import datetime as dt
from statistics import mean, median
from typing import Any

HEATING, COOLING = "heating", "cooling"
OWN_AUTO = "heat_cool"
DAY = 86400.0
GAP = DAY  # a thermostat or sensor that reported nothing at all for longer said nothing in between
STEP = 300.0
SOON_AFTER = 3 * 3600.0
BLIP = 60.0  # out of reach for no longer than this: the run went on
AFTER_HEATING = 2 * 3600.0
MIN_OF_A_DAY = 360.0  # six minutes of heating and of cooling make a day with both
MIN_OF_A_NIGHT = 1800.0  # half an hour at or above the limit makes a night that counts


@dataclass(slots=True)
class Span:
    """A stretch of a thermostat's history during which nothing changed."""

    start: float
    end: float
    mode: str | None  # None: unavailable
    action: str | None  # None: it didn't say
    low: float | None  # what it heats to, where known
    high: float | None  # what it cools to, where known


@dataclass(slots=True)
class Run:
    """A stretch of heating or of cooling, exactly as long as the thermostat said so."""

    start: float
    end: float
    what: str
    resumed: bool = False  # goes on after a moment out of reach: the same run, not a new start


class Series:
    """Readings over time. A reading of None means: unknown from here on."""

    def __init__(self, points: list[tuple[float, float | None]], hold: float = GAP) -> None:
        points = sorted(points, key=lambda p: p[0])
        self.times = [p[0] for p in points]
        self.values = [p[1] for p in points]
        self.hold = hold

    def __bool__(self) -> bool:
        return any(v is not None for v in self.values)

    def at(self, ts: float) -> float | None:
        """The last reading, while it is fresh."""
        i = bisect.bisect_right(self.times, ts) - 1
        if i < 0 or ts - self.times[i] > self.hold:
            return None
        return self.values[i]

    def between(self, ts: float) -> float | None:
        """On the straight line between the readings on either side."""
        i = bisect.bisect_right(self.times, ts) - 1
        if i < 0 or self.values[i] is None:
            return None
        if i + 1 >= len(self.times) or self.values[i + 1] is None:
            return self.at(ts)
        t0, t1 = self.times[i], self.times[i + 1]
        if t1 - t0 > self.hold:
            return None
        return self.values[i] + (ts - t0) / (t1 - t0) * (self.values[i + 1] - self.values[i])


def runs(spans: list[Span]) -> list[Run]:
    """Heating and cooling runs. Idle time is never part of one, however short."""
    out: list[Run] = []
    silent = False  # since the last run, the thermostat has only been out of reach
    for span in spans:
        if span.action in (HEATING, COOLING) and span.end - span.start <= GAP:
            same = bool(out) and out[-1].what == span.action
            if same and span.start - out[-1].end < 1e-6:
                out[-1].end = span.end
            else:
                again = same and silent and span.start - out[-1].end <= BLIP
                out.append(Run(span.start, span.end, span.action, again))
            silent = True
        else:
            silent = silent and span.mode is None
    return out


Local = Callable[[float], dt.datetime]


def _by_day(start: float, end: float, local: Local) -> Iterator[tuple[dt.date, float]]:
    """A stretch of time as (day, seconds) pieces, cut at local midnight."""
    t = start
    while t < end:
        moment = local(t)
        midnight = (moment + dt.timedelta(days=1)).replace(hour=0, minute=0, second=0, microsecond=0)
        stop = min(end, midnight.timestamp())
        if stop <= t:  # never stand still, whatever a clock change does
            stop = end
        yield moment.date(), stop - t
        t = stop


def _hours(seconds: float) -> float:
    return round(seconds / 3600, 1)


def _days_with_both(per_day: dict[dt.date, dict[str, float]]) -> int:
    return sum(d[HEATING] >= MIN_OF_A_DAY and d[COOLING] >= MIN_OF_A_DAY for d in per_day.values())


def zone_findings(
    spans: list[Span],
    room: Series,
    outdoor: Series,
    now: float,
    local: Local,
    cooling_limit: float,
    days: int,
) -> dict[str, Any]:
    """One zone over the last so many days."""
    since = now - days * DAY
    seconds: dict[str, float] = defaultdict(float)
    counted: dict[str, int] = defaultdict(int)
    per_day: dict[dt.date, dict[str, float]] = defaultdict(lambda: defaultdict(float))
    months: dict[str, dict[str, float]] = defaultdict(lambda: defaultdict(float))
    cooler_outside = below_limit = unknown = 0.0
    for run in runs(spans):
        start, end = max(run.start, since), min(run.end, now)
        if end <= start:
            continue
        counted[run.what] += run.start >= since and not run.resumed
        seconds[run.what] += end - start
        for day, piece in _by_day(start, end, local):
            per_day[day][run.what] += piece
            months[day.strftime("%Y-%m")][run.what] += piece
        if run.what != COOLING:
            continue
        t = start
        while t < end:
            step = min(STEP, end - t)
            out, inside = outdoor.at(t), room.at(t)
            if out is None or inside is None:
                unknown += step
            if out is not None:
                if out < cooling_limit:
                    below_limit += step
                    months[local(t).strftime("%Y-%m")]["below_limit"] += step
                if inside is not None and out < inside:
                    cooler_outside += step
            t += step

    own_auto = 0.0
    auto_days: dict[dt.date, dict[str, float]] = defaultdict(lambda: defaultdict(float))
    for span in spans:
        start, end = max(span.start, since), min(span.end, now)
        if span.mode != OWN_AUTO or end <= start or span.end - span.start > GAP:
            continue
        own_auto += end - start
        if span.action in (HEATING, COOLING):
            for day, piece in _by_day(start, end, local):
                auto_days[day][span.action] += piece
    return {
        "reports_action": any(s.action is not None for s in spans),
        "heating_hours": _hours(seconds[HEATING]),
        "cooling_hours": _hours(seconds[COOLING]),
        "heating_runs": counted[HEATING],
        "cooling_runs": counted[COOLING],
        "both_days": _days_with_both(per_day),
        "both_days_in_own_auto": _days_with_both(auto_days),
        "own_auto_hours": _hours(own_auto),
        "cooling_cooler_outside_hours": _hours(cooler_outside),
        "cooling_below_limit_hours": _hours(below_limit),
        "cooling_without_readings_hours": _hours(unknown),
        "by_month": {
            m: {
                "heating_hours": _hours(v[HEATING]),
                "cooling_hours": _hours(v[COOLING]),
                "cooling_below_limit_hours": _hours(v["below_limit"]),
            }
            for m, v in sorted(months.items())
        },
    }


def house_findings(
    zones: dict[str, list[Span]], now: float, local: Local, rest: float, days: int
) -> dict[str, Any]:
    """All zones together over the last so many days: did they work against each other?"""
    since = now - days * DAY
    after = max(SOON_AFTER, rest)
    # with what ended shortly before the period, to judge the first runs in it
    all_runs = {
        name: [r for r in runs(spans) if r.end > since - after and r.start < now]
        for name, spans in zones.items()
    }
    known = all(zones.values())  # with no records for a zone, what the zones did to each other is unknown

    # at the same moment: every run's start and end in order, ends before starts
    edges = sorted(
        (t, opening, name, r.what)
        for name, zone_runs in all_runs.items()
        for r in zone_runs
        for t, opening in ((r.start, 1), (r.end, 0))
    )
    doing: dict[str, str | None] = {}
    opposing = 0.0
    last: float | None = None
    for t, opening, name, what in edges:
        if last is not None and {HEATING, COOLING} <= set(doing.values()):
            opposing += max(0.0, min(t, now) - max(last, since))
        doing[name] = what if opening else None
        last = t

    # one after the other: a run that starts while the opposite runs elsewhere, or after it
    soon = within_3h = started = 0
    for name, zone_runs in all_runs.items():
        others = [r for other, rs in all_runs.items() if other != name for r in rs]
        for run in zone_runs:
            if run.start < since or run.resumed:
                continue
            started += 1
            gaps = [
                max(0.0, run.start - r.end)
                for r in others
                if r.what != run.what and r.start <= run.start and run.start - r.end <= after
            ]
            if gaps:
                within_3h += min(gaps) <= SOON_AFTER
                soon += min(gaps) <= rest

    per_day: dict[dt.date, dict[str, float]] = defaultdict(lambda: defaultdict(float))
    for zone_runs in all_runs.values():
        for run in zone_runs:
            start, end = max(run.start, since), min(run.end, now)
            if end > start:
                for day, piece in _by_day(start, end, local):
                    per_day[day][run.what] += piece
    first = [spans[0].start for spans in zones.values() if spans]
    return {
        "opposing_minutes": round(opposing / 60) if known else None,
        "opposing_starts": soon if known else None,
        "opposing_starts_3h": within_3h if known else None,
        "both_days": _days_with_both(per_day),
        "runs": started,
        # as far back as every zone has records
        "days_of_records": round(min(days, (now - max(first)) / DAY)) if known and first else 0,
    }


def sleep_findings(
    room: Series,
    spans: list[Span],
    now: float,
    local: Local,
    sleep_from: dt.time,
    sleep_to: dt.time,
    limit: float,
    days: int,
) -> dict[str, Any]:
    """A room where people sleep, over the last so many nights, with what its own system did."""
    since = now - days * DAY
    overnight = sleep_from > sleep_to
    nominal = _whole_night(sleep_from, sleep_to)

    def asleep(moment: dt.datetime) -> bool:
        clock = moment.time()
        if overnight:
            return clock >= sleep_from or clock < sleep_to
        return sleep_from <= clock < sleep_to

    def night_of(moment: dt.datetime) -> dt.date:
        """A night belongs to the day it starts on."""
        if overnight and moment.time() < sleep_to:
            return moment.date() - dt.timedelta(days=1)
        return moment.date()

    own = runs(spans)
    cooling_runs = [r for r in own if r.what == COOLING]
    heating_runs = [r for r in own if r.what == HEATING]
    cooling_starts = [r.start for r in cooling_runs]
    heating_starts = [r.start for r in heating_runs]

    def own_system(ts: float) -> tuple[bool, bool]:
        """Cooling at that moment; heating then or in the two hours before."""
        i = bisect.bisect_right(cooling_starts, ts) - 1
        j = bisect.bisect_right(heating_starts, ts) - 1
        return (
            i >= 0 and cooling_runs[i].end > ts,
            j >= 0 and heating_runs[j].end > ts - AFTER_HEATING,
        )

    def new_night() -> dict[str, Any]:
        return {"window": 0.0, "known": 0.0, "above": 0.0, "longest": 0.0, "stretch": 0.0,
                "start": None, "began": None, "under": None, "cooling": 0.0, "heated": 0.0}

    nights: dict[dt.date, dict[str, Any]] = defaultdict(new_night)
    t = since - since % STEP
    while t + STEP <= now:
        moment = local(t)
        if asleep(moment):
            night = nights[night_of(moment)]
            first = night["window"] == 0.0
            night["window"] += STEP
            value = room.between(t + STEP / 2)
            if first:
                night["began"] = t
                night["start"] = room.between(t)  # None when the night's first reading came later
            if value is not None:
                night["known"] += STEP
                if value >= limit:
                    night["above"] += STEP
                    night["stretch"] += STEP
                    night["longest"] = max(night["longest"], night["stretch"])
                    cooling, heated = own_system(t + STEP / 2)
                    night["cooling"] += STEP * cooling
                    night["heated"] += STEP * heated
                else:
                    night["stretch"] = 0.0
                    if night["under"] is None:
                        night["under"] = t
            else:
                night["stretch"] = 0.0  # a stretch is only as long as it is known to be
        t += STEP
    if asleep(local(now)):
        nights.pop(night_of(local(now)), None)  # the night in progress is not over yet
    full = {
        d: n
        for d, n in nights.items()
        if n["window"] >= 0.8 * nominal and n["known"] >= 0.75 * n["window"]
    }
    bad = [n for n in full.values() if n["above"] >= MIN_OF_A_NIGHT]
    began_warm = [n for n in bad if n["start"] is not None and n["start"] >= limit]
    cooled_down = [
        (n["under"] - n["began"]) / 3600 for n in began_warm if n["under"] is not None
    ]
    months: dict[str, dict[str, float]] = defaultdict(lambda: defaultdict(float))
    for day, night in full.items():
        month = months[day.strftime("%Y-%m")]
        month["nights"] += 1
        month["nights_at_or_above"] += night["above"] >= MIN_OF_A_NIGHT
        month["hours_at_or_above"] += night["above"] / 3600
    last = max(full) if full else None
    known_starts = [n["start"] for n in full.values() if n["start"] is not None]
    bad_starts = [n["start"] for n in bad if n["start"] is not None]
    return {
        "nights": len(full),
        "nights_at_or_above": len(bad),
        "hours_at_or_above": _hours(sum(n["above"] for n in full.values())),
        "longest_hours": _hours(max((n["longest"] for n in full.values()), default=0.0)),
        "hours_at_or_above_while_cooling": _hours(sum(n["cooling"] for n in full.values())),
        "hours_at_or_above_after_heating": _hours(sum(n["heated"] for n in full.values())),
        "at_sleep_start": round(mean(known_starts), 1) if known_starts else None,
        "at_sleep_start_on_those_nights": round(mean(bad_starts), 1) if bad_starts else None,
        "nights_started_at_or_above": len(began_warm),
        "hours_until_under": round(median(cooled_down), 1) if cooled_down else None,
        "last_night_hours_at_or_above": _hours(full[last]["above"]) if last else None,
        "by_month": {
            m: {k: round(v, 1) for k, v in sorted(month.items())} for m, month in sorted(months.items())
        },
    }


def _whole_night(sleep_from: dt.time, sleep_to: dt.time) -> float:
    seconds = (
        (sleep_to.hour - sleep_from.hour) * 3600 + (sleep_to.minute - sleep_from.minute) * 60
    ) % DAY
    return seconds or DAY
