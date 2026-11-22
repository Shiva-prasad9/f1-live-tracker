"""Pre-race forecast: circuits, line-up, the plan, the upcoming race lookup, and the routes."""
import asyncio
from datetime import datetime, timedelta, timezone

import pytest

from tests.test_model import CIRCUITS, DRIVERS, fill_store
from tracker import openf1
from tracker.analysis import forecast, live, online, review, service
from tracker.analysis.store import Store

NOW = datetime(2026, 12, 1, tzinfo=timezone.utc)


@pytest.fixture
def store(tmp_path, monkeypatch):
    monkeypatch.setattr(service, "MODEL_CACHE", tmp_path / "no_report.json")
    monkeypatch.setattr(online, "ADAPT_FILE", tmp_path / "adapt.json")
    live._MODEL_CACHE.update(fp=None, frame=None)
    forecast._MODEL.update(key=None, model=None)
    forecast._UPCOMING.update(t=0.0, val=None)
    st = Store(tmp_path / "t.db")
    fill_store(st, wet={(2025, 2)})
    yield st
    live._MODEL_CACHE.update(fp=None, frame=None)
    forecast._MODEL.update(key=None, model=None)
    forecast._UPCOMING.update(t=0.0, val=None)


def test_circuits_and_lineup_come_from_the_dry_races_in_the_data(store):
    cs = forecast.circuits(store)
    assert [c["circuit"] for c in cs] == sorted(n for n, _ in CIRCUITS.values())
    beta = next(c for c in cs if c["circuit"] == "Beta")
    assert beta["last_year"] == 2026 and beta["laps"] == 50
    assert [d["acronym"] for d in forecast.lineup(store)] == sorted(DRIVERS)             # drivers of the latest race
    assert forecast.lineup(Store(store.path.parent / "empty.db")) == []


def test_forecast_gives_every_driver_a_lap_by_lap_prediction_for_the_plan(store):
    f = forecast.forecast(2, "MEDIUM", "HARD", pit_lap=20, store=store, now=NOW)
    assert f["available"] and f["circuit"] == "Beta" and f["laps"] == 50 and f["pit"] == 20 and f["plan"] == ["MEDIUM", "HARD"]
    assert [d["driver"] for d in f["drivers"]] == sorted((d["driver"] for d in f["drivers"]), key=lambda c: next(x["avg"] for x in f["drivers"] if x["driver"] == c))
    d = f["drivers"][0]
    assert len(d["laps"]) == 50 and d["laps"][0] is None and d["laps"][19] is None and d["laps"][20] is None     # start, in-lap, out-lap
    assert all(t is not None for t in d["laps"][1:19] + d["laps"][21:])
    assert d["avg"] == pytest.approx(sum(t for t in d["laps"] if t) / sum(1 for t in d["laps"] if t), abs=1e-2)
    assert set(d["ref"]) == {"SOFT", "MEDIUM", "HARD"} and all(80 < v < 110 for v in d["ref"].values())
    assert d["laps"][2] > d["laps"][40] - 5                                               # sane magnitudes (fuel burns off, tyres age)
    assert f["drivers"][0]["avg"] < f["drivers"][-1]["avg"]                                # the synthetic AAA is the quickest


def test_a_longer_first_stint_changes_the_plan_and_bad_inputs_are_handled(store):
    short = forecast.forecast(2, "SOFT", "HARD", pit_lap=15, store=store, now=NOW)
    long = forecast.forecast(2, "SOFT", "HARD", pit_lap=35, store=store, now=NOW)
    assert short["drivers"][0]["laps"] != long["drivers"][0]["laps"]
    assert forecast.forecast(2, store=store, now=NOW)["pit"] == 20                       # default: 40% of the race
    assert forecast.forecast(2, pit_lap=1, store=store, now=NOW)["pit"] == 4               # clamped into the race
    assert forecast.forecast(2, pit_lap=999, store=store, now=NOW)["pit"] == 46
    with pytest.raises(ValueError):
        forecast.forecast(2, "INTERMEDIATE", "HARD", store=store, now=NOW)
    out = forecast.forecast(424242, store=store, now=NOW)
    assert out["available"] is False and "no dry race" in out["reason"].lower()
    empty = forecast.forecast(2, store=Store(store.path.parent / "empty.db"), now=NOW)
    assert empty["available"] is False


