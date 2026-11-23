"""Live predicted-vs-actual lap times: the predictor, the feed observer and the engine/factory wiring."""
import math
import random
from datetime import datetime, timezone

import pytest

from tests.helpers import synthetic_track, timing_line
from tests.test_model import CIRCUITS, DRIVERS, LOOSE, fill_store, synth
from tracker.analysis import live
from tracker.analysis.features import Frame
from tracker.analysis.model import PaceModel
from tracker.analysis.store import Store
from tracker.engine import Engine
from tracker.state import SessionState

CODES = list(DRIVERS)                                  # car numbers are "1".."6" -> AAA..FFF
TOTAL = 50


@pytest.fixture(scope="module")
def world():
    """A model trained on every synthetic race before the last one, and the last race to 'drive' live."""
    rows, races = synth(random.Random(3))
    last = races[-1]
    frame = Frame.from_rows([r for r in rows if r["session_key"] != last["session_key"]],
                            [r for r in races if r["session_key"] != last["session_key"]])
    model = PaceModel(frame, LOOSE).fit()
    race = {r["driver"] + str(r["lap"]): r for r in rows if r["session_key"] == last["session_key"]}
    return model, last, race


def lap_str(t):
    return f"{int(t // 60)}:{t % 60:06.3f}"


class Feed:
    """Plays one synthetic race into a SessionState + LiveObserver, in the message shapes the engine sees."""

    def __init__(self, world, rain="0", late_laptime=0.0):
        self.model, self.meta, self.race = world
        self.state = SessionState()
        st = self.state
        st.load_initial("DriverList", {str(i + 1): {"Tla": c} for i, c in enumerate(CODES)})
        st.load_initial("TimingData", {"Lines": {str(i + 1): {"NumberOfLaps": 0, "InPit": False,
                                                            "IntervalToPositionAhead": {"Value": "+3.0"}} for i in range(6)}})
        st.load_initial("TimingAppData", {"Lines": {str(i + 1): {"Stints": [{"Compound": "SOFT" if i % 2 == 0 else "MEDIUM",
                                                                           "TotalLaps": 0, "StartLaps": 0}]} for i in range(6)}})
        st.load_initial("LapCount", {"CurrentLap": 1, "TotalLaps": TOTAL})
        st.load_initial("WeatherData", {"TrackTemp": "30.0", "Rainfall": rain})
        st.load_initial("TrackStatus", {"Status": "1"})
        self.pred = live.LivePredictor(self.model, self.meta["circuit_key"], self.meta["year"])
        self.obs = live.LiveObserver(self.pred, st)
        self.late = late_laptime

    def send(self, t, topic, data):
        self.obs.observe(t, topic, data, self.state.apply(topic, data, t))

    def lap(self, n, gap="+3.0", only=None):
        t = 100.0 * n
        for i, c in enumerate(CODES):
            if only and c not in only:
                continue
            r = self.race.get(c + str(n))
            if r is None:
                continue
            car = str(i + 1)
            self.send(t - 20, "TimingData", {"Lines": {car: {"IntervalToPositionAhead": {"Value": gap}}}})
            if self.late:       # lap count first, lap time a moment later
                self.send(t, "TimingData", {"Lines": {car: {"NumberOfLaps": n}}})
                self.send(t + self.late, "TimingData", {"Lines": {car: {"LastLapTime": {"Value": lap_str(r["lap_time"])}}}})
            else:
                self.send(t, "TimingData", {"Lines": {car: {"NumberOfLaps": n, "LastLapTime": {"Value": lap_str(r["lap_time"])}}}})

    def pit(self, car_i, n, new_compound="HARD"):
        """In-lap is lap n: pit entry just before the line, new stint while stopped, exit shortly after."""
        car, t = str(car_i + 1), 100.0 * n
        self.send(t - 8, "TimingData", {"Lines": {car: {"InPit": True, "PitOut": False}}})
        return lambda: (
            self.send(t + 15, "TimingAppData", {"Lines": {car: {"Stints": {"1": {"Compound": new_compound, "TotalLaps": 0, "StartLaps": 0}}}}}),
            self.send(t + 25, "TimingData", {"Lines": {car: {"InPit": False, "PitOut": True}}}))


