"""The guard: what may be sent to a real thermostat and what is refused.

    python3 tests/test_guard.py
"""

import importlib.util
import pathlib
import sys

path = pathlib.Path(__file__).resolve().parents[1] / "custom_components/hvac/guard.py"
spec = importlib.util.spec_from_file_location("guard", path)
g = importlib.util.module_from_spec(spec)
sys.modules["guard"] = g
spec.loader.exec_module(g)

failed = []


def ok(condition, text):
    print(("PASS " if condition else "FAIL ") + text)
    if not condition:
        failed.append(text)


def refused(service, **data):
    """The reason a command is refused, or None when it may be sent."""
    try:
        g.check(NEST, service, data)
    except g.Refused as no:
        return no.reason
    return None


NEST = g.Thermostat(("heat", "cool", "heat_cool", "off"), ("on", "off"), ("none", "eco"), 50.0, 90.0, mode="heat")
AUTO = g.Thermostat(("heat", "cool", "heat_cool", "off"), ("on", "off"), ("none", "eco"), 50.0, 90.0, mode="heat_cool", low=68.0, high=75.0)


def refused(service, thermostat=NEST, **data):
    """The reason a command is refused, or None when it may be sent."""
    try:
        g.check(thermostat, service, data)
    except g.Refused as no:
        return no.reason
    return None


ok(refused("set_hvac_mode", hvac_mode="cool") is None, "1 a mode the thermostat offers is passed on")
ok(refused("set_hvac_mode", hvac_mode="dry") == "mode_not_offered", "2 a mode it doesn't offer is refused")
ok(refused("set_temperature", temperature=70) is None, "3 a temperature within its range is passed on")
ok(refused("set_temperature", temperature=49.5) == "too_low" and refused("set_temperature", temperature=90.5) == "too_high",
   "4 a temperature outside its range is refused, on either side")
ok(refused("set_temperature", temperature=50) is None and refused("set_temperature", temperature=90) is None, "5 the ends of the range are inside it")
ok(refused("set_temperature", AUTO, target_temp_low=68, target_temp_high=75) is None, "6 a range is passed on to a thermostat that is in heat/cool")
ok(refused("set_temperature", AUTO, target_temp_low=76, target_temp_high=75) == "low_above_high", "7 heating above cooling is refused")
ok(refused("set_temperature", AUTO, target_temp_low=68, target_temp_high=95) == "too_high", "8 a range with one end outside is refused whole")
ok(refused("set_temperature", temperature=float("nan")) == "not_a_temperature" and refused("set_temperature", temperature="70") == "not_a_temperature"
   and refused("set_temperature", temperature=True) == "not_a_temperature", "9 what is no number is no temperature")
ok(refused("set_temperature", hvac_mode="cool") == "no_temperature", "10 a temperature command without a temperature is refused")
ok(refused("set_temperature", temperature=70, hvac_mode="dry") == "mode_not_offered", "11 ... and so is one with a mode it doesn't offer")
ok(refused("set_fan_mode", fan_mode="on") is None and refused("set_fan_mode", fan_mode="turbo") == "fan_mode_not_offered", "12 fan modes")
ok(refused("set_preset_mode", preset_mode="eco") is None and refused("set_preset_mode", preset_mode="party") == "preset_not_offered", "13 presets")
ok(refused("turn_off") is None and refused("turn_on") is None, "14 on and off are passed on")
ok(refused("set_humidity", humidity=40) == "unknown_command", "15 a command that isn't one of the six is refused")
ok(refused("set_hvac_mode", hvac_mode="cool", entity_id="climate.other") == "unknown_field" and refused("turn_off", entity_id="climate.other") == "unknown_field"
   and refused("set_temperature", temperature=70, bogus=1) == "unknown_field", "15b anything extra in a command is refused, and named as what it is")
ok(refused("set_hvac_mode") == "missing_field", "15c a command without what it is about is refused")
# from the second review, 2026-12-24
ok(refused("set_temperature", temperature=500) == "too_high" and refused("set_temperature", temperature=-40) == "too_low",
   "16 there is always a range: 500 degrees is never passed on")
ok(refused("set_temperature", AUTO, temperature=70, target_temp_low=65, target_temp_high=75) == "single_and_range", "17 one temperature and a range together are refused")
ok(refused("set_temperature", AUTO, target_temp_low=89) == "low_above_high", "18 moving only the heating end above the cooling end it has (75) is refused")
ok(refused("set_temperature", AUTO, target_temp_high=60) == "low_above_high" and refused("set_temperature", AUTO, target_temp_high=72) is None,
   "19 ... and the same for the cooling end alone")
ok(refused("set_temperature", target_temp_low=68, target_temp_high=75) == "needs_one_temperature", "20 a range for a thermostat in heat is refused")
ok(refused("set_temperature", hvac_mode="heat", target_temp_low=68) == "needs_one_temperature", "21 ... also when the mode comes with the command")
ok(refused("set_temperature", AUTO, temperature=70) == "needs_a_range" and refused("set_temperature", hvac_mode="heat_cool", temperature=70) == "needs_a_range",
   "22 one temperature for heat/cool is refused")
