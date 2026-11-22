"""What the web layer needs: dataset coverage, one race's lap table, and a background ingest job."""
from __future__ import annotations

import json
import logging
import threading
import time

from . import backtest, ingest
from .store import ROOT, Store


log = logging.getLogger(__name__)


def issues(s: dict) -> list[str]:
    """Why a stored race should be treated with care (shown as a warning on the page)."""
    if s["status"] != "ok":
        return []
    out = []
    for key, what in (("pct_gap", "Gap data incomplete, so the traffic filter is unreliable"),
                      ("pct_tyre", "Tyre data incomplete"), ("pct_weather", "Weather data incomplete")):
        if s.get(key) is not None and s[key] < 0.9:
            out.append(what)
    if s["n_laps"] and s["n_clean"] / s["n_laps"] < 0.25:
        out.append("Few representative laps")
    return out


def coverage(store: Store | None = None) -> dict:
    store = store or Store()
    sessions = store.sessions()
    for s in sessions:
        s["issues"] = issues(s)
    ok = [s for s in sessions if s["status"] == "ok"]
    laps = sum(s["n_laps"] or 0 for s in ok)
    clean = sum(s["n_clean"] or 0 for s in ok)
    with_tyre = sum((s["pct_tyre"] or 0) * (s["n_laps"] or 0) for s in ok)
    return {
        "years": ingest.available_years(),
        "totals": {"races": len(ok), "laps": laps, "clean": clean, "tyre": round(with_tyre),
                   "wet_races": sum(1 for s in ok if s["wet"]),
                   "problems": sum(1 for s in sessions if s["status"] in ("empty", "error")),
                   "warnings": sum(1 for s in sessions if s["issues"])},
        "sessions": sessions,
    }


def race(key: int, store: Store | None = None) -> dict | None:
    store = store or Store()
    session = store.session(key)
    if session is None:
        return None
    return {"session": session, "drivers": store.drivers(key), "laps": store.laps(key)}


class IngestJob:
    """One ingest at a time, in a background thread; the page polls ``snapshot``."""

    def __init__(self, store: Store | None = None):
        self._store = store
        self._lock = threading.Lock()
        self._s = {"state": "idle", "done": 0, "total": 0, "current": "", "message": "",
                   "ok": 0, "empty": 0, "error": 0, "skipped": 0}

    def snapshot(self) -> dict:
        with self._lock:
            return dict(self._s)

    def start(self, years: list[int], force: bool = False) -> bool:
        with self._lock:
            if self._s["state"] == "running":
                return False
            self._s.update(state="running", done=0, total=0, current="Listing races…", message="",
                           ok=0, empty=0, error=0, skipped=0)
        threading.Thread(target=self._run, args=(years, force), daemon=True).start()
        return True

    def _update(self, **kw) -> None:
        with self._lock:
            self._s.update(kw)

    def _run(self, years: list[int], force: bool) -> None:
        try:
            r = ingest.run(years, self._store, force=force,
                           progress=lambda p: self._update(done=p["done"], total=p["total"], current=p["current"]))
        except Exception as e:  # noqa: BLE001  (shown on the page)
            self._update(state="error", message=str(e), current="")
            return
        state = "locked" if r["locked"] else ("error" if r["error"] and not r["ok"] else "done")
        message = r["message"]
        if r["ok"] or force:                                   # new races: add them to the accuracy log
            self._update(current="Updating the accuracy log…")
            try:
                from . import review
                n = review.refresh_log(self._store or Store(), r.get("stored_keys"))
                if n:
                    message = (message + " " if message else "") + f"{n} race{'s' if n != 1 else ''} added to the accuracy log."
            except Exception as e:  # noqa: BLE001  (the dataset itself is fine)
                log.warning("accuracy log not updated: %s", e)
        self._update(state=state, message=message, current="", ok=r["ok"], empty=r["empty"], error=r["error"], skipped=r["skipped"])


JOB = IngestJob()


