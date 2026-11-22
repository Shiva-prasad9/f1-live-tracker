"""Race replay, the predicted-vs-actual log, its summaries, tuning, and the automatic updater."""
import asyncio
import time

import pytest

from tests.test_model import DRIVERS, fill_store
from tracker.analysis import live, online, review, service
from tracker.analysis.online import Adapt
from tracker.analysis.store import Store


@pytest.fixture
def store(tmp_path, monkeypatch):
    monkeypatch.setattr(service, "MODEL_CACHE", tmp_path / "no_report.json")
    monkeypatch.setattr(online, "ADAPT_FILE", tmp_path / "adapt.json")
    monkeypatch.setattr(review, "MIN_HISTORY", 6)                 # 16 synthetic races: replay everything after the sixth
    live._MODEL_CACHE.update(fp=None, frame=None)
    st = Store(tmp_path / "t.db")
    fill_store(st)
    yield st
    live._MODEL_CACHE.update(fp=None, frame=None)


def test_replay_gives_every_lap_a_prediction_made_before_it(store):
    inputs = review.prepare(store)
    assert len(inputs) == 10 and all(i.model.train and max(i.model.f.races[k]["date"] for k in i.model.train) < i.model.as_of for i in inputs)
    inp = inputs[-1]
    recs = review.simulate(inp, Adapt())
    assert len(recs) == len(inp.rows) and {r["car"] for r in recs} == set(DRIVERS)
    sc = review.score(recs)
    assert sc["n"] > 100 and sc["adaptive"] < 0.6 and sc["pre"] is not None and sc["static"] is not None
    assert all(r["pred"] != r["actual"] for r in recs if r["pred"] is not None)


def test_replay_skips_wet_races_and_races_without_history(tmp_path, monkeypatch):
    monkeypatch.setattr(service, "MODEL_CACHE", tmp_path / "x.json")
    monkeypatch.setattr(review, "MIN_HISTORY", 6)
    live._MODEL_CACHE.update(fp=None, frame=None)
    st = Store(tmp_path / "w.db")
    races = fill_store(st, wet={(2025, 1), (2025, 2)})
    keys = {i.key for i in review.prepare(st)}
    assert not keys & {r["session_key"] for r in races if r["wet"]}                 # wet races are not replayed
    assert not keys & {r["session_key"] for r in races[:6]}                         # the first six have too little history
    live._MODEL_CACHE.update(fp=None, frame=None)


def test_log_is_built_incrementally_and_rebuilt_when_the_settings_change(store):
    assert review.missing_races(store)
    n = review.build_log(store, Adapt())
    assert n == 10 and review.missing_races(store) == [] and len(store.logged_sessions()) == 10
    assert review.refresh_log(store) == 0                                           # nothing new, nothing changed
    online.save_adapt(Adapt(sd_delta=0.009), {}, online.ADAPT_FILE)
    assert review.refresh_log(store) == 10                                          # settings changed: the log is stale
    assert review.refresh_log(store) == 0
    first = sorted(store.logged_sessions())[0]
    store.save_pred_laps(first, [])                                                  # a race goes missing from the log ...
    assert review.refresh_log(store) == 1 and first in store.logged_sessions()        # ... and only it is added back


def test_summaries_for_the_pages(store):
    review.build_log(store, Adapt())
    a = review.accuracy(store)
    assert a["races"] and a["seasons"][-1]["year"] == 2026 and {t["comp"] for t in a["tyres"]} == {"SOFT", "MEDIUM", "HARD"}
    assert [t["comp"] for t in a["tyres"]] == ["SOFT", "MEDIUM", "HARD"] and a["adapt"]["sd_noise"] > 0 and a["built_at"]
    r0 = a["races"][-1]
    assert r0["n"] > 0 and r0["adaptive"] is not None and r0["pre"] is not None
    d = review.race_review(store, r0["session_key"])
    assert d["race"]["name"] and len(d["drivers"]) == 6 and d["laps"] and len(d["laps"][0]) == 10
    best = d["drivers"][0]
    assert best["adaptive"] <= d["drivers"][-1]["adaptive"] and set(best["tyres"]) <= {"SOFT", "MEDIUM", "HARD"}
    assert review.race_review(store, 1) is None
    e = review.recent_errors(store)
    assert e["adaptive"] is not None and e["pre"] is not None
    assert review.recent_errors(Store(store.path.parent / "empty.db")) == {"pre": None, "adaptive": None}


