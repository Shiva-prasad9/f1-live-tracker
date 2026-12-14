"""Live predicted-vs-actual lap times.

``LivePredictor`` is the model side: it predicts each completed lap from the car's tyre, tyre age, fuel
fraction and track temperature, tags the lap representative or not with the same rules as the lap table,
and sets the race's pace level from the representative laps driven so far (history until there are enough).

``LiveObserver`` is the feed side: it watches the timing messages of a ``SessionState`` and turns them into
completed laps (lap time, tyre, tyre age, pit / safety-car / traffic flags) for the predictor. It only needs
what the free live feed carries (lap times, intervals, stints, weather, track status), never car data.
"""
from __future__ import annotations

import logging
import math
import statistics
from collections import defaultdict, deque
from datetime import datetime, timezone

from ..state import SessionState, parse_gap, parse_laptime
from .features import COMPOUNDS, TEMP_REF
from .laptable import NEUTRAL_TAIL, SLOW_FACTOR, TRAFFIC_GAP, parse_date
from .model import PaceModel, Params
from .online import Adapt, DriverFilter, load_adapt

log = logging.getLogger(__name__)

CALIBRATE_AFTER = 10      # representative laps needed before the level is taken from the race itself
CALIB_WINDOW = 100        # the level follows the most recent representative laps (track evolution, conditions)
WET_RECENT = 120          # laps looked at to decide whether conditions are wet (about 6 laps of the whole field) ...
WET_SHARE = 0.1           # ... and the share of them on rain tyres / in rain that pauses predictions
DRIFT_SECONDS = 0.8       # a car whose last 3 representative laps average this far off its prediction is flagged
NEUTRAL_CODES = {"4", "5", "6", "7"}   # safety car, red flag, VSC deployed, VSC ending
STALE_LAPTIME_S = 8.0     # LastLapTime normally lands with the lap count; give up waiting after this long
RETRO_PIT_S = 20.0        # pit entry reported this soon after a lap ended means that lap was the in-lap

REASONS = {"lap1": "Lap 1", "pit": "Pit lap", "neutralised": "Safety car / flag", "traffic": "Traffic",
           "slow": "Slow lap", "wet": "Wet running", "tyre": "Tyre unknown", "laps": "Race length unknown"}