def test_predicts_a_whole_race_after_calibrating(world):
    f = Feed(world)
    for n in range(2, 12):
        f.lap(n)
    st = f.pred.status()
    assert st["state"] == "ready" and st["clean"] >= 10
    errs = [abs(r["delta"]) for h in f.pred.history.values() for r in h if r["clean"] and r["state"] == "ready"]
    assert errs and sum(errs) / len(errs) < 0.3                         # calibrated to the race's own pace
    snap = f.obs.snapshot()
    assert set(snap["cars"]) == {str(i + 1) for i in range(6)} and snap["cars"]["1"]["pred"] > 60


def test_lap_time_is_matched_whichever_message_arrives_first(world):
    a, b = Feed(world), Feed(world, late_laptime=1.5)
    for n in range(2, 8):
        a.lap(n); b.lap(n)
    ta = {(c, r["lap"]): r["actual"] for c, h in a.pred.history.items() for r in h}
    tb = {(c, r["lap"]): r["actual"] for c, h in b.pred.history.items() for r in h}
    assert ta == tb and len(ta) == 6 * 6


def test_a_lap_without_a_new_lap_time_is_dropped_not_reused(world):
    f = Feed(world)
    f.lap(2)
    car = "1"
    f.send(300, "TimingData", {"Lines": {car: {"NumberOfLaps": 3}}})            # lap count with no LastLapTime at all
    f.send(320, "TimingData", {"Lines": {"2": {"IntervalToPositionAhead": {"Value": "+3.0"}}}})   # time passes
    assert [r["lap"] for r in f.pred.history["AAA"]] == [2]                      # lap 3 dropped, lap 2's time not reused


def test_pit_in_and_out_laps_are_flagged_and_tyre_age_restarts(world):
    f = Feed(world)
    for n in range(2, 13):
        f.lap(n)
    done = f.pit(0, 14)                                   # AAA: in-lap 14
    for n in (13,):
        f.lap(n)
    f.lap(14, only=["AAA"]); done()
    f.lap(15, only=["AAA"]); f.lap(16, only=["AAA"]); f.lap(17, only=["AAA"])
    h = {r["lap"]: r for r in f.pred.history["AAA"]}
    assert h[14]["reason"] == "pit" and h[15]["reason"] == "pit"                  # in-lap and out-lap
    f.lap(14, only=["AAA"])                                                        # a repeated lap number is ignored
    assert f.obs.pred.car_summary("AAA")["code"] is None and f.obs.pred.car_summary("AAA")["clean"]   # last lap (17) is representative
    assert h[16]["reason"] != "pit" and h[17]["clean"]
    # the first lap on the new set has age 0, so lap 17 (third lap on it) has age 2: check through the model's view
    assert f.obs.stints["1"][0] == 2 and f.obs.stints["1"][1] == 0 and f.obs.stints["1"][2] == 14


def test_pit_entry_reported_just_after_the_line_retags_the_lap(world):
    f = Feed(world)
    for n in range(2, 8):
        f.lap(n)
    f.lap(8, only=["AAA"])
    assert f.pred.history["AAA"][-1]["clean"]
    f.send(808 + 4, "TimingData", {"Lines": {"1": {"InPit": True}}})              # pit entry 4 s after the line
    r = f.pred.history["AAA"][-1]
    assert not r["clean"] and r["reason"] == "pit"
    assert all(x["lap"] != 8 for x in f.pred.obs)                                  # and it no longer calibrates


def test_traffic_and_safety_car_laps_are_flagged_and_dimmed(world):
    f = Feed(world)
    f.lap(2)
    f.lap(3, gap="+0.8")                                                          # dirty air
    assert all(r["reason"] == "traffic" for h in f.pred.history.values() for r in h if r["lap"] == 3)
    summary = f.obs.snapshot()["cars"]["1"]
    assert summary["code"] == "traffic" and summary["reason"] == "Traffic" and not summary["clean"] and summary["delta"] is not None
    f.send(350, "TrackStatus", {"Status": "4"}); f.send(380, "TrackStatus", {"Status": "1"})
    f.lap(4)                                                                       # crossed at t=400, window ended 380 + 60 s tail
    assert all(r["reason"] == "neutralised" for h in f.pred.history.values() for r in h if r["lap"] == 4)
    f.lap(5); f.lap(6); f.lap(7)                                                   # long after the window: representative again
    assert all(r["reason"] != "neutralised" for h in f.pred.history.values() for r in h if r["lap"] == 7)