def test_tuning_never_uses_the_holdout_season_and_does_not_make_things_worse(store):
    seen = []
    real = review.objective
    review.objective = lambda inputs, a: (seen.extend(i.year for i in inputs), real(inputs, a))[1]
    try:
        best, info = review.tune(store, grid={"sd_delta": (0.0, 0.005), "sd_noise": (0.0075, 0.015)}, rounds=1)
    finally:
        review.objective = real
    assert seen and max(seen) < review.HOLDOUT_FROM and info["races"] == len({i.key for i in review.prepare(store) if i.year < 2026})
    assert info["error_tuned"] <= real(review.prepare(store)[:0] or [i for i in review.prepare(store) if i.year < 2026], Adapt()) + 1e-9
    assert isinstance(best, Adapt)


def test_the_retune_job_saves_the_settings_and_rebuilds_the_log(store, monkeypatch):
    monkeypatch.setattr(review, "GRID", {"sd_delta": (0.0, 0.005)})
    monkeypatch.setattr(review, "tune", lambda st, progress=None: (Adapt(sd_delta=0.006), {"races": 3, "error_before": 0.5, "error_tuned": 0.4}))
    job = service.TuneJob(store)
    assert job.start() and job.snapshot()["state"] in ("running", "done")
    assert not job.start() or job.snapshot()["state"] != "running"
    for _ in range(300):
        if job.snapshot()["state"] != "running":
            break
        time.sleep(0.05)
    s = job.snapshot()
    assert s["state"] == "done" and s["result"]["adapt"]["sd_delta"] == 0.006
    assert online.load_adapt().sd_delta == 0.006 and len(store.logged_sessions()) == 10


def test_the_automatic_updater_runs_on_schedule_and_can_be_switched_off(store):
    class FakeJob:
        started = 0
        def start(self, years, force=False):
            FakeJob.started += 1
            return True
    auto = service.AutoUpdater(FakeJob(), store, interval=3600.0, first_delay=0)
    assert auto.enabled() and auto.due(1000.0)
    assert auto.run_once(1000.0) is True and FakeJob.started == 1
    assert not auto.due(1000.0 + 3599) and auto.due(1000.0 + 3601)
    assert auto.run_once(1500.0) is False and FakeJob.started == 1                  # not yet due
    auto.set_enabled(False)
    assert not auto.enabled() and not auto.due(1e9) and auto.run_once(1e9) is False
    st = auto.status()
    assert st["enabled"] is False and st["interval_h"] == 1.0 and st["last_run"] == 1000.0 and st["next_run"] == 4600.0
    auto.set_enabled(True)
    assert auto.enabled()


def test_routes_for_review_tuning_and_auto_update(store, monkeypatch):
    from aiohttp.test_utils import TestClient, TestServer
    from tracker import server
    review.build_log(store, Adapt())
    monkeypatch.setattr("tracker.analysis.store.Store", lambda *a, **k: store)
    key = review.accuracy(store)["races"][-1]["session_key"]
    auto = service.AutoUpdater(service.JOB, store)
    monkeypatch.setattr(service, "AUTO", auto)
    monkeypatch.setattr(service.TUNE, "start", lambda: True)

    async def go():
        async with TestClient(TestServer(server.make_app({}, server.Broadcaster()))) as c:
            a = await (await c.get("/api/review/accuracy")).json()
            assert a["races"] and a["tyres"]
            assert (await c.get(f"/api/review/race?session_key={key}")).status == 200
            assert (await c.get("/api/review/race?session_key=1")).status == 404
            assert (await c.get("/api/review/race")).status == 400
            assert (await (await c.get("/api/review/tune")).json())["state"] in ("idle", "done", "running", "error")
            assert (await c.post("/api/review/tune")).status == 200
            on = await (await c.post("/api/analysis/auto", json={"enabled": False})).json()
            assert on["enabled"] is False
            assert (await (await c.get("/api/analysis/auto")).json())["enabled"] is False
            assert (await c.post("/api/analysis/auto", data="nope")).status == 400

    asyncio.run(go())


def test_a_redownloaded_race_has_its_log_rebuilt(store):
    review.build_log(store, Adapt())
    key = sorted(store.logged_sessions())[-1]
    before = store.pred_laps(key)
    store.save_pred_laps(key, [(key, "AAA", 2, "SOFT", 1, 1, None, 1.0, 1.0, 1.0, 1.0, "ready")])        # stale content
    assert review.refresh_log(store) == 0                                          # it is "in the log", so nothing is redone ...
    assert review.refresh_log(store, redownloaded=[key]) == 1                       # ... unless it was just downloaded again
    assert len(store.pred_laps(key)) == len(before) > 1
    assert review.refresh_log(store, redownloaded=[999999]) == 0                    # an unknown key is simply skipped