ok(refused("set_temperature", AUTO, temperature=70, hvac_mode="heat") is None and refused("set_temperature", target_temp_low=68, target_temp_high=75, hvac_mode="heat_cool") is None,
   "23 the mode that comes with a command is the one its temperatures are for")
ok(refused("set_temperature", AUTO, target_temp_low=70, target_temp_high=70) is None, "24 both ends on the same temperature is left to the thermostat")
ok(refused("set_temperature", temperature=70, hvac_mode="off") == "off_with_temperature" and refused("set_hvac_mode", hvac_mode="off") is None,
   "25 switching off together with a temperature is refused; switching off alone is passed on")
IS_OFF = g.Thermostat(("heat", "cool", "heat_cool", "off"), ("on", "off"), ("none", "eco"), 50.0, 90.0, mode="off")
ok(refused("set_temperature", IS_OFF, temperature=70) == "off_with_temperature" and refused("set_temperature", IS_OFF, temperature=70, hvac_mode="heat") is None
   and refused("set_hvac_mode", IS_OFF, hvac_mode="heat") is None,
   "26 a thermostat that is off takes no temperature, unless the command also switches it on")

COLD_OUT = g.Thermostat(("heat", "cool", "heat_cool", "off"), ("on", "off"), ("none", "eco"), 50.0, 90.0, mode="heat", forbidden=("cool",))
ok(refused("set_hvac_mode", COLD_OUT, hvac_mode="cool") == "outdoor_limit", "27 cooling is refused while the outdoor limit rules it out, whoever asks")
ok(refused("set_temperature", COLD_OUT, hvac_mode="cool", temperature=72) == "outdoor_limit", "28 ... also when it comes together with a temperature")
ok(refused("set_hvac_mode", COLD_OUT, hvac_mode="heat") is None and refused("set_hvac_mode", COLD_OUT, hvac_mode="off") is None
   and refused("set_temperature", COLD_OUT, temperature=68) is None, "29 ... while heat, off and a temperature are passed on")

OTHER_HEATS = g.Thermostat(("heat", "cool", "heat_cool", "off"), ("on", "off"), ("none", "eco"), 50.0, 90.0, mode="heat", against=(("cool", "Downstairs"),))
try:
    g.check(OTHER_HEATS, "set_hvac_mode", {"hvac_mode": "cool"})
    ok(False, "30 cool is refused while another zone is heating")
except g.Refused as no:
    ok((no.reason, no.details) == ("other_zone_working", {"mode": "cool", "zone": "Downstairs"}), "30 cool is refused while another zone is heating, and the refusal names that zone")
ok(refused("set_hvac_mode", OTHER_HEATS, hvac_mode="heat") is None and refused("set_hvac_mode", OTHER_HEATS, hvac_mode="off") is None
   and refused("set_temperature", OTHER_HEATS, temperature=68) is None, "31 ... while heat, off and a temperature are passed on")

IDLE_IN_COOL = g.Thermostat(("heat", "cool", "off"), ("on", "off"), ("none", "eco"), 50.0, 90.0, mode="cool", against=(("cool", "Downstairs"),), room=72.0)
ok(refused("set_temperature", IDLE_IN_COOL, temperature=68) == "would_work_against" and refused("set_temperature", IDLE_IN_COOL, temperature=72) == "would_work_against",
   "32 a thermostat sitting idle in cool while another zone heats takes no temperature that would start its cooling")
ok(refused("set_temperature", IDLE_IN_COOL, temperature=78) is None, "33 ... but one further from the room is passed on")
ok(refused("set_temperature", g.Thermostat(("heat", "cool", "off"), (), (), 50.0, 90.0, mode="cool", against=(("cool", "Downstairs"),)), temperature=78) == "would_work_against",
   "34 ... and without a reading of the room none is")
IDLE_IN_HEAT = g.Thermostat(("heat", "cool", "off"), (), (), 50.0, 90.0, mode="heat", against=(("heat", "Upstairs"),), room=68.0)
ok(refused("set_temperature", IDLE_IN_HEAT, temperature=70) == "would_work_against" and refused("set_temperature", IDLE_IN_HEAT, temperature=65) is None,
   "35 the same the other way round: no temperature that would start heating while another zone cools")

IN_COOL_COLD_OUT = g.Thermostat(("heat", "cool", "off"), (), (), 50.0, 90.0, mode="cool", forbidden=("cool",), room=68.0)
ok(refused("set_temperature", IN_COOL_COLD_OUT, temperature=65) == "outdoor_limit" and refused("set_temperature", IN_COOL_COLD_OUT, temperature=72) is None,
   "36 below the cooling limit a thermostat that is in cool takes no temperature that would start it, and still takes one that wouldn't")

print("ALL PASS" if not failed else f"{len(failed)} FAILED")
sys.exit(bool(failed))