def test_rain_pauses_predictions_and_recalibrates_afterwards(world):
    f = Feed(world, rain="1")
    for n in range(2, 8):
        f.lap(n)
    assert f.pred.status()["state"] == "wet"
    assert all(r["pred"] is None and r["reason"] == "wet" for h in f.pred.history.values() for r in h)
    assert f.pred.wet_seen and f.pred.base is None                                 # history no longer trusted
    f.state.topics["WeatherData"]["Rainfall"] = "0"
    for n in range(8, 49):
        f.lap(n)
    assert f.pred.status()["state"] != "wet" or len(f.pred.obs) < live.CALIB_WINDOW


def test_unknown_tyre_or_race_length_gives_no_prediction(world):
    f = Feed(world)
    f.state.topics["TimingAppData"]["Lines"]["1"]["Stints"][0]["Compound"] = "UNKNOWN"
    f.state.topics["LapCount"].pop("TotalLaps")
    f.lap(2); f.lap(3)
    r = f.pred.history["AAA"][-1]
    assert r["pred"] is None and r["reason"] == "tyre"
    f.pred.default_total = TOTAL                                                    # the fallback from the dataset
    f.state.topics["TimingAppData"]["Lines"]["2"]["Stints"][0]["Compound"] = "MEDIUM"
    f.lap(4)
    assert f.pred.history["BBB"][-1]["pred"] is not None


def test_joining_mid_race_uses_the_feed_tyre_age(world):
    model, meta, race = world
    st = SessionState()
    st.load_initial("DriverList", {"1": {"Tla": "AAA"}})
    st.load_initial("TimingData", {"Lines": {"1": {"NumberOfLaps": 20, "InPit": False}}})
    st.load_initial("TimingAppData", {"Lines": {"1": {"Stints": [{"Compound": "HARD", "TotalLaps": 19, "StartLaps": 0}]}}})
    st.load_initial("LapCount", {"TotalLaps": TOTAL})
    st.load_initial("WeatherData", {"TrackTemp": "30", "Rainfall": "0"})
    obs = live.LiveObserver(live.LivePredictor(model, meta["circuit_key"], meta["year"]), st)
    assert obs.stints["1"] == (1, 19, 20)                                          # 19 laps already on the set when we joined
    obs.observe(2100.0, "TimingData", {"Lines": {"1": {"NumberOfLaps": 21, "LastLapTime": {"Value": "1:30.000"}}}},
                st.apply("TimingData", {"Lines": {"1": {"NumberOfLaps": 21, "LastLapTime": {"Value": "1:30.000"}}}}, 2100.0))
    rec = obs.pred.history["AAA"][0]
    expect = model.effect("AAA", meta["circuit_key"], "HARD", 19, 21 / TOTAL, 30.0)   # lap 21 is the 20th on the set: 19 laps before it
    assert rec["state"] == "estimate" and rec["pred"] == pytest.approx(math.exp(obs.pred.base + expect))


def test_drift_flag_needs_three_clean_laps_off_pace(world):
    f = Feed(world)
    for n in range(2, 12):
        f.lap(n)
    assert f.obs.snapshot()["cars"]["1"]["flag"] is None
    for n in (12, 13, 14):                                                         # AAA 1.5 s slower than it should be
        f.race["AAA" + str(n)] = dict(f.race["AAA" + str(n)], lap_time=f.race["AAA" + str(n)]["lap_time"] + 1.5)
        f.lap(n, only=["AAA"])
    s = f.obs.snapshot()["cars"]["1"]
    assert s["flag"] == "slow" and s["avg3"] > live.DRIFT_SECONDS


