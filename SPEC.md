# HVAC: design

Whole-house heating and cooling for Home Assistant. The README says how to use it. This
says what it does and why, for whoever works on the code.

## Priorities

1. **Fail-safe.** Never heating in one zone while another cools. Nothing sent that the
   equipment should not get. When in doubt, less is done, not more.
2. **Comfort.** A room outside its limits gets help. What a person asks for is done at once.
3. **Efficiency.** After those two.

## Parts

- **Real thermostat**: an existing `climate` entity of any brand, with heat, cool and off and
  one target temperature. It stays as smart as it is: its schedule, its app and its own
  protections keep working. The one thing it is never asked for is its own automatic mode.
- **Zone**: one real thermostat and what the house knows about it: a name, a floor, comfort
  limits, and sleep hours with their own limits where people sleep there.
- **Virtual thermostat**: one per zone. It is what people use, on dashboards, by voice and in
  automations. It measures nothing: the room temperature it shows is the real thermostat's.
- **The house**: all zones, the outdoor temperature and the forecast. It decides the mode.
  One part of the code (`control.py`) is the only writer of a real thermostat.

Room temperatures come from the real thermostat's own device: its temperature sensor where
it has one, else the thermostat's reading.

## The rules

1. **One mode for the house**: Heat or Cool. Every zone's thermostat is put in that mode and
   keeps its own target. A thermostat in the same mode as the others cannot work against them.
2. **A temperature set on a virtual thermostat is where the room is wanted, and it does not
   wait.** Below the room it needs cooling, above it heating, and the house changes mode for
   it right then if it has to. Within half a degree of the room it changes nothing but the
   target. It ends a hold when it needs the other mode. It is kept until the thermostat's own
   schedule, or somebody at the thermostat, sets another.
3. **Auto, Heat, Cool and Off on a virtual thermostat.** Heat or Cool is a hold: the house
   goes to that mode and stays there. A hold is a person's and temporary. It ends at that
   thermostat's next schedule step, when its target is changed at the thermostat, when Auto
   or Off is chosen there, when another mode is chosen anywhere, when the weather rules the
   mode out, and after a day at the latest. Auto is a command, not a mode: it releases a hold
   made in that zone and has the house look again. Nothing Auto does by itself makes a hold.
4. **At the thermostat on the wall** a temperature is left alone: it is for the mode the
   thermostat is in, and it ends a temperature asked earlier on the virtual thermostat. Heat
   or Cool chosen there counts once it has stood for half a minute; the house follows, with
   no hold. Where the house cannot follow, and when the thermostat's own automatic mode is
   chosen, the thermostat is put back in the house's mode.
5. **Off is the wrong mode, for a while.** A thermostat that is switched off stays off until
   a temperature is set on its virtual thermostat, its room reaches a comfort limit, or the
   house changes mode; that holds when every thermostat is off as well. When Auto switches
   one on it says so, through the notify service that is set or as a notification in Home
   Assistant. To take a zone out for good, disable its virtual thermostat. Its system is
   still seen, so nothing is started against it.
6. **The mode for the day is decided once**, at the decision time (09:00 unless set). Where
   the house has learned what its rooms do by themselves, their course over the next day is
   worked out from the forecast, and the mode is the one a room will need first. Until then
   the forecast average for the day decides, against a fixed line. With no forecast there is
   no decision that day. It is carried out once, waits for a running system and for the
   outdoor limit, and is dropped when a room or a person needs the present mode, or when it
   still waits as people go to sleep.
7. **A room at its comfort limit changes the mode**, at any time of day, when all of this
   holds: no room needs the present mode and nobody is still waiting for a temperature they
   asked for in it; nothing is held; no system is running; the wait after the last run or
   change of mode has passed; the room is not already going back by itself; its thermostat
   is not set to hold it at that limit; and the house has not yet changed to that mode for a
   room in this part of the day. The parts begin at the day's decision, at bedtime and at
   waking. That count is what makes heating and cooling taking turns impossible: once each way
   in a part of the day, so the night always has its own.
8. **The weather rules out cooling only.** Below the outdoor limit for cooling nobody gets
   Cool, and a house that is cooling goes to Heat, at any time. Cooling comes back two
   degrees above the limit. Heating has no such limit.