class LivePredictor:
    def __init__(self, model: PaceModel, circuit_key: int | None, year: int, default_total: int | None = None,
                 adapt: Adapt | None = None):
        self.model, self.circuit_key, self.default_total = model, circuit_key, default_total
        self.adapt = adapt if adapt is not None else Adapt()
        self.filters: dict[str, DriverFilter] = {}             # what has been learned about each driver this race
        self.base = model.base_log(circuit_key, year) if circuit_key is not None else None
        self.obs: deque[dict] = deque(maxlen=CALIB_WINDOW)     # representative laps (rec["obs"] = log time - effect)
        self.times: list[float] = []                           # their lap times (for the slow-lap rule)
        self.recent_wet: deque[bool] = deque(maxlen=WET_RECENT)
        self.wet_seen = False          # once it has rained the history says nothing about this track any more
        self.history: dict[str, list[dict]] = defaultdict(list)

    # ---- level ---------------------------------------------------------------------------
    def level(self) -> tuple[float | None, str]:
        """(log race level, state). state: 'ready' once calibrated, 'estimate' from history, 'calibrating' if neither."""
        if len(self.obs) >= CALIBRATE_AFTER:
            return statistics.median(r["obs"] for r in self.obs), "ready"
        if self.base is not None:
            return self.base, "estimate"
        return None, "calibrating"

    # ---- one lap -------------------------------------------------------------------------
    def lap(self, car: str, lap: int, lap_time: float, compound: str | None, tyre_age: float | None,
            total_laps: int | None, track_temp: float | None, rain: bool, reason: str | None,
            eff: float | None = None, with_next: bool = True) -> dict:
        """Record a completed lap. ``reason`` is the caller's exclusion (lap1, pit, neutralised, traffic) or None.

        ``pred`` is the prediction that was available *before* the lap: the model's, plus what has been learned about
        this driver so far. ``static`` is the model alone and ``pre`` the history-only forecast (no calibration).
        ``eff`` lets a caller that already computed the model's effect for the lap pass it in."""
        rec = {"car": car, "lap": lap, "actual": lap_time, "pred": None, "static": None, "pre": None, "delta": None,
               "next": None, "clean": False, "reason": reason, "state": None}
        comp = (compound or "").upper()
        if rain or comp in ("INTERMEDIATE", "WET"):
            rec["reason"] = reason or "wet"
        elif comp not in COMPOUNDS or tyre_age is None:
            rec["reason"] = reason or "tyre"
        elif not (total_laps or self.default_total):
            rec["reason"] = reason or "laps"
        else:
            total_laps = total_laps or self.default_total   # the feed's lap count when it has one
            temp = track_temp or TEMP_REF
            if eff is None:
                eff = self.model.effect(car, self.circuit_key, comp, tyre_age, lap / total_laps, temp)
            level, state = self.level()
            rec["state"] = state
            flt = self.filters.get(car)
            if flt is None:
                flt = self.filters[car] = DriverFilter(self.adapt)
            if level is not None:
                rec["static"] = math.exp(level + eff)
                learned = flt.predict(tyre_age) if state == "ready" else 0.0   # learn only once the field level is calibrated
                rec["pred"] = math.exp(level + eff + learned)
                rec["delta"] = lap_time - rec["pred"]
            if self.base is not None:
                rec["pre"] = math.exp(self.base + eff)
            if reason is None and self.times and lap_time > SLOW_FACTOR * statistics.median(self.times):
                rec["reason"] = "slow"
            if rec["reason"] is None:
                rec["clean"], rec["obs"] = True, math.log(lap_time) - eff
                if state == "ready":
                    flt.update(comp, tyre_age, math.log(lap_time) - (level + eff))
                self.obs.append(rec)
                self.times.append(lap_time)
            if with_next:
                rec["next"] = self.predict_next(car, comp, tyre_age + 1, lap + 1, total_laps, temp)
        self.recent_wet.append(rec["reason"] == "wet" or (rain and reason != "lap1"))
        if self.is_wet() and not self.wet_seen:
            # a wet (or drying) track invalidates both the historical level and the dry laps calibrated so far:
            # start again from the laps driven once it is dry
            self.wet_seen, self.base = True, None
            self.obs.clear()
            self.times.clear()
            self.filters.clear()
        if self.paused():                      # wet, or still drying out: no prediction rather than a wrong one
            rec["pred"] = rec["static"] = rec["pre"] = rec["delta"] = rec["next"] = None
            rec["state"] = "wet"
        self.history[car].append(rec)
        return rec

    def predict_next(self, car: str, comp: str, tyre_age: float, lap: int, total_laps: int, temp: float) -> float | None:
        """The prediction for this driver's next lap on the same tyres, with everything learned so far."""
        level, state = self.level()
        if level is None or lap > total_laps:
            return None
        flt = self.filters.get(car)
        learned = flt.predict(tyre_age) if (flt is not None and state == "ready") else 0.0
        return math.exp(level + self.model.effect(car, self.circuit_key, comp, tyre_age, lap / total_laps, temp) + learned)

    def retag(self, car: str, lap: int, reason: str) -> None:
        """A lap turned out not to be representative after all (e.g. pit entry reported just after it ended)."""
        for rec in self.history.get(car, []):
            if rec["lap"] == lap and rec["clean"]:
                rec["clean"], rec["reason"] = False, reason
                if rec in self.obs:
                    self.obs.remove(rec)
                if rec["actual"] in self.times:
                    self.times.remove(rec["actual"])

    # ---- what the page shows -------------------------------------------------------------
    def car_summary(self, car: str) -> dict | None:
        h = self.history.get(car)
        if not h:
            return None
        last = h[-1]
        recent = [r["delta"] for r in h if r["clean"] and r["delta"] is not None][-3:]
        avg = sum(recent) / len(recent) if recent else None
        flag = None
        if avg is not None and len(recent) >= 3:
            flag = "slow" if avg >= DRIFT_SECONDS else "fast" if avg <= -DRIFT_SECONDS else None
        flt = self.filters.get(car)
        return {"lap": last["lap"], "actual": last["actual"], "pred": last["pred"], "delta": last["delta"],
                "next": last["next"], "clean": last["clean"], "code": last["reason"],
                "reason": REASONS.get(last["reason"] or "", ""), "avg3": avg, "flag": flag,
                "learned": flt.summary() if flt is not None and flt.laps_learned else None}

    def is_wet(self) -> bool:
        return len(self.recent_wet) >= 10 and sum(self.recent_wet) / len(self.recent_wet) >= WET_SHARE

    def paused(self) -> bool:
        """Wet now, or it has been wet and a full window of dry laps has not been driven since (the track is
        still drying, so a calibration made now would lag behind the improving lap times)."""
        return self.is_wet() or (self.wet_seen and len(self.obs) < CALIB_WINDOW)

    def status(self) -> dict:
        _, state = self.level()
        if self.paused():
            state = "wet"      # the model only knows dry running: say so instead of showing nonsense deltas
        return {"state": state, "clean": len(self.obs), "needed": CALIBRATE_AFTER,
                "drift": DRIFT_SECONDS, "has_history": self.base is not None, "wet_seen": self.wet_seen}


