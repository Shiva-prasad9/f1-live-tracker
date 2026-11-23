"""Driver duels: the gap maths, the past / next / live views of it, and their routes."""
import asyncio
import types

import pytest

from tests.test_live import Feed, TOTAL, world  # noqa: F401  (fixture + helper)
from tests.test_model import DRIVERS, fill_store
from tracker.analysis import duel, live, online, review, service
from tracker.analysis.online import Adapt
from tracker.analysis.store import Store


def row(lap, actual, pred=None, pre=None, clean=True, reason=None):
    return {"lap": lap, "actual": actual, "pred": pred, "pre": pre, "clean": clean, "reason": reason}


# ---- the maths --------------------------------------------------------------------------------------
def test_gap_is_b_minus_a_so_positive_means_a_was_quicker_and_pit_laps_are_left_out():
    a = [row(n, 90.0, pred=90.1, pre=90.4) for n in range(2, 12)]
    b = [row(n, 90.5, pred=90.6, pre=90.5) for n in range(2, 12)]
    a[3], b[6] = row(5, 120.0, reason="pit", clean=False), row(8, 121.0, reason="pit", clean=False)      # in-laps
    b[1] = row(3, 95.0, pred=90.6, pre=90.5, clean=False, reason="traffic")
    laps = duel.align(a, b)
    assert [r["lap"] for r in laps if r["lap"] in (5, 8)] == []                                         # pit laps dropped
    assert all(r["gap"] == pytest.approx(r["b"] - r["a"]) for r in laps) and laps[0]["gap"] == pytest.approx(0.5)
    assert laps[0]["gap_pred"] == pytest.approx(0.5) and laps[0]["gap_pre"] == pytest.approx(0.1)
    traffic = next(r for r in laps if r["lap"] == 3)
    assert not traffic["clean"] and traffic["b_why"] == "traffic" and traffic["a_why"] is None


def test_the_summary_scores_only_laps_where_both_were_in_clear_air():
    a = [row(n, 90.0, pred=90.0, pre=90.3) for n in range(2, 14)]
    b = [row(n, 90.5, pred=90.4, pre=90.2) for n in range(2, 14)]
    b[0] = row(2, 99.0, pred=90.4, pre=90.2, clean=False, reason="traffic")                              # would wreck the average if it counted
    s = duel.summarize(duel.align(a, b))
    assert s["enough"] and s["n"] == 11 and s["actual"] == pytest.approx(0.5) and s["pred"] == pytest.approx(0.4)
    assert s["pre"] == pytest.approx(-0.1) and s["quicker_actual"] == "a" and s["quicker_pred"] == "a" and s["agree"]
    assert s["lap_hits"] == 11 and s["lap_hit_rate"] == 1.0 and s["lap_error"] == pytest.approx(0.1)
    wrong = duel.summarize(duel.align(a, [row(n, 90.5, pred=89.5) for n in range(2, 14)]))           # the model picked the wrong driver
    assert not wrong["agree"] and wrong["lap_hits"] == 0
    assert duel.summarize(duel.align(a[:2], b[:2]))["enough"] is False                                   # too few laps to say anything


# ---- logged races -----------------------------------------------------------------------------------
@pytest.fixture
def store(tmp_path, monkeypatch):
    monkeypatch.setattr(service, "MODEL_CACHE", tmp_path / "no_report.json")
    monkeypatch.setattr(online, "ADAPT_FILE", tmp_path / "adapt.json")
    monkeypatch.setattr(review, "MIN_HISTORY", 6)
    live._MODEL_CACHE.update(fp=None, frame=None)
    duel._RELIABILITY.update(key=None, value=None)
    from tracker.analysis import forecast
    forecast._MODEL.update(key=None, model=None)
    st = Store(tmp_path / "t.db")
    fill_store(st)
    review.build_log(st, Adapt())
    yield st
    live._MODEL_CACHE.update(fp=None, frame=None)
    duel._RELIABILITY.update(key=None, value=None)
    forecast._MODEL.update(key=None, model=None)


def last_key(store):
    return review.accuracy(store)["races"][-1]["session_key"]


def test_a_past_duel_compares_two_drivers_with_what_was_predicted(store):
    d = duel.past_duel(store, last_key(store), "AAA", "FFF")
    assert d["race"]["name"] and d["a"]["driver"] == "AAA" and d["b"]["driver"] == "FFF" and d["laps"]
    s = d["summary"]
    assert s["enough"] and s["quicker_actual"] == "a" and s["agree"] and s["actual"] > 0 and s["pred"] > 0     # the synthetic AAA is quicker
    assert len(d["series"]["a"]) == len(d["series"]["b"]) > 20 and len(d["series"]["a"][0]) == 8
    flipped = duel.past_duel(store, last_key(store), "FFF", "AAA")["summary"]
    assert flipped["quicker_actual"] == "b" and flipped["actual"] == pytest.approx(-s["actual"], abs=1e-6)  # swapping the drivers flips the sign
    with pytest.raises(ValueError):
        duel.past_duel(store, last_key(store), "AAA", "AAA")
    with pytest.raises(ValueError):
        duel.past_duel(store, last_key(store), "AAA", "ZZZ")
    assert duel.past_duel(store, 1, "AAA", "FFF") is None                                                  # not in the log


