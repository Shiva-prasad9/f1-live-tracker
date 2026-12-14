"""Forecast of lap times for a race that has not been run yet, from previous seasons at that circuit.

The history-only prediction: the circuit's pace from its latest dry edition (plus this season's shift), then each
driver's effect, the tyre, its age, the fuel burnt and the track temperature. Once the race starts the live predictor
takes over, calibrates on the real laps and learns each driver; this is only the starting point.
"""
from __future__ import annotations

import logging
import math
import time
from datetime import datetime, timezone
from typing import Callable

from .. import openf1
from . import live
from .features import COMPOUNDS, TEMP_REF
from .laptable import parse_date
from .model import PaceModel
from .store import Store

log = logging.getLogger(__name__)
REF_AGE, REF_FRAC = 8, 0.5     # the "typical lap" shown per tyre: 8 laps old, half way through the race
_UPCOMING = {"t": 0.0, "val": None}
_MODEL = {"key": None, "model": None}


def circuits(store: Store) -> list[dict]:
    """Circuits the model has dry history for, with their latest edition."""
    best: dict[int, dict] = {}
    for s in store.sessions():
        if s["status"] == "ok" and not s["wet"] and s["race_laps"]:
            if s["circuit_key"] not in best or s["date_start"] > best[s["circuit_key"]]["date_start"]:
                best[s["circuit_key"]] = s
    return sorted(({"circuit_key": k, "circuit": s["circuit"], "last_year": s["year"], "laps": s["race_laps"],
                    "meeting": s["meeting_name"]} for k, s in best.items()), key=lambda c: c["circuit"] or "")


def lineup(store: Store) -> list[dict]:
    """The drivers of the most recent race: the best guess for who races next."""
    ok = [s for s in store.sessions() if s["status"] == "ok"]
    if not ok:
        return []
    last = max(ok, key=lambda s: s["date_start"])
    with_laps = {l["driver"] for l in store.laps(last["session_key"]) if l["lap_time"] is not None}
    return [d for d in store.drivers(last["session_key"]) if d["driver"] in with_laps and d["acronym"]]


def upcoming_race(now: datetime | None = None, get: Callable = openf1.get, ttl: float = 3600.0) -> dict | None:
    """The next race on the calendar (from OpenF1), or None if it cannot be found (offline, season over)."""
    now = now or datetime.now(timezone.utc)
    if _UPCOMING["val"] is not None and time.time() - _UPCOMING["t"] < ttl:
        return _UPCOMING["val"] or None
    found = None
    try:
        sessions = [s for s in get("sessions", use_cache=False, year=now.year, session_name="Race")
                    if s.get("date_end") and parse_date(s["date_end"]) > now]
        meetings = {m["meeting_key"]: m for m in get("meetings", use_cache=False, year=now.year)}
        if sessions:
            s = min(sessions, key=lambda s: s["date_start"])
            found = {"circuit_key": s.get("circuit_key"), "circuit": s.get("circuit_short_name"), "date": s["date_start"],
                     "name": meetings.get(s["meeting_key"], {}).get("meeting_name") or f"{s.get('location', '')} Grand Prix"}
    except openf1.OpenF1Error as e:
        log.info("could not look up the next race: %s", e)
    _UPCOMING.update(t=time.time(), val=found or {})
    return found


def _model(store: Store) -> PaceModel:
    from . import service
    key = (str(store.path), service.fingerprint(store))
    if _MODEL["key"] != key:
        _MODEL.update(key=key, model=PaceModel(live._frame(store), live._params()).fit())
    return _MODEL["model"]


def _track_temp(store: Store, session_key: int) -> float:
    r = store.rows("SELECT AVG(track_temp) FROM laps WHERE session_key=? AND track_temp IS NOT NULL", (session_key,))
    return float(r[0][0]) if r and r[0][0] is not None else TEMP_REF


def pre_race_error(store: Store) -> float | None:
    """How far off the history-only forecast has been lately (seconds per lap, representative laps)."""
    r = store.rows("""SELECT AVG(ABS(p.actual - p.pre)) FROM pred_laps p JOIN sessions s USING (session_key)
                      WHERE p.clean = 1 AND p.pre IS NOT NULL AND s.year >= (SELECT MAX(year) FROM sessions) - 1""")
    return float(r[0][0]) if r and r[0][0] is not None else None


def forecast(circuit_key: int, first: str = "MEDIUM", second: str = "HARD", pit_lap: int | None = None,
             store: Store | None = None, now: datetime | None = None) -> dict:
    """Predicted lap times for every driver of the current line-up at one circuit, for a one-stop plan."""
    store = store or Store()
    now = now or datetime.now(timezone.utc)
    first, second = first.upper(), second.upper()
    if first not in COMPOUNDS or second not in COMPOUNDS:
        raise ValueError("compounds must be SOFT, MEDIUM or HARD")
    cir = next((c for c in circuits(store) if c["circuit_key"] == circuit_key), None)
    if cir is None:
        return {"available": False, "reason": "There is no dry race at this circuit in the data, so there is nothing to forecast from."}
    try:
        m = _model(store)
    except ValueError:
        return {"available": False, "reason": "The model has no data yet. Download the dataset first."}
    base = m.base_log(circuit_key, now.year)
    if base is None:
        return {"available": False, "reason": "No dry race at this circuit to learn from."}
    n_laps = int(cir["laps"])
    pit = int(pit_lap) if pit_lap else max(5, round(0.4 * n_laps))
    pit = min(max(pit, 4), n_laps - 4)
    last = max((s for s in store.sessions() if s["circuit_key"] == circuit_key and s["status"] == "ok" and not s["wet"]),
               key=lambda s: s["date_start"])
    temp = _track_temp(store, last["session_key"])
    plan = []
    for n in range(1, n_laps + 1):
        if n == 1 or n in (pit, pit + 1):
            plan.append(None)                                  # the standing start, the in-lap and the out-lap
        elif n < pit:
            plan.append((first, n - 1))                        # age = laps already on the set
        else:
            plan.append((second, n - (pit + 1)))
    out = []
    for d in lineup(store):
        code = d["acronym"]
        laps = [None if p is None else round(math.exp(base + m.effect(code, circuit_key, p[0], p[1], n / n_laps, temp)), 3)
                for n, p in enumerate(plan, 1)]
        ref = {c: round(math.exp(base + m.effect(code, circuit_key, c, REF_AGE, REF_FRAC, temp)), 3) for c in COMPOUNDS}
        valid = [t for t in laps if t is not None]
        out.append({"driver": code, "name": d["name"], "team": d["team"], "colour": d["team_colour"],
                    "avg": round(sum(valid) / len(valid), 3), "laps": laps, "ref": ref})
    out.sort(key=lambda r: r["avg"])
    return {"available": True, "circuit_key": circuit_key, "circuit": cir["circuit"], "meeting": cir["meeting"],
            "laps": n_laps, "last_year": cir["last_year"], "pit": pit, "plan": [first, second], "track_temp": round(temp, 1),
            "reference": {"age": REF_AGE, "frac": REF_FRAC}, "error": pre_race_error(store), "drivers": out}
