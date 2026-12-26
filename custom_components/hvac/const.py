"""Constants for the HVAC integration."""

from __future__ import annotations

from datetime import timedelta

DOMAIN = "hvac"
PLATFORMS = ["climate", "sensor"]

CONF_WEATHER = "weather"
CONF_OUTDOOR = "outdoor_sensor"
CONF_COOLING_LIMIT = "cooling_limit"
CONF_REST = "rest_minutes"
CONF_NOTIFY = "notify_service"  # the notify service that is told when Auto switches a thermostat on that was off
CONF_UNIT = "unit"  # the unit the temperatures beside it were saved in
CONF_DECIDE_AT = "decide_at"  # the time of day at which Auto decides the mode for the day

SUBENTRY_ZONE = "zone"
CONF_THERMOSTAT = "thermostat"
CONF_NAME = "name"
CONF_FLOOR = "floor"
CONF_SLEEPS = "people_sleep_here"
CONF_SLEEP_FROM = "sleep_from"
CONF_SLEEP_TO = "sleep_to"
CONF_SLEEP_LIMIT = "sleep_limit"  # too warm for sleeping at or above this
CONF_SLEEP_COLD = "sleep_too_cold"  # too cold for sleeping at or below this
CONF_TOO_COLD = "too_cold"  # outside sleeping hours
CONF_TOO_WARM = "too_warm"

# Starting values, in Fahrenheit and Celsius.
DEFAULT_COOLING_LIMIT = {"°F": 55.0, "°C": 13.0}
DEFAULT_SLEEP_LIMIT = {"°F": 67.0, "°C": 19.5}
DEFAULT_REST = 30
DEFAULT_DECIDE_AT = "09:00:00"
COOL_FROM = {"°F": 60.0, "°C": 15.5}  # until the rooms are known: cool when the forecast average for the day ahead is at or above this
EDGE = {"°F": 2.0, "°C": 1.0}  # within this of the line, the forecast changes nothing
FORECAST_WAIT = 900  # seconds the day's decision waits for a forecast that should come
DECIDE_WITHIN = 1800  # seconds after its time in which the day's decision is still made (the forecast late, or Home Assistant just started)
OUTLOOK_HOURS = 24  # the day ahead that the forecast is averaged over
FORECAST_RETRY = 120  # seconds before a forecast that didn't come is asked for again
DEFAULT_SLEEP_COLD = {"°F": 60.0, "°C": 15.5}
DEFAULT_TOO_COLD = {"°F": 66.0, "°C": 19.0}
DEFAULT_TOO_WARM = {"°F": 78.0, "°C": 25.5}
STEP = {"°F": 1.0, "°C": 0.5}  # a thermostat's smallest change
MARGIN = {"°F": 0.5, "°C": 0.3}  # this close to a limit, a room needs help
# What a room does by itself is taken from the records once there are this many readings of it, over at least this
# wide a range of weather (outdoor minus room). Until then the day's mode is decided from the forecast average.
LEAST_READINGS = 200
LEAST_WEATHER = {"°F": 15.0, "°C": 8.0}
LEAST_DRIFT = {"°F": 0.3, "°C": 0.15}  # degrees an hour from which a room counts as gaining or losing by itself
SETTLE = 30  # seconds a mode set at a thermostat has to stand before it counts as made
OWN_AFTER_MODE = 1800  # seconds a thermostat that showed no temperature after a change of mode may still show its own for it
BACK_IN = {"°F": 2.0, "°C": 1.0}  # an outdoor limit that was passed counts until it is this far behind
# Nothing outside these is ever sent to a thermostat.
DEFAULT_LIMITS = {"°F": (45.0, 95.0), "°C": (7.0, 35.0)}
SEND_TIMEOUT = 30  # seconds a thermostat gets to answer a command
CONFIRM_TIMEOUT = 20  # and then to show the mode it was asked for
DEFAULT_SLEEP_FROM = "22:00:00"
DEFAULT_SLEEP_TO = "06:00:00"

DAYS_SHORT = 30
DAYS_LONG = 365
REFRESH = timedelta(hours=3)  # the last 30 days
CHUNK = timedelta(days=30)  # how much of the recorder is read in one go
CONTROL_EVERY = timedelta(seconds=60)  # Auto looks again at least this often
FORECAST_EVERY = 1800  # seconds between readings of the forecast
RETRY_AFTER = 300  # seconds before a thermostat that didn't take a command is asked again; twice as long each time
LONGEST_PAUSE = 3600  # ... up to this
LOAD_WITHIN = 60  # seconds after a temperature has shown in which a thermostat's own for the mode may still show after it
ECHO_WITHIN = 600  # seconds a temperature that was replaced before it showed may still show, late
MAX_COMMANDS_PER_HOUR = 12  # per thermostat, from Auto
HOLD_AT_MOST = 86400  # seconds a mode a person chose holds the house, if nothing ends it sooner
HOLD_FOR = 3600  # seconds an unreachable thermostat counts as still doing what it last did
KEEP_OUTDOOR = 3 * 3600  # seconds the last outdoor reading stands in for a missing one
PASSES = 4  # how often one look at the house may start over before it waits for the next
YEAR_EVERY = timedelta(hours=23)  # the whole year

ROOM_CHANGES_A_DAY = 1  # how often a room may change the house's mode, each way, in a part of the day: these begin at the day's decision, at bedtime and at waking
SIGNAL_UPDATE = f"{DOMAIN}_update_{{}}"
