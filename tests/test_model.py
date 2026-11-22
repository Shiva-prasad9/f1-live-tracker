"""Pace model, backtest and report on synthetic seasons with known ground truth."""
import asyncio
import math
import random
from datetime import datetime, timezone

import numpy as np
import pytest

from tracker.analysis import backtest, service
from tracker.analysis.features import Frame, load_frame
from tracker.analysis.model import PaceModel, Params
from tracker.analysis.store import Store

DRIVERS = {"AAA": -0.008, "BBB": -0.003, "CCC": 0.0, "DDD": 0.004, "EEE": 0.009, "FFF": 0.013}   # log pace
FUEL = -0.03                      # log time over a full race distance
DEG = {"SOFT": 0.0030, "MEDIUM": 0.0020, "HARD": 0.0012}     # log time per 10 laps of tyre age
OFF = {"SOFT": -0.004, "MEDIUM": 0.0, "HARD": 0.003}
CIRCUITS = {1: ("Alpha", 80.0), 2: ("Beta", 92.0), 3: ("Gamma", 70.0), 4: ("Delta", 101.0)}
SEASON_DRIFT = {2023: 0.0, 2024: -0.012, 2025: -0.020, 2026: -0.031}


def synth(rng, years=(2023, 2024, 2025, 2026), wet=()):
    """rows + race dicts for every circuit in every year, with staggered two-stop-free strategies."""
    rows, races, key = [], [], 1000
    for yi, y in enumerate(years):
        for ci, (ck, (name, base)) in enumerate(CIRCUITS.items()):
            key += 1
            date = datetime(y, 3 + 2 * ci, 10, 14, tzinfo=timezone.utc).isoformat()
            races.append({"session_key": key, "circuit_key": ck, "circuit": name, "meeting_name": f"{name} GP", "year": y,
                          "date_start": date, "wet": int((y, ck) in wet)})
            fe = math.log(base) + SEASON_DRIFT[y]
            for di, (drv, eff) in enumerate(DRIVERS.items()):
                pit = 15 + 5 * di                                   # staggered stops make tyre age and fuel separable
                first, second = ("SOFT", "HARD") if di % 2 == 0 else ("MEDIUM", "HARD")
                for lap in range(2, 51):
                    comp, age = (first, lap) if lap < pit else (second, lap - pit + 1)
                    rel = (fe + eff + OFF[comp] + DEG[comp] * age / 10 + FUEL * lap / 50 + rng.gauss(0, 0.0015))
                    rows.append({"session_key": key, "driver": drv, "lap": lap, "lap_time": math.exp(rel), "compound": comp,
                                 "tyre_age": age, "lap_frac": lap / 50, "track_temp": 30.0})
    return rows, races


@pytest.fixture(scope="module")
def frame():
    rows, races = synth(random.Random(1))
    return Frame.from_rows(rows, races, {d: {"name": d, "team": "T"} for d in DRIVERS})


@pytest.fixture(autouse=True)
def small_history(monkeypatch):
    """Synthetic data has 16 races and 6 drivers; real-data thresholds would skip almost everything."""
    monkeypatch.setattr(backtest, "MIN_TRAIN", 6)
    monkeypatch.setattr(backtest, "MIN_RANK_DRIVERS", 5)


LOOSE = Params(half_life=1e6, lam_driver=1.0, lam_circuit=1.0, lam_global=0.01)


def test_fit_recovers_fuel_driver_order_and_tyre_wear(frame):
    m = PaceModel(frame, LOOSE).fit()
    assert abs(m.beta[0] - FUEL) < 0.004
    ranked = [d["driver"] for d in m.driver_table()]
    assert ranked == list(DRIVERS)                                   # fastest first, as built
    eff = [m.driver_effect(d) for d in DRIVERS]
    assert abs((eff[5] - eff[0]) - (DRIVERS["FFF"] - DRIVERS["AAA"])) < 0.003
    glob = m.degradation_table()[0]["compounds"]
    assert glob["SOFT"]["deg"] > glob["MEDIUM"]["deg"] > glob["HARD"]["deg"] > 0
    assert abs(glob["MEDIUM"]["deg"] - 85 * DEG["MEDIUM"] / 10) < 0.03       # about 0.017 s per lap at an 85 s lap
    assert abs(m.fuel_seconds_per_race() - FUEL * np.median(frame.t)) < 0.4