class LiveObserver:
    """Feeds a ``LivePredictor`` from the messages applied to a ``SessionState``."""

    def __init__(self, predictor: LivePredictor, state: SessionState):
        self.pred, self.state = predictor, state
        self.last_laps: dict[str, int] = {}
        self.start_t: dict[str, float | None] = {}
        self.pit_seen: dict[str, bool] = defaultdict(bool)
        self.gaps: dict[str, list[tuple[float, float | None]]] = defaultdict(list)
        self.carry_gap: dict[str, float | None] = {}
        self.lt_val: dict[str, str] = {}
        self.lt_seq: dict[str, int] = defaultdict(int)
        self.seq_used: dict[str, int] = defaultdict(int)
        self.pending: dict[str, tuple[int, float]] = {}
        self.resolved: dict[str, tuple[int, float]] = {}       # car -> (lap, when) of the last lap handed to the predictor
        self.stints: dict[str, tuple[int, int, int]] = {}      # car -> (stint count, tyre age at first sight, laps done then)
        self.neutral: list[list] = []                           # [start, end or None]
        self.sync()

    # ---- state -> bookkeeping ------------------------------------------------------------
    def sync(self) -> None:
        """Pick up whatever the state already holds (mid-session start, or after an initial load)."""
        for car in self.state.drivers:
            self.last_laps.setdefault(car, self.state.laps_done(car))
        self._stints(set(self.state.drivers), initial=True)
        code = self.state.track_status
        if code in NEUTRAL_CODES and not self.neutral:
            self.neutral.append([self.state.clock, None])

    def _stint_list(self, car: str) -> list:
        stints = ((self.state.topics.get("TimingAppData") or {}).get("Lines", {}).get(car) or {}).get("Stints")
        if isinstance(stints, dict):
            stints = [stints[k] for k in sorted(stints, key=lambda k: int(k))]
        return [s for s in (stints or []) if isinstance(s, dict)]

    def _stints(self, cars, initial: bool = False) -> None:
        for car in cars:
            lst = self._stint_list(car)
            if not lst:
                continue
            seen = self.stints.get(car)
            if seen is None or len(lst) > seen[0]:
                cur = lst[-1]
                key = "TotalLaps" if (initial or seen is None) else "StartLaps"
                age = cur.get(key, cur.get("TotalLaps", 0))
                try:
                    age = int(age or 0)
                except (TypeError, ValueError):
                    age = 0
                self.stints[car] = (len(lst), age, self.state.laps_done(car))

    def observe_initial(self, topic: str) -> None:
        self.sync()

    def observe(self, t: float, topic: str, data, events: list[tuple]) -> None:
        for ev in events:
            if ev[0] == "track_status":
                self._track_status(ev[1], str(ev[2]))
            elif ev[0] in ("pit_in", "pit_out"):
                self.pit_seen[ev[1]] = True
                last = self.resolved.get(ev[1])
                if ev[0] == "pit_in" and last and 0 <= t - last[1] <= RETRO_PIT_S:
                    self.pred.retag(self._code(ev[1]), last[0], "pit")
        if topic == "TimingAppData" and isinstance(data, dict) and isinstance(data.get("Lines"), dict):
            self._stints(set(data["Lines"]))
        if topic == "TimingData" and isinstance(data, dict) and isinstance(data.get("Lines"), dict):
            for car, d in data["Lines"].items():
                if isinstance(d, dict):
                    self._line(car, d, t)
        for car in list(self.pending):
            self._try_resolve(car, t)

    def _track_status(self, t: float, code: str) -> None:
        if code in NEUTRAL_CODES:
            if not self.neutral or self.neutral[-1][1] is not None:
                self.neutral.append([t, None])
        elif self.neutral and self.neutral[-1][1] is None:
            self.neutral[-1][1] = t + NEUTRAL_TAIL

    def _line(self, car: str, d: dict, t: float) -> None:
        iv = d.get("IntervalToPositionAhead")
        if isinstance(iv, dict) and "Value" in iv:
            g = parse_gap(iv["Value"])
            self.gaps[car].append((t, g))
            self.carry_gap[car] = g
        if "NumberOfLaps" in d:
            try:
                n = int(d["NumberOfLaps"])
            except (TypeError, ValueError):
                n = None
            if n is not None:
                if n > self.last_laps.get(car, 0):
                    self.pending[car] = (n, t)
                self.last_laps[car] = max(n, self.last_laps.get(car, 0))
        lt = d.get("LastLapTime")
        if isinstance(lt, dict) and isinstance(lt.get("Value"), str) and lt["Value"].strip():
            # a re-sent identical value is not a new lap time, unless a lap is waiting for one
            if lt["Value"] != self.lt_val.get(car) or car in self.pending:
                self.lt_seq[car] += 1
            self.lt_val[car] = lt["Value"]

    # ---- a lap is complete -----------------------------------------------------------------
    def _try_resolve(self, car: str, t: float) -> None:
        lap, t_cross = self.pending[car]
        if self.lt_seq[car] <= self.seq_used[car] and t - t_cross < STALE_LAPTIME_S:
            return                                                # still waiting for this lap's LastLapTime
        del self.pending[car]
        fresh = self.lt_seq[car] > self.seq_used[car]
        self.seq_used[car] = self.lt_seq[car]
        # without a new LastLapTime the stored one belongs to the previous lap: drop this lap rather than reuse it
        lap_time = parse_laptime(self.lt_val.get(car)) if fresh else None
        start = self.start_t.get(car)
        in_pit = bool((self.state.lines.get(car) or {}).get("InPit"))
        reason = None
        if lap <= 1:
            reason = "lap1"
        elif self.pit_seen[car] or in_pit:
            reason = "pit"
        elif start is not None and any(a < t_cross and start < (b if b is not None else float("inf"))
                                       for a, b in self.neutral):
            reason = "neutralised"
        else:
            gap = self._median_gap(car, start, t_cross)
            if gap is not None and gap < TRAFFIC_GAP:
                reason = "traffic"
        self.start_t[car] = t_cross
        self.pit_seen[car] = in_pit
        self.gaps[car] = []
        if lap_time is None:
            return
        stint = self._stint_list(car)
        base = self.stints.get(car)
        compound = stint[-1].get("Compound") if stint else None
        age = (base[1] + lap - base[2] - 1) if base else None
        w = self.state.topics.get("WeatherData") or {}
        temp = _float(w.get("TrackTemp"))
        rain = bool(_float(w.get("Rainfall")))
        total = _int((self.state.topics.get("LapCount") or {}).get("TotalLaps"))
        self.pred.lap(self._code(car), lap, lap_time, compound, age, total, temp, rain, reason)
        self.resolved[car] = (lap, t_cross)

    def _code(self, car: str) -> str:
        return (self.state.drivers.get(car) or {}).get("Tla") or car

    def _median_gap(self, car: str, start: float | None, end: float) -> float | None:
        vals = [g for ts, g in self.gaps[car] if g is not None and (start is None or ts >= start)]
        return statistics.median(vals) if vals else self.carry_gap.get(car)

    # ---- output --------------------------------------------------------------------------
    def history(self, car: str) -> dict | None:
        """Every lap handed to the predictor for one car (by car number), for the lap-time chart."""
        d = self.state.drivers.get(car)
        if d is None:
            return None
        code = d.get("Tla") or car
        laps = [{"lap": r["lap"], "actual": r["actual"], "pred": r["pred"], "static": r["static"], "pre": r["pre"], "delta": r["delta"],
                 "next": r["next"], "clean": r["clean"], "code": r["reason"]} for r in self.pred.history.get(code, [])]
        return {"car": car, "code": code, "laps": laps}

    def duel(self, a_car: str, b_car: str) -> dict | None:
        """The predicted and actual gap between two cars so far, and the predicted gap on their next lap."""
        from . import duel
        ha, hb = self.history(a_car), self.history(b_car)
        if ha is None or hb is None or a_car == b_car:
            return None
        rows = lambda h: [{"lap": l["lap"], "actual": l["actual"], "pred": l["pred"], "pre": l["pre"], "clean": l["clean"], "reason": l["code"]}  # noqa: E731
                          for l in h["laps"]]
        laps = duel.align(rows(ha), rows(hb))
        na = ha["laps"][-1]["next"] if ha["laps"] else None
        nb = hb["laps"][-1]["next"] if hb["laps"] else None
        info = lambda car, h: {"car": car, "driver": h["code"], **{k: (self.state.drivers.get(car) or {}).get(src) for k, src in  # noqa: E731
                                                                    (("name", "FullName"), ("team", "TeamName"), ("colour", "TeamColour"))}}
        return {"a": info(a_car, ha), "b": info(b_car, hb), "laps": laps, "summary": duel.summarize(laps),
                "next_gap": None if na is None or nb is None else nb - na, "state": self.pred.status()["state"]}

    def snapshot(self) -> dict:
        cars = {}
        for car, d in self.state.drivers.items():
            s = self.pred.car_summary(d.get("Tla") or car)
            if s:
                cars[car] = s
        return {**self.pred.status(), "cars": cars}


