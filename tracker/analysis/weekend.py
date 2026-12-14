"""Weekend adjustment: use the same weekend's practice, sprint and qualifying to sharpen a race prediction.

The base pace model is trained on past race laps only. Before a race, its error is dominated by the
**base level** (how fast this weekend's track is) and by drivers whose form has changed. The weekend
sessions measure both, with caveats:

* **Practice and sprint long runs** (>= 5 consecutive laps on one set, within 3 % of the stint median):
  the lap times, corrected for tyre compound and age by the base model, give
    - a weekend pace level -> blended with the history-based race level, after removing the typical
      practice-to-race offset (fuel loads differ; learnt only from earlier weekends), and
    - each driver's form relative to the field -> compared with the model's driver effect.
  Fuel is unknown in practice, so only *relative* information is trusted and the absolute offset is learnt.
* **Qualifying**: low fuel, new softs, one lap. Never used as a lap time; only each driver's best lap
  relative to the field median, as a small nudge to their driver effect.

How much each signal counts (``WeekendParams``) is decided by the time-ordered backtest
(``tracker.analysis.weekend_backtest``); a weight of 0 switches a signal off. Every driver nudge is capped.
"""
from __future__ import annotations

import logging
import math
import statistics
from dataclasses import asdict, dataclass, field
from datetime import timedelta
from typing import Callable

import numpy as np

from .. import openf1
from .features import COMPOUNDS
from .laptable import parse_date

log = logging.getLogger(__name__)

PRACTICE = ("Practice 1", "Practice 2", "Practice 3", "Sprint")
QUALI = ("Qualifying",)
LONG_RUN_LAPS = 5        # consecutive usable laps on one set to count as a long run
LONG_RUN_SPREAD = 0.03   # laps within 3 % of the stint median
QUALI_CUTOFF = 1.07      # 107 % of the best lap: slower "best laps" are aborted runs or problems
FP_FRAC = 0.3            # assumed fuel state of a practice long run (the learnt offset absorbs the error)
MIN_FP_LAPS = 30         # field-wide long-run laps needed before the weekend level is trusted
MIN_DRIVER_LAPS = 5      # a driver's long-run laps needed for a form estimate
CAP = 0.015              # largest driver nudge (log, ~1.5 % of lap time)


@dataclass(frozen=True)
class WeekendParams:
    w_level: float = 0.0     # weight of the practice-based level vs history (0..1)
    a_fp: float = 0.0        # pull of a driver's effect toward their practice form
    a_q: float = 0.0         # pull toward their qualifying gap

    def as_dict(self) -> dict:
        return asdict(self)

    @property
    def active(self) -> bool:
        return bool(self.w_level or self.a_fp or self.a_q)


@dataclass
class WeekendData:
    """What the weekend sessions say, before any weighting. All values in log seconds."""
    fp_level: float | None = None                       # field long-run level, model-corrected, no driver term
    fp_form: dict[str, float] = field(default_factory=dict)   # driver -> long-run residual minus field median
    q_gap: dict[str, float] = field(default_factory=dict)     # driver -> best quali lap minus field median
    fp_laps: int = 0
    sessions: list[str] = field(default_factory=list)


# ---- fetching -------------------------------------------------------------------------------------
def weekend_sessions(race: dict, get: Callable = openf1.get) -> list[dict]:
    """Practice / sprint / qualifying sessions of the race's weekend that ended before the race started."""
    start = parse_date(race["date_start"])
    out = []
    for s in get("sessions", year=race["year"]):
        if s.get("circuit_key") != race["circuit_key"] or not s.get("date_start") or not s.get("date_end"):
            continue
        d = parse_date(s["date_start"])
        if start - timedelta(days=4) < d and parse_date(s["date_end"]) <= start \
                and s.get("session_name") in PRACTICE + QUALI:
            out.append(s)
    return sorted(out, key=lambda s: s["date_start"])


def _laps_with_tyres(session_key: int, get: Callable) -> list[dict]:
    """Laps with driver acronym, compound and tyre age attached (dry slicks only)."""
    laps = get("laps", session_key=session_key)
    stints = get("stints", session_key=session_key)
    drivers = {d["driver_number"]: d.get("name_acronym") or f"#{d['driver_number']}"
               for d in get("drivers", session_key=session_key)}
    by_car: dict[int, list[dict]] = {}
    for st in stints:
        by_car.setdefault(st["driver_number"], []).append(st)
    out = []
    for lp in laps:
        t = lp.get("lap_duration")
        if not t or lp.get("is_pit_out_lap"):
            continue
        n = lp["lap_number"]
        st = next((s for s in by_car.get(lp["driver_number"], [])
                   if (s.get("lap_start") or 0) <= n <= (s.get("lap_end") or 10 ** 6)), None)
        if not st or st.get("compound") not in COMPOUNDS:
            continue
        out.append({"driver": drivers.get(lp["driver_number"], f"#{lp['driver_number']}"), "lap": n, "t": float(t),
                    "compound": st["compound"], "stint": st.get("stint_number"),
                    "age": (st.get("tyre_age_at_start") or 0) + n - (st.get("lap_start") or n)})
    return out