def test_fit_never_sees_the_future(frame):
    cutoff = frame.races[7]["date"]
    m = PaceModel(frame, LOOSE).fit(as_of=cutoff)
    assert m.train == [i for i, r in enumerate(frame.races) if r["date"] < cutoff]
    assert all(frame.races[i]["date"] < cutoff for i in m.fe)
    with pytest.raises(ValueError):
        PaceModel(frame, LOOSE).fit(as_of=frame.races[0]["date"])    # nothing earlier


def test_recent_races_weigh_more(frame):
    old = PaceModel(frame, Params(half_life=1e6)).fit()
    recent = PaceModel(frame, Params(half_life=30.0)).fit()
    assert not np.allclose(old.beta, recent.beta)


def test_fit_is_stable_with_tiny_penalties(frame):
    m = PaceModel(frame, Params(1e6, 0.0, 0.0, 0.0)).fit()           # driver columns are collinear: needs the floor
    assert np.all(np.isfinite(m.beta))


def test_base_level_uses_latest_edition_and_season_shift(frame):
    r = next(i for i, x in enumerate(frame.races) if x["year"] == 2026 and x["circuit_key"] == 4)
    m = PaceModel(frame, LOOSE).fit(as_of=frame.races[r]["date"])
    truth = math.log(101.0) + SEASON_DRIFT[2026]
    shifted = m.base_log(4, 2026)
    assert abs((shifted - m.fe[max(i for i in m.train if frame.races[i]["circuit_key"] == 4)]) - (SEASON_DRIFT[2026] - SEASON_DRIFT[2025])) < 0.004
    assert abs(shifted - m.fe[next(i for i in reversed(m.train) if frame.races[i]["circuit_key"] == 4)] - 0) < 0.05
    assert m.base_log(99, 2026) is None                               # a circuit never raced has no base
    assert m.last_edition_median(99) is None and m.last_edition_median(4) > 90
    assert abs(m.base_log(4, 2026) - (truth + sum(m.driver_effect(d) for d in DRIVERS) / 6)) < 0.03


def test_predict_matches_truth_after_calibration(frame):
    r = len(frame.races) - 1
    m = PaceModel(frame, LOOSE).fit(as_of=frame.races[r]["date"])
    a, b = frame.sl[r]
    xb = m.row_effects(slice(a, b))
    early = frame.lap[a:b] <= 6
    level = m.calibrate(m.base_log(frame.races[r]["circuit_key"], frame.races[r]["year"]), frame.y[a:b][early], xb[early])
    pred = np.exp(level + xb)
    assert np.mean(np.abs(pred - frame.t[a:b])) < 0.15
    one = m.predict(level, "CCC", frame.races[r]["circuit_key"], "MEDIUM", 10, 0.5, 30.0)
    assert 95 < one < 106
    assert m.predict(level, "ZZZ", 999, "MEDIUM", 10, 0.5) > 0           # unknown driver / circuit still predicts


def test_evaluate_reports_every_variant_and_beats_baseline(frame):
    last = len(frame.races) - 1
    res = backtest.evaluate(frame, LOOSE, last)
    assert set(res) >= {"baseline", "model", "cal", "oracle", "rank_corr", "driver_mae", "train_races", "n_laps"}
    assert res["cal"] < res["baseline"] and res["oracle"] <= res["cal"] + 0.05
    assert res["rank_corr"] > 0.8
    assert backtest.evaluate(frame, LOOSE, 0) is None                 # no history: nothing to backtest


def test_summary_gate_and_caveats(frame):
    res = backtest.run(frame, LOOSE)
    assert res and all(r["year"] >= 2024 for r in res)                # the first races have too little history
    assert len(res) == len(frame.races) - 6
    s = backtest.summarize(res)
    assert s["races"] == len(res) and 0 <= s["win_share"] <= 1
    assert backtest.gate({"races": 0})["passed"] is None
    ok = backtest.gate({"races": 10, "cal": 0.5, "win_share": 0.9})
    bad = backtest.gate({"races": 10, "cal": 1.5, "win_share": 0.9})
    assert ok["passed"] is True and bad["passed"] is False


