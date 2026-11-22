"""Lap table, store, ingest and the analysis web routes (all offline, synthetic data)."""
import asyncio
from datetime import datetime, timedelta, timezone

import pytest

from tracker import openf1
from tracker.analysis import ingest, laptable, service
from tracker.analysis.store import Store

T0 = datetime(2025, 3, 16, 5, 0, tzinfo=timezone.utc)
iso = lambda dt: dt.isoformat()  # noqa: E731
SESSION = {"session_key": 1, "year": 2025, "circuit_key": 10, "circuit_short_name": "Melbourne",
           "country_name": "Australia", "session_name": "Race", "date_start": iso(T0),
           "date_end": iso(T0 + timedelta(hours=2)), "meeting_key": 5, "meeting_name": "Australian Grand Prix"}


def lap(d, n, t=90.0, **kw):
    return {"driver_number": d, "lap_number": n, "lap_duration": t, "date_start": iso(T0 + timedelta(seconds=100 * n)),
            "duration_sector_1": 30.0, "duration_sector_2": 30.0, "duration_sector_3": 30.0,
            "is_pit_out_lap": False, "i1_speed": 300, "i2_speed": 290, "st_speed": 310, **kw}


def build(laps, stints=(), weather=(), rc=(), pit=(), intervals=()):
    return laptable.build_rows(SESSION, list(laps), list(stints), list(weather), list(rc), list(pit), list(intervals))


def by_lap(rows, d=1):
    return {r["lap"]: r for r in rows if r["driver"] == d}


# ---- lap table ------------------------------------------------------------------------------
def test_every_exclusion_reason_is_tagged():
    laps = [lap(1, n, 90 + 0.01 * n) for n in range(1, 13)]
    laps[5]["is_pit_out_lap"] = True                      # lap 6
    laps[10]["lap_duration"] = 140.0                      # lap 11: spin
    laps[7]["lap_duration"] = None                        # lap 8: no time
    sc = [{"date": iso(T0 + timedelta(seconds=100 * 3 + 5)), "message": "SAFETY CAR DEPLOYED", "flag": None, "scope": None},
          {"date": iso(T0 + timedelta(seconds=100 * 3 + 80)), "message": "SAFETY CAR IN THIS LAP", "flag": None, "scope": None}]
    rows, meta = build(laps, rc=sc, pit=[{"driver_number": 1, "lap_number": 9}])
    r = by_lap(rows)
    assert r[1]["reason"] == "lap1" and r[6]["reason"] == "pit_out" and r[9]["reason"] == "pit_in"
    assert r[3]["reason"] == "neutralised" and r[8]["reason"] == "no_time" and r[11]["reason"] == "slow"
    assert r[2]["clean"] == 1 and r[12]["clean"] == 1
    assert meta["race_laps"] == 12 and meta["n_laps"] == 11 and meta["n_clean"] == sum(x["clean"] for x in rows if x["lap_time"])


def test_pit_in_lap_is_derived_from_stints_when_pit_endpoint_is_empty():
    laps = [lap(1, n) for n in range(1, 9)]
    stints = [{"driver_number": 1, "stint_number": 1, "lap_start": 1, "lap_end": 4, "compound": "SOFT", "tyre_age_at_start": 2},
              {"driver_number": 1, "stint_number": 2, "lap_start": 5, "lap_end": None, "compound": "HARD", "tyre_age_at_start": 0}]
    r = by_lap(build(laps, stints)[0])
    assert r[4]["reason"] == "pit_in"                    # last lap of a stint that is followed by another
    assert (r[3]["compound"], r[3]["tyre_age"], r[3]["stint"]) == ("SOFT", 4, 1)   # started the stint at age 2
    assert (r[8]["compound"], r[8]["tyre_age"]) == ("HARD", 3)


def test_traffic_uses_median_gap_and_ignores_unparseable_gaps():
    laps = [lap(1, n) for n in range(2, 5)] + [lap(2, n) for n in range(2, 5)]
    iv = []
    for n in range(2, 5):
        for s in range(0, 90, 10):
            t = iso(T0 + timedelta(seconds=100 * n + s))
            iv.append({"date": t, "driver_number": 1, "interval": 0.8 if n == 3 else 3.0})   # lap 3: in dirty air
            iv.append({"date": t, "driver_number": 2, "interval": "+1 LAP"})                  # no numeric gap
    r1, r2 = by_lap(build(laps, intervals=iv)[0], 1), by_lap(build(laps, intervals=iv)[0], 2)
    assert r1[3]["reason"] == "traffic" and r1[3]["gap_ahead"] == 0.8
    assert r1[2]["clean"] == 1 and r1[2]["gap_ahead"] == 3.0
    assert r2[3]["gap_ahead"] is None and r2[3]["clean"] == 1