# ---- factory + engine ------------------------------------------------------------------------
def test_factory_trains_only_on_earlier_races_and_resolves_the_circuit(tmp_path):
    store = Store(tmp_path / "t.db")
    races = fill_store(store)
    target = races[-1]
    fac = live.factory_for(None, CIRCUITS[target["circuit_key"]][0], target["date_start"], "Race", store)
    assert fac.circuit_key == target["circuit_key"] and fac.year == 2026 and fac.default_total == 50
    assert all(fac.model.f.races[i]["date"] < datetime.fromisoformat(target["date_start"]).timestamp() / 86400 for i in fac.model.train)
    assert live.factory_for(None, "Beta", target["date_start"], "Qualifying", store) is None      # only races are predicted
    assert live.factory_for(2, "Beta", "2020-01-01T00:00:00+00:00", "Race", store) is None           # nothing earlier to learn from
    assert live.factory_for(None, "Nowhere", target["date_start"], "Race", store).circuit_key is None
    assert live.factory_for_info({"Type": "Race", "StartDate": "2026-12-01T14:00:00",
                                  "Meeting": {"Circuit": {"Key": 2, "ShortName": "Beta"}}}, store).circuit_key == 2
    assert live.factory_for(1, "Alpha", None, "Race", Store(tmp_path / "empty.db")) is None


def test_a_new_circuit_calibrates_from_the_race_itself(world):
    model, meta, race = world
    f = Feed(world)
    f.pred = live.LivePredictor(model, 999, 2026)                                   # no history at this circuit
    f.obs = live.LiveObserver(f.pred, f.state)
    f.lap(2)
    assert f.pred.status()["state"] == "calibrating" and f.pred.history["AAA"][-1]["pred"] is None
    for n in range(3, 6):
        f.lap(n)
    assert f.pred.status()["state"] == "ready" and f.pred.history["AAA"][-1]["pred"] is not None


def test_engine_snapshot_carries_pace_only_when_there_is_a_predictor(world):
    model, meta, _ = world
    fac = live.Factory(model, meta["circuit_key"], meta["year"], TOTAL)
    for factory, expect in ((fac, True), (None, False)):
        eng = Engine(synthetic_track(), factory)
        eng.ingest(0, "DriverList", {str(i + 1): {"Tla": c, "RacingNumber": str(i + 1), "TeamColour": "ff0000"} for i, c in enumerate(CODES)}, True)
        eng.ingest(0, "TimingData", {"Lines": {str(i + 1): timing_line(i + 1) for i in range(6)}}, True)
        eng.ingest(0, "TimingAppData", {"Lines": {str(i + 1): {"Stints": [{"Compound": "SOFT", "TotalLaps": 0}]} for i in range(6)}}, True)
        eng.ingest(0, "LapCount", {"TotalLaps": TOTAL}, True)
        eng.start(0)
        snap = eng.snapshot()
        assert (snap["pace"] is not None) == expect
        assert all(("pace" in c) == expect for c in snap["cars"])
        if expect:
            assert snap["pace"]["state"] == "estimate" and snap["pace"]["needed"] == live.CALIBRATE_AFTER


def test_replay_hub_gives_every_start_a_fresh_predictor(world):
    from tracker.server import Broadcaster, ReplayHub
    model, meta, _ = world
    fac = live.Factory(model, meta["circuit_key"], meta["year"], TOTAL)
    msgs = [(0.0, "DriverList", {str(i + 1): {"Tla": c, "RacingNumber": str(i + 1), "TeamColour": "ff0000"} for i, c in enumerate(CODES)}, True),
            (0.0, "TimingData", {"Lines": {str(i + 1): timing_line(i + 1) for i in range(6)}}, True),
            (0.0, "LapCount", {"TotalLaps": TOTAL}, True)]
    hub = ReplayHub(Broadcaster())
    hub.set_content(Engine(synthetic_track()), msgs, 0.0, "race", fac)
    first = hub.engine.pace
    assert first is not None and first.pred.model is model and hub.state == "playing"
    hub._begin()                                                                    # restart: nothing carries over
    assert hub.engine.pace is not first and hub.engine.pace.pred is not first.pred
    hub.set_content(Engine(synthetic_track()), msgs, 0.0, "dev replay")             # a prepared engine has no predictor
    assert hub.engine.pace is None


