"""Training frame for the pace model: representative, dry, slick-tyre laps as numpy arrays.

Model (on log lap time), with one fixed effect per race that soaks up circuit, season and weekend level:

    log t = race_effect
          + fuel * lap_fraction
          + compound offset                                  (global + per-circuit deviation)
          + tyre degradation * age                           (global + per-circuit deviation, per compound)
          + curvature * age^2  +  heat * age * (track_temp - 30)   (per compound)
          + driver effect

Because the race effect is one-hot per race it is removed by demeaning inside each race, so the rest of the
regression only needs one small Gram matrix per race; any refit (different training cut-off or time decay)
is a weighted sum of those matrices.
"""
from __future__ import annotations

import sqlite3
from dataclasses import dataclass

import numpy as np

from .laptable import parse_date
from .store import Store

COMPOUNDS = ("SOFT", "MEDIUM", "HARD")
N_GLOBAL = 12      # fuel/track evolution (lap fraction), soft/hard offset, age x3, age^2 x3, age*temp x3
N_CIRC = 5         # per circuit: soft/hard offset deviation, age slope deviation x3
TEMP_REF = 30.0
MIN_ROWS = 100     # a race needs this many usable laps to be modelled


def design(comp: np.ndarray, age: np.ndarray, frac: np.ndarray, temp: np.ndarray,
           circ: np.ndarray, drv: np.ndarray, n_circ: int, n_drv: int) -> np.ndarray:
    """Design matrix. ``comp`` 0..2 (soft, medium, hard); ``circ``/``drv`` index or -1 for unknown."""
    n = len(comp)
    X = np.zeros((n, N_GLOBAL + N_CIRC * n_circ + n_drv))
    a = age / 10.0
    X[:, 0] = frac
    X[:, 1] = comp == 0
    X[:, 2] = comp == 2
    for c in range(3):
        m = comp == c
        X[m, 3 + c] = a[m]
        X[m, 6 + c] = a[m] ** 2
        X[m, 9 + c] = a[m] * (temp[m] - TEMP_REF) / 10.0
    rows = np.nonzero(circ >= 0)[0]
    if len(rows):
        b = N_GLOBAL + N_CIRC * circ[rows]
        X[rows, b] = comp[rows] == 0
        X[rows, b + 1] = comp[rows] == 2
        for c in range(3):
            m = comp[rows] == c
            X[rows[m], b[m] + 2 + c] = a[rows[m]]
    dm = np.nonzero(drv >= 0)[0]
    X[dm, N_GLOBAL + N_CIRC * n_circ + drv[dm]] = 1.0
    return X