# ---- store -> frame -> report -> service -----------------------------------------------------
def fill_store(store, wet=()):
    rows, races = synth(random.Random(2), wet=wet)
    by = {}
    for r in rows:
        by.setdefault(r["session_key"], []).append(r)
    for s in races:
        lap_rows = [{"session_key": s["session_key"], "driver": i, "lap": r["lap"], "lap_time": r["lap_time"],
                     "s1": None, "s2": None, "s3": None, "i1_speed": None, "i2_speed": None, "st_speed": None,
                     "date_start": None, "compound": r["compound"], "tyre_age": r["tyre_age"], "stint": 1, "track_temp": 30.0,
                     "air_temp": 20.0, "rain": 0, "gap_ahead": None, "lap_frac": r["lap_frac"], "reason": None, "clean": 1}
                    for r in by[s["session_key"]] for i in [list(DRIVERS).index(r["driver"]) + 1]]
        sess = {"session_key": s["session_key"], "year": s["year"], "circuit_key": s["circuit_key"], "circuit_short_name": s["circuit"],
                "country_name": "X", "meeting_name": s["meeting_name"], "session_name": "Race", "date_start": s["date_start"]}
        meta = {"race_laps": 50, "n_laps": len(lap_rows), "n_clean": len(lap_rows), "pct_tyre": 1.0, "pct_weather": 1.0,
                "pct_gap": 1.0, "wet": s["wet"]}
        store.save_session(sess, lap_rows, meta, [{"driver_number": i + 1, "name_acronym": d, "full_name": d, "team_name": "T",
                                                  "team_colour": "fff"} for i, d in enumerate(DRIVERS)], {})
    return races


def test_load_frame_keeps_only_clean_dry_slick_laps_keyed_by_acronym(tmp_path):
    store = Store(tmp_path / "t.db")
    races = fill_store(store, wet={(2023, 1)})
    import sqlite3
    c = sqlite3.connect(store.path)
    first = races[1]["session_key"]
    c.execute("UPDATE laps SET clean = 0 WHERE session_key = ? AND lap < 10", (first,))
    c.execute("UPDATE laps SET compound = 'INTERMEDIATE' WHERE session_key = ? AND lap = 20", (first,))
    c.execute("UPDATE laps SET rain = 1 WHERE session_key = ? AND lap = 21", (first,))
    c.commit(); c.close()
    f = load_frame(store)
    assert races[0]["session_key"] not in {r["session_key"] for r in f.races}            # wet race excluded
    assert f.drivers == sorted(DRIVERS)                                                    # acronyms, not car numbers
    n_first = next(b - a for r, (a, b) in zip(f.races, f.sl) if r["session_key"] == first)
    assert n_first == 6 * 49 - 6 * 8 - 6 - 6                                              # laps 2-9, 20 and 21 removed
    assert set(np.unique(f.comp)) <= {0, 1, 2}


def test_report_is_built_cached_and_invalidated(tmp_path):
    store = Store(tmp_path / "t.db")
    fill_store(store)
    job = service.ModelJob(store, tmp_path / "report.json")
    rep = job.compute()
    assert rep["fingerprint"] and rep["data"]["races"] == 16 and rep["backtest"]["holdout"]["races"] == 4
    assert rep["gate"]["passed"] is True and rep["degradation"][0]["circuit"] == "All circuits" and rep["drivers"]
    assert len(rep["caveats"]) >= 3 and "compound" in rep["caveats"][0]
    first = (tmp_path / "report.json").read_text()
    assert job.compute()["built_at"] == rep["built_at"] and (tmp_path / "report.json").read_text() == first   # cache hit
    import sqlite3
    c = sqlite3.connect(store.path)
    c.execute("UPDATE sessions SET n_clean = n_clean - 1 WHERE session_key = (SELECT MIN(session_key) FROM sessions)")
    c.commit(); c.close()
    assert job._fresh(store) is None                                                       # dataset changed: stale


def test_model_job_computes_in_the_background(tmp_path):
    import time
    store = Store(tmp_path / "t.db")
    fill_store(store)
    job = service.ModelJob(store, tmp_path / "r.json")
    assert job.get()["state"] == "computing"
    for _ in range(300):
        got = job.get()
        if got["state"] != "computing":
            break
        time.sleep(0.1)
    assert got["state"] == "ready" and got["report"]["params"]


def test_model_job_reports_too_little_data(tmp_path):
    store = Store(tmp_path / "empty.db")
    job = service.ModelJob(store, tmp_path / "r.json")
    job.get()
    import time
    for _ in range(100):
        got = job.get()
        if got["state"] == "error":
            break
        time.sleep(0.05)
    assert got["state"] == "error" and "Not enough data" in got["message"]