def test_weather_and_wet_flag():
    laps = [lap(1, n) for n in range(1, 11)]
    wx = [{"date": iso(T0), "track_temperature": 30.0, "air_temperature": 20.0, "rainfall": 0},
          {"date": iso(T0 + timedelta(seconds=100 * 5)), "track_temperature": 22.0, "air_temperature": 18.0, "rainfall": 1}]
    rows, meta = build(laps, weather=wx)
    assert by_lap(rows)[2]["track_temp"] == 30.0 and by_lap(rows)[9]["rain"] == 1
    assert meta["wet"] == 1 and meta["pct_weather"] == 1.0 and meta["pct_tyre"] == 0.0
    assert build(laps)[1]["wet"] == 0


def test_neutral_windows_close_on_green_and_in_this_lap():
    msgs = [{"date": iso(T0), "message": "RED FLAG", "flag": "RED", "scope": "Track"},
            {"date": iso(T0 + timedelta(minutes=10)), "message": "GREEN LIGHT - PIT EXIT OPEN", "flag": "GREEN", "scope": "Track"},
            {"date": iso(T0 + timedelta(minutes=30)), "message": "VIRTUAL SAFETY CAR DEPLOYED", "flag": None, "scope": None},
            {"date": iso(T0 + timedelta(minutes=32)), "message": "VIRTUAL SAFETY CAR ENDING", "flag": None, "scope": None},
            {"date": iso(T0 + timedelta(minutes=50)), "message": "SAFETY CAR DEPLOYED", "flag": None, "scope": None}]
    w = laptable.neutral_windows(msgs)
    assert len(w) == 3 and w[0][1] - w[0][0] == timedelta(minutes=10, seconds=laptable.NEUTRAL_TAIL)
    assert w[2][1] - w[2][0] == timedelta(hours=3)        # never closed: finished under the safety car


# ---- store + ingest ------------------------------------------------------------------------
class FakeAPI:
    """Stands in for openf1.get; counts calls and can lock part-way."""

    def __init__(self, lock_after=None):
        self.calls, self.lock_after = [], lock_after
        self.laps = [lap(d, n, 90 + d) for d in (1, 2) for n in range(1, 9)]

    def __call__(self, endpoint, *filters, use_cache=True, **params):
        assert use_cache is False                          # the dataset must not duplicate data/cache
        if self.lock_after is not None and len(self.calls) >= self.lock_after:
            raise openf1.OpenF1Locked("locked")
        self.calls.append((endpoint, params.get("session_key"), params.get("year")))
        if endpoint == "meetings":
            return [{"meeting_key": 5, "meeting_name": "Australian Grand Prix"}]
        if endpoint == "sessions":
            past = dict(SESSION, date_start=iso(T0 - timedelta(days=400)), date_end=iso(T0 - timedelta(days=400, hours=-2)))
            future = dict(SESSION, session_key=9, date_start=iso(datetime.now(timezone.utc) + timedelta(days=9)),
                          date_end=iso(datetime.now(timezone.utc) + timedelta(days=9, hours=2)))
            sprint = dict(past, session_key=7, session_name="Sprint")
            return [past, future, sprint]
        if endpoint == "laps":
            return self.laps if params["session_key"] == 1 else []
        if endpoint == "drivers":
            return [{"driver_number": 1, "name_acronym": "AAA", "full_name": "A Driver", "team_name": "T", "team_colour": "ff0000"}]
        return []


def test_ingest_stores_and_is_resumable(tmp_path):
    store, api = Store(tmp_path / "t.db"), FakeAPI()
    r = ingest.run([2025], store, get=api)
    assert (r["total"], r["ok"], r["skipped"]) == (1, 1, 0)       # future race and sprint are not ingested
    s = store.session(1)
    assert s["status"] == "ok" and s["meeting_name"] == "Australian Grand Prix" and s["n_laps"] == 16
    assert len(store.laps(1)) == 16 and store.drivers(1)[0]["acronym"] == "AAA"
    assert "laps" in store.raw(1) and "segments_sector_1" not in store.raw(1)["laps"][0]

    api2 = FakeAPI()
    r2 = ingest.run([2025], store, get=api2)
    assert (r2["ok"], r2["skipped"]) == (0, 1)
    assert not [c for c in api2.calls if c[0] == "laps"]          # nothing downloaded again
    assert ingest.run([2025], store, force=True, get=FakeAPI())["ok"] == 1
    assert ingest.run([2025], store, include_sprint=True, get=FakeAPI())["empty"] == 1   # sprint has no laps -> shown as 'empty'
    assert store.session(7)["status"] == "empty"


