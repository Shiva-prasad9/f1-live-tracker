"""Driver duels: the predicted gap between two drivers against the actual gap.

The gap on a lap is ``time of B minus time of A``, so a positive gap means A was quicker. A lap only counts for
scoring when both drivers were in clear air (representative laps): a driver stuck in traffic says nothing about
who is quicker. The same maths serves three views:

    past race   from the accuracy log (what was predicted one lap ahead for each driver, against what happened)
    next race   from the history-only forecast, with how reliable such a forecast has been
    live        from the live predictor's history for two cars
"""
from __future__ import annotations

import json
import statistics
from collections import defaultdict

from .store import Store

PIT = "pit"
MIN_LAPS = 10                                     # laps both drivers need before a duel is meaningful
BINS = (0.0, 0.1, 0.25, 0.5, 1.0, 99.0)           # size of the predicted race-average gap, in seconds
_RELIABILITY: dict = {"key": None, "value": None}


def sign(x: float) -> int:
    return (x > 0) - (x < 0)


def align(a_rows: list[dict], b_rows: list[dict]) -> list[dict]:
    """Laps both drivers completed (pit laps left out), with the actual and predicted gap. Rows need: lap, actual,
    pred, pre, clean, reason. ``gap`` is B minus A: positive means A was quicker."""
    b_by = {r["lap"]: r for r in b_rows}
    out = []
    for a in sorted(a_rows, key=lambda r: r["lap"]):
        b = b_by.get(a["lap"])
        if b is None or a["actual"] is None or b["actual"] is None or PIT in (a["reason"], b["reason"]):
            continue
        both = bool(a["clean"] and b["clean"])
        out.append({
            "lap": a["lap"], "a": a["actual"], "b": b["actual"], "gap": b["actual"] - a["actual"],
            "gap_pred": None if a["pred"] is None or b["pred"] is None else b["pred"] - a["pred"],
            "gap_pre": None if a["pre"] is None or b["pre"] is None else b["pre"] - a["pre"],
            "a_pred": a["pred"], "b_pred": b["pred"], "clean": both, "a_clean": bool(a["clean"]), "b_clean": bool(b["clean"]),
            "a_why": None if a["clean"] else a["reason"], "b_why": None if b["clean"] else b["reason"]})
    return out


def summarize(laps: list[dict]) -> dict:
    """How the prediction did over the laps where both drivers were in clear air."""
    scored = [r for r in laps if r["clean"] and r["gap_pred"] is not None]
    if len(scored) < 3:
        return {"n": len(scored), "enough": False}
    actual = statistics.mean(r["gap"] for r in scored)
    pred = statistics.mean(r["gap_pred"] for r in scored)
    pre = [r["gap_pre"] for r in scored if r["gap_pre"] is not None]
    hits = sum(1 for r in scored if sign(r["gap"]) == sign(r["gap_pred"]))
    return {"n": len(scored), "enough": True, "actual": actual, "pred": pred,
            "pre": statistics.mean(pre) if pre else None,
            "quicker_actual": "a" if actual > 0 else "b", "quicker_pred": "a" if pred > 0 else "b",
            "agree": sign(actual) == sign(pred), "lap_hits": hits, "lap_hit_rate": hits / len(scored),
            "lap_error": statistics.mean(abs(r["gap"] - r["gap_pred"]) for r in scored)}


def _info(d: dict | None, code: str) -> dict:
    d = d or {}
    return {"driver": code, "name": d.get("name"), "team": d.get("team"), "colour": d.get("team_colour")}


# ---- past race -------------------------------------------------------------------------------------
def past_duel(store: Store, session_key: int, a: str, b: str) -> dict | None:
    """None: that race is not in the accuracy log. ValueError: a driver did not take part."""
    if session_key not in store.logged_sessions():
        return None
    by: dict[str, list[dict]] = defaultdict(list)
    for r in store.pred_laps(session_key):
        by[r["driver"]].append({"lap": r["lap"], "actual": r["actual"], "pred": r["adaptive"], "pre": r["pre"], "clean": bool(r["clean"]),
                                "reason": r["reason"], "comp": r["comp"], "age": r["age"]})
    if a not in by or b not in by or a == b:
        raise ValueError("pick two different drivers who both raced")
    names = {d["acronym"]: d for d in store.drivers(session_key)}
    s = store.session(session_key)
    laps = align(by[a], by[b])
    return {"race": {"session_key": session_key, "name": s["meeting_name"], "year": s["year"], "circuit": s["circuit"]},
            "a": _info(names.get(a), a), "b": _info(names.get(b), b), "laps": laps, "summary": summarize(laps),
            "series": {"a": [[r["lap"], r["actual"], r["pred"], r["pre"], int(r["clean"]), r["reason"], r["comp"], r["age"]] for r in by[a]],
                       "b": [[r["lap"], r["actual"], r["pred"], r["pre"], int(r["clean"]), r["reason"], r["comp"], r["age"]] for r in by[b]]}}


