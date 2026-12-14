import pytest

from tracker.analysis.weekend import (CAP, WeekendData, WeekendParams, blended_level, driver_nudges,
                                      long_runs, weekend_sessions)


def _lap(d, n, t, stint=1):
    return {"driver": d, "lap": n, "t": t, "compound": "MEDIUM", "stint": stint, "age": n}


def test_long_runs_keeps_only_consecutive_steady_laps():
    laps = [_lap("VER", n, 90.0 + 0.05 * n) for n in range(1, 8)]        # 7 steady laps -> long run
    laps += [_lap("VER", 9, 120.0)]                                      # cool-down lap, dropped
    laps += [_lap("HAM", n, 80.0, stint=2) for n in (1, 2, 3)]          # quali-style short run
    out = long_runs(laps)
    assert {x["driver"] for x in out} == {"VER"} and len(out) == 7


def test_long_run_broken_by_slow_lap_needs_five_on_each_side():
    laps = [_lap("NOR", n, 90.0) for n in (1, 2, 3)] + [_lap("NOR", 4, 99.0)] + \
           [_lap("NOR", n, 90.0) for n in range(5, 11)]
    out = long_runs(laps)
    assert [x["lap"] for x in out] == list(range(5, 11))


def test_driver_nudges_pull_toward_weekend_and_are_capped():
    wd = WeekendData(fp_form={"A": -0.01, "B": 0.01, "C": 0.0}, q_gap={"A": -0.1})
    effects = {"A": 0.0, "B": 0.0, "C": 0.0}
    n = driver_nudges(wd, effects, WeekendParams(a_fp=0.5))
    assert n["A"] == pytest.approx(-0.005) and n["B"] == pytest.approx(0.005) and n["C"] == 0
    n = driver_nudges(wd, effects, WeekendParams(a_q=1.0))
    assert n["A"] == -CAP
    assert driver_nudges(wd, effects, WeekendParams()) == {}


def test_blended_level():
    wd = WeekendData(fp_level=4.40)
    assert blended_level(4.50, wd, 0.02, WeekendParams()) == 4.50                  # off -> history
    assert blended_level(4.50, wd, 0.02, WeekendParams(w_level=1.0)) == pytest.approx(4.42)
    assert blended_level(4.50, wd, 0.02, WeekendParams(w_level=0.5)) == pytest.approx(4.46)
    assert blended_level(4.50, wd, None, WeekendParams(w_level=1.0)) == 4.50      # no learnt offset yet
    assert blended_level(None, wd, 0.02, WeekendParams(w_level=0.5)) == pytest.approx(4.42)


def test_weekend_sessions_only_before_the_race():
    race = {"year": 2025, "circuit_key": 14, "date_start": "2025-11-09T17:00:00+00:00"}
    sessions = [
        {"session_key": 1, "circuit_key": 14, "session_name": "Practice 1",
         "date_start": "2025-11-07T14:30:00+00:00", "date_end": "2025-11-07T15:30:00+00:00"},
        {"session_key": 2, "circuit_key": 14, "session_name": "Qualifying",
         "date_start": "2025-11-08T18:00:00+00:00", "date_end": "2025-11-08T19:00:00+00:00"},
        {"session_key": 3, "circuit_key": 14, "session_name": "Race",
         "date_start": "2025-11-09T17:00:00+00:00", "date_end": "2025-11-09T19:00:00+00:00"},
        {"session_key": 4, "circuit_key": 99, "session_name": "Practice 1",
         "date_start": "2025-11-07T14:30:00+00:00", "date_end": "2025-11-07T15:30:00+00:00"},
    ]
    got = weekend_sessions(race, get=lambda *a, **k: sessions)
    assert [s["session_key"] for s in got] == [1, 2]