def test_lock_pauses_the_run_and_keeps_progress(tmp_path):
    store = Store(tmp_path / "t.db")
    r = ingest.run([2025], store, get=FakeAPI(lock_after=1))      # sessions list ok, then locked mid-session
    assert r["locked"] and r["ok"] == 0
    assert store.statuses() == {}                                 # nothing half-written
    assert ingest.run([2025], store, get=FakeAPI())["ok"] == 1    # a later run completes it
    assert ingest.run([2025], store, get=FakeAPI(lock_after=0))["locked"]   # lock while listing is reported too


def test_rebuild_applies_new_thresholds_without_network(tmp_path, monkeypatch):
    store = Store(tmp_path / "t.db")
    ingest.run([2025], store, get=FakeAPI())
    assert store.session(1)["n_clean"] == 14                      # lap 1 of both drivers excluded
    monkeypatch.setattr(laptable, "SLOW_FACTOR", 1.0001)          # driver 2 is ~1.1% slower: now "slow"
    assert ingest.rebuild(store) == 1
    assert store.session(1)["n_clean"] == 7
    assert {r["reason"] for r in store.laps(1) if r["driver"] == 2} == {"lap1", "slow"}


def test_service_coverage_and_race(tmp_path):
    store = Store(tmp_path / "t.db")
    assert service.coverage(store)["totals"]["races"] == 0
    ingest.run([2025], store, get=FakeAPI())
    c = service.coverage(store)
    assert c["totals"]["races"] == 1 and c["totals"]["laps"] == 16 and c["years"][0] == 2023
    race = service.race(1, store)
    assert race["session"]["circuit"] == "Melbourne" and len(race["laps"]) == 16
    assert service.race(999, store) is None


def test_ingest_job_runs_in_background(tmp_path, monkeypatch):
    import time
    store = Store(tmp_path / "t.db")
    monkeypatch.setattr(ingest, "run", lambda years, st, force=False, progress=None, **kw: (
        progress({"done": 1, "total": 2, "current": "x"}),
        {"ok": 2, "empty": 0, "error": 0, "skipped": 0, "locked": False, "total": 2, "message": ""})[1])
    job = service.IngestJob(store)
    assert job.start([2025]) and job.snapshot()["state"] in ("running", "done")
    for _ in range(100):
        if job.snapshot()["state"] != "running":
            break
        time.sleep(0.02)
    assert job.snapshot()["state"] == "done" and job.snapshot()["ok"] == 2


# ---- web routes ------------------------------------------------------------------------------
def test_routes(tmp_path, monkeypatch):
    from aiohttp.test_utils import TestClient, TestServer
    from tracker import server
    store = Store(tmp_path / "t.db")
    ingest.run([2025], store, get=FakeAPI())
    monkeypatch.setattr(service, "Store", lambda: store)
    started = []
    monkeypatch.setattr(service.JOB, "start", lambda years, force=False: started.append(years) or True)

    async def go():
        app = server.make_app({}, server.Broadcaster())
        async with TestClient(TestServer(app)) as c:
            assert (await c.get("/analysis")).status == 200
            cov = await (await c.get("/api/analysis/coverage")).json()
            assert cov["totals"]["races"] == 1
            assert (await c.get("/api/analysis/race?session_key=1")).status == 200
            assert (await c.get("/api/analysis/race?session_key=999")).status == 404
            assert (await c.get("/api/analysis/race")).status == 400
            assert (await c.get("/api/analysis/status")).status == 200
            assert (await c.post("/api/analysis/ingest", json={"years": [1999]})).status == 400
            assert (await c.post("/api/analysis/ingest", json={"years": []})).status == 400
            assert (await c.post("/api/analysis/ingest", json={"years": [2024, 2025]})).status == 200
            assert started == [[2024, 2025]]

    asyncio.run(go())


# ---- review fixes (each one came from a real-data finding) -----------------------------------
def test_chequered_flag_closes_an_open_window_and_ends_processing():
    msgs = [{"date": iso(T0), "message": "SAFETY CAR DEPLOYED", "flag": None, "scope": None},
            {"date": iso(T0 + timedelta(minutes=20)), "message": "CHEQUERED FLAG", "flag": "CHEQUERED", "scope": "Track"},
            {"date": iso(T0 + timedelta(minutes=30)), "message": "RED FLAG", "flag": "RED", "scope": "Track"}]
    w = laptable.neutral_windows(msgs)
    assert w == [(T0, T0 + timedelta(minutes=20))]     # no 3 h window from a red flag after the finish


