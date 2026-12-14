"""In-race learning: the driver filter, and what it does inside the live predictor."""
import math
import statistics

import pytest

from tests.test_live import Feed, TOTAL, world  # noqa: F401  (fixture + helpers)
from tests.test_model import LOOSE
from tracker.analysis import live, online
from tracker.analysis.online import Adapt, DriverFilter


def test_filter_learns_a_constant_offset_and_stays_near_zero_before_it_has_seen_laps():
    f = DriverFilter(Adapt())
    assert f.predict(5) == 0.0                                   # nothing learned yet: the model alone
    for age in range(1, 16):
        f.update("MEDIUM", age, 0.010)                           # this driver is 1% slower than the model thinks
    assert f.predict(16) == pytest.approx(0.010, abs=0.002)
    assert f.laps_learned == 15 and f.summary()["offset_s"] == pytest.approx(0.9, abs=0.2)


def test_filter_learns_a_faster_tyre_wear():
    f = DriverFilter(Adapt(sd_gamma=0.004))
    for age in range(1, 25):
        f.update("SOFT", age, 0.0005 * age)                      # wear 0.0005 per lap = 0.005 per 10 laps worse than the model
    assert f.m[1] == pytest.approx(0.005, abs=0.0015)
    assert f.predict(30) > f.predict(10) + 0.006                 # and it extrapolates the trend


def test_a_new_set_of_tyres_keeps_the_driver_offset_but_forgets_the_wear():
    f = DriverFilter(Adapt(sd_gamma=0.004))
    for age in range(1, 20):
        f.update("SOFT", age, 0.006 + 0.0006 * age)
    offset, wear = f.m[0], f.m[1]
    assert abs(wear) > 0.0015
    f.update("HARD", 1, 0.006)                                    # age drops and the compound changes: a new stint
    assert f.m[1] == pytest.approx(0.0, abs=0.002) and f.m[0] == pytest.approx(offset, abs=0.003)


def test_an_outlier_lap_does_not_move_the_estimate():
    f = DriverFilter(Adapt())
    for age in range(1, 12):
        f.update("MEDIUM", age, 0.004)
    before = f.m.copy()
    f.update("MEDIUM", 12, 0.25)                                  # a pit lap that slipped through: +20 s
    assert (f.m == before).all()


def test_off_means_the_model_alone():
    f = DriverFilter(Adapt.off())
    for age in range(1, 10):
        f.update("MEDIUM", age, 0.02)
    assert f.predict(10) == 0.0 and f.laps_learned == 0 and not Adapt.off().active


def test_settings_round_trip_and_bad_files_fall_back(tmp_path):
    path = tmp_path / "adapt.json"
    assert online.load_adapt(path) == Adapt()                    # missing file
    online.save_adapt(Adapt(sd_delta=0.007, sd_noise=0.004), {"races": 9}, path)
    got = online.load_adapt(path)
    assert got.sd_delta == 0.007 and got.sd_noise == 0.004 and got.sd_gamma == Adapt().sd_gamma
    path.write_text("not json")
    assert online.load_adapt(path) == Adapt()
    path.write_text('{"adapt": {"sd_delta": "x"}}')
    assert online.load_adapt(path) == Adapt()


def test_learning_cuts_the_error_for_a_driver_who_differs_from_the_model(world):  # noqa: F811
    """AAA is really 1.2% slower than the model thinks; with learning the predictions close that gap."""
    def run(adapt):
        f = Feed(world)
        f.pred = live.LivePredictor(f.model, f.meta["circuit_key"], f.meta["year"], TOTAL, adapt)
        f.obs = live.LiveObserver(f.pred, f.state)
        for n in range(2, 12):
            f.race["AAA" + str(n)] = dict(f.race["AAA" + str(n)], lap_time=f.race["AAA" + str(n)]["lap_time"] * 1.012)
        for n in range(2, 13):
            f.lap(n)
        return [abs(r["actual"] - r["pred"]) for r in f.pred.history["AAA"] if r["clean"] and r["lap"] >= 7 and r["pred"] is not None]
    with_learning, without = run(Adapt()), run(Adapt.off())
    assert statistics.mean(with_learning) < 0.6 * statistics.mean(without)


def test_the_prediction_for_a_lap_is_made_before_the_lap_and_matches_the_next_lap_forecast(world):  # noqa: F811
    f = Feed(world)
    for n in range(2, 11):
        f.lap(n)
    h = f.pred.history["AAA"]
    assert all(r["pred"] is None or r["pred"] != r["actual"] for r in h)               # never the answer itself
    for a, b in zip(h, h[1:]):
        if a["next"] is not None and b["pred"] is not None and b["lap"] == a["lap"] + 1:
            # "next" is the forecast for that lap made right after the previous one; by the time the lap is predicted the other
            # cars' laps in between have nudged the race level a little, so it is close, not identical
            assert a["next"] == pytest.approx(b["pred"], rel=3e-3)
    early = [r for r in h if r["state"] == "estimate"]
    assert all(r["pred"] == r["static"] for r in early)                               # no learning before the race level is calibrated
    last = f.obs.snapshot()["cars"]["1"]
    assert last["next"] > 60 and last["learned"]["laps"] > 0 and "offset_s" in last["learned"]


def test_a_wet_phase_forgets_what_was_learned(world):  # noqa: F811
    f = Feed(world)
    for n in range(2, 9):
        f.lap(n)
    assert f.pred.filters["AAA"].laps_learned > 0
    f.state.topics["WeatherData"]["Rainfall"] = "1"
    for n in range(9, 14):
        f.lap(n)
    assert f.pred.wet_seen and not f.pred.filters                                     # cleared along with the calibration
