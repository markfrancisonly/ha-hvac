"""What Auto and control did and why, in plain sentences.

No Home Assistant in here. Keys come from auto.py and control.py.
"""

from __future__ import annotations

_MODE = {"heat": "heating", "cool": "cooling"}

ZONE = {
    "fine": "The room is within its comfort limits.",
    "served": "The house is already set for {doing}.",
    "no_reading": "The room temperature is unavailable.",
    "waits_settling": "Auto is waiting to see if the wall thermostat stays in its new mode.",
    "waits_hold": "Waiting for the hold on {zone} to end before switching to {doing}.",
    "waits_running": "Waiting for {zone} to finish its run before switching to {doing}.",
    "waits_day": "Auto won't switch to {doing} again for a room until bedtime, wake-up or the next daily decision, whichever comes first.",
    "waits_turn": "Waiting for {doing}. The current mode has priority for another {minutes} min.",
    "waits_other_past_limit": "Waiting for {doing}. {zone} has reached a comfort limit and gets priority.",
    "waits_outdoor_limit": "Waiting for the outdoor temperature to change before {doing}. It's {outdoor}° outside and the limit is {limit}°.",
    "waits_going_back": "The room is near its comfort limit and coming back by itself, so Auto isn't switching to {doing}.",
    "set_there": "The room is at its comfort limit because its thermostat is set to {set}°.",
    "set_instead": "It's too cold outside for cooling: {outdoor}° outside and the limit is {limit}°. Heat is set to {set}° instead.",
    "waits_house_mode": "The house is set to {house}. This room's target of {set}° would need {doing}.",
    "waits_house_mode_for": "The house is set to {house} for {zone}. This room's target of {set}° would need {doing}.",
    "thermostat_waits": "The room is {room}° and {doing} is set to {set}°. The thermostat starts by itself.",
    "too_many_commands": "Auto has paused changes to this thermostat to stay within the hourly command limit.",
    "change_failed": "Waiting for {doing}. Auto couldn't confirm the change on the {zone} thermostat.",
    "on_its_own": "Auto is paused while this thermostat is in Eco or Away mode.",
    "unavailable": "Home Assistant can't reach this thermostat.",
    "temperature_not_taken": "Auto couldn't set the target temperature. It will try again later.",
    "not_following": "This thermostat hasn't confirmed the new mode. Auto will try again later.",
}

HOUSE = {
    "starting": "Auto is checking the thermostats.",
    "stay": "The house is still set to {mode}.",
    "nothing_to_do": "No thermostats are available in Auto.",
    "change_needed": "Auto switched to {doing} for {zone}.",
    "change_outdoor_limit": "Auto switched to {doing} because the outdoor temperature of {outdoor}° crossed the {limit}° limit.",
    "change_forecast": "The forecast called for an average of {outlook}° outside, so Auto switched to {doing}.",
    "change_predicted": "Auto switched to {doing} because it expected {zone} to reach {limit}° within {hours} h.",
    "change_waits": "Auto is waiting for {zone} to finish its run before switching to {doing}.",
    "change_waits_weather": "Auto is waiting for the outdoor temperature to allow {doing}. It's {outdoor}° outside and the limit is {limit}°.",
    "waits_settling": "Auto is waiting to see if the wall thermostat stays in its new mode.",
    "change_asked": "Auto switched to {doing} to match the new setting for {zone}.",
    "change_failed": "Auto couldn't switch the house to {doing}. Check the {zone} thermostat.",
    "failed": "Auto couldn't finish checking the house. Check the thermostat settings and the Home Assistant log.",
}

NOTE = {
    "turned_off": "The {zone} thermostat was turned off.",
    "switched_on": "Auto turned the {zone} thermostat back on for {doing}.",
    "put_back": "The {zone} thermostat was set to {was}. Auto switched it back to {mode}.",
    "temperature_not_taken": "Auto couldn't set the target temperature for {zone}. It will try again later.",
    "did_not_follow": "Auto couldn't confirm that the {zone} thermostat switched to {mode}.",
    "too_many_commands": "Auto delayed a change to the {zone} thermostat to stay within its hourly command limit.",
    "chosen_at_thermostat": "Auto switched the house to {mode} to match the {zone} thermostat.",
    "hold_over": "The mode hold for {zone} reached its time limit.",
    "hold_ended": "The hold on {zone} ended.",
}


def sentence(key: str, details: dict[str, str], names: dict[str, str], table: dict[str, str] = ZONE) -> str:
    """A reason as a sentence; zone ids become names, modes become words."""
    filled = dict(details)
    if "zone" in filled:
        filled["zone"] = names.get(filled["zone"], filled["zone"])
    if filled.get("was") == "heat_cool":
        filled["was"] = "heat/cool"
    if "mode" in filled:
        filled["doing"] = _MODE.get(filled["mode"], filled["mode"])
    try:
        return table.get(key, key).format(**filled)
    except KeyError:
        return key