def test_model_route(tmp_path, monkeypatch):
    from aiohttp.test_utils import TestClient, TestServer
    from tracker import server
    store = Store(tmp_path / "t.db")
    fill_store(store)
    job = service.ModelJob(store, tmp_path / "r.json")
    job.compute()
    monkeypatch.setattr(service, "MODEL", job)

    async def go():
        async with TestClient(TestServer(server.make_app({}, server.Broadcaster()))) as c:
            body = await (await c.get("/api/analysis/model")).json()
            assert body["state"] == "ready" and body["report"]["backtest"]["races"]

    asyncio.run(go())


def test_tune_without_enough_history_keeps_defaults(frame, monkeypatch):
    monkeypatch.setattr(backtest, "MIN_TRAIN", 1000)
    params, table = backtest.tune(frame)
    assert params == Params() and table == []


def test_tune_never_looks_at_the_holdout_season(frame, monkeypatch):
    seen = []
    real = backtest.run
    monkeypatch.setattr(backtest, "run", lambda fr, p, targets=None: (seen.extend(targets or []), real(fr, p, targets))[1])
    backtest.tune(frame, {"half_life": (180.0,), "lam_driver": (100.0,), "lam_circuit": (300.0,)})
    assert seen and all(frame.races[i]["year"] < backtest.HOLDOUT_FROM for i in seen)


# ---- predicted vs actual for one race (the page's plots) -------------------------------------
def test_race_detail_lists_every_lap_with_both_predictions(frame):
    last = len(frame.races) - 1
    d = backtest.race_detail(frame, LOOSE, last)
    a, b = frame.sl[last]
    assert len(d["laps"]) == b - a and d["drivers"] == sorted(DRIVERS) and d["session_key"] == frame.races[last]["session_key"]
    lap = d["laps"][0]
    assert set(lap) == {"d", "lap", "actual", "pred", "pre", "comp", "age", "early"} and lap["comp"] in ("SOFT", "MEDIUM", "HARD")
    assert {x["early"] for x in d["laps"] if x["lap"] <= d["calib_laps"]} == {True}
    assert {x["early"] for x in d["laps"] if x["lap"] > d["calib_laps"]} == {False}
    assert d["n"] == sum(not x["early"] for x in d["laps"])
    assert d["mae"] == pytest.approx(sum(abs(x["actual"] - x["pred"]) for x in d["laps"] if not x["early"]) / d["n"], abs=1e-2)
    assert d["mae"] < d["mae_pre"] + 0.5 and d["mae"] < 0.3                         # calibrated on the first laps: close
    ages = {(x["d"], x["lap"]): x["age"] for x in d["laps"]}
    assert ages[("AAA", 10)] == 10 and ages[("AAA", 40)] == 40 - 15 + 1             # AAA pits on lap 15: age restarts (generator convention)
    assert backtest.race_detail(frame, LOOSE, 0) is None                            # nothing earlier to learn from


def test_race_detail_without_history_still_calibrates_from_the_race(frame):
    first_at_its_circuit = 3        # 2023 races come in circuit order 1..4, so index 3 is circuit 4's first edition
    assert frame.races[first_at_its_circuit]["circuit_key"] == 4 and frame.races[first_at_its_circuit]["year"] == 2023
    d = backtest.race_detail(frame, LOOSE, first_at_its_circuit)
    assert d is not None and d["mae"] is not None                                    # level comes from the race's own early laps
    assert d["mae_pre"] is None and all(x["pre"] is None for x in d["laps"])         # but there is no "before the race" figure


def test_service_and_routes_for_race_detail(tmp_path, monkeypatch):
    import asyncio
    from aiohttp.test_utils import TestClient, TestServer
    from tracker import server
    from tracker.analysis import live
    monkeypatch.setattr(service, "MODEL_CACHE", tmp_path / "none.json")              # never read the real report in a test
    live._MODEL_CACHE.update(fp=None, frame=None)
    store = Store(tmp_path / "t.db")
    races = fill_store(store)
    key = races[-1]["session_key"]
    d = service.model_race(key, store)
    assert d and d["session_key"] == key and d["laps"] and d["mae"] is not None
    assert service.model_race(1, store) is None and service.model_race(key, Store(tmp_path / "empty.db")) is None
    monkeypatch.setattr(service, "Store", lambda: store)

    async def go():
        async with TestClient(TestServer(server.make_app({}, server.Broadcaster()))) as c:
            ok = await c.get(f"/api/analysis/model/race?session_key={key}")
            assert ok.status == 200 and (await ok.json())["laps"]
            assert (await c.get("/api/analysis/model/race?session_key=1")).status == 404
            assert (await c.get("/api/analysis/model/race")).status == 400

    asyncio.run(go())
    live._MODEL_CACHE.update(fp=None, frame=None)


