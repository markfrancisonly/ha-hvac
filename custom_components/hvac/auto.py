"""Auto: should the house be in heat or in cool?

No Home Assistant in here. The mode is decided once a day from the forecast for the day ahead.
After that it changes only when a room crosses its threshold on the other side, when a person asks
for something, or for the outdoor limits. It changes nothing itself.
"""

from __future__ import annotations

import bisect
from collections import deque
from dataclasses import dataclass, field
from typing import Any

HEAT, COOL = "heat", "cool"
HEATING, COOLING = "heating", "cooling"
OTHER = {HEAT: COOL, COOL: HEAT}
WORK = {HEAT: HEATING, COOL: COOLING}
IDLE = "idle"
GAINING, LOSING, STEADY = "gaining", "losing", "steady"

class Rate:
    """How fast a room's temperature changes in one state: while it heats, while it cools, or left to itself.

    Read all the time, and counted only while the room is in that state. The last rate that was measured
    is kept for the times it is not, with the time it is from.
    """

    def __init__(self, settle: float, shortest: float, longest: float) -> None:
        self._settle = settle  # after the state begins, the room is given this long before readings count
        self._shortest, self._longest = shortest, longest  # a rate needs readings over this long; older ones are dropped
        self._samples: deque[tuple[float, float]] = deque()
        self._from: float | None = None
        self.rate: float | None = None  # degrees an hour: above zero gaining, below zero losing
        self.at: float | None = None  # when that was measured

    def observe(self, now: float, room: float | None, counts: bool) -> None:
        """A reading. counts: the room is in this state right now."""
        if not counts or room is None:
            self._samples.clear()
            self._from = None
            return
        if self._from is None:
            self._from = now
        if now - self._from < self._settle:
            return
        samples = self._samples
        if not samples or now - samples[-1][0] >= 60:
            samples.append((now, room))
        while now - samples[0][0] > self._longest:
            samples.popleft()
        then, was = samples[0]
        if now - then >= self._shortest:
            self.rate, self.at = (room - was) / (now - then) * 3600.0, now


class Rates:
    """A room's rate of change, kept apart for heating, for cooling, and for when nothing in the house runs.

    The last of these is what the room does by itself (the weather, the sun, the people and machines in
    it): whether it is gaining or losing temperature naturally.
    """

    def __init__(self) -> None:
        # settles ten minutes after a system stopped; twenty minutes of readings at least, three hours at most (a
        # thermostat that reads in steps of half a degree Celsius shows a slow drift only over a long while)
        self.idle = Rate(600.0, 1200.0, 10800.0)
        self.heating = Rate(180.0, 600.0, 3600.0)  # a system takes a few minutes to show in the room; ten minutes of readings
        self.cooling = Rate(180.0, 600.0, 3600.0)

    def observe(self, now: float, room: float | None, doing: str | None) -> None:
        """A reading. doing: HEATING or COOLING by this room's own system, IDLE while nothing in the house runs,
        None otherwise (another room's system runs: then this room is neither worked on nor left to itself)."""
        self.idle.observe(now, room, doing == IDLE)
        self.heating.observe(now, room, doing == HEATING)
        self.cooling.observe(now, room, doing == COOLING)

    def naturally(self, now: float, least: float, good_for: float = 10800.0) -> str | None:
        """Gaining, losing or steady by itself, from a rate no older than good_for. None: not known."""
        rate, at = self.idle.rate, self.idle.at
        if rate is None or at is None or now - at > good_for:
            return None
        return GAINING if rate >= least else LOSING if rate <= -least else STEADY


@dataclass(slots=True)
class Zone:
    """One zone as Auto sees it."""

    id: str
    room: float | None
    too_cold: float  # the room needs heating at or below this
    too_warm: float  # and cooling at or above this
    idle_in: str | None = None  # a mode in which its thermostat, as it is set, would not run for this room
    naturally: str | None = None  # what the room does by itself: GAINING, LOSING, STEADY, or None while not known
    set_past: str | None = None  # a mode whose limit the room is held past by its own thermostat, as that is set


@dataclass(slots=True)
class House:
    """What a decision rests on."""

    mode: str
    zones: list[Zone]
    outdoor: float | None
    cooling_limit: float  # no cooling below this outdoor temperature
    back_in: float  # a limit that was passed counts until it is this far behind
    margin: float  # this close to a limit, a room needs help
    held_by: str | None = None  # a person chose this mode at that zone


@dataclass(slots=True)
class Decision:
    mode: str
    reason: str = "stay"
    details: dict[str, str] = field(default_factory=dict)