def long_runs(laps: list[dict]) -> list[dict]:
    """Laps that belong to a long run: >= LONG_RUN_LAPS consecutive laps within LONG_RUN_SPREAD of the stint median."""
    out = []
    groups: dict[tuple, list[dict]] = {}
    for lp in laps:
        groups.setdefault((lp["driver"], lp["stint"]), []).append(lp)
    for g in groups.values():
        g.sort(key=lambda x: x["lap"])
        med = statistics.median(x["t"] for x in g)
        ok = [x for x in g if abs(x["t"] / med - 1) <= LONG_RUN_SPREAD]
        run: list[dict] = []
        for x in ok:
            if run and x["lap"] != run[-1]["lap"] + 1:
                if len(run) >= LONG_RUN_LAPS:
                    out += run
                run = []
            run.append(x)
        if len(run) >= LONG_RUN_LAPS:
            out += run
    return out


def collect(race: dict, model, get: Callable = openf1.get) -> WeekendData:
    """Measure the weekend sessions of ``race`` with ``model`` (a fitted PaceModel) for tyre corrections."""
    wd = WeekendData()
    fp_laps, q_best = [], {}
    for s in weekend_sessions(race, get):
        try:
            laps = _laps_with_tyres(s["session_key"], get)
        except openf1.OpenF1Locked:
            raise
        except openf1.OpenF1Error as e:
            log.warning("weekend session %s skipped: %s", s["session_key"], e)
            continue
        if not laps:
            continue
        wd.sessions.append(s["session_name"])
        if s["session_name"] in QUALI:
            for lp in laps:
                if lp["t"] < q_best.get(lp["driver"], 1e9):
                    q_best[lp["driver"]] = lp["t"]
        else:
            fp_laps += long_runs(laps)

    if len(fp_laps) >= MIN_FP_LAPS:
        eff = model.effects([""] * len(fp_laps), race["circuit_key"], [x["compound"] for x in fp_laps],
                            [x["age"] for x in fp_laps], [FP_FRAC] * len(fp_laps), [30.0] * len(fp_laps))
        res = np.log([x["t"] for x in fp_laps]) - eff
        ok = ~np.isnan(res)
        drv = np.array([x["driver"] for x in fp_laps])[ok]
        res = res[ok]
        wd.fp_laps = int(len(res))
        per = {d: float(np.median(res[drv == d])) for d in set(drv) if (drv == d).sum() >= MIN_DRIVER_LAPS}
        if per:
            mid = statistics.median(per.values())
            wd.fp_level = float(np.median(res))
            wd.fp_form = {d: v - mid for d, v in per.items()}
    if q_best:
        pole = min(q_best.values())
        good = {d: math.log(t) for d, t in q_best.items() if t <= pole * QUALI_CUTOFF}
        if len(good) >= 8:
            mid = statistics.median(good.values())
            wd.q_gap = {d: v - mid for d, v in good.items()}
    return wd


# ---- applying -------------------------------------------------------------------------------------
def driver_nudges(wd: WeekendData, model_effects: dict[str, float], p: WeekendParams) -> dict[str, float]:
    """Per-driver change (log) to the model's driver effect. ``model_effects``: drivers in this race."""
    if not model_effects or not (p.a_fp or p.a_q):
        return {}
    mid = statistics.median(model_effects.values())
    out = {}
    for d, e in model_effects.items():
        rel = e - mid
        delta = 0.0
        if p.a_fp and d in wd.fp_form:
            delta += p.a_fp * (wd.fp_form[d] - rel)
        if p.a_q and d in wd.q_gap:
            delta += p.a_q * (wd.q_gap[d] - rel)
        out[d] = max(-CAP, min(CAP, delta))
    return out


def blended_level(base_hist: float | None, wd: WeekendData, offset: float | None, p: WeekendParams) -> float | None:
    """History-based race level blended with the practice level (+ learnt practice-to-race offset)."""
    if wd.fp_level is None or offset is None or not p.w_level:
        return base_hist
    fp = wd.fp_level + offset
    if base_hist is None:
        return fp
    return (1 - p.w_level) * base_hist + p.w_level * fp
