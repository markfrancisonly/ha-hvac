"""A first model of the house from exported history: how each zone's temperature moves in an hour.

    python3 tools/model.py <folder with raw.jsonl and outdoor_hourly.json> <time zone>

Per zone, the change over an hour is fitted as the sum of: loss or gain toward outdoors, exchange with the
other zone, what its own system adds or removes, what the other zone's system does to it in that hour and the
three before, sun, and the time of day. It is judged on months it was not fitted on.
"""

from __future__ import annotations

import datetime as dt
import importlib.util
import json
import pathlib
import sys
from zoneinfo import ZoneInfo

import numpy as np

sys.path.insert(0, str(pathlib.Path(__file__).parent))
from history import load_raw, number  # noqa: E402

path = pathlib.Path(__file__).resolve().parents[1] / "custom_components/hvac/findings.py"
spec = importlib.util.spec_from_file_location("findings", path)
f = importlib.util.module_from_spec(spec)
sys.modules["findings"] = f
spec.loader.exec_module(f)

STEP = 600  # seconds
HOUR = 6  # steps


def load(folder: pathlib.Path):
    raw = load_raw(folder / "raw.jsonl")
    hourly = json.load((folder / "outdoor_hourly.json").open())
    zones = sorted(e.split(".")[1] for e in raw if e.startswith("climate."))
    start = max(raw[f"climate.{z}"][0][0] for z in zones)
    end = min(raw[f"climate.{z}"][-1][0] for z in zones)
    start += -start % 3600
    n = int((end - start) // STEP)
    times = start + STEP * np.arange(n)
    data = {"t": times}
    for key, name in (("temperature", "out"), ("irradiance", "sun"), ("wind_speed_average", "wind")):
        series = next(v for k, v in hourly.items() if k.endswith(key))
        s = f.Series([(p[0] / 1000 + 1800, p[1]) for p in series], hold=2 * 3600)  # an hour's mean sits at its middle
        data[name] = np.array([np.nan if (v := s.between(t)) is None else v for t in times])
    for z in zones:
        room = f.Series([(r[0], number(r[1])) for r in raw[f"sensor.{z}_temperature"]])
        data[f"T_{z}"] = np.array([np.nan if (v := room.between(t)) is None else v for t in times])
        spans = []
        rows = raw[f"climate.{z}"]
        for row, nxt in zip(rows, rows[1:]):
            a = row[2] if len(row) > 2 else {}
            gone = row[1] in ("unavailable", "unknown")
            spans.append(f.Span(row[0], nxt[0], None if gone else row[1], None if gone else a.get("hvac_action"), None, None))
        for what in ("heating", "cooling"):
            on = np.zeros(n)
            for run in f.runs(spans):
                if run.what != what or run.end <= start:
                    continue
                i0, i1 = max(0, int((run.start - start) // STEP)), min(n - 1, int((run.end - start) // STEP))
                for i in range(i0, i1 + 1):
                    on[i] += max(0.0, min(run.end, times[i] + STEP) - max(run.start, times[i])) / STEP
            data[f"{what}_{z}"] = on
    return zones, data


def hourly_frame(zones, d, tz):
    """One row per hour: the change in each zone and what went on in that hour."""
    n = (len(d["t"]) // HOUR - 1) * HOUR
    idx = np.arange(0, n, HOUR)
    mean = lambda x: np.nanmean(x[: n].reshape(-1, HOUR), axis=1)  # noqa: E731
    out = {"t": d["t"][idx], "out": mean(d["out"]), "sun": mean(d["sun"]), "wind": mean(d["wind"])}
    for z in zones:
        T = d[f"T_{z}"]
        out[f"T_{z}"] = T[idx]
        out[f"d_{z}"] = T[idx + HOUR] - T[idx]
        for what in ("heating", "cooling"):
            out[f"{what}_{z}"] = mean(d[f"{what}_{z}"])
    local = [dt.datetime.fromtimestamp(t, tz) for t in out["t"]]
    out["hour"] = np.array([m.hour for m in local])
    out["month"] = np.array([m.strftime("%Y-%m") for m in local])
    return out


def design(h, zone, other):
    """The columns of the fit for one zone, with their names."""
    lag = lambda x, k: np.concatenate([np.full(k, np.nan), x[:-k]])  # noqa: E731
    angle = 2 * np.pi * h["hour"] / 24
    cols = {
        "toward outdoors": h["out"] - h[f"T_{zone}"],
        "toward outdoors, with wind": (h["out"] - h[f"T_{zone}"]) * h["wind"] / 10,
        "toward the other floor": h[f"T_{other}"] - h[f"T_{zone}"],
        "own heating": h[f"heating_{zone}"],
        "own cooling": h[f"cooling_{zone}"],
        "own cooling, per 10 degrees hotter outside": h[f"cooling_{zone}"] * (h["out"] - 80) / 10,
        "other floor heating, this hour": h[f"heating_{other}"],
        "other floor heating, 1 h before": lag(h[f"heating_{other}"], 1),
        "other floor heating, 2 h before": lag(h[f"heating_{other}"], 2),
        "other floor heating, 3 h before": lag(h[f"heating_{other}"], 3),
        "other floor cooling, this hour": h[f"cooling_{other}"],
        "other floor cooling, 1 h before": lag(h[f"cooling_{other}"], 1),
        "own heating, 1 h before": lag(h[f"heating_{zone}"], 1),
        "own cooling, 1 h before": lag(h[f"cooling_{zone}"], 1),
        "sun (per 500 W/m2)": h["sun"] / 500,
        "sun, 1 h before": lag(h["sun"], 1) / 500,
        "time of day (cos)": np.cos(angle),
        "time of day (sin)": np.sin(angle),
        "always": np.ones(len(h["t"])),
    }
    return list(cols), np.column_stack(list(cols.values()))


def fit(X, y):
    """Least squares, then once more without the hours that fit worst (a window open, a party)."""
    keep = np.isfinite(y) & np.isfinite(X).all(axis=1)
    for _ in range(2):
        beta, *_ = np.linalg.lstsq(X[keep], y[keep], rcond=None)
        resid = y - X @ beta
        mad = np.nanmedian(np.abs(resid[keep] - np.nanmedian(resid[keep])))
        keep = keep & (np.abs(resid) <= 4.5 * 1.4826 * mad)
    sigma2 = np.sum((y[keep] - X[keep] @ beta) ** 2) / (keep.sum() - X.shape[1])
    se = np.sqrt(np.diag(sigma2 * np.linalg.inv(X[keep].T @ X[keep])))
    return beta, se, keep


if __name__ == "__main__":
    folder, tz = pathlib.Path(sys.argv[1]), ZoneInfo(sys.argv[2])
    zones, d = load(folder)
    h = hourly_frame(zones, d, tz)
    print(f"{len(h['t'])} hours from {dt.datetime.fromtimestamp(h['t'][0], tz):%Y-%m-%d} to {dt.datetime.fromtimestamp(h['t'][-1], tz):%Y-%m-%d}")
    for zone in zones:
        other = next(z for z in zones if z != zone)
        names, X = design(h, zone, other)
        y = h[f"d_{zone}"]
        beta, se, keep = fit(X, y)
        print(f"\n== {zone}: degrees per hour ({keep.sum()} hours used, {np.isfinite(y).sum() - keep.sum()} left out as not fitting)")
        for name, b, s in zip(names, beta, se):
            sure = "" if abs(b) > 2 * s else "   (not told apart from zero)"
            print(f"   {name:44s} {b:+7.3f}  give or take {2 * s:.3f}{sure}")
        # judged on months it was not fitted on, against "nothing changes"
        errs, base, errs3, base3 = [], [], [], []
        for month in sorted(set(h["month"])):
            test = (h["month"] == month) & np.isfinite(y) & np.isfinite(X).all(axis=1)
            train = (h["month"] != month)
            if test.sum() < 100:
                continue
            b2, _, _ = fit(X[train], y[train])
            pred = X[test] @ b2
            errs.append(np.abs(pred - y[test]))
            base.append(np.abs(y[test]))
            # three hours ahead: add up three predicted hours, each from what was known of that hour
            where = np.where(test)[0]
            where = where[where + 2 < len(y)]
            ok3 = np.isfinite(y[where] + y[where + 1] + y[where + 2]) & np.isfinite(X[where + 1]).all(axis=1) & np.isfinite(X[where + 2]).all(axis=1)
            w = where[ok3]
            p3 = X[w] @ b2 + X[w + 1] @ b2 + X[w + 2] @ b2
            a3 = y[w] + y[w + 1] + y[w + 2]
            errs3.append(np.abs(p3 - a3))
            base3.append(np.abs(a3))
        e, b0, e3, b3 = (np.concatenate(x) for x in (errs, base, errs3, base3))
        print(f"   on months it was not fitted on: one hour ahead it is off by {e.mean():.2f} degrees on average; assuming nothing changes is off by {b0.mean():.2f}")
        print(f"   three hours ahead: off by {e3.mean():.2f}; assuming nothing changes: {b3.mean():.2f}")