# ---- pace model report: computed in the background, cached on disk, rebuilt when the dataset changes ----
MODEL_CACHE = ROOT / "data" / "analysis" / "model_report.json"


def fingerprint(store: Store) -> str:
    ok = [s for s in store.sessions() if s["status"] == "ok"]
    from .model import MODEL_VERSION
    return f"v{MODEL_VERSION}|{len(ok)}|{max((s['ingested_at'] or '' for s in ok), default='')}|{sum(s['n_clean'] or 0 for s in ok)}"


class ModelJob:
    def __init__(self, store: Store | None = None, cache=MODEL_CACHE):
        self._store, self._cache = store, cache
        self._lock = threading.Lock()
        self._running, self._error = False, ""

    def _fresh(self, store: Store) -> dict | None:
        try:
            rep = json.loads(self._cache.read_text())
        except (OSError, ValueError):
            return None
        return rep if rep.get("fingerprint") == fingerprint(store) else None

    def compute(self, store: Store | None = None, force: bool = False) -> dict:
        """Build (or load) the report synchronously."""
        store = store or self._store or Store()
        rep = None if force else self._fresh(store)
        if rep is None:
            rep = backtest.build_report(store)
            rep["fingerprint"] = fingerprint(store)
            self._cache.parent.mkdir(parents=True, exist_ok=True)
            self._cache.write_text(json.dumps(rep))
        return rep

    def get(self) -> dict:
        """What the page polls: the report when ready, else starts the computation."""
        store = self._store or Store()
        rep = self._fresh(store)
        if rep is not None:
            return {"state": "ready", "report": rep}
        with self._lock:
            if self._running:
                return {"state": "computing"}
            if self._error:
                err, self._error = self._error, ""
                return {"state": "error", "message": err}
            self._running = True
        threading.Thread(target=self._run, args=(store,), daemon=True).start()
        return {"state": "computing"}

    def _run(self, store: Store) -> None:
        try:
            self.compute(store, force=True)
        except Exception as e:  # noqa: BLE001  (shown on the page)
            self._error = ("Not enough data to fit the model yet. Press “Update dataset” on the Dataset tab to download the races first."
                           if isinstance(e, ValueError) else str(e))
        finally:
            with self._lock:
                self._running = False


MODEL = ModelJob()


def model_race(session_key: int, store: Store | None = None) -> dict | None:
    """Predicted vs actual for one backtested race (None if that race is not in the model's dry-race data)."""
    from . import live
    store = store or Store()
    try:
        frame = live._frame(store)
    except ValueError:
        return None
    idx = next((i for i, r in enumerate(frame.races) if r["session_key"] == session_key), None)
    return None if idx is None else backtest.race_detail(frame, live._params(), idx)


def race_predictions(session_key: int, store: Store | None = None) -> dict | None:
    """What the model expects of every lap that has a known tyre, as if driven in clear air: for the dataset page's
    chart. The model sees only earlier races and is calibrated on this race's first laps. None = unknown race;
    ``available: False`` with a reason when the model cannot speak about it (wet race, no data...)."""
    import math

    from . import live
    from .features import COMPOUNDS, TEMP_REF
    from .model import PaceModel
    store = store or Store()
    s = store.session(session_key)
    if s is None:
        return None
    if s["status"] != "ok":
        return {"available": False, "reason": "OpenF1 has no lap data for this race."}
    if s["wet"]:
        return {"available": False, "reason": "it was a wet race and the model only predicts dry running."}
    try:
        frame = live._frame(store)
    except ValueError:
        return {"available": False, "reason": "the model has no data to learn from yet."}
    idx = next((i for i, r in enumerate(frame.races) if r["session_key"] == session_key), None)
    if idx is None:
        return {"available": False, "reason": "too few representative dry laps in this race to model it."}
    race = frame.races[idx]
    try:
        m = PaceModel(frame, live._params()).fit(as_of=race["date"])
    except ValueError:
        return {"available": False, "reason": "there are no earlier races to learn from."}
    level, cutoff = backtest.race_level(m, frame, idx, m.base_log(race["circuit_key"], race["year"]))
    names = {d["driver"]: d["acronym"] or f"#{d['driver']}" for d in store.drivers(session_key)}
    preds = []
    for l in store.laps(session_key):
        if (l["compound"] not in COMPOUNDS or l["tyre_age"] is None or l["lap_frac"] is None or l["rain"]
                or l["reason"] in ("pit_in", "pit_out")):
            continue                                  # a pit lap includes the stop; without a tyre there is nothing to predict
        eff = m.effect(names.get(l["driver"], ""), race["circuit_key"], l["compound"], l["tyre_age"], l["lap_frac"],
                       l["track_temp"] if l["track_temp"] is not None else TEMP_REF)
        preds.append([l["driver"], l["lap"], round(math.exp(level + eff), 3)])
    return {"available": True, "calib_laps": cutoff, "preds": preds}