# ---- per-lap predictions for the dataset page's chart -----------------------------------------------
def test_race_predictions_cover_every_lap_with_a_tyre_except_pit_laps(tmp_path, monkeypatch):
    import sqlite3
    from tracker.analysis import live
    monkeypatch.setattr(service, "MODEL_CACHE", tmp_path / "none.json")
    live._MODEL_CACHE.update(fp=None, frame=None)
    store = Store(tmp_path / "t.db")
    races = fill_store(store, wet={(2023, 2)})
    key = races[-1]["session_key"]
    c = sqlite3.connect(store.path)
    c.execute("UPDATE laps SET reason='pit_in', clean=0 WHERE session_key=? AND driver=1 AND lap=20", (key,))        # in-lap
    c.execute("UPDATE laps SET reason='traffic', clean=0 WHERE session_key=? AND driver=2 AND lap BETWEEN 10 AND 14", (key,))
    c.execute("UPDATE laps SET rain=1 WHERE session_key=? AND driver=3 AND lap=30", (key,))
    c.execute("UPDATE laps SET compound=NULL WHERE session_key=? AND driver=4 AND lap=31", (key,))
    c.commit(); c.close()
    r = service.race_predictions(key, store)
    assert r["available"] and r["calib_laps"] >= 2
    have = {(d, n) for d, n, _ in r["preds"]}
    assert (1, 20) not in have and (3, 30) not in have and (4, 31) not in have          # pit lap, rain lap, unknown tyre
    assert all((2, n) in have for n in range(10, 15))                                   # traffic laps ARE predicted (clear-air time)
    assert len(have) == len(r["preds"]) == 6 * 49 - 3
    actual = {(l["driver"], l["lap"]): l["lap_time"] for l in store.laps(key)}
    err = [abs(actual[(d, n)] - p) for d, n, p in r["preds"]]
    assert sum(err) / len(err) < 0.3                                                    # calibrated on the race's first laps
    assert all(40 < p < 160 for _, _, p in r["preds"])


def test_race_predictions_say_why_there_are_none(tmp_path, monkeypatch):
    from tracker.analysis import live
    monkeypatch.setattr(service, "MODEL_CACHE", tmp_path / "none.json")
    live._MODEL_CACHE.update(fp=None, frame=None)
    store = Store(tmp_path / "t.db")
    races = fill_store(store, wet={(2023, 2)})
    wet = next(r for r in races if r["wet"])
    out = service.race_predictions(wet["session_key"], store)
    assert out["available"] is False and "wet" in out["reason"] and "preds" not in out
    store.mark({"session_key": 5, "year": 2023, "circuit_key": 1, "circuit_short_name": "X", "date_start": "2023-01-01T00:00:00+00:00"}, "empty", "")
    assert service.race_predictions(5, store)["available"] is False
    assert service.race_predictions(424242, store) is None
    first = races[0]                                                                    # nothing earlier to learn from
    assert service.race_predictions(first["session_key"], store)["available"] is False
    empty = service.race_predictions(races[-1]["session_key"], Store(tmp_path / "empty.db"))
    assert empty is None                                                                # unknown there


def test_predictions_route(tmp_path, monkeypatch):
    import asyncio
    from aiohttp.test_utils import TestClient, TestServer
    from tracker import server
    from tracker.analysis import live
    monkeypatch.setattr(service, "MODEL_CACHE", tmp_path / "none.json")
    live._MODEL_CACHE.update(fp=None, frame=None)
    store = Store(tmp_path / "t.db")
    key = fill_store(store)[-1]["session_key"]
    monkeypatch.setattr(service, "Store", lambda: store)

    async def go():
        async with TestClient(TestServer(server.make_app({}, server.Broadcaster()))) as c:
            r = await c.get(f"/api/analysis/race/predictions?session_key={key}")
            assert r.status == 200 and (await r.json())["available"] is True
            assert (await c.get("/api/analysis/race/predictions?session_key=1")).status == 404
            assert (await c.get("/api/analysis/race/predictions")).status == 400

    asyncio.run(go())
    live._MODEL_CACHE.update(fp=None, frame=None)
