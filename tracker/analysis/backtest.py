"""Time-ordered backtest of the pace model, hyperparameter tuning and the report the page shows.

For every dry race: train only on races before it, predict that race's representative laps (using each
lap's actual tyre, age, fuel fraction and track temperature, as a live feed would give) and report the
mean absolute error in seconds for four variants:

  baseline      the previous dry edition's median lap for every lap (the number to beat)
  model         base level from history (latest dry edition + season shift) x the shape model
  model+cal     base level recalibrated on the first N representative laps: how live use will look
  model+oracle  base level set from the race itself: isolates the shape model from base-level error

plus, per driver, how well the model's pre-race driver effects rank the field.
"""
from __future__ import annotations

import itertools
import statistics
from datetime import datetime, timezone

import numpy as np

from .features import COMPOUNDS, Frame, load_frame
from .model import PaceModel, Params
from .store import Store

MIN_TRAIN = 12          # races of history before a race is backtested
CALIB_LAPS = 5          # laps of the race used to recalibrate
MIN_RANK_DRIVERS = 8    # drivers needed before a driver-ranking correlation means anything
HOLDOUT_FROM = 2026     # tuning only ever sees earlier seasons; this season is the untouched test
GRID = {"half_life": (90.0, 180.0, 365.0, 730.0), "lam_driver": (30.0, 100.0, 300.0),
        "lam_circuit": (300.0, 1000.0, 3000.0)}
GATE = {"max_cal_mae": 1.0, "min_win_share": 0.7}   # the pass criteria from the architecture doc


def _rank_corr(a: np.ndarray, b: np.ndarray) -> float | None:
    if len(a) < MIN_RANK_DRIVERS:
        return None
    ra, rb = np.argsort(np.argsort(a)), np.argsort(np.argsort(b))
    c = np.corrcoef(ra, rb)[0, 1]
    return None if np.isnan(c) else float(c)


def evaluate(frame: Frame, params: Params, r: int, calib_laps: int = CALIB_LAPS) -> dict | None:
    """Backtest race index ``r``. None when there is too little history or no earlier edition of the circuit."""
    race = frame.races[r]
    if sum(1 for x in frame.races if x["date"] < race["date"]) < MIN_TRAIN:
        return None
    m = PaceModel(frame, params).fit(as_of=race["date"])
    base = m.base_log(race["circuit_key"], race["year"])
    if base is None:
        return None
    a, b = frame.sl[r]
    xb, ylog, t, lap = m.row_effects(slice(a, b)), frame.y[a:b], frame.t[a:b], frame.lap[a:b]
    uniq = np.unique(lap)
    cutoff = uniq[min(calib_laps, len(uniq)) - 1]
    early, late = lap <= cutoff, lap > cutoff
    if early.sum() < 10 or late.sum() < 50:
        return None
    pred = lambda level: np.exp(level + xb)  # noqa: E731
    mae = lambda level: float(np.mean(np.abs(t[late] - pred(level)[late])))  # noqa: E731
    cal = m.calibrate(base, ylog[early], xb[early])
    oracle = m.calibrate(base, ylog, xb)
    naive = m.last_edition_median(race["circuit_key"])

    # driver level: can the pre-race driver effects order the field, and how far off is each driver's pace?
    drv = frame.drv[a:b]
    dcol = frame.driver_col
    own = frame.X[a:b, dcol:] @ m.beta[dcol:]
    pre, act, d_err, d_base = [], [], [], []
    for d in np.unique(drv):
        k = drv == d
        if k.sum() < 8:
            continue
        pre.append(m.beta[dcol + d])
        act.append(np.median(ylog[k] - (xb[k] - own[k])))
        d_err.append(abs(float(np.median(pred(base)[k])) - float(np.median(t[k]))))
        d_base.append(abs(naive - float(np.median(t[k]))))
    return {
        "session_key": race["session_key"], "year": race["year"], "circuit": race["circuit"], "name": race["name"],
        "train_races": len(m.train), "n_laps": int(late.sum()),
        "baseline": float(np.mean(np.abs(t[late] - naive))), "model": mae(base), "cal": mae(cal), "oracle": mae(oracle),
        "driver_mae": float(np.mean(d_err)) if d_err else None, "driver_mae_base": float(np.mean(d_base)) if d_base else None,
        "rank_corr": _rank_corr(np.array(pre), np.array(act)) if pre else None,
    }