def _float(v) -> float | None:
    try:
        return float(v)
    except (TypeError, ValueError):
        return None


def _int(v) -> int | None:
    try:
        return int(v) if v not in (None, "") else None
    except (TypeError, ValueError):
        return None


# ---- building a predictor for a session -----------------------------------------------------
_MODEL_CACHE: dict = {"fp": None, "frame": None}


def _frame(store):
    from . import service
    from .features import load_frame
    fp = (str(store.path), service.fingerprint(store))
    if _MODEL_CACHE["fp"] != fp:
        _MODEL_CACHE.update(fp=fp, frame=load_frame(store))
    return _MODEL_CACHE["frame"]


def _params() -> Params:
    """The tuned settings from the last model report, else the defaults."""
    import json
    from . import service
    try:
        return Params(**json.loads(service.MODEL_CACHE.read_text())["params"])
    except (OSError, ValueError, KeyError, TypeError):
        return Params()


def resolve_circuit(circuit_key: int | None, short_name: str | None, store) -> int | None:
    """The OpenF1 circuit key: given directly, or found from the circuit name in the dataset."""
    if circuit_key is not None:
        return int(circuit_key)
    want = (short_name or "").strip().lower()
    for s in store.sessions():
        if want and (s.get("circuit") or "").strip().lower() == want:
            return s["circuit_key"]
    return None