def test_the_forecast_quotes_how_far_off_it_has_been(store, monkeypatch):
    monkeypatch.setattr(review, "MIN_HISTORY", 6)                 # 16 synthetic races: replay everything after the sixth
    assert forecast.pre_race_error(store) is None                 # nothing logged yet
    review.build_log(store, online.Adapt())
    err = forecast.pre_race_error(store)
    assert err is not None and 0 < err < 3
    assert forecast.forecast(2, store=store, now=NOW)["error"] == err


def test_upcoming_race_is_the_first_one_that_has_not_finished(monkeypatch):
    s = lambda key, days, name: {"session_key": key, "meeting_key": key, "circuit_key": 100 + key, "circuit_short_name": name,  # noqa: E731
                                 "date_start": (NOW + timedelta(days=days)).isoformat(),
                                 "date_end": (NOW + timedelta(days=days, hours=2)).isoformat(), "location": name}
    calls = []

    def get(ep, *a, **kw):
        calls.append(ep)
        if ep == "meetings":
            return [{"meeting_key": 2, "meeting_name": "Second Grand Prix"}]
        return [s(1, -7, "Past"), s(3, 14, "Later"), s(2, 7, "Soon")]

    forecast._UPCOMING.update(t=0.0, val=None)
    up = forecast.upcoming_race(NOW, get=get)
    assert up["circuit_key"] == 102 and up["name"] == "Second Grand Prix" and up["circuit"] == "Soon"
    n = len(calls)
    assert forecast.upcoming_race(NOW, get=get) == up and len(calls) == n                  # cached for an hour
    forecast._UPCOMING.update(t=0.0, val=None)

    def offline(*a, **kw):
        raise openf1.OpenF1Locked("closed")
    assert forecast.upcoming_race(NOW, get=offline) is None                                # a lock or no network is not an error
    assert forecast.upcoming_race(NOW, get=get) is None                                    # and "none" is cached too, not retried at once
    forecast._UPCOMING.update(t=0.0, val=None)
    assert forecast.upcoming_race(NOW, get=lambda ep, *a, **k: [] if ep == "meetings" else [s(1, -7, "Past")]) is None   # season over


def test_forecast_routes(store, monkeypatch):
    from aiohttp.test_utils import TestClient, TestServer
    from tracker import server
    monkeypatch.setattr("tracker.analysis.store.Store", lambda *a, **k: store)
    monkeypatch.setattr(forecast, "upcoming_race", lambda *a, **k: {"circuit_key": 2, "circuit": "Beta", "name": "Beta Grand Prix",
                                                                    "date": "2026-12-06T13:00:00+00:00"})

    async def go():
        async with TestClient(TestServer(server.make_app({}, server.Broadcaster()))) as c:
            n = await (await c.get("/api/forecast/next")).json()
            assert n["upcoming"]["name"] == "Beta Grand Prix" and len(n["circuits"]) == 4 and "learned_error" in n
            r = await c.get("/api/forecast?circuit_key=2&first=SOFT&second=HARD&pit=18")
            body = await r.json()
            assert r.status == 200 and body["available"] and body["pit"] == 18 and body["plan"] == ["SOFT", "HARD"]
            assert (await c.get("/api/forecast?circuit_key=abc")).status == 400
            assert (await c.get("/api/forecast?circuit_key=2&first=NOPE")).status == 400
            assert (await (await c.get("/api/forecast?circuit_key=999")).json())["available"] is False

    asyncio.run(go())