def needs(zone: Zone, margin: float) -> str | None:
    """HEAT, COOL or nothing: where the room is between too cold and too warm."""
    if zone.room is None:
        return None
    wants = HEAT if zone.room <= zone.too_cold + margin else COOL if zone.room >= zone.too_warm - margin else None
    # A mode in which its own thermostat wouldn't run for the room does nothing for it: it is not needed,
    # and must not keep the house from a room the other mode would help.
    return None if wants == zone.idle_in else wants


def target_side(room: float | None, target: float, margin: float) -> str | None:
    """Which side of a temperature a person asked for is the room on?"""
    if room is None:
        return None
    if room >= target + margin:
        return COOL
    if room <= target - margin:
        return HEAT
    return None


def allowed(house: House, mode: str) -> bool:
    """The outdoor limit: may the house be in this mode at all right now? Only cooling has one, for the compressor."""
    if mode != COOL or house.outdoor is None:
        return True  # heating is never ruled out; with nothing to judge by, cooling is as on a plain thermostat
    return house.outdoor >= house.cooling_limit + (0 if house.mode == COOL else house.back_in)


def shown(reading: float, against: float) -> str:
    """A reading for a sentence: in whole degrees, unless that would read the same as the limit it stands next to."""
    whole = f"{reading:.0f}"
    return whole if whole != f"{against:g}" else f"{reading:.1f}"


def limit(house: House) -> Decision | None:
    """The outdoor limit holds all the time: a house that cools when it is too cold outdoors for that goes to heat."""
    if allowed(house, house.mode):
        return None
    return Decision(HEAT, "change_outdoor_limit", {"outdoor": shown(house.outdoor, house.cooling_limit), "limit": f"{house.cooling_limit:g}"})


def plan(house: House, outlook: float | None, cool_from: float, edge: float) -> Decision:
    """The mode for the day, decided once a day from the forecast.

    outlook is the forecast outdoor temperature averaged over the day ahead. At or above cool_from the
    house cools, below it the house heats. Within edge of that line it stays in the mode it is in: a
    forecast that close doesn't justify a change, and the house must not teeter. Without a forecast
    nothing is decided: then only the rooms change the mode (switchover).

    A decision that names a mode (its reason is not "stay") is where the house belongs that day, also
    when it is in that mode already. Whether the outdoor limit allows the mode right now is not looked
    at here: what is decided waits for it. "stay" means no more than that: nothing is to be done.
    """
    wanted = None
    if outlook is not None and outlook >= cool_from + edge:
        wanted = Decision(COOL, "change_forecast", {"outlook": f"{outlook:.0f}"})
    elif outlook is not None and outlook <= cool_from - edge:
        wanted = Decision(HEAT, "change_forecast", {"outlook": f"{outlook:.0f}"})
    return Decision(house.mode) if wanted is None or house.held_by is not None else wanted


@dataclass(slots=True)
class Response:
    """How a room's own rate of change follows the weather, learned from the room itself.

    While nothing in the house runs, a room changes by: per_degree x (outdoor - room) + gain, in degrees an
    hour. per_degree is how fast it follows the weather; gain is what the sun, the people and the machines
    in it add. Both are fitted to what was measured, as a straight line through the readings.
    """

    count: int = 0
    sum_x: float = 0.0  # x: outdoor minus room, when a rate was measured
    sum_y: float = 0.0  # y: that rate
    sum_xx: float = 0.0
    sum_xy: float = 0.0
    lowest: float | None = None  # the range of x that was seen
    highest: float | None = None

    def add(self, difference: float, rate: float) -> None:
        self.count += 1
        self.sum_x += difference
        self.sum_y += rate
        self.sum_xx += difference * difference
        self.sum_xy += difference * rate
        self.lowest = difference if self.lowest is None else min(self.lowest, difference)
        self.highest = difference if self.highest is None else max(self.highest, difference)

    def fit(self, least_count: int, least_range: float) -> tuple[float, float] | None:
        """(per_degree, gain), or None while too little was measured or over too narrow a range of weather."""
        if self.count < least_count or self.lowest is None or self.highest - self.lowest < least_range:
            return None
        spread = self.count * self.sum_xx - self.sum_x * self.sum_x
        if spread <= 0:
            return None
        per_degree = (self.count * self.sum_xy - self.sum_x * self.sum_y) / spread
        if per_degree <= 0:
            return None  # a room that would run away from the weather: the readings don't describe it yet
        return per_degree, (self.sum_y - per_degree * self.sum_x) / self.count