def race_level(m: PaceModel, frame: Frame, r: int, base: float | None, calib_laps: int = CALIB_LAPS) -> tuple[float, int]:
    """The race's pace level (log s) set from its first ``calib_laps`` laps, and the last lap used. Falls back to
    all laps when the early ones are too few to trust (and ignores ``base``: it only matters with no laps at all)."""
    a, b = frame.sl[r]
    xb, ylog, lap = m.row_effects(slice(a, b)), frame.y[a:b], frame.lap[a:b]
    uniq = np.unique(lap)
    cutoff = int(uniq[min(calib_laps, len(uniq)) - 1])
    early = lap <= cutoff
    if early.sum() >= 10:
        return m.calibrate(base if base is not None else 0.0, ylog[early], xb[early]), cutoff
    return m.calibrate(base if base is not None else 0.0, ylog, xb), cutoff


def race_detail(frame: Frame, params: Params, r: int, calib_laps: int = CALIB_LAPS) -> dict | None:
    """Every representative lap of race ``r`` with what the model (trained only on earlier races) predicted:
    ``pred`` after recalibrating on the first laps, ``pre`` from history alone. For the page's plots."""
    race = frame.races[r]
    try:
        m = PaceModel(frame, params).fit(as_of=race["date"])
    except ValueError:
        return None
    base = m.base_log(race["circuit_key"], race["year"])
    a, b = frame.sl[r]
    xb, ylog, t, lap, comp = m.row_effects(slice(a, b)), frame.y[a:b], frame.t[a:b], frame.lap[a:b], frame.comp[a:b]
    level, cutoff = race_level(m, frame, r, base, calib_laps)
    early = lap <= cutoff
    pred = np.exp(level + xb)
    pre = np.exp(base + xb) if base is not None else None
    age = np.rint(10.0 * frame.X[a:b][np.arange(b - a), 3 + comp]).astype(int)
    late = ~early
    laps = [{"d": frame.drivers[int(frame.drv[a + i])], "lap": int(lap[i]), "actual": round(float(t[i]), 3),
             "pred": round(float(pred[i]), 3), "pre": None if pre is None else round(float(pre[i]), 3),
             "comp": COMPOUNDS[int(comp[i])], "age": int(age[i]), "early": bool(early[i])} for i in range(b - a)]
    return {"session_key": race["session_key"], "year": race["year"], "name": race["name"], "circuit": race["circuit"],
            "calib_laps": cutoff, "n": int(late.sum()),
            "mae": float(np.mean(np.abs(t[late] - pred[late]))) if late.any() else None,
            "mae_pre": float(np.mean(np.abs(t[late] - pre[late]))) if pre is not None and late.any() else None,
            "drivers": sorted({x["d"] for x in laps}), "laps": laps}


def run(frame: Frame, params: Params, targets: list[int] | None = None) -> list[dict]:
    out = []
    for r in (range(len(frame.races)) if targets is None else targets):
        res = evaluate(frame, params, r)
        if res:
            out.append(res)
    return out


def summarize(results: list[dict]) -> dict:
    if not results:
        return {"races": 0}
    mean = lambda k: float(statistics.mean(r[k] for r in results if r[k] is not None))  # noqa: E731
    ranks = [r["rank_corr"] for r in results if r["rank_corr"] is not None]
    return {"races": len(results), "baseline": mean("baseline"), "model": mean("model"), "cal": mean("cal"),
            "oracle": mean("oracle"), "win_share": sum(r["cal"] < r["baseline"] for r in results) / len(results),
            "driver_mae": mean("driver_mae"), "driver_mae_base": mean("driver_mae_base"),
            "rank_corr": float(statistics.mean(ranks)) if ranks else None}