class TuneJob:
    """Re-tune the in-race learning on the accuracy history (about two minutes), then rebuild the log with it."""

    def __init__(self, store: Store | None = None):
        self._store = store
        self._lock = threading.Lock()
        self._s = {"state": "idle", "message": "", "result": None}

    def snapshot(self) -> dict:
        with self._lock:
            return dict(self._s)

    def start(self) -> bool:
        with self._lock:
            if self._s["state"] == "running":
                return False
            self._s.update(state="running", message="Trying settings on past races…", result=None)
        threading.Thread(target=self._run, daemon=True).start()
        return True

    def _set(self, **kw) -> None:
        with self._lock:
            self._s.update(kw)

    def _run(self) -> None:
        from . import review
        from .online import save_adapt
        store = self._store or Store()
        try:
            best, info = review.tune(store, progress=lambda m: self._set(message=m))
            save_adapt(best, info)
            self._set(message="Rebuilding the accuracy log with the new settings…")
            review.build_log(store, best)
            self._set(state="done", message="Done.", result={"adapt": best.as_dict(), **info})
        except Exception as e:  # noqa: BLE001  (shown on the page)
            self._set(state="error", message=str(e))


class AutoUpdater:
    """Checks for newly finished races every few hours while the server runs, and brings the dataset and the accuracy
    log up to date. Can be switched off from the page. OpenF1 refuses requests during a real session; the update then
    simply stops and tries again at the next check."""

    def __init__(self, job: "IngestJob", store: Store | None = None, interval: float = 6 * 3600.0, first_delay: float = 30.0):
        self.job, self._store, self.interval, self.first_delay = job, store, interval, first_delay
        self.last_run: float | None = None
        self._thread: threading.Thread | None = None

    def _meta(self) -> Store:
        return self._store or Store()

    def enabled(self) -> bool:
        return (self._meta().get_meta("auto_update") or "1") == "1"

    def set_enabled(self, on: bool) -> None:
        self._meta().set_meta("auto_update", "1" if on else "0")

    def due(self, now: float | None = None) -> bool:
        now = now or time.time()
        return self.enabled() and (self.last_run is None or now - self.last_run >= self.interval)

    def run_once(self, now: float | None = None) -> bool:
        if not self.due(now):
            return False
        self.last_run = now or time.time()
        return self.job.start(ingest.available_years())

    def start(self) -> None:
        if self._thread is not None:
            return

        def loop():
            time.sleep(self.first_delay)
            while True:
                try:
                    self.run_once()
                except Exception as e:  # noqa: BLE001  (never let the checker die)
                    log.warning("automatic update failed: %s", e)
                time.sleep(60)

        self._thread = threading.Thread(target=loop, daemon=True, name="auto-update")
        self._thread.start()

    def status(self) -> dict:
        nxt = None if self.last_run is None else self.last_run + self.interval
        return {"enabled": self.enabled(), "last_run": self.last_run, "next_run": nxt, "interval_h": self.interval / 3600.0}


TUNE = TuneJob()
AUTO = AutoUpdater(JOB)
