"""SQLite store for the analysis dataset (data/analysis/analysis.db, git-ignored).

* ``sessions``  one row per race with ingest status and data-completeness figures
* ``laps``      the tagged lap table
* ``drivers``   driver names / teams per session
* ``raw``       the compressed OpenF1 payloads the lap table is built from, so thresholds can be
                changed and the table rebuilt without downloading anything again
"""
from __future__ import annotations

import json
import sqlite3
import zlib
from contextlib import contextmanager
from datetime import datetime, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
DEFAULT_DB = ROOT / "data" / "analysis" / "analysis.db"

LAP_COLS = ["session_key", "driver", "lap", "lap_time", "s1", "s2", "s3", "i1_speed", "i2_speed", "st_speed",
            "date_start", "compound", "tyre_age", "stint", "track_temp", "air_temp", "rain", "gap_ahead",
            "lap_frac", "reason", "clean"]
SESSION_META = ["race_laps", "n_laps", "n_clean", "pct_tyre", "pct_weather", "pct_gap", "wet"]

SCHEMA = """
CREATE TABLE IF NOT EXISTS sessions (
    session_key INTEGER PRIMARY KEY, year INTEGER, circuit_key INTEGER, circuit TEXT, country TEXT,
    meeting_name TEXT, session_name TEXT, date_start TEXT,
    race_laps INTEGER, n_laps INTEGER, n_clean INTEGER, pct_tyre REAL, pct_weather REAL, pct_gap REAL, wet INTEGER,
    status TEXT NOT NULL DEFAULT 'pending', note TEXT, ingested_at TEXT);
CREATE TABLE IF NOT EXISTS drivers (
    session_key INTEGER, driver INTEGER, acronym TEXT, name TEXT, team TEXT, team_colour TEXT,
    PRIMARY KEY (session_key, driver));
CREATE TABLE IF NOT EXISTS laps (
    session_key INTEGER, driver INTEGER, lap INTEGER, lap_time REAL, s1 REAL, s2 REAL, s3 REAL,
    i1_speed INTEGER, i2_speed INTEGER, st_speed INTEGER, date_start TEXT, compound TEXT, tyre_age INTEGER,
    stint INTEGER, track_temp REAL, air_temp REAL, rain INTEGER, gap_ahead REAL, lap_frac REAL,
    reason TEXT, clean INTEGER, PRIMARY KEY (session_key, driver, lap));
CREATE TABLE IF NOT EXISTS pred_laps (
    session_key INTEGER, driver TEXT, lap INTEGER, comp TEXT, age INTEGER, clean INTEGER, reason TEXT,
    actual REAL, pre REAL, static REAL, adaptive REAL, state TEXT, PRIMARY KEY (session_key, driver, lap));
CREATE TABLE IF NOT EXISTS meta (key TEXT PRIMARY KEY, value TEXT);
CREATE TABLE IF NOT EXISTS raw (
    session_key INTEGER, endpoint TEXT, payload BLOB, PRIMARY KEY (session_key, endpoint));
"""


