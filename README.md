# HVAC for Home Assistant

Each **zone** is the part of your home served by one thermostat. HVAC gives
each zone a **virtual thermostat** for your dashboard or voice assistant.

**Auto manages every zone you add.** It chooses one mode for the house,
**Heat** or **Cool**. Each zone keeps its own target. Asking for 68°F
upstairs can switch both floors to Cool while downstairs keeps its 72°F
target.

![Thermostat card examples showing heating in orange, cooling in blue and an idle thermostat in gray](docs/card.png)

The [thermostat card](#add-the-hvac-thermostat-card) shows the room
temperature in the center and the target on the rim. In the heating
example, the room is at 66°F and the target is 68°F.

Once a day, Auto uses the forecast and your home's temperature history
to predict whether you'll need heating or cooling first. Even without a
forecast, Auto responds when you set a temperature or a room reaches a
comfort limit. Each thermostat follows its own schedule and decides
when to run.

HVAC uses Home Assistant's
[Recorder](https://www.home-assistant.io/integrations/recorder/) to show how often
zones heat and cool at the same time, how warm bedrooms get overnight and what
you might want to change.

<!-- ha-marketplace:exclude-start -->

## Installation

### Home Assistant Marketplace

[![Open HVAC in Home Assistant Marketplace](https://my.home-assistant.io/badges/marketplace_repository.svg)](https://my.home-assistant.io/redirect/marketplace_repository/?owner=markfrancisonly&repository=ha-hvac&category=integration)

1. Open the button above as a Home Assistant administrator. HVAC requires
   Home Assistant 2026.12 or later.
2. Connect GitHub if prompted, then add **markfrancisonly/ha-hvac** as a
   custom **Integration** repository and select **Install**.
3. Restart Home Assistant if prompted, then [add HVAC to Home Assistant](#add-hvac-to-home-assistant).

You can also use **Settings → Marketplace → Add from link** and paste
`https://github.com/markfrancisonly/ha-hvac`.

<details>
<summary>Manual installation</summary>

Copy the `custom_components/hvac` directory from this
repository into `config/custom_components/`.

Restart Home Assistant, then continue with setup.

</details>

<!-- ha-marketplace:exclude-end -->

## Add HVAC to Home Assistant

1. Go to **Settings → Devices & services → Add integration**.
2. Search for **HVAC** and select it.

## Set up your home

**Auto can change the thermostat's mode as soon as you save the zone.**
Check each thermostat's **Heat** and **Cool** schedules first. A Nest
can also have a separate **Heat/Cool** schedule. HVAC uses the individual
Heat and Cool schedules.

1. Choose an **Outdoor temperature sensor** and a **Weather** entity if you have them.
   You can leave either or both blank and add them later under **HVAC settings**.
2. On the HVAC integration page, select **Add zone** and choose the real thermostat.
3. Check the zone name and floor level. Give each zone a different name. It appears
   on the virtual thermostat and the zone's sensors.
4. Set **Too cold** and **Too warm** to the temperatures at which the room starts
   to feel uncomfortable.
5. For a bedroom, turn on **Use sleep hours**. Set **Bedtime**, **Wake-up time**,
   **Too cold for sleep** and **Too warm for sleep**. You can use daytime hours, too.
6. Save the zone. Repeat **Add zone** for each remaining thermostat.

The virtual thermostat shows the room temperature reported by the real thermostat.
It takes no readings of its own. For Auto and reports, HVAC uses the temperature sensor
on the same device as the real thermostat. If that sensor is missing, disabled or
has no readings, HVAC uses the room temperature the thermostat reports.

## Use Auto

**Off is temporary, even when every thermostat is off.** Auto can
[turn a thermostat back on](#when-an-off-thermostat-comes-back-on)
when its room reaches a comfort limit or the house changes mode.

To take a zone out of Auto, disable its **virtual thermostat** entity
in Home Assistant. Leave the physical thermostat enabled. HVAC stops
sending it commands and still checks whether it's heating or cooling
so the other zones can avoid running against it. Re-enable the virtual
thermostat to put the zone back under Auto.

**If you're upgrading**, Auto also manages existing zones that used to
pass commands straight through to the thermostat.

### Find a setting

Open **HVAC settings** to see all six settings for the house on one
page. Every field is optional. Clear a field and save to restore its default.

| Setting | Default | What it does |
| --- | --- | --- |
| **Outdoor temperature sensor** | None | Auto checks this sensor first for the outdoor temperature. |
| **Weather** | None | Supplies the hourly forecast and a backup outdoor temperature. |
| **Outdoor temperature limit for cooling** | 55°F or 13°C | Below this temperature, Auto switches away from cooling. |
| **Daily decision time** | 09:00 local time | When Auto uses the forecast to choose Heat or Cool for the day. |
| **Wait after a run or mode change** | 30 minutes | How long Auto waits before switching modes for a room. Your requests still take effect right away. |
| **Notification service** | Home Assistant notification | Where Auto sends a message when it turns a thermostat back on. |

Edit a **zone** to change its comfort limits and sleep hours. Edit the
[thermostat card](#add-the-hvac-thermostat-card) to change the fan
choices or how long it waits after a dial adjustment.

HVAC saves only settings that differ from the defaults. If you switch
between °F and °C, it converts your saved temperatures. If you upgrade
from a version with more settings, HVAC uses the [fixed values](#fixed-timings)
for the options that are gone. It drops the old values the next time you save.

### Add the HVAC thermostat card

HVAC loads the card automatically. Refresh your dashboard after setup.
In the dashboard editor, add a **Manual** card and paste this YAML.
Replace `climate.upstairs_thermostat` with the entity ID of the zone's
**virtual thermostat**.

```yaml
type: custom:hvac-thermostat-card
entity: climate.upstairs_thermostat
name: Upstairs
```

Add one card per zone. Omit `name` to use the thermostat's name.

- The center shows the room temperature. The number on the rim shows
  the target. Bright ticks show the difference between them.
- The arc just inside the ticks marks the zone's current comfort limits.
  When the system is idle, the dial is dark. A red arc means Heat and
  a blue arc means Cool.
- The dial turns orange while heating and blue while cooling. The arc
  turns white. A spinning fan below the room temperature means the fan
  is running on its own.

Tap a tick, drag the target marker or use the arrows at the bottom of
the dial. The card shows your choice right away. By default, it sends
one request 1.5 seconds after your last adjustment. If you choose a
mode during that delay, the card sends the temperature first.

Set `send_after` in seconds and `fan_times` in minutes in each card's
YAML. Both options apply only to that card. This example waits two
seconds after the last adjustment and offers three fan times.

```yaml
type: custom:hvac-thermostat-card
entity: climate.upstairs_thermostat
send_after: 2
fan_times: [15, 30, 60]
```

Tap the **room temperature** to open the mode and fan controls.

If you already use a select entity for settings such as Comfort, Eco
and Vacation, add `level_entity: select.hvac_level` with its entity ID.
The card shows a button for each option. HVAC doesn't create the select
or assign behavior to its options.

### Set a temperature

On the dashboard or by voice, set the temperature you want for that zone.
Auto checks whether the house needs heating or cooling. If the mode
changes, HVAC waits for the thermostat to report the new mode before
sending your target. This matters because a Nest loads its own target
when it changes modes.

For example, suppose it's 71°F downstairs and 76°F outside. The house
is in Heat with no hold, and you want 69°F downstairs.

| Where you set 69°F | What happens |
| --- | --- |
| Downstairs virtual thermostat or voice assistant | HVAC switches the house to Cool, then sets downstairs to 69°F. Upstairs keeps its own target for cooling. |
| Downstairs wall thermostat or its app | The thermostat sets its heating target to 69°F. The house stays in Heat unless Auto has another reason to switch. |

A target you set on the virtual thermostat applies in both modes. HVAC
sends it again after a mode change. A different target from the wall
thermostat, its app or its schedule ends that request. When there's no
request, each thermostat uses its own target for the new mode.

HVAC accepts targets from 45 to 95°F or 7 to 35°C. When the thermostat
reports its own limits, the virtual thermostat and the card dial use
the stricter limit at each end.

Some thermostats report a new mode before they report the target saved
for it. If you adjust the wall thermostat within a minute of seeing your
requested target, HVAC can mistake your adjustment for that delayed
report and set your requested temperature again.

Setting a temperature on a virtual thermostat turns that zone on if
it's off. If your request changes the house's mode, other zones that
were off can come on too.

### Choose a mode

Tap the room temperature and choose a mode, or use voice control.
The dialog shows **Auto** while HVAC chooses the mode for this zone.
The thermostat itself reports **Heat** or **Cool**. For example, you
can see **Auto** in the dialog and a red arc on the idle dial.

- **Heat** or **Cool** starts a temporary mode hold for the whole house.
  For example, choosing Cool upstairs can also switch downstairs to
  Cool. Each zone keeps its own target.
- **Auto** releases a mode hold started in this zone and checks the
  house again. It turns the zone on if it's off. A hold from another
  zone stays in place.
- **Off** turns the thermostat off and clears that zone's target request
  and any hold it started. Auto can turn it back on.

A mode hold ends when the thermostat that started it reports a different
target from its schedule, its app or someone turning the dial. HVAC
treats all three alike. A schedule step that leaves the target unchanged
won't end the hold. Choosing another mode on a virtual thermostat replaces
the hold. The hold also ends if the house follows a different mode
chosen at the wall. A Cool hold ends if the outdoor temperature drops
below the cooling limit. Any hold lasts at most 24 hours.

If you ask for Heat and 68°F together, HVAC sets the heating target to
68°F. A later request for just a temperature lets HVAC choose the mode
again. If that request switches the house to Cool, it ends the Heat hold,
whichever zone you ask from. If it's too cold outside to cool, the Heat
hold stays in place.

### When an off thermostat comes back on

Auto keeps a mode for the house even when every thermostat is off.

- **A room reaches a comfort limit.** Suppose both thermostats are off,
  the house is in Heat and the upstairs room drops to 64°F with **Too
  cold** set to 66°F. Auto turns upstairs on in Heat. Downstairs can
  stay off. If the room needs the other mode, the usual
  [rules for switching modes](#when-a-room-gets-too-warm-or-too-cold) apply.
- **The house changes mode.** Auto switches the active thermostats
  first, then turns the others on in the new mode.

When Auto turns a thermostat back on, it adds a note to **House mode**
and sends a notification. Under **HVAC settings**, enter a
**Notification service** such as `notify.notify`. If you leave it blank
or the service is unavailable, the notification appears in Home Assistant.
Turning a zone on yourself doesn't trigger a notification for that zone.

### Run the fan

If your thermostat supports fan control, tap the room temperature and
choose a run time under **Fan**. The default choices are **1 h**, **2 h**
and **4 h**. The dialog shows when the timer ends. To stop the fan early,
choose **Off** under **Fan**. This leaves the heating or cooling mode alone.

To change the choices, set `fan_times` in that card's YAML. Use
`fan_times: []` to hide the fan controls.

In an automation, use the **Set fan timer** action with the virtual
thermostat. This example runs the fan for 30 minutes.

```yaml
action: hvac.set_fan_timer
target:
  entity_id: climate.upstairs_thermostat
data:
  duration:
    minutes: 30
```

The fan can run for up to 12 hours at a time. HVAC uses the Nest fan
timer when available. Otherwise, the thermostat must support turning
the fan off and Home Assistant needs to be running to do it. The
virtual thermostat's `fan_until` attribute gives the scheduled end time.

### At the wall thermostat

Turning the dial changes the target in the current mode. If you switch
between Heat and Cool at the wall, HVAC waits 30 seconds.
If the new mode still shows, the house follows. This doesn't start a
hold, so Auto can switch again if a room needs it. If the house can't
follow, HVAC tries to return that thermostat to the house's mode.

If you select **Heat/Cool** on a Nest, the virtual thermostat can briefly show
**Unknown**. After the same wait, HVAC returns the Nest to the house's mode.
If you haven't requested a target, HVAC uses the lower end of the Nest's
range for Heat or the upper end for Cool. For example, with a range of
66–72°F and the house in Heat, HVAC sets the Nest to Heat at 66°F.

### When a temperature request changes the mode

When you set just a temperature by voice or on the virtual thermostat,
Auto chooses a mode right away. It compares your target with the room
temperature, even if the room is already warming or cooling on its own.

- If your target is at least 0.5°F or 0.3°C above room temperature,
  Auto chooses Heat.
- If it's that far below room temperature, Auto chooses Cool.
- For a smaller difference, Auto sets the target in the current mode.

The outdoor temperature can rule out cooling. For example, suppose the
house is in Heat and you ask for 71°F in a 72°F room. With the default
cooling limit, Auto switches to Cool at 60°F outside. At 41°F, it sets the
heating target to 71°F and leaves the house in Heat. It doesn't queue
a switch to Cool for later. If it warms to 60°F outside, the 71°F
target alone won't switch the house to Cool.

### How Auto uses the forecast

Auto checks the next 24 hours of the hourly forecast once a day.
The default time is **09:00**. To choose a different time, change
**Daily decision time** under **HVAC settings**.

Starting with the current room temperatures, Auto estimates how warm
or cold each room would get hour by hour if the house went without
heating or cooling. The first room likely to need either one determines
the mode. For example, if the bedroom would get too warm by noon and
downstairs wouldn't need heat until evening, Auto chooses Cool in the
morning. The bedroom thermostat decides when to start cooling.

For the current mode, Auto checks the room against its thermostat's
target. For the other mode, it uses the room's comfort limit for that
hour, including any sleep hours. If none of the rooms in the prediction
would need heating or cooling, Auto keeps the current mode.

Auto learns how each room responds to outdoor temperatures from up to
a year of Recorder history. It needs at least 200 measurements of how
the room temperature changed while the whole house was idle. The gap
between outdoor and room temperatures must vary by at least 15°F or
8°C across those measurements. Auto can use a room as soon as the records
show how it follows the weather and there's a current reading, even if
other rooms don't have enough history.

If Auto can't predict any room's temperature, it uses the average
outdoor temperature in the forecast. An average close to 60°F or
15.5°C leaves the house in its current mode.

| Average in °F | Average in °C | Mode |
| --- | --- | --- |
| 58 or lower | 14.5 or lower | Heat |
| Between 58 and 62 | Between 14.5 and 16.5 | Keep the current mode |
| 62 or higher | 16.5 or higher | Cool |

Auto skips the forecast change if there's a mode hold or a room still
needs the current mode. For example, if you asked for 68°F and the
room is still at 66°F, a warm forecast won't take heating away.
Otherwise, the change waits for heating or cooling to finish. A switch
to Cool also waits until it's warm enough outside. If the change is
still waiting when sleep hours begin, Auto drops it. A forecast never
starts a hold.
If the house is already in the suggested mode, Auto is done with the
forecast for the day.

If Home Assistant starts late, Auto can still use the forecast for
30 minutes after the decision time. Within that window, Auto waits up
to 15 minutes for a forecast if you've set up a weather entity.
Both methods need temperatures for at least 19 of the 24 hours.
Without enough readings, Auto skips the daily decision. It still
responds to room temperatures and your requests.

### When a room gets too warm or too cold

Suppose the house is in Cool at night and you've set **Too cold for
sleep** to 66°F. If the bedroom drops to 65°F, Auto can switch the
house to Heat. The thermostat uses its own heating target. The 66°F
limit tells Auto when to consider switching and leaves the schedule alone.

Each zone has its own comfort limits. These are the defaults.

| When | Too cold at or below | Too warm at or above |
| --- | --- | --- |
| Outside sleep hours | 66°F or 19°C | 78°F or 25.5°C |
| During sleep hours | 60°F or 15.5°C | 67°F or 19.5°C |

The sleep defaults match the 60–67°F bedroom range recommended by the
[National Sleep Foundation](https://www.thensf.org/how-to-make-a-sleep-friendly-bedroom/).
These limits tell Auto when to consider switching modes. Your thermostat
still follows its own schedule. Adjust **Too cold for sleep** and
**Too warm for sleep** to suit each bedroom.

Each **Too cold** value must be lower than the corresponding **Too warm**
value. HVAC checks both pairs before saving and uses the defaults above
for any limits you leave blank.

With **Use sleep hours** off, the first row applies all day. The arc
on the dial shows the limits in effect now. Setting a target leaves
those limits in place. Auto treats a room within 0.5°F or 0.3°C of
either limit as having reached it.

Auto checks whether switching would help before changing modes for a room.

- If the room is already warming or cooling back toward comfort on its
  own, Auto waits. A temperature trend alone never triggers a switch.
- Auto respects a thermostat set to hold the room at or beyond a comfort
  limit. It also skips a switch if the target it knows for the other
  mode would leave the thermostat idle.
- A room that still needs the current mode keeps it. A room already at
  its target won't block another zone. For example, if downstairs is
  at 66°F with Heat set to 66°F, Auto can switch to Cool for a warm
  bedroom upstairs.

To avoid switching back and forth, Auto waits for any mode hold to end
and for heating or cooling to finish. By default, it also waits 30 minutes
after the last run or mode change, whichever came later. Adjust **Wait
after a run or mode change** under **HVAC settings**.

All rooms together can trigger one switch to Heat and one
to Cool in each part of the day. A new part starts at the daily decision
time, at bedtime and at wake-up, so the night has its own count. Bedtime
and wake-up come from the zones that use sleep hours, or 22:00 and 06:00
if none does. The counts reset at those times even without a forecast. The wait and the counts survive a restart
or a settings change.

The wait and daily limit apply only to switches for room comfort.
They don't apply to your requests, the daily forecast or a switch to
Heat because it's too cold outside to cool.

### Outdoor temperature limit for cooling

**Heating has no outdoor temperature limit.** You can ask for Heat
even on a hot day.

When the outdoor temperature drops below **55°F or 13°C**, Auto switches
the house from Cool to Heat and refuses requests for Cool. To change
this threshold, open **HVAC settings** and adjust **Outdoor temperature
limit for cooling**.

You can request Cool as soon as the outdoor temperature reaches the
limit. Auto waits until it's 2°F or 1°C above the limit before switching
to Cool on its own. For example, with a 55°F limit, you can choose Cool
at 55°F. A switch based on the forecast can go ahead at 57°F.

Auto checks your outdoor sensor first, then the weather entity. If both
stop reporting, HVAC uses the last reading to check the cooling limit
for up to three hours. Without a recent reading, the limit doesn't
block cooling.

### If a zone is waiting

Check the virtual thermostat's `reason` and the notes on **House mode**.
The round card leaves the message area blank when the room is fine.
The virtual thermostat reports the real thermostat's target. If the
thermostat hasn't confirmed a new target after 15 seconds, the card
goes back to showing the reported value. While a request is active,
`asked_heat_to` and `asked_cool_to` both show what you asked for.

- Auto pauses for a zone while its thermostat is in Eco or Away.
  If another system is heating and HVAC can't switch it, cooling
  has to wait. The same applies in reverse. An unreachable thermostat's
  last reported activity counts for up to an hour.
- HVAC changes modes one thermostat at a time. If one doesn't confirm
  the new mode, HVAC tries to return the others to the previous mode.
  On the next attempt, HVAC starts with the thermostat that didn't
  respond. If it still doesn't respond, the others stay in their mode.
  HVAC never turns a thermostat off just to switch modes.
- If the thermostat accepts the mode but rejects your target, the
  mode stays in effect and HVAC tries the temperature again later.
- Auto allows 12 mode and temperature commands per thermostat in a
  rolling hour. Before switching the house, Auto checks that each
  active thermostat changing mode has room for two commands, one for
  the mode and one for the target. If a switch fails, the limit won't
  prevent Auto from putting thermostats back in their previous mode.
  Reloading the integration resets the count.

For automations, `comfort_low` and `comfort_high` give the limits shown
on the dial. `held_mode` shows the mode chosen in the zone that
started a hold. In other zones it stays empty. The `automatic` attribute
is true when the zone is on and has no hold of its own. The
`last_auto_request` attribute records the last time HVAC accepted Auto
or On since the integration loaded. It updates even if the mode stays
the same.

### How fast a room warms or cools

The virtual thermostat's attributes show how fast the room temperature
changed in degrees per hour. Positive values mean the room warmed.
Negative values mean it cooled.

| Attribute | When HVAC measured the change |
| --- | --- |
| `rate_idle` | No zone was heating or cooling. |
| `rate_heating` | This zone was heating. |
| `rate_cooling` | This zone was cooling. |

Each rate stays empty until HVAC has enough readings, then shows the
last measurement for that condition. The `naturally` attribute describes
the room during the last idle measurement as `gaining`, `losing` or
`steady`. It's empty if that measurement is missing or over three hours old.
Changes slower than 0.3°F or 0.15°C per hour count as steady.

## Sensors

HVAC reads the history when you add a zone. Most sensors cover the **past 30 days**
and update every three hours. Open a sensor's attributes to see more detail.
HVAC checks the full year of history at startup and once a day after that.

### Each zone

| Sensor | What it shows |
| --- | --- |
| Heating time | Hours the thermostat reported heating. The attributes include the number of runs and monthly totals. |
| Cooling time | Hours the thermostat reported cooling, with the same breakdown as heating. |
| Days with heating and cooling | Days with at least six minutes of heating and six minutes of cooling in this zone. The attributes show how many of those days included both in heat/cool mode. |
| Time in heat/cool mode | Hours the thermostat was set to `heat_cool`, including time it was idle. |
| Cooling when warmer indoors | Hours of cooling when it was cooler outside than in the room. The attributes show hours below the outdoor temperature limit and hours with missing readings. |

Turning on **Use sleep hours** adds two more sensors. Both use **Too warm for sleep**
as the sleep limit.

| Sensor | What it shows |
| --- | --- |
| Warm nights | Nights when the room spent at least 30 minutes at or above the sleep limit. The minutes can be spread across the night. |
| Warm hours overnight | Time at or above the limit during the most recent night with enough readings, even if it was less than 30 minutes. |

HVAC estimates the room temperature every five minutes between bedtime and wake-up
time. It skips the night in progress and nights with readings for less than three
quarters of the time. The **Warm nights** attributes show how many nights counted,
the longest warm stretch and how many warm hours the air conditioner ran.

### Whole house

**House mode** shows **Heat** or **Cool** even when all thermostats
are off. It's unavailable until you add a zone. It shows **Unknown**
when Auto has no thermostat it can manage, for example if you've
disabled every virtual thermostat.

Open its attributes to see how Auto made its choice.

| Attribute | What it shows |
| --- | --- |
| `reason` | What Auto is doing now, including whether it's waiting for a run to finish. |
| `last_change` | Why the house last switched modes. |
| `next_decision` | When Auto will next use the forecast to choose a mode. |
| `decided_from` | `rooms` for room predictions or `forecast average` for the fallback. If `forecast_average` is empty, Auto had no forecast to act on. |
| `predicted` | The low and high each room would reach over the day ahead if heating and cooling stayed off, estimated at the daily decision time. |
| `learned` | Each room's measurement count (`readings`), how quickly it follows outdoor temperatures (`per_degree`) and how many degrees it gains or loses per hour when it's equally warm inside and out (`gain`). |
| `forecast_average` | The average outdoor temperature over the forecast period at the last daily decision. Empty if there was no usable forecast. |
| `forecast_available` | Whether HVAC currently has an hourly forecast. |
| `outdoor_source` | The entity supplying the outdoor temperature, `last_reading` for a saved reading or empty if there's none. |

The sensor also shows when the current mode began, when Auto last
checked the house and up to 20 recent notes.

The other house sensors use Recorder history.

| Sensor | What it shows |
| --- | --- |
| Heating and cooling overlap | Minutes in the **past 365 days** when one zone heated while another cooled. The attributes include the 30-day total and the number of times heating started during or soon after cooling in another zone, or vice versa. |
| Days with heating and cooling | Days with at least six minutes of heating and six minutes of cooling across all zones. They can happen in different zones or at different times. |
| History length | How far back the thermostat records go for all zones, up to 365 days. If one zone has a year of history and another has 10 days, this sensor shows 10 days. |
| Recommendations | Number of things to check from the past 30 days. Open the `recommendations` attribute to read them. The `worked_out` attribute shows when HVAC last updated the results. |

### Reading the results

HVAC can only use the history Recorder keeps. If Recorder keeps ten days, a 30-day
total covers at most ten days. Make sure Recorder includes the real thermostats,
their temperature sensors and any outdoor temperature sensor you use.

If any zone has no thermostat records, **History length** shows zero days.
**Heating and cooling overlap** shows **unknown**, as do both counts of starts
in opposite modes.

A thermostat set to `heat` can sit idle for hours. HVAC uses the thermostat's
`hvac_action` attribute to tell when the system actually runs. If the thermostat
never reports this, **Heating time**, **Cooling time**, **Days with heating and cooling**
and **Cooling when warmer indoors** stay **unavailable** for that zone.

For an outdoor sensor, HVAC uses hourly averages when available. A brief dip below
the outdoor temperature limit can disappear in the average.

## Fixed timings

The following limits and timings are built into HVAC. Changing the daily
decision time, for example, leaves the forecast refresh interval unchanged.

### Mode decisions and limits

| Rule | Fixed value |
| --- | --- |
| Daily forecast | Auto needs at least 19 of the next 24 hourly temperatures. It waits up to 15 minutes for the forecast and skips the decision once 30 minutes have passed since the scheduled time. |
| Learning a room's response | At least 200 measurements while the house was idle. The difference between outdoor and room temperature must span at least 15°F or 8°C. |
| Forecast average when no room prediction is available | Auto keeps the current mode within 2°F of 60°F or 1°C of 15.5°C. At either boundary it [chooses Heat or Cool](#how-auto-uses-the-forecast). |
| Room temperature trend | A change of less than 0.3°F or 0.15°C per hour counts as steady. |
| Room temperature margin | 0.5°F or 0.3°C for comparing the room with a requested target or a comfort limit. |
| Switches for room comfort | One switch to Heat and one to Cool across all zones in each part of the day. A part starts at the daily decision time, at bedtime and at wake-up. |
| Automatic switch to Cool | The outdoor temperature must be at least 2°F or 1°C above the cooling limit when a recent reading is available. |
| Mode chosen at the wall | HVAC waits 30 seconds to see if the mode stays selected. |
| Heat or Cool hold | Up to 24 hours. |
| Targets sent to a thermostat | 45–95°F or 7–35°C, subject to the thermostat's own limits. |
| Auto commands | 12 mode and temperature commands per thermostat in a rolling hour. Auto can exceed this limit to reverse a failed mode change. |
| Fan timer | Up to 12 hours per run. |

### Readings and history

| What HVAC checks | Timing |
| --- | --- |
| House conditions | Every 60 seconds and whenever a thermostat, room sensor, outdoor sensor or weather entity reports a change. |
| Hourly forecast | Every 30 minutes while the weather entity is available. Each request can take up to 20 seconds. If it fails or returns fewer than three usable hours, HVAC tries again after 2 minutes. |
| Last 30 days of history | At startup and every 3 hours. HVAC reads Recorder history in blocks of up to 30 days. |
| Last 365 days of history | At startup and on the first regular refresh at least 23 hours after the previous full check. That's normally once a day. |
| Unreachable thermostat | HVAC counts its last known heating or cooling activity for up to 1 hour. This won't delay a switch to Heat required by the cooling limit. |
| Missing outdoor temperature | HVAC can use the last reading for up to 3 hours from the time the source reported it. Checking again doesn't renew it. |

### Commands and late reports

| What happens | How long HVAC waits |
| --- | --- |
| A command goes to a thermostat | Up to 30 seconds for the service to answer. For a mode change, HVAC then allows up to 20 more seconds for the thermostat to show the new mode. |
| Auto needs to retry a failed command | 5 minutes for the first failure on that thermostat, then 10, 20 and 40 minutes, then 1 hour between attempts. A successful command resets the count. |
| The thermostat accepts a target but hasn't shown it | Auto normally allows 5 minutes before sending the target again. The card shows an unconfirmed choice for up to 15 seconds. |
| An old mode or target appears late | For 10 minutes, HVAC can recognize a mode it requested or a target you replaced before the thermostat showed it. |
| A new mode appears without a target | HVAC allows up to 30 minutes for the thermostat's saved target to appear. Once your requested target appears, at most 1 minute remains for a late report. |
| A timed fan run starts or ends | After 2 minutes, a report that the fan is still off clears the timer. If Home Assistant needs to stop the fan and the command fails, it tries again after 5 minutes. |

### Measuring how fast a room changes

HVAC lets the room settle before collecting readings. The reading
period starts **after** that wait. For example, the first idle rate
needs at least 30 minutes without heating or cooling.

| Condition | Initial wait | Minimum time covered by readings | Oldest reading used |
| --- | --- | --- | --- |
| No zone heating or cooling | 10 minutes | 20 minutes | 3 hours |
| This zone heating | 3 minutes | 10 minutes | 1 hour |
| This zone cooling | 3 minutes | 10 minutes | 1 hour |

HVAC saves at most one sample per minute for these rates. A missing
room temperature or a change of condition starts a new measurement.
The last idle rate can inform a mode decision for up to 3 hours.
When learning from Recorder history, HVAC counts idle measurements
at least 30 minutes apart.