def test_missing_lap_start_is_rebuilt_from_the_previous_lap_or_excluded():
    laps = [lap(1, n) for n in range(1, 7)]
    laps[3]["date_start"] = None                       # lap 4: rebuilt from lap 3 start + duration
    laps[0]["date_start"] = None                       # lap 1: nothing to rebuild from
    laps[5]["date_start"] = None                       # lap 6 follows a timed lap -> rebuilt too
    r = by_lap(build(laps)[0])
    assert r[4]["date_start"] == iso(T0 + timedelta(seconds=300 + 90))     # lap 3 start + its 90 s duration
    assert r[4]["clean"] == 1 and r[6]["clean"] == 1
    laps2 = [lap(1, 2), lap(1, 3)]
    laps2[0]["date_start"] = None                      # first stored lap, previous unknown
    assert by_lap(build(laps2)[0])[2]["reason"] == "no_start"


def test_unknown_compounds_are_not_treated_as_real_tyres():
    stints = [{"driver_number": 1, "stint_number": 1, "lap_start": 1, "lap_end": 3, "compound": "UNKNOWN", "tyre_age_at_start": 0},
              {"driver_number": 1, "stint_number": 2, "lap_start": 4, "lap_end": None, "compound": "medium", "tyre_age_at_start": 0}]
    rows, meta = build([lap(1, n) for n in range(1, 7)], stints)
    r = by_lap(rows)
    assert r[2]["compound"] is None and r[5]["compound"] == "MEDIUM"
    assert meta["pct_tyre"] == 0.5


def test_duplicate_laps_keep_the_timed_one():
    laps = [lap(1, 2, None), lap(1, 2, 91.0), lap(1, 3)]
    rows, _ = build(laps)
    assert len([r for r in rows if r["lap"] == 2]) == 1 and by_lap(rows)[2]["lap_time"] == 91.0


def test_failed_redownload_never_wipes_good_data(tmp_path):
    store = Store(tmp_path / "t.db")
    ingest.run([2025], store, get=FakeAPI())
    assert store.mark(SESSION, "error", "boom") is False and store.mark(SESSION, "empty") is False
    assert store.session(1)["status"] == "ok" and len(store.laps(1)) == 16 and "laps" in store.raw(1)

    class Boom(FakeAPI):
        def __call__(self, endpoint, *f, **kw):
            if endpoint == "intervals":
                raise openf1.OpenF1Error("giving up")
            return super().__call__(endpoint, *f, **kw)
    r = ingest.run([2025], store, force=True, get=Boom())
    assert r["error"] == 1 and store.session(1)["status"] == "ok" and len(store.laps(1)) == 16


def test_recent_races_are_refetched_until_final():
    ended = laptable.parse_date(SESSION["date_end"])
    fresh = ("ok", iso(ended + timedelta(hours=3)))           # ingested 3 h after the flag: maybe incomplete
    final = ("ok", iso(ended + timedelta(hours=ingest.PROVISIONAL_HOURS + 1)))
    assert not ingest._is_final(fresh, SESSION) and ingest._is_final(final, SESSION)
    assert not ingest._is_final(("empty", final[1]), SESSION) and not ingest._is_final(None, SESSION)


def test_old_database_is_migrated(tmp_path):
    import sqlite3
    db = tmp_path / "old.db"
    c = sqlite3.connect(db)
    c.execute("CREATE TABLE sessions (session_key INTEGER PRIMARY KEY, year INTEGER, status TEXT NOT NULL DEFAULT 'pending')")
    c.commit(); c.close()
    store = Store(db)
    with store._conn() as conn:
        assert "pct_gap" in {r["name"] for r in conn.execute("PRAGMA table_info(sessions)")}


def test_quality_issues_flag_incomplete_data():
    base = {"status": "ok", "n_laps": 1000, "n_clean": 500, "pct_gap": 1.0, "pct_tyre": 1.0, "pct_weather": 1.0}
    assert service.issues(base) == []
    assert any("traffic" in i for i in service.issues(base | {"pct_gap": 0.5}))
    assert any("Tyre" in i for i in service.issues(base | {"pct_tyre": 0.2}))
    assert any("Few" in i for i in service.issues(base | {"n_clean": 100}))
    assert service.issues(base | {"status": "empty"}) == []