9. **Changing the mode** is one thermostat at a time: its mode, wait until it shows that
   mode, then its temperature. One that did not follow lately goes first, one whose system
   is running next, the one a person asked at last. If one does not follow, those that
   changed go back. A change is not begun unless every thermostat can still be sent what it
   takes within its commands for the hour.

## What is never sent

Every command to a real thermostat passes one guard (`guard.py`), separate from what decides.
It refuses the thermostat's own automatic mode, a temperature outside 45 to 95 °F (7 to
35 °C) or outside the thermostat's own range, cooling below the outdoor limit, and a mode or
a temperature that would start a system against one that is running in a zone the house
cannot switch. A thermostat gets at most twelve commands an hour. One that did not take a
command is left alone for five minutes, then ten, twenty, forty, and an hour from there on.

## What Auto learns

- How fast each room changes while its system heats it, while it cools it, and by itself
  while nothing in the house runs. A room counts as gaining or losing by itself from 0.3 °F
  an hour.
- From the recorder's last year, per zone: how fast the room moves toward the outdoor
  temperature, and what it gains by itself. That is used for the day's decision once there
  are 200 readings over a range of weather of at least 15 °F.

Nothing learned loosens the guard or a limit.

## Fan

`hvac.set_fan_timer` runs a zone's fan for a time, twelve hours at most. A thermostat whose
integration keeps a fan timer itself is given the time; any other is switched on and
switched off again from here, and is not started if its fan cannot be switched off.

## Settings

For the house: an outdoor temperature sensor, a weather entity, the outdoor limit for
cooling (55 °F), the decision time (09:00), the wait after a run or mode change (30 minutes)
and a notify service. For a zone: its thermostat, name, floor, comfort limits (66 and 78 °F),
and sleep hours (22:00 to 06:00) with their limits (60 and 67 °F). Every field but the name
may be left empty and then has the value given here. Only what differs from it is stored.

Fixed in the code, with their reasons in `const.py`: the forecast line (60 °F, two degrees
either side), the margin at a limit (half a degree), the longest hold (a day), the range of
temperatures sent, the commands an hour, and the timings. The card's own options (fan times,
send delay) are the card's.

## What it shows

Per zone, the virtual thermostat, with attributes for the card and for automations (whether
Auto chooses, a held mode, the comfort limits, the rates of change, a reason in one
sentence), and sensors from the recorder: days with both heating and cooling, warm nights,
hours at or above the sleep limit last night, minutes of heating against cooling. For the
house: its mode, the days of records, and a list of recommendations. The advice never acts.

## When something fails

| What fails | What happens |
|---|---|
| Home Assistant | Each thermostat carries on alone in its last mode, at its temperature, on its own schedule. |
| A thermostat is out of reach | It is left alone and counts as still doing what it last did, for an hour. |
| A thermostat does not follow | It is said, and it is tried again after the pauses above. A change of the house's mode is undone. |
| The outdoor reading | The sensor, then the weather entity, then the last reading for three hours. After that the outdoor limit cannot be checked. |
| The forecast | No decision for that day. Rooms and people still change the mode. |

## Not built

- Levels for the whole house: comfort, eco and vacation. The card can show a switch for an
  entity that holds a level; nothing in the integration acts on it.
- A floor of priority by time of day, with a looser second setting for the other floor.
- An answer from the records to "does this setting save anything?".
- More statistics: time inside the limits, hours of running, starts and short runs.
- What one floor's system does to another floor, and sun and wind, in what is learned.
- Having a room at a temperature by a set time.
- Safety temperatures of the integration's own. The thermostat's own are relied on.
- Temperatures and a schedule kept here, for thermostats that have none.
- Several room sensors for one zone, humidity, window and door sensors.

## Tests

`tests/test_auto.py`, `tests/test_guard.py` and `tests/test_findings.py` run on plain Python,
and `tests/card.js` on Node. The others (`control`, `sending`, `conditions`, `voice`,
`weather_config`, `fan`) use Home Assistant's libraries without starting it:
`python3 tests/control.py /path/to/custom_components`.
