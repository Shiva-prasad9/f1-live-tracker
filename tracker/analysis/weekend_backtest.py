"""Does the weekend (practice / sprint / qualifying) make race predictions more accurate? Time-ordered test.

For every dry race with enough history: fit the base model on earlier races only, read that race's weekend
sessions, and predict every representative race lap two ways:

  pre   before the race (history level, optionally blended with the practice level)
  cal   after recalibrating the level on the first laps (what live use sees: isolates the driver nudges)

The weights are grid-searched on seasons before HOLDOUT_FROM and judged on the untouched holdout season.
The practice-to-race offset for a race is learnt only from earlier weekends.

    python -m tracker.analysis.weekend_backtest
"""
from __future__ import annotations

import itertools
import json
import logging
import statistics
import sys

import numpy as np

from .backtest import CALIB_LAPS, HOLDOUT_FROM, MIN_TRAIN
from .features import load_frame
from .model import PaceModel
from .store import Store
from .weekend import WeekendParams, blended_level, collect, driver_nudges

log = logging.getLogger(__name__)
GRID = {"w_level": (0.0, 0.25, 0.5, 0.75, 1.0), "a_fp": (0.0, 0.25, 0.5, 0.75, 1.0), "a_q": (0.0, 0.1, 0.25, 0.5)}
MIN_OFFSETS = 3          # earlier weekends needed before the practice-to-race offset is trusted


def prepare(store: Store | None = None, params=None, progress=print) -> list[dict]:
    """Per race: everything the grid needs (one model fit and one weekend fetch per race)."""
    from .live import _params
    store = store or Store()
    frame = load_frame(store)
    params = params or _params()
    sessions = {s["session_key"]: s for s in store.sessions()}
    out = []
    for r, race in enumerate(frame.races):
        if sum(1 for x in frame.races if x["date"] < race["date"]) < MIN_TRAIN:
            continue
        m = PaceModel(frame, params).fit(as_of=race["date"])
        base = m.base_log(race["circuit_key"], race["year"])
        if base is None:
            continue
        a, b = frame.sl[r]
        lap = frame.lap[a:b]
        uniq = np.unique(lap)
        early = lap <= uniq[min(CALIB_LAPS, len(uniq)) - 1]
        if early.sum() < 10 or (~early).sum() < 50:
            continue
        drv = np.array([frame.drivers[int(d)] for d in frame.drv[a:b]])
        wd = collect(sessions[race["session_key"]], m)
        xb = m.row_effects(slice(a, b))
        progress(f"{race['year']} {race['name']}: {', '.join(wd.sessions) or 'no weekend data'} "
                 f"({wd.fp_laps} long-run laps, {len(wd.q_gap)} quali)")
        out.append({"year": race["year"], "name": race["name"], "date": race["date"], "base": base, "wd": wd,
                    "xb": xb, "y": frame.y[a:b], "t": frame.t[a:b], "early": early, "drv": drv,
                    "oracle": m.calibrate(base, frame.y[a:b], xb),
                    "effects": {d: m.driver_effect(d) for d in set(drv)}})
    return out


def _offset(races: list[dict], before: float) -> float | None:
    vals = [r["oracle"] - r["wd"].fp_level for r in races if r["date"] < before and r["wd"].fp_level is not None]
    return statistics.median(vals) if len(vals) >= MIN_OFFSETS else None


def score(races: list[dict], p: WeekendParams) -> list[dict]:
    out = []
    for r in races:
        level = blended_level(r["base"], r["wd"], _offset(races, r["date"]), p)
        nud = driver_nudges(r["wd"], r["effects"], p)
        xb = r["xb"] + np.array([nud.get(d, 0.0) for d in r["drv"]])
        late, early = ~r["early"], r["early"]
        cal = float(np.median(r["y"][early] - xb[early]))
        pre_err = np.abs(r["t"] - np.exp(level + xb))[late]
        cal_pred = np.exp(cal + xb)
        drv_err = [abs(float(np.median(cal_pred[late & (r["drv"] == d)])) - float(np.median(r["t"][late & (r["drv"] == d)])))
                   for d in set(r["drv"]) if (late & (r["drv"] == d)).sum() >= 8]
        out.append({"year": r["year"], "name": r["name"], "pre": float(pre_err.mean()),
                    "cal": float(np.abs(r["t"] - cal_pred)[late].mean()),
                    "driver": float(np.mean(drv_err)) if drv_err else None,
                    "has_fp": r["wd"].fp_level is not None, "has_q": bool(r["wd"].q_gap)})
    return out


def summary(rows: list[dict]) -> dict:
    if not rows:
        return {"races": 0}
    m = lambda k: float(np.mean([x[k] for x in rows if x[k] is not None]))  # noqa: E731
    return {"races": len(rows), "pre": m("pre"), "cal": m("cal"), "driver": m("driver")}


def tune(races: list[dict]) -> tuple[WeekendParams, list[dict]]:
    val = [r for r in races if r["year"] < HOLDOUT_FROM]
    table = []
    for combo in itertools.product(*GRID.values()):
        p = WeekendParams(**dict(zip(GRID, combo)))
        s = summary(score(val, p))
        table.append({**p.as_dict(), **s})
    table.sort(key=lambda x: x["pre"] + x["cal"])
    best = table[0]
    return WeekendParams(**{k: best[k] for k in GRID}), table


def report(races: list[dict]) -> dict:
    best, table = tune(races)
    hold = [r for r in races if r["year"] >= HOLDOUT_FROM]
    val = [r for r in races if r["year"] < HOLDOUT_FROM]
    off = WeekendParams()
    res = {"params": best.as_dict(),
           "validation": {"model": summary(score(val, off)), "weekend": summary(score(val, best))},
           "holdout": {"model": summary(score(hold, off)), "weekend": summary(score(hold, best))},
           "signals_only": {}}
    for name, p in (("level", WeekendParams(w_level=best.w_level)), ("practice_form", WeekendParams(a_fp=best.a_fp)),
                    ("quali", WeekendParams(a_q=best.a_q))):
        res["signals_only"][name] = {"validation": summary(score(val, p)), "holdout": summary(score(hold, p))}
    res["per_race_holdout"] = [{**a, "pre_model": b["pre"], "cal_model": b["cal"]}
                               for a, b in zip(score(hold, best), score(hold, off))]
    return res


def main() -> int:
    logging.basicConfig(level=logging.WARNING)
    races = prepare()
    res = report(races)
    print(json.dumps({k: v for k, v in res.items() if k != "per_race_holdout"}, indent=1))
    from .service import MODEL_CACHE
    path = MODEL_CACHE.parent / "weekend_backtest.json"
    path.write_text(json.dumps(res, indent=1))
    print("wrote", path)
    return 0


if __name__ == "__main__":
    sys.exit(main())
