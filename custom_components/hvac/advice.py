"""Recommendations in plain sentences, each with the numbers behind it.

No Home Assistant in here. Advice is for people; nothing acts on it.
"""

from __future__ import annotations

from typing import Any


def _n(value: float) -> str:
    return f"{value:g}"


def _hours(value: float) -> str:
    return f"{_n(value)} hour" if value == 1 else f"{_n(value)} hours"


def advice(
    house: dict[str, Any], zones: list[tuple[str, dict[str, Any]]], unit: str, cooling_limit: float, days: int
) -> list[str]:
    """What the last so many days suggest. zones: (name, findings) pairs, with "sleep" where people sleep."""
    out: list[str] = []
    for name, zone in zones:
        sleep = zone.get("sleep")
        if sleep and sleep["nights_at_or_above"] >= 3:
            line = (
                f"{name} was at or above {_n(sleep['limit'])}{unit} for a total of "
                f"{_hours(sleep['hours_at_or_above'])} over {sleep['nights']} nights. "
                f"On {sleep['nights_at_or_above']} nights, it was that warm for at least 30 minutes."
            )
            if sleep["at_sleep_start_on_those_nights"] is not None:
                line += f" The average bedtime temperature on those nights was {_n(sleep['at_sleep_start_on_those_nights'])}{unit}."
            out.append(line)
        if not zone["reports_action"]:
            out.append(
                f"Run times are unavailable for {name}. The thermostat history doesn't show "
                "when the system heated or cooled."
            )
            continue
        if zone["both_days"] >= 2:
            line = f"{name} used both heating and cooling on {zone['both_days']} of the past {days} days."
            if zone["both_days_in_own_auto"] >= 1:
                line += f" On {zone['both_days_in_own_auto']} of those days, both ran with the thermostat set to heat/cool."
            out.append(line)
        if zone["cooling_below_limit_hours"] >= 1:
            out.append(
                f"Check the cooling settings for {name}. The air conditioner ran for "
                f"{_hours(zone['cooling_below_limit_hours'])} when it was below {_n(cooling_limit)}{unit} outside."
            )
        elif zone["cooling_cooler_outside_hours"] >= 5:
            out.append(
                f"The air conditioner for {name} ran for {_hours(zone['cooling_cooler_outside_hours'])} "
                f"in the past {days} days while it was cooler outside than inside."
            )
    if (house["opposing_minutes"] or 0) >= 5:
        out.append(
            f"Check the schedules for your zones. In the past {days} days, one zone heated while another "
            f"cooled for a total of {house['opposing_minutes']} minutes."
        )
    if (house["opposing_starts"] or 0) >= 2:
        out.append(
            f"In the past {days} days, {house['opposing_starts']} heating or cooling runs started while "
            "another zone was doing the opposite or before the rest period ended."
        )
    return out
