"""Replay stored races lap by lap through the live predictor and keep predicted against actual.

Every lap of a past race is fed to ``LivePredictor`` in the order it happened, exactly as the live page does, so the
prediction logged for a lap is the one that existed *before* that lap: model trained only on earlier races, race level
calibrated from the laps already driven, and what has been learned about that driver this race. Three predictions are
kept per lap:

    pre       history only (the forecast made before the race starts)
    static    the model with the race level calibrated, nothing learned about the driver
    adaptive  static plus what was learned about the driver's pace and tyre wear (what the page shows)

The log is what the accuracy page reads and what the learning settings are tuned on.
"""
from __future__ import annotations

import json
import logging
import math
import statistics
from dataclasses import dataclass
from datetime import datetime, timezone
from typing import Callable

import numpy as np

from . import live
from .features import TEMP_REF
from .laptable import parse_date
from .live import LivePredictor
from .model import PaceModel
from .online import Adapt, load_adapt, save_adapt
from .store import Store

log = logging.getLogger(__name__)
HOLDOUT_FROM = 2026          # settings are tuned on earlier seasons only
MIN_HISTORY = 12             # earlier dry races needed before a race is replayed
REASON_MAP = {"pit_in": "pit", "pit_out": "pit"}


@dataclass
class RaceInput:
    key: int
    year: int
    name: str
    circuit: str
    circuit_key: int
    date: str
    total: int
    model: PaceModel
    rows: list[dict]
    eff: np.ndarray


def _rows(store: Store, session: dict) -> list[dict]:
    names = {d["driver"]: d["acronym"] or f"#{d['driver']}" for d in store.drivers(session["session_key"])}
    out = []
    for l in store.laps(session["session_key"]):
        if l["lap_time"] is None:
            continue
        out.append({"driver": names.get(l["driver"], f"#{l['driver']}"), "lap": l["lap"], "lap_time": l["lap_time"],
                    "compound": l["compound"], "age": l["tyre_age"], "frac": l["lap_frac"], "temp": l["track_temp"],
                    "rain": bool(l["rain"]), "reason": REASON_MAP.get(l["reason"], l["reason"])})
    return out


def eligible(store: Store) -> list[dict]:
    """The dry races that can be replayed: they need enough earlier races for the model to learn from."""
    try:
        frame = live._frame(store)
    except ValueError:
        return []
    dates = sorted(r["date"] for r in frame.races)
    return [s for s in store.sessions()
            if s["status"] == "ok" and not s["wet"] and s["race_laps"]
            and sum(1 for d in dates if d < parse_date(s["date_start"]).timestamp() / 86400.0) >= MIN_HISTORY]


def prepare(store: Store, params=None, keys: list[int] | None = None, years: list[int] | None = None) -> list[RaceInput]:
    """Everything needed to replay each dry race: the model trained only on earlier races, and its effect for every lap."""
    out = []
    todo = eligible(store)
    if not todo:
        return out
    frame = live._frame(store)
    params = params or live._params()
    for s in todo:
        if (keys and s["session_key"] not in keys) or (years and s["year"] not in years):
            continue
        when = parse_date(s["date_start"]).timestamp() / 86400.0
        rows = _rows(store, s)
        if not rows:
            continue
        model = PaceModel(frame, params).fit(as_of=when)
        eff = model.effects([r["driver"] for r in rows], s["circuit_key"], [r["compound"] for r in rows],
                            [r["age"] or 0 for r in rows], [r["frac"] or 0 for r in rows],
                            [r["temp"] if r["temp"] is not None else TEMP_REF for r in rows])
        out.append(RaceInput(s["session_key"], s["year"], s["meeting_name"], s["circuit"], s["circuit_key"],
                             s["date_start"], s["race_laps"], model, rows, eff))
    return out


def simulate(inp: RaceInput, adapt: Adapt) -> list[dict]:
    """Replay one race. Returns one record per lap (see ``LivePredictor.lap``) plus driver, tyre and age."""
    lp = LivePredictor(inp.model, inp.circuit_key, int(inp.date[:4]), inp.total, adapt)
    out = []
    for r, e in zip(inp.rows, inp.eff):
        rec = lp.lap(r["driver"], r["lap"], r["lap_time"], r["compound"], r["age"], inp.total, r["temp"], r["rain"],
                     r["reason"], eff=None if math.isnan(e) else float(e), with_next=False)
        rec["comp"], rec["age"] = r["compound"], r["age"]
        out.append(rec)
    return out


def score(records: list[dict]) -> dict:
    """Errors (seconds) of the three predictions on the laps they are meant for: representative laps."""
    use = [r for r in records if r["clean"] and r["pred"] is not None]
    pre = [r for r in records if r["clean"] and r["pre"] is not None]
    mae = lambda rs, k: statistics.mean(abs(r["actual"] - r[k]) for r in rs) if rs else None  # noqa: E731
    return {"n": len(use), "adaptive": mae(use, "pred"), "static": mae(use, "static"), "pre": mae(pre, "pre"),
            "bias": statistics.mean(r["actual"] - r["pred"] for r in use) if use else None}


