"""What the web layer needs: dataset coverage, one race's lap table, and a background ingest job."""
from __future__ import annotations

import threading

from . import ingest
from .store import Store

STATE_FIELDS = ("state", "done", "total", "current", "message", "ok", "empty", "error", "skipped")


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
        self._update(state=state, message=r["message"], current="",
                     ok=r["ok"], empty=r["empty"], error=r["error"], skipped=r["skipped"])


JOB = IngestJob()