def learned(
    spans: dict[str, list[Any]], rooms: dict[str, Any], outdoor: Any, start: float, end: float, step: float = 300.0
) -> dict[str, Response]:
    """How each room follows the weather by itself, from the records.

    The records are gone through as the house was lived in: each room's rate of change is measured
    while nothing in the house ran (Rates), and every half hour such a rate is noted with how much colder
    or warmer it was outside than in the room. spans: each zone's thermostat over time (start, action);
    rooms and outdoor: readings over time (findings.Series).
    """
    def lookup(times: list[float], values: list[Any]) -> Any:
        def at(ts: float) -> Any:
            i = bisect.bisect_right(times, ts) - 1
            return values[i] if i >= 0 else None

        return at

    doing = {zone: lookup([s.start for s in parts], [s.action for s in parts]) for zone, parts in spans.items()}
    # a room that didn't change shows its last reading: no change is a reading too
    room = {zone: lookup(series.times, series.values) for zone, series in rooms.items()}
    rates = {zone: Rates() for zone in spans}
    found = {zone: Response() for zone in spans}
    noted = dict.fromkeys(spans, 0.0)
    ts = start
    while ts <= end:
        acts = {zone: doing[zone](ts) for zone in spans}
        running = any(act in (HEATING, COOLING) for act in acts.values())
        outside = outdoor.at(ts)
        for zone in spans:
            reading = room[zone](ts) if zone in room and acts[zone] is not None else None
            state = acts[zone] if acts[zone] in (HEATING, COOLING) else None if running else IDLE
            rates[zone].observe(ts, reading, state)
            idle = rates[zone].idle
            if idle.at == ts and ts - noted[zone] >= 1800 and outside is not None and reading is not None:
                found[zone].add(outside - reading, idle.rate)
                noted[zone] = ts
        ts += step
    return found


def course(room: float, outdoor: list[float], per_degree: float, gain: float) -> list[float]:
    """Where a room's temperature goes hour by hour with nothing running, for these outdoor temperatures."""
    out = []
    for outside in outdoor:
        room += per_degree * (outside - room) + gain
        out.append(room)
    return out


def day_ahead(house: House, courses: dict[str, list[tuple[float, float, float]]]) -> Decision | None:
    """The mode for the day from what the rooms would do by themselves.

    courses: for each zone, hour by hour, (the room's temperature with nothing running, the temperature
    at or below which it needs heating, the temperature at or above which it needs cooling). The first
    of these any room would reach decides: a room that would need cooling first makes it a day for
    cooling, one that would need heating first a day for heating. None when no room would reach either:
    then the house stays as it is. Never against a mode a person holds.
    """
    first: tuple[int, str, str, float] | None = None
    for zone_id, hours in courses.items():
        for hour, (room, heat_at, cool_at) in enumerate(hours):
            reached = (COOL, cool_at) if room >= cool_at else (HEAT, heat_at) if room <= heat_at else None
            if reached is not None:
                if first is None or hour < first[0]:
                    first = (hour, zone_id, *reached)
                break
    if first is None or house.held_by is not None:
        return None
    hour, zone_id, mode, line = first
    return Decision(mode, "change_predicted", {"zone": zone_id, "limit": f"{line:.0f}", "hours": str(hour + 1)})


def asked(house: House) -> dict[str, str]:
    """Every room that is at its limit on the other side, and what comes of it: "asks", or why it does not.

    "set_there": its own thermostat holds it there, as that is set: that is where a person wanted it.
    "going_back": it is on its way back by itself: too warm and coming down, or too cold and coming up.
    One pass says both what is done and why, so that a room that is left alone is never left without a reason.
    """
    other = OTHER[house.mode]
    back = LOSING if other == COOL else GAINING  # on its way back by itself from the limit that asks for the other mode
    out: dict[str, str] = {}
    for zone in house.zones:
        if needs(zone, house.margin) != other:
            continue
        if zone.set_past == other:
            out[zone.id] = "set_there"
        elif zone.naturally == back:
            out[zone.id] = "going_back"
        else:
            out[zone.id] = "asks"
    return out


def switchover(house: House) -> Decision | None:
    """After the day's decision the mode changes only for a room: one at its comfort limit on the other side.

    Heat and cool must never take turns, whatever is known or not known about the rooms. Three things see
    to that, and none of them is an estimate:
    - the limits lie apart: the readings that call for a change one way never call for the change back;
    - a room that needs the mode the house is in keeps the house there, always;
    - a room that its own thermostat holds past a limit, as that is set, asks for nothing: that is where
      a person wanted it. Nor does a room for which the other mode would do nothing, because its
      thermostat, as it was last set for that mode, would not run for it.
    What a room does by itself (gaining or losing temperature) is only ever a reason not to change: a
    room that is too warm and coming down, or too cold and coming up, is left to it. Where that isn't
    known, or is wrong, the limits decide alone.
    """
    asking = next((zone_id for zone_id, what in asked(house).items() if what == "asks"), None)
    if asking is None or house.held_by is not None or any(needs(zone, house.margin) == house.mode for zone in house.zones):
        return None
    return Decision(OTHER[house.mode], "change_needed", {"zone": asking})