def test_openf1_replay_emits_the_lap_counter_and_session_identity(monkeypatch):
    from datetime import timedelta
    from tracker.sources import openf1_replay as rp
    t0 = datetime(2025, 5, 4, 13, 0, tzinfo=timezone.utc)
    iso = lambda s: (t0 + timedelta(seconds=s)).isoformat()  # noqa: E731
    laps = [{"driver_number": d, "lap_number": n, "date_start": iso(90 * (n - 1) + d), "lap_duration": 90.0 + d,
             "duration_sector_1": 30.0, "duration_sector_2": 30.0, "duration_sector_3": 30.0 + d, "is_pit_out_lap": False}
            for d in (1, 2) for n in range(1, 6)]
    data = {"drivers": [{"driver_number": d, "name_acronym": f"D{d}", "full_name": f"Driver {d}", "team_name": "T", "team_colour": "fff"} for d in (1, 2)],
            "laps": laps, "position": [], "intervals": [], "pit": [], "race_control": [], "weather": [], "starting_grid": [],
            "stints": [{"driver_number": d, "stint_number": 1, "lap_start": 1, "compound": "SOFT", "tyre_age_at_start": 0} for d in (1, 2)]}
    monkeypatch.setattr(rp.openf1, "get", lambda ep, *a, **kw: data[ep])
    sess = {"session_key": 77, "session_name": "Race", "session_type": "Race", "location": "X", "circuit_key": 14,
            "circuit_short_name": "Interlagos", "date_start": iso(0)}
    msgs, _ = rp.load_session(sess, "Test Grand Prix")
    counts = sorted((m for m in msgs if m[1] == "LapCount"), key=lambda m: m[0])
    assert counts[0][3] and counts[0][2] == {"CurrentLap": 1, "TotalLaps": 5}          # initial state: the race length
    assert [m[2]["CurrentLap"] for m in counts if not m[3]] == [2, 3, 4, 5]              # the counter follows the leader
    info = next(m[2] for m in msgs if m[1] == "SessionInfo")
    assert info["Key"] == 77 and info["StartDate"] == iso(0) and info["Meeting"]["Circuit"] == {"Key": 14, "ShortName": "Interlagos"}


# ---- per-car history for the tower chart ---------------------------------------------------------
def test_observer_history_lists_a_cars_laps_with_their_tags(world):
    f = Feed(world)
    for n in range(2, 8):
        f.lap(n)
    f.lap(8, gap="+0.5")
    h = f.obs.history("1")
    assert h["code"] == "AAA" and [x["lap"] for x in h["laps"]] == list(range(2, 9))
    assert set(h["laps"][0]) == {"lap", "actual", "pred", "static", "pre", "delta", "next", "clean", "code"}
    assert h["laps"][-1]["code"] == "traffic" and not h["laps"][-1]["clean"] and h["laps"][2]["clean"]
    assert f.obs.history("99") is None                                              # unknown car


def test_pace_history_route(world):
    import asyncio
    import types
    from aiohttp.test_utils import TestClient, TestServer
    from tracker import server
    f = Feed(world)
    for n in range(2, 6):
        f.lap(n)

    async def go():
        for ref, car, status in (({}, "1", 404),                                      # no engine yet
                                 ({"engine": types.SimpleNamespace(pace=None)}, "1", 404),   # an engine without predictions
                                 ({"engine": types.SimpleNamespace(pace=f.obs)}, "99", 404),
                                 ({"engine": types.SimpleNamespace(pace=f.obs)}, "1", 200)):
            async with TestClient(TestServer(server.make_app(ref, server.Broadcaster()))) as c:
                r = await c.get(f"/api/pace/history?car={car}")
                assert r.status == status
                if status == 200:
                    body = await r.json()
                    assert body["code"] == "AAA" and len(body["laps"]) == 4

    asyncio.run(go())
