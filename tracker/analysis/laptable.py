"""Tagged lap table: one row per driver lap, joined with tyre, weather and traffic information.

Every lap is kept. A lap that is not representative of a car's true pace carries an ``reason``
(why it was excluded) and ``clean = False``; laps with ``reason is None`` are the ones the pace model
trains on. Everything here is a pure function over already-fetched OpenF1 payloads.
"""
from __future__ import annotations

import bisect
import statistics
from datetime import datetime, timedelta, timezone

# Tunable thresholds (changing one only needs `analysis-rebuild`, no re-download).
TRAFFIC_GAP = 1.5      # s: median gap to the car ahead below this = dirty air
SLOW_FACTOR = 1.07     # laps slower than this x the race median are not representative
WET_SHARE = 0.10       # a race is "wet" when more than this share of laps is on rain tyres / rain
NEUTRAL_TAIL = 60      # s: laps stay excluded this long after a safety car / VSC ends

COMPOUNDS = ("SOFT", "MEDIUM", "HARD", "INTERMEDIATE", "WET")
REASONS = {
    "no_time": "No lap time",
    "no_start": "No lap start time",
    "lap1": "Lap 1",
    "pit_in": "In-lap",
    "pit_out": "Out-lap",
    "neutralised": "Safety car / VSC / red flag",
    "traffic": "Traffic (dirty air)",
    "slow": "Slow lap",
}
WET_COMPOUNDS = ("INTERMEDIATE", "WET")


def parse_date(s: str) -> datetime:
    d = datetime.fromisoformat(s.replace("Z", "+00:00"))
    return d if d.tzinfo else d.replace(tzinfo=timezone.utc)


def neutral_windows(messages: list[dict]) -> list[tuple[datetime, datetime]]:
    """Safety car, VSC and red-flag periods from race control messages."""
    wins, start = [], None
    for m in sorted((m for m in messages if m.get("date")), key=lambda m: m["date"]):
        txt = (m.get("message") or "").upper()
        flag, scope = m.get("flag"), m.get("scope")
        if flag == "CHEQUERED":  # race over: close anything still open, ignore whatever follows
            if start is not None:
                wins.append((start, parse_date(m["date"])))
                start = None
            break
        deployed = "DEPLOYED" in txt and "SAFETY CAR" in txt
        if start is None:
            if deployed or flag == "RED":
                start = parse_date(m["date"])
        elif "IN THIS LAP" in txt or "ENDING" in txt or (flag in ("GREEN", "CLEAR") and scope in (None, "Track")):
            wins.append((start, parse_date(m["date"]) + timedelta(seconds=NEUTRAL_TAIL)))
            start = None
    if start is not None:  # never closed (e.g. race finished under the safety car)
        wins.append((start, start + timedelta(hours=3)))
    return wins


def _nearest_weather(weather: list[dict]):
    pts = sorted((parse_date(w["date"]).timestamp(), w) for w in weather if w.get("date"))
    times = [p[0] for p in pts]

    def at(ts: float) -> dict | None:
        if not pts:
            return None
        i = bisect.bisect_left(times, ts)
        near = [pts[j] for j in (i - 1, i) if 0 <= j < len(pts)]
        return min(near, key=lambda p: abs(p[0] - ts))[1]

    return at


def _stint_lookup(stints: list[dict]):
    by: dict[int, list[dict]] = {}
    for s in stints:
        by.setdefault(s["driver_number"], []).append(s)
    for v in by.values():
        v.sort(key=lambda s: s.get("stint_number") or 0)

    def at(driver: int, lap: int):
        for s in by.get(driver, []):
            end = s.get("lap_end") or 10**6
            if s["lap_start"] <= lap <= end:
                age = (s.get("tyre_age_at_start") or 0) + lap - s["lap_start"]
                return _compound(s.get("compound")), age, s.get("stint_number")
        return None, None, None

    in_laps = {(d, v[i]["lap_end"]) for d, v in by.items() for i in range(len(v) - 1) if v[i].get("lap_end")}
    return at, in_laps


def _compound(c: str | None) -> str | None:
    """Only real race compounds; 'UNKNOWN' / 'TEST_UNKNOWN' / '' become None (tyre not known)."""
    c = (c or "").upper()
    return c if c in COMPOUNDS else None


def _unique_laps(laps: list[dict]) -> list[dict]:
    """One entry per (driver, lap): if OpenF1 repeats a lap, keep the one that has a lap time."""
    best: dict[tuple, dict] = {}
    for l in laps:
        k = (l["driver_number"], l["lap_number"])
        if k not in best or (l.get("lap_duration") and not best[k].get("lap_duration")):
            best[k] = l
    return sorted(best.values(), key=lambda l: (l["driver_number"], l["lap_number"]))