def pairs(store: Store, session_key: int, top: int = 8) -> list[dict] | None:
    """Pairs of drivers in a logged race ranked by how many laps both drove in clear air (the laps a duel is scored on).
    Every teammate pair is included, plus the ``top`` best other pairs."""
    if session_key not in store.logged_sessions():
        return None
    clean: dict[str, set[int]] = defaultdict(set)
    for drv, lap in store.rows("SELECT driver, lap FROM pred_laps WHERE session_key = ? AND clean = 1 AND adaptive IS NOT NULL", (session_key,)):
        clean[drv].add(lap)
    team = {d["acronym"]: d["team"] for d in store.drivers(session_key) if d["acronym"]}
    names = sorted(clean)
    out = [{"a": a, "b": b, "n": len(clean[a] & clean[b]), "teammates": bool(team.get(a)) and team.get(a) == team.get(b), "team": team.get(a),
            "colour": next((d["team_colour"] for d in store.drivers(session_key) if d["acronym"] == a), None)}
           for i, a in enumerate(names) for b in names[i + 1:]]
    mates = [p for p in out if p["teammates"]]
    others = sorted((p for p in out if not p["teammates"]), key=lambda p: -p["n"])[:top]
    return sorted(mates, key=lambda p: -p["n"]) + others


# ---- how reliable a pre-race gap has been ------------------------------------------------------------
def reliability(store: Store) -> dict:
    """For every pair of drivers in every logged race: the gap the history-only forecast expected against the gap
    that happened (race averages over laps both drove in clear air), grouped by the size of the expected gap."""
    try:
        key = json.loads(store.get_meta("pred_log") or "{}").get("built_at")
    except ValueError:
        key = None
    ck = (str(store.path), key)
    if _RELIABILITY["key"] == ck and key is not None:
        return _RELIABILITY["value"]
    races: dict[int, dict[str, dict[int, tuple]]] = defaultdict(lambda: defaultdict(dict))
    for sk, drv, lap, actual, pre in store.rows("SELECT session_key, driver, lap, actual, pre FROM pred_laps WHERE clean = 1 AND pre IS NOT NULL"):
        races[sk][drv][lap] = (actual, pre)
    counts = [[0, 0] for _ in BINS[:-1]]                # [pairs, hits] per bin
    misses = []
    for drivers in races.values():
        names = sorted(d for d, v in drivers.items() if len(v) >= MIN_LAPS)
        for i, a in enumerate(names):
            for b in names[i + 1:]:
                common = drivers[a].keys() & drivers[b].keys()
                if len(common) < MIN_LAPS:
                    continue
                pre_gap = statistics.mean(drivers[b][n][1] - drivers[a][n][1] for n in common)
                act_gap = statistics.mean(drivers[b][n][0] - drivers[a][n][0] for n in common)
                k = next(j for j in range(len(BINS) - 1) if abs(pre_gap) < BINS[j + 1])
                counts[k][0] += 1
                counts[k][1] += int(sign(pre_gap) == sign(act_gap))
                misses.append(abs(pre_gap - act_gap))
    bins = [{"lo": BINS[i], "hi": BINS[i + 1], "n": n, "hit_rate": (h / n if n else None)} for i, (n, h) in enumerate(counts)]
    total = sum(n for n, _ in counts)
    out = {"bins": bins, "pairs": total, "hit_rate": (sum(h for _, h in counts) / total if total else None),
           "typical_miss": statistics.mean(misses) if misses else None}
    _RELIABILITY.update(key=ck, value=out)
    return out


def reliability_for(rel: dict, gap: float) -> dict:
    """The row of ``reliability`` that an expected gap of this size falls in."""
    for b in rel["bins"]:
        if abs(gap) < b["hi"]:
            return b
    return rel["bins"][-1]


# ---- next race ---------------------------------------------------------------------------------------
def next_duel(circuit_key: int, a: str, b: str, first: str = "MEDIUM", second: str = "HARD", pit: int | None = None,
              store: Store | None = None) -> dict:
    from . import forecast
    store = store or Store()
    f = forecast.forecast(circuit_key, first, second, pit, store=store)
    if not f["available"]:
        return {"available": False, "reason": f["reason"]}
    by = {d["driver"]: d for d in f["drivers"]}
    if a not in by or b not in by or a == b:
        raise ValueError("pick two different drivers from the line-up")
    la, lb = by[a]["laps"], by[b]["laps"]
    gap = [None if x is None or y is None else round(y - x, 3) for x, y in zip(la, lb)]
    valid = [g for g in gap if g is not None]
    avg = statistics.mean(valid)
    rel = reliability(store)
    return {"available": True, "circuit": f["circuit"], "meeting": f["meeting"], "laps": f["laps"], "pit": f["pit"], "plan": f["plan"],
            "a": _info(by[a] | {"team_colour": by[a]["colour"]}, a), "b": _info(by[b] | {"team_colour": by[b]["colour"]}, b),
            "a_laps": la, "b_laps": lb, "gap": gap, "avg_gap": avg, "quicker": "a" if avg > 0 else "b",
            "reliability": reliability_for(rel, avg) if rel["pairs"] else None, "typical_miss": rel["typical_miss"]}