class Factory:
    """Makes a fresh observer per engine (each replay restart starts clean) around one fitted model."""

    def __init__(self, model: PaceModel, circuit_key: int | None, year: int, default_total: int | None = None,
                 adapt: Adapt | None = None):
        self.model, self.circuit_key, self.year, self.default_total = model, circuit_key, year, default_total
        self.adapt = adapt if adapt is not None else load_adapt()

    def __call__(self, state: SessionState) -> LiveObserver:
        return LiveObserver(LivePredictor(self.model, self.circuit_key, self.year, self.default_total, self.adapt), state)


def factory_for(circuit_key: int | None, short_name: str | None, start: str | None, session_type: str | None = "Race",
                store=None) -> Factory | None:
    """A factory for the race at this circuit, fitted only on races before ``start``. None when there is nothing
    to predict with (not a race, no dataset yet)."""
    from .store import Store
    if (session_type or "Race") != "Race":
        return None
    store = store or Store()
    try:
        frame = _frame(store)
    except ValueError:
        return None                                              # dataset empty
    when = parse_date(start) if start else datetime.now(timezone.utc)
    try:
        model = PaceModel(frame, _params()).fit(as_of=when.timestamp() / 86400.0)
    except ValueError:
        return None                                              # no earlier races
    ck = resolve_circuit(circuit_key, short_name, store)
    # race length to fall back on until the feed's lap count arrives: the circuit's latest stored race
    done = [x for x in store.sessions() if x["circuit_key"] == ck and x["status"] == "ok" and x["race_laps"]
            and parse_date(x["date_start"]) < when]
    default_total = max(done, key=lambda x: x["date_start"])["race_laps"] if done else None
    return Factory(model, ck, when.year, default_total)


def factory_for_info(info: dict | None, store=None) -> Factory | None:
    """From a live ``SessionInfo`` topic."""
    info = info or {}
    circ = (info.get("Meeting") or {}).get("Circuit") or {}
    start = info.get("StartDate")
    return factory_for(circ.get("Key"), circ.get("ShortName"), (start + "+00:00") if start and "+" not in start else start,
                       info.get("Type"), store)