def _lap_starts(laps: list[dict]) -> dict[tuple, datetime | None]:
    """Lap start times; a missing one is rebuilt from the previous lap's start + duration."""
    out: dict[tuple, datetime | None] = {}
    prev: dict[int, datetime | None] = {}
    for l in laps:  # sorted by driver, lap
        d, start = l["driver_number"], None
        if l.get("date_start"):
            start = parse_date(l["date_start"])
        elif prev.get(d) is not None and l.get("lap_number", 0) > 1:
            start = prev[d]
        out[(d, l["lap_number"])] = start
        prev[d] = start + timedelta(seconds=l["lap_duration"]) if (start and l.get("lap_duration")) else None
    return out


def _number(v) -> float | None:
    if isinstance(v, (int, float)):
        return float(v)
    if isinstance(v, str):
        try:
            return float(v.lstrip("+"))
        except ValueError:
            return None  # e.g. "+1 LAP"
    return None


def _gap_lookup(intervals: list[dict]):
    """Median gap to the car ahead over a lap window (carrying the last sample before it forward)."""
    by: dict[int, list[tuple[float, float | None]]] = {}
    for r in intervals:
        if r.get("date"):
            by.setdefault(r["driver_number"], []).append((parse_date(r["date"]).timestamp(), _number(r.get("interval"))))
    times = {}
    for d, v in by.items():
        v.sort(key=lambda p: p[0])
        times[d] = [p[0] for p in v]

    def over(driver: int, t0: float, t1: float) -> float | None:
        v = by.get(driver)
        if not v:
            return None
        ts = times[driver]
        i = max(0, bisect.bisect_right(ts, t0) - 1)
        j = bisect.bisect_right(ts, t1)
        vals = [x for _, x in v[i:j] if x is not None]
        return statistics.median(vals) if vals else None

    return over


def build_rows(session: dict, laps: list[dict], stints: list[dict], weather: list[dict],
               race_control: list[dict], pit: list[dict], intervals: list[dict]) -> tuple[list[dict], dict]:
    """Return (rows, meta). ``meta`` has race length, wet flag and data-completeness figures."""
    stint_at, stint_in_laps = _stint_lookup(stints)
    weather_at, gap_over = _nearest_weather(weather), _gap_lookup(intervals)
    windows = neutral_windows(race_control)
    in_laps = {(p["driver_number"], p["lap_number"]) for p in pit} | stint_in_laps
    laps = _unique_laps(laps)
    starts = _lap_starts(laps)
    race_laps = max((l["lap_number"] for l in laps), default=0)

    rows = []
    for lap in laps:
        d, n, t = lap["driver_number"], lap["lap_number"], lap.get("lap_duration")
        start = starts[(d, n)]
        end = start + timedelta(seconds=t) if (start and t) else None
        compound, age, stint = stint_at(d, n)
        w = weather_at(start.timestamp()) if start else None
        gap = gap_over(d, start.timestamp(), end.timestamp()) if end else None

        reason = None
        if not t:
            reason = "no_time"
        elif start is None:            # cannot check safety car / traffic, so cannot call it representative
            reason = "no_start"
        elif n <= 1:
            reason = "lap1"
        elif (d, n) in in_laps:
            reason = "pit_in"
        elif lap.get("is_pit_out_lap"):
            reason = "pit_out"
        elif end and any(a < end and start < b for a, b in windows):
            reason = "neutralised"
        elif gap is not None and gap < TRAFFIC_GAP:
            reason = "traffic"
        rows.append({
            "session_key": session["session_key"], "driver": d, "lap": n, "lap_time": t,
            "s1": lap.get("duration_sector_1"), "s2": lap.get("duration_sector_2"), "s3": lap.get("duration_sector_3"),
            "i1_speed": lap.get("i1_speed"), "i2_speed": lap.get("i2_speed"), "st_speed": lap.get("st_speed"),
            "date_start": start.isoformat() if start else None, "compound": compound, "tyre_age": age, "stint": stint,
            "track_temp": w.get("track_temperature") if w else None,
            "air_temp": w.get("air_temperature") if w else None,
            "rain": int(bool(w and w.get("rainfall"))),
            "gap_ahead": None if gap is None else round(gap, 3),
            "lap_frac": round(n / race_laps, 4) if race_laps else None,
            "reason": reason,
        })

    pace = [r["lap_time"] for r in rows if r["reason"] is None]
    if pace:
        cutoff = statistics.median(pace) * SLOW_FACTOR
        for r in rows:
            if r["reason"] is None and r["lap_time"] > cutoff:
                r["reason"] = "slow"
    for r in rows:
        r["clean"] = int(r["reason"] is None)

    timed = [r for r in rows if r["lap_time"]]
    share = lambda pred: (sum(1 for r in timed if pred(r)) / len(timed)) if timed else 0.0  # noqa: E731
    meta = {
        "race_laps": race_laps, "n_laps": len(timed), "n_clean": sum(r["clean"] for r in timed),
        "pct_tyre": round(share(lambda r: r["compound"] is not None), 4),
        "pct_weather": round(share(lambda r: r["track_temp"] is not None), 4),
        "pct_gap": round(share(lambda r: r["gap_ahead"] is not None), 4),
        "wet": int(share(lambda r: r["rain"] or (r["compound"] or "") in WET_COMPOUNDS) > WET_SHARE),
    }
    return rows, meta
