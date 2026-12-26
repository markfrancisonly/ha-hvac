"""Run the integration's own findings over an exported history (a check against the first tools).

    python3 tools/check_export.py <folder> <time zone> <bedroom zone> <sleep limit>
"""

import datetime as dt
import importlib.util
import json
import pathlib
import sys
from zoneinfo import ZoneInfo

sys.path.insert(0, str(pathlib.Path(__file__).parent))
from history import load_raw, number  # noqa: E402

path = pathlib.Path(__file__).resolve().parents[1] / "custom_components/hvac/findings.py"
spec = importlib.util.spec_from_file_location("findings", path)
f = importlib.util.module_from_spec(spec)
sys.modules["findings"] = f
spec.loader.exec_module(f)

folder, tz, bedroom, limit = pathlib.Path(sys.argv[1]), ZoneInfo(sys.argv[2]), sys.argv[3], float(sys.argv[4])
raw = load_raw(folder / "raw.jsonl")
hourly = json.load((folder / "outdoor_hourly.json").open())
outdoor = f.Series([(p[0] / 1000, p[1]) for p in next(v for k, v in hourly.items() if k.endswith("temperature"))], hold=2 * 3600)
local = lambda ts: dt.datetime.fromtimestamp(ts, tz)


def spans(rows):
    out = []
    for row, nxt in zip(rows, rows[1:]):
        a = row[2] if len(row) > 2 else {}
        gone = row[1] in ("unavailable", "unknown")
        single = a.get("temperature")
        out.append(f.Span(row[0], nxt[0], None if gone else row[1], None if gone else a.get("hvac_action"),
                          a.get("target_temp_low") if row[1] == "heat_cool" else single if row[1] == "heat" else None,
                          a.get("target_temp_high") if row[1] == "heat_cool" else single if row[1] == "cool" else None))
    return out


zones = {e.split(".")[1]: spans(rows) for e, rows in raw.items() if e.startswith("climate.")}
now = max(s[-1].end for s in zones.values())
for days in (30, 365):
    print(f"--- last {days} days")
    print("house", f.house_findings(zones, now, local, 1800.0, days))
    for name, zone in zones.items():
        room = f.Series([(r[0], number(r[1])) for r in raw[f"sensor.{name}_temperature"]])
        z = f.zone_findings(zone, room, outdoor, now, local, 55.0, days)
        z.pop("by_month")
        print(name, z)
        if name == bedroom:
            s = f.sleep_findings(room, zone, now, local, dt.time(22), dt.time(6), limit, days)
            months = s.pop("by_month")
            print("  sleep", s)
            if days == 365:
                print("  nights at or above, per month:", {m: int(v["nights_at_or_above"]) for m, v in months.items()})
