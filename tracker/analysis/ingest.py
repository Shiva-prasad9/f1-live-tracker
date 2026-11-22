"""Resumable bulk ingest of race sessions from OpenF1 into the analysis store.

* A session already ingested ('ok') is skipped unless ``force``; 'empty' / 'error' sessions are retried,
  and so is a session that was ingested less than 48 h after it ended (its data may have been incomplete).
* OpenF1 refuses requests while a real F1 session runs: the run stops cleanly (``locked``) and the next
  run carries on where it left off.
* Raw payloads are saved compressed, so lap-table rules can be re-run offline with ``rebuild``.
"""
from __future__ import annotations

import logging
from datetime import datetime, timedelta, timezone
from typing import Callable

from .. import openf1
from . import laptable
from .store import Store

log = logging.getLogger(__name__)
FIRST_YEAR = 2023
PROVISIONAL_HOURS = 48   # OpenF1 can still be filling in a race this long after it ends; re-fetch until then
ENDPOINTS = ("laps", "stints", "weather", "pit", "race_control", "intervals", "drivers")


def available_years(now: datetime | None = None) -> list[int]:
    return list(range(FIRST_YEAR, (now or datetime.now(timezone.utc)).year + 1))


def list_races(years: list[int], include_sprint: bool = False, now: datetime | None = None,
               get: Callable = openf1.get) -> list[dict]:
    """Finished Race (optionally Sprint) sessions of the given seasons, oldest first."""
    now = now or datetime.now(timezone.utc)
    names = {"Race", "Sprint"} if include_sprint else {"Race"}
    out = []
    for y in years:
        meetings = {m["meeting_key"]: m for m in get("meetings", use_cache=False, year=y)}
        for s in get("sessions", use_cache=False, year=y):
            if s.get("session_name") in names and s.get("date_end") \
                    and laptable.parse_date(s["date_end"]) < now - timedelta(hours=2):
                out.append(dict(s, meeting_name=meetings.get(s["meeting_key"], {}).get("meeting_name")
                                or f"{s.get('location', '')} Grand Prix"))
    return sorted(out, key=lambda s: s["date_start"])


def _slim(endpoint: str, rows: list[dict]) -> list[dict]:
    """Keep only what the lap table needs; intervals are by far the largest payload."""
    if endpoint == "laps":
        return [{k: v for k, v in r.items() if not k.startswith("segments_")} for r in rows]
    if endpoint == "intervals":
        return [{k: r.get(k) for k in ("date", "driver_number", "interval")} for r in rows]
    return rows


def ingest_session(store: Store, session: dict, get: Callable = openf1.get) -> str:
    """Download and store one session. Returns 'ok' or 'empty'; raises OpenF1Locked / OpenF1Error."""
    key = session["session_key"]
    raw = {ep: _slim(ep, get(ep, use_cache=False, session_key=key)) for ep in ENDPOINTS}
    if not raw["laps"]:
        store.mark(session, "empty", "OpenF1 has no lap data for this session")
        return "empty"
    rows, meta = laptable.build_rows(session, **_inputs(raw))
    store.save_session(session, rows, meta, raw["drivers"], raw)
    return "ok"


def _inputs(raw: dict) -> dict:
    return dict(laps=raw["laps"], stints=raw["stints"], weather=raw["weather"],
                race_control=raw["race_control"], pit=raw["pit"], intervals=raw["intervals"])


def _is_final(entry: tuple[str, str] | None, session: dict) -> bool:
    """True when the stored copy is complete: ingested ok, and not within the provisional window."""
    if not entry or entry[0] != "ok" or not entry[1]:
        return False
    return laptable.parse_date(entry[1]) >= laptable.parse_date(session["date_end"]) + timedelta(hours=PROVISIONAL_HOURS)


def run(years: list[int], store: Store | None = None, force: bool = False, include_sprint: bool = False,
        progress: Callable[[dict], None] | None = None, get: Callable = openf1.get) -> dict:
    """Ingest every finished race of ``years``. Returns counts and whether OpenF1 locked us out."""
    store = store or Store()
    report = {"ok": 0, "empty": 0, "error": 0, "skipped": 0, "locked": False, "total": 0, "message": "", "stored_keys": []}
    emit = progress or (lambda _: None)
    try:
        races = list_races(years, include_sprint, get=get)
    except openf1.OpenF1Locked as e:
        report.update(locked=True, message=str(e))
        return report
    except openf1.OpenF1Error as e:
        report["message"] = f"Could not list the races: {e}"
        report["error"] = 1
        return report
    report["total"] = len(races)
    known = store.ingested()
    for i, s in enumerate(races, 1):
        label = f"{s['year']} {s['meeting_name']}"
        emit({"done": i - 1, "total": len(races), "current": label})
        if _is_final(known.get(s["session_key"]), s) and not force:
            report["skipped"] += 1
            continue
        try:
            result = ingest_session(store, s, get)
            report[result] += 1
            if result == "ok":
                report["stored_keys"].append(s["session_key"])
        except openf1.OpenF1Locked as e:
            report.update(locked=True, message=str(e))
            break
        except openf1.OpenF1Error as e:
            log.warning("%s failed: %s", label, e)
            store.mark(s, "error", str(e)[:300])
            report["error"] += 1
    emit({"done": report["total"], "total": report["total"], "current": ""})
    return report


def rebuild(store: Store | None = None) -> int:
    """Re-tag every stored session from its saved raw data (no network). Returns sessions rebuilt."""
    store = store or Store()
    n = 0
    for s in store.sessions():
        if s["status"] != "ok":
            continue
        raw = store.raw(s["session_key"])
        if not raw.get("laps"):
            continue
        rows, meta = laptable.build_rows(s, **_inputs(raw))
        store.replace_laps(s["session_key"], rows, meta)
        n += 1
    return n