@dataclass
class Frame:
    races: list[dict]            # chronological; session_key, circuit_key, circuit, name, year, date (days)
    circuits: list[int]
    drivers: list[str]
    sl: list[tuple[int, int]]    # row slice per race
    X: np.ndarray
    y: np.ndarray                # log lap time
    t: np.ndarray                # lap time (s)
    lap: np.ndarray
    drv: np.ndarray              # driver index per row
    comp: np.ndarray             # compound index per row (0 soft, 1 medium, 2 hard)
    temp: np.ndarray             # track temperature per row (missing values filled with the race mean)
    gram_w: np.ndarray           # (R, Q, Q) Gram of the non-driver columns demeaned within each driver and race
    xty_w: np.ndarray            # (R, Q)
    gram: np.ndarray             # (R, P, P) within-race Gram of the demeaned design
    xty: np.ndarray              # (R, P)
    xbar: np.ndarray             # (R, P)
    ybar: np.ndarray             # (R,)
    names: dict                  # driver id -> {"name": .., "team": ..}

    @property
    def n_features(self) -> int:
        return self.X.shape[1]

    @property
    def driver_col(self) -> int:
        return N_GLOBAL + N_CIRC * len(self.circuits)

    @classmethod
    def from_rows(cls, rows: list[dict], races: list[dict], names: dict | None = None) -> "Frame":
        """``rows``: session_key, driver (id string), lap, lap_time, compound, tyre_age, lap_frac, track_temp.
        ``races``: session_key, circuit_key, circuit, meeting_name, year, date_start (iso)."""
        by: dict[int, list[dict]] = {}
        for r in rows:
            by.setdefault(r["session_key"], []).append(r)
        meta = []
        for s in races:
            if len(by.get(s["session_key"], [])) >= MIN_ROWS:
                meta.append({"session_key": s["session_key"], "circuit_key": s["circuit_key"],
                             "circuit": s.get("circuit"), "name": s.get("meeting_name"), "year": s["year"],
                             "date": parse_date(s["date_start"]).timestamp() / 86400.0})
        if not meta:
            raise ValueError("no races with enough clean dry laps")
        meta.sort(key=lambda m: m["date"])
        circuits = sorted({m["circuit_key"] for m in meta})
        drivers = sorted({r["driver"] for m in meta for r in by[m["session_key"]]})
        cidx, didx = {c: i for i, c in enumerate(circuits)}, {d: i for i, d in enumerate(drivers)}

        parts, sl, pos = [], [], 0
        for m in meta:
            rs = by[m["session_key"]]
            temps = [r["track_temp"] for r in rs if r.get("track_temp") is not None]
            fill = float(np.mean(temps)) if temps else TEMP_REF
            comp = np.array([COMPOUNDS.index(r["compound"]) for r in rs])
            temp = np.array([r["track_temp"] if r.get("track_temp") is not None else fill for r in rs], float)
            parts.append((
                design(comp, np.array([r["tyre_age"] for r in rs], float), np.array([r["lap_frac"] for r in rs], float),
                       temp, np.full(len(rs), cidx[m["circuit_key"]]), np.array([didx[r["driver"]] for r in rs]),
                       len(circuits), len(drivers)),
                np.array([r["lap_time"] for r in rs], float), np.array([r["lap"] for r in rs]),
                np.array([didx[r["driver"]] for r in rs]), comp, temp))
            sl.append((pos, pos + len(rs)))
            pos += len(rs)
        X = np.vstack([p[0] for p in parts])
        t = np.concatenate([p[1] for p in parts])
        y = np.log(t)
        P, R = X.shape[1], len(meta)
        gram, xty, xbar, ybar = np.zeros((R, P, P)), np.zeros((R, P)), np.zeros((R, P)), np.zeros(R)
        Q = N_GLOBAL + N_CIRC * len(circuits)                      # columns before the driver block
        gram_w, xty_w = np.zeros((R, Q, Q)), np.zeros((R, Q))
        drv_all = np.concatenate([p[3] for p in parts])
        for i, (a, b) in enumerate(sl):
            xm, ym = X[a:b].mean(0), y[a:b].mean()
            xd = X[a:b] - xm
            gram[i], xty[i], xbar[i], ybar[i] = xd.T @ xd, xd.T @ (y[a:b] - ym), xm, ym
            # the same, but removing each driver's own level in this race: what is left is how lap time moves with
            # tyre, age and fuel, free of "this driver is having a good or a bad day" (which tyre choice correlates with)
            xq, yy, dr = X[a:b, :Q].copy(), y[a:b].copy(), drv_all[a:b]
            for d in np.unique(dr):
                k = dr == d
                xq[k] -= xq[k].mean(0)
                yy[k] -= yy[k].mean()
            gram_w[i], xty_w[i] = xq.T @ xq, xq.T @ yy
        return cls(meta, circuits, drivers, sl, X, y, t, np.concatenate([p[2] for p in parts]),
                   np.concatenate([p[3] for p in parts]), np.concatenate([p[4] for p in parts]),
                   np.concatenate([p[5] for p in parts]), gram_w, xty_w, gram, xty, xbar, ybar, names or {})


def load_frame(store: Store | None = None) -> Frame:
    """Clean, dry, slick-tyre laps of every stored dry race. Drivers are keyed by acronym (car numbers
    get reused by different drivers across seasons)."""
    store = store or Store()
    con = sqlite3.connect(store.path)
    con.row_factory = sqlite3.Row
    try:
        rows = [dict(r) for r in con.execute("""
            SELECT l.session_key, COALESCE(d.acronym, '#' || l.driver) AS driver, l.lap, l.lap_time, l.compound,
                   l.tyre_age, l.lap_frac, l.track_temp
            FROM laps l JOIN sessions s USING (session_key)
            LEFT JOIN drivers d ON d.session_key = l.session_key AND d.driver = l.driver
            WHERE s.status = 'ok' AND s.wet = 0 AND l.clean = 1 AND l.rain = 0
              AND l.compound IN ('SOFT', 'MEDIUM', 'HARD') AND l.lap_time IS NOT NULL
              AND l.tyre_age IS NOT NULL AND l.lap_frac IS NOT NULL""")]
        races = [dict(r) for r in con.execute("SELECT * FROM sessions WHERE status = 'ok' AND wet = 0")]
        names = {}
        for r in con.execute("""SELECT d.acronym, d.name, d.team, MAX(s.date_start) AS last FROM drivers d
                                JOIN sessions s USING (session_key) WHERE d.acronym IS NOT NULL GROUP BY d.acronym"""):
            names[r["acronym"]] = {"name": r["name"], "team": r["team"]}
    finally:
        con.close()
    return Frame.from_rows(rows, races, names)