class Store:
    def __init__(self, path: str | Path | None = None):
        self.path = Path(path or DEFAULT_DB)
        self.path.parent.mkdir(parents=True, exist_ok=True)
        with self._conn() as c:
            c.execute("PRAGMA journal_mode=WAL")  # the page can read while an update writes
            c.executescript(SCHEMA)
            have = {r["name"] for r in c.execute("PRAGMA table_info(sessions)")}
            if "pct_gap" not in have:  # database created before this column existed
                c.execute("ALTER TABLE sessions ADD COLUMN pct_gap REAL")

    @contextmanager
    def _conn(self):
        c = sqlite3.connect(self.path, timeout=30)
        c.row_factory = sqlite3.Row
        try:
            yield c
            c.commit()
        except Exception:
            c.rollback()
            raise
        finally:
            c.close()

    # ---- writes ----------------------------------------------------------------------------
    @staticmethod
    def _session_row(s: dict) -> dict:
        return {"session_key": s["session_key"], "year": s.get("year"), "circuit_key": s.get("circuit_key"),
                "circuit": s.get("circuit_short_name"), "country": s.get("country_name"),
                "meeting_name": s.get("meeting_name"), "session_name": s.get("session_name"),
                "date_start": s.get("date_start")}

    def mark(self, session: dict, status: str, note: str = "") -> bool:
        """Record a session that has no lap data (empty / error) so it still shows up in coverage.
        Never replaces a session that already holds good data (a failed re-download must not wipe it).
        Returns whether anything was written."""
        if self.statuses().get(session["session_key"]) == "ok":
            return False
        row = self._session_row(session) | {"status": status, "note": note, "ingested_at": _now()}
        cols = list(row)
        with self._conn() as c:
            c.execute("DELETE FROM laps WHERE session_key=?", (row["session_key"],))
            c.execute(f"INSERT OR REPLACE INTO sessions ({','.join(cols)}) VALUES ({','.join('?' * len(cols))})",
                      [row[k] for k in cols])
        return True

    def save_session(self, session: dict, rows: list[dict], meta: dict, drivers: list[dict],
                     raw: dict[str, list]) -> None:
        key = session["session_key"]
        srow = self._session_row(session) | {k: meta[k] for k in SESSION_META} | {
            "status": "ok", "note": "", "ingested_at": _now()}
        cols = list(srow)
        with self._conn() as c:
            c.execute(f"INSERT OR REPLACE INTO sessions ({','.join(cols)}) VALUES ({','.join('?' * len(cols))})",
                      [srow[k] for k in cols])
            c.execute("DELETE FROM drivers WHERE session_key=?", (key,))
            c.executemany("INSERT INTO drivers VALUES (?,?,?,?,?,?)",
                          [(key, d["driver_number"], d.get("name_acronym"), d.get("full_name"),
                            d.get("team_name"), d.get("team_colour")) for d in drivers])
            self._write_laps(c, key, rows)
            c.execute("DELETE FROM raw WHERE session_key=?", (key,))
            c.executemany("INSERT INTO raw VALUES (?,?,?)",
                          [(key, ep, zlib.compress(json.dumps(v, separators=(",", ":")).encode(), 6))
                           for ep, v in raw.items()])

    def replace_laps(self, session_key: int, rows: list[dict], meta: dict) -> None:
        """Rebuild path: new tags for an already-stored session."""
        sets = ",".join(f"{k}=?" for k in SESSION_META)
        with self._conn() as c:
            c.execute(f"UPDATE sessions SET {sets} WHERE session_key=?", [meta[k] for k in SESSION_META] + [session_key])
            self._write_laps(c, session_key, rows)

    @staticmethod
    def _write_laps(c, key: int, rows: list[dict]) -> None:
        c.execute("DELETE FROM laps WHERE session_key=?", (key,))
        c.executemany(f"INSERT INTO laps ({','.join(LAP_COLS)}) VALUES ({','.join('?' * len(LAP_COLS))})",
                      [[r[k] for k in LAP_COLS] for r in rows])

    # ---- predicted-vs-actual log and small settings ----------------------------------------------
    def save_pred_laps(self, session_key: int, rows: list[tuple]) -> None:
        with self._conn() as c:
            c.execute("DELETE FROM pred_laps WHERE session_key=?", (session_key,))
            c.executemany("INSERT OR REPLACE INTO pred_laps VALUES (?,?,?,?,?,?,?,?,?,?,?,?)", rows)

    def logged_sessions(self) -> set[int]:
        with self._conn() as c:
            return {r[0] for r in c.execute("SELECT DISTINCT session_key FROM pred_laps")}

    def pred_laps(self, session_key: int) -> list[dict]:
        with self._conn() as c:
            return [dict(r) for r in c.execute("SELECT * FROM pred_laps WHERE session_key=? ORDER BY lap, driver", (session_key,))]

    def rows(self, sql: str, args: tuple = ()) -> list[tuple]:
        """Run a read-only query (used for the aggregate numbers the pages show)."""
        with self._conn() as c:
            return [tuple(r) for r in c.execute(sql, args)]

    def set_meta(self, key: str, value: str) -> None:
        with self._conn() as c:
            c.execute("INSERT OR REPLACE INTO meta VALUES (?,?)", (key, value))

    def get_meta(self, key: str) -> str | None:
        with self._conn() as c:
            r = c.execute("SELECT value FROM meta WHERE key=?", (key,)).fetchone()
            return r[0] if r else None

    # ---- reads -----------------------------------------------------------------------------
    def statuses(self) -> dict[int, str]:
        with self._conn() as c:
            return {r["session_key"]: r["status"] for r in c.execute("SELECT session_key, status FROM sessions")}

    def ingested(self) -> dict[int, tuple[str, str]]:
        """session_key -> (status, ingested_at) for every known session."""
        with self._conn() as c:
            return {r["session_key"]: (r["status"], r["ingested_at"])
                    for r in c.execute("SELECT session_key, status, ingested_at FROM sessions")}

    def sessions(self) -> list[dict]:
        with self._conn() as c:
            return [dict(r) for r in c.execute("SELECT * FROM sessions ORDER BY date_start")]

    def session(self, key: int) -> dict | None:
        with self._conn() as c:
            r = c.execute("SELECT * FROM sessions WHERE session_key=?", (key,)).fetchone()
            return dict(r) if r else None

    def drivers(self, key: int) -> list[dict]:
        with self._conn() as c:
            return [dict(r) for r in c.execute(
                "SELECT driver, acronym, name, team, team_colour FROM drivers WHERE session_key=? ORDER BY acronym", (key,))]

    def laps(self, key: int) -> list[dict]:
        with self._conn() as c:
            return [dict(r) for r in c.execute(
                "SELECT * FROM laps WHERE session_key=? ORDER BY lap, driver", (key,))]

    def raw(self, key: int) -> dict[str, list]:
        with self._conn() as c:
            return {r["endpoint"]: json.loads(zlib.decompress(r["payload"]))
                    for r in c.execute("SELECT endpoint, payload FROM raw WHERE session_key=?", (key,))}


def _now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")