# ---------------------------------------------------------------------------------------------------
# persistence
# ---------------------------------------------------------------------------------------------------
def build_log(store: Store, adapt: Adapt | None = None, keys: list[int] | None = None,
              progress: Callable[[int, int, str], None] | None = None) -> int:
    """(Re)build the predicted-vs-actual log for the given races (default: every dry race). Returns races logged."""
    adapt = adapt or load_adapt()
    inputs = prepare(store, keys=keys)
    for i, inp in enumerate(inputs, 1):
        if progress:
            progress(i, len(inputs), f"{inp.year} {inp.name}")
        store.save_pred_laps(inp.key, [
            (inp.key, r["car"], r["lap"], r["comp"], r["age"], int(r["clean"]), r["reason"], r["actual"],
             r["pre"], r["static"], r["pred"], r["state"]) for r in simulate(inp, adapt)])
    from .model import MODEL_VERSION
    if keys is None:       # a partial build keeps the settings of the full one it extends
        store.set_meta("pred_log", json.dumps({"adapt": adapt.as_dict(), "model_version": MODEL_VERSION, "races": len(inputs),
                                               "built_at": datetime.now(timezone.utc).isoformat(timespec="seconds")}))
    else:
        meta = json.loads(store.get_meta("pred_log") or "{}")
        meta.update(races=len(store.logged_sessions()), built_at=datetime.now(timezone.utc).isoformat(timespec="seconds"))
        store.set_meta("pred_log", json.dumps(meta))
    return len(inputs)


def refresh_log(store: Store, redownloaded: list[int] | None = None) -> int:
    """Bring the log up to date: new races are added (and races that were just downloaded again, whose data may have
    changed); if the model or the learning settings changed since the log was built, everything is rebuilt.
    Returns the number of races (re)logged."""
    from .model import MODEL_VERSION
    adapt = load_adapt()
    try:
        meta = json.loads(store.get_meta("pred_log") or "{}")
    except ValueError:
        meta = {}
    stale = meta.get("model_version") != MODEL_VERSION or meta.get("adapt") != adapt.as_dict()
    keys = None if stale else sorted(set(missing_races(store)) | set(redownloaded or []))
    if keys is not None and not keys:
        return 0
    return build_log(store, adapt, keys=keys)


def missing_races(store: Store) -> list[int]:
    """Races that can be replayed but are not in the log yet (new races are added to it as they arrive)."""
    have = store.logged_sessions()
    return [s["session_key"] for s in eligible(store) if s["session_key"] not in have]


# ---------------------------------------------------------------------------------------------------
# tuning
# ---------------------------------------------------------------------------------------------------
GRID = {"sd_delta": (0.0, 0.002, 0.004, 0.006, 0.01), "sd_gamma": (0.0, 0.001, 0.002, 0.004),
        "sd_noise": (0.005, 0.0075, 0.01, 0.015), "q_delta": (0.0, 1e-6, 5e-6, 2e-5), "new_set_sd_delta": (0.0, 0.002, 0.004)}


def objective(inputs: list[RaceInput], adapt: Adapt) -> float:
    """Mean one-lap-ahead error (s) over races, equal weight per race."""
    errs = [s["adaptive"] for s in (score(simulate(i, adapt)) for i in inputs) if s["adaptive"] is not None]
    return statistics.mean(errs)


def tune(store: Store, grid: dict | None = None, rounds: int = 2,
         progress: Callable[[str], None] | None = None) -> tuple[Adapt, dict]:
    """Coordinate descent on the learning settings using races before the holdout season only."""
    grid = grid or GRID
    inputs = [i for i in prepare(store) if i.year < HOLDOUT_FROM]
    if not inputs:
        return Adapt(), {"note": "not enough history to tune"}
    best = Adapt()
    off = objective(inputs, Adapt.off())
    best_err = objective(inputs, best)
    for rnd in range(rounds):
        for name, values in grid.items():
            for v in values:
                cand = Adapt(**{**best.as_dict(), name: v})
                err = objective(inputs, cand)
                if err < best_err - 1e-5:
                    best, best_err = cand, err
            if progress:
                progress(f"round {rnd + 1}: {name} -> {getattr(best, name)} (error {best_err:.4f} s)")
    return best, {"races": len(inputs), "error_before": off, "error_tuned": best_err}