def tune(frame: Frame, grid: dict | None = None) -> tuple[Params, list[dict]]:
    """Pick hyperparameters on races before the holdout season (never looks at the holdout)."""
    grid = grid or GRID
    val = [i for i, r in enumerate(frame.races) if r["year"] < HOLDOUT_FROM]
    table = []
    for combo in itertools.product(*grid.values()):
        p = Params(**dict(zip(grid, combo)))
        s = summarize(run(frame, p, val))
        if s["races"]:
            table.append({**p.as_dict(), "cal": s["cal"], "model": s["model"], "races": s["races"]})
    if not table:   # too little history to validate on: keep the defaults instead of failing
        return Params(), []
    table.sort(key=lambda r: (r["cal"] + r["model"]))
    best = table[0]
    return Params(**{k: best[k] for k in grid}), table[:8]


def gate(holdout: dict) -> dict:
    if not holdout.get("races"):
        return {"passed": None, "reason": "no holdout races yet"}
    ok = holdout["cal"] <= GATE["max_cal_mae"] and holdout["win_share"] >= GATE["min_win_share"]
    return {"passed": bool(ok), "criteria": GATE,
            "reason": f"calibrated error {holdout['cal']:.2f} s (limit {GATE['max_cal_mae']:.1f}), beats the baseline in "
                      f"{holdout['win_share']:.0%} of races (needs {GATE['min_win_share']:.0%})"}


def caveats(report: dict) -> list[str]:
    """Plain statements of what the numbers do not show, derived from the report itself."""
    out = ["Tyre degradation is compared between circuits, not between compounds: teams choose compounds and "
           "stint lengths for strategic reasons, and a tyre that fell off is not driven long enough to be seen, "
           "so compound-to-compound differences are not reliable."]
    h = report["backtest"]["holdout"]
    if h.get("races") and h["cal"] > 0.9 * GATE["max_cal_mae"]:
        out.append(f"The calibrated error ({h['cal']:.2f} s) is close to the {GATE['max_cal_mae']:.1f} s limit and rests on "
                   f"{h['races']} holdout races, so the pass is narrow.")
    out.append(f"Before a race the model is about {report['backtest']['validation'].get('model', float('nan')):.1f} s per lap "
               "off: the circuit's base level shifts between seasons. It becomes accurate once recalibrated on the "
               f"first {report['calib_laps']} laps, so use it live, not as a stand-alone pre-race forecast.")
    out.append("A new regulation season or a driver changing team resets the history: the first races of such a "
               "season rely on the previous one.")
    return out


def build_report(store: Store | None = None, do_tune: bool = True, params: Params | None = None) -> dict:
    """Everything the page shows: tuned backtest, holdout verdict, tyre degradation, driver ranking."""
    store = store or Store()
    frame = load_frame(store)
    tuned = []
    if do_tune and params is None:
        params, tuned = tune(frame)
    params = params or Params()
    results = run(frame, params)
    val = [r for r in results if r["year"] < HOLDOUT_FROM]
    hold = [r for r in results if r["year"] >= HOLDOUT_FROM]
    final = PaceModel(frame, params).fit()
    report = {
        "built_at": datetime.now(timezone.utc).isoformat(timespec="seconds"),
        "data": {"races": len(frame.races), "laps": int(len(frame.t))},
        "params": params.as_dict(), "tuning": tuned, "holdout_from": HOLDOUT_FROM, "calib_laps": CALIB_LAPS,
        "backtest": {"races": results, "validation": summarize(val), "holdout": summarize(hold)},
        "gate": gate(summarize(hold)),
        "fuel_seconds_per_race": final.fuel_seconds_per_race(),
        "degradation": final.degradation_table(),
        "drivers": final.driver_table(),
    }
    report["caveats"] = caveats(report)
    return report