def test_pairs_are_ranked_by_laps_both_drove_in_clear_air(store):
    ps = duel.pairs(store, last_key(store))
    assert len(ps) == 15 and all(p["teammates"] for p in ps)                                           # the synthetic grid is one team
    assert [p["n"] for p in ps] == sorted((p["n"] for p in ps), reverse=True)
    assert {frozenset((p["a"], p["b"])) for p in ps} == {frozenset((a, b)) for i, a in enumerate(sorted(DRIVERS)) for b in sorted(DRIVERS)[i + 1:]}
    assert duel.pairs(store, 1) is None


def test_reliability_says_how_often_an_expected_gap_picked_the_quicker_driver(store):
    rel = duel.reliability(store)
    assert rel["pairs"] > 50 and 0.9 < rel["hit_rate"] <= 1.0 and rel["typical_miss"] is not None
    assert [(b["lo"], b["hi"]) for b in rel["bins"]][0] == (0.0, 0.1) and sum(b["n"] for b in rel["bins"]) == rel["pairs"]
    assert all(b["hit_rate"] is None or 0 <= b["hit_rate"] <= 1 for b in rel["bins"])
    assert duel.reliability(store) is rel                                                                  # cached until the log is rebuilt
    assert duel.reliability_for(rel, 0.05)["lo"] == 0.0 and duel.reliability_for(rel, -0.3)["lo"] == 0.25 and duel.reliability_for(rel, 7)["hi"] == 99.0


def test_a_next_race_duel_uses_the_forecast_and_says_how_reliable_that_is(store):
    n = duel.next_duel(2, "AAA", "FFF", store=store)
    assert n["available"] and len(n["gap"]) == n["laps"] and n["gap"][0] is None and n["quicker"] == "a" and n["avg_gap"] > 0
    assert n["reliability"]["n"] > 0 and n["typical_miss"] is not None and n["a"]["driver"] == "AAA"
    rev = duel.next_duel(2, "FFF", "AAA", store=store)
    assert rev["quicker"] == "b" and rev["avg_gap"] == pytest.approx(-n["avg_gap"], abs=1e-6)
    assert duel.next_duel(424242, "AAA", "FFF", store=store)["available"] is False
    for bad in (("AAA", "AAA"), ("AAA", "ZZZ")):
        with pytest.raises(ValueError):
            duel.next_duel(2, *bad, store=store)


# ---- live ---------------------------------------------------------------------------------------------
def test_a_live_duel_follows_two_cars_and_predicts_the_next_lap_gap(world):  # noqa: F811
    f = Feed(world)
    for n in range(2, 14):
        f.lap(n)
    d = f.obs.duel("1", "6")                                       # AAA (quickest) against FFF
    assert d["a"]["driver"] == "AAA" and d["b"]["driver"] == "FFF" and d["laps"] and d["state"] in ("ready", "estimate")
    assert d["summary"]["enough"] and d["summary"]["quicker_actual"] == "a"
    assert d["next_gap"] is not None and d["next_gap"] > 0          # the model expects AAA to stay ahead on the next lap
    assert f.obs.duel("1", "1") is None and f.obs.duel("1", "99") is None


# ---- routes ---------------------------------------------------------------------------------------------
def test_duel_routes(store, world, monkeypatch):  # noqa: F811
    from aiohttp.test_utils import TestClient, TestServer
    from tracker import server
    monkeypatch.setattr("tracker.analysis.store.Store", lambda *a, **k: store)
    key = last_key(store)
    f = Feed(world)
    for n in range(2, 12):
        f.lap(n)

    async def go():
        async with TestClient(TestServer(server.make_app({"engine": types.SimpleNamespace(pace=f.obs)}, server.Broadcaster()))) as c:
            r = await c.get(f"/api/duel/past?session_key={key}&a=AAA&b=FFF")
            assert r.status == 200 and (await r.json())["summary"]["enough"]
            assert (await c.get(f"/api/duel/past?session_key={key}&a=AAA&b=AAA")).status == 400
            assert (await c.get("/api/duel/past?session_key=1&a=AAA&b=FFF")).status == 404
            assert (await c.get("/api/duel/past?a=AAA&b=FFF")).status == 400
            ps = await (await c.get(f"/api/duel/pairs?session_key={key}")).json()
            assert len(ps) == 15 and (await c.get("/api/duel/pairs?session_key=1")).status == 404
            assert (await (await c.get("/api/duel/reliability")).json())["pairs"] > 0
            nx = await (await c.get("/api/duel/next?circuit_key=2&a=AAA&b=FFF&first=SOFT&second=HARD&pit=18")).json()
            assert nx["available"] and nx["pit"] == 18 and nx["plan"] == ["SOFT", "HARD"]
            assert (await c.get("/api/duel/next?circuit_key=2&a=AAA&b=AAA")).status == 400
            assert (await c.get("/api/duel/next?circuit_key=x&a=AAA&b=FFF")).status == 400
            live_d = await c.get("/api/duel/live?a=1&b=6")
            assert live_d.status == 200 and (await live_d.json())["a"]["driver"] == "AAA"
            assert (await c.get("/api/duel/live?a=1&b=1")).status == 404
        async with TestClient(TestServer(server.make_app({}, server.Broadcaster()))) as c:        # no race is running
            assert (await c.get("/api/duel/live?a=1&b=6")).status == 404

    asyncio.run(go())