# ---------------------------------------------------------------------------------------------------
# what the pages show
# ---------------------------------------------------------------------------------------------------
_USE = "p.clean = 1 AND p.adaptive IS NOT NULL"
_COLS = f"""COUNT(CASE WHEN {_USE} THEN 1 END),
    AVG(CASE WHEN {_USE} THEN ABS(p.actual - p.adaptive) END), AVG(CASE WHEN {_USE} THEN ABS(p.actual - p.static) END),
    AVG(CASE WHEN p.clean = 1 AND p.pre IS NOT NULL THEN ABS(p.actual - p.pre) END),
    AVG(CASE WHEN {_USE} THEN p.actual - p.adaptive END)"""


def _err(row: tuple) -> dict:
    n, ad, st, pre, bias = row
    return {"n": n, "adaptive": ad, "static": st, "pre": pre, "bias": bias}


def accuracy(store: Store) -> dict:
    """How accurate the predictions have been, over all logged races: by race, season and tyre."""
    races = [{"session_key": r[0], "year": r[1], "name": r[2], "circuit": r[3], "date": r[4][:10], **_err(r[5:])}
             for r in store.rows(f"""SELECT s.session_key, s.year, s.meeting_name, s.circuit, s.date_start, {_COLS}
                                      FROM pred_laps p JOIN sessions s USING (session_key) GROUP BY s.session_key
                                      ORDER BY s.date_start""") if r[5]]
    seasons = [{"year": r[0], "races": r[1], **_err(r[2:])}
               for r in store.rows(f"""SELECT s.year, COUNT(DISTINCT s.session_key), {_COLS}
                                       FROM pred_laps p JOIN sessions s USING (session_key) GROUP BY s.year ORDER BY s.year""") if r[2]]
    tyres = [{"comp": r[0], **_err(r[1:])}
             for r in store.rows(f"SELECT p.comp, {_COLS} FROM pred_laps p WHERE p.comp IN ('SOFT','MEDIUM','HARD') GROUP BY p.comp")]
    order = {"SOFT": 0, "MEDIUM": 1, "HARD": 2}
    tyres.sort(key=lambda t: order[t["comp"]])
    try:
        info = json.loads(store.get_meta("pred_log") or "{}")
    except ValueError:
        info = {}
    adapt_info = {}
    try:
        from .online import ADAPT_FILE
        adapt_info = json.loads(ADAPT_FILE.read_text()).get("info", {})
    except (OSError, ValueError):
        pass
    return {"races": races, "seasons": seasons, "tyres": tyres, "adapt": load_adapt().as_dict(), "adapt_info": adapt_info,
            "built_at": info.get("built_at"), "holdout_from": HOLDOUT_FROM}


def recent_errors(store: Store) -> dict:
    """Pooled errors of the last two seasons: what the forecast page quotes as typical."""
    rows = store.rows(f"""SELECT {_COLS} FROM pred_laps p JOIN sessions s USING (session_key)
                          WHERE s.year >= (SELECT MAX(year) FROM sessions WHERE status = 'ok') - 1""")
    e = _err(rows[0]) if rows else {"pre": None, "adaptive": None}
    return {"pre": e["pre"], "adaptive": e["adaptive"]}


def race_review(store: Store, session_key: int) -> dict | None:
    """Predicted against actual for every lap of one logged race, with the error of each driver and tyre."""
    s = store.session(session_key)
    if s is None or session_key not in store.logged_sessions():
        return None
    names = {d["acronym"]: d for d in store.drivers(session_key) if d["acronym"]}
    drivers = []
    for r in store.rows(f"""SELECT p.driver, {_COLS} FROM pred_laps p WHERE p.session_key = ? GROUP BY p.driver""", (session_key,)):
        if not r[1]:
            continue
        info = names.get(r[0], {})
        drivers.append({"driver": r[0], "name": info.get("name"), "team": info.get("team"), "colour": info.get("team_colour"), **_err(r[1:])})
    tyres: dict[str, dict] = {}
    for r in store.rows(f"SELECT p.driver, p.comp, {_COLS} FROM pred_laps p WHERE p.session_key = ? AND p.comp IN ('SOFT','MEDIUM','HARD') GROUP BY p.driver, p.comp", (session_key,)):
        if r[2]:
            tyres.setdefault(r[0], {})[r[1]] = {"n": r[2], "adaptive": r[3], "bias": r[6]}
    for d in drivers:
        d["tyres"] = tyres.get(d["driver"], {})
    drivers.sort(key=lambda d: d["adaptive"])
    laps = [[l["driver"], l["lap"], l["comp"], l["age"], l["clean"], l["reason"], l["actual"], l["pre"], l["static"], l["adaptive"]]
            for l in store.pred_laps(session_key)]
    total = store.rows(f"SELECT {_COLS} FROM pred_laps p WHERE p.session_key = ?", (session_key,))[0]
    return {"race": {"session_key": session_key, "year": s["year"], "name": s["meeting_name"], "circuit": s["circuit"],
                     "date": s["date_start"][:10], "laps": s["race_laps"], **_err(total)}, "drivers": drivers, "laps": laps}
