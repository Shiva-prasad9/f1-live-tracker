"""Pace model: weighted ridge regression over the per-race Gram matrices of a ``Frame`` (see features.py).

``fit(as_of)`` uses only races that happened before ``as_of`` (days since epoch), each weighted by
0.5 ** (age_in_days / half_life), so a backtest can never see the future and recent form counts more.
"""
from __future__ import annotations

import statistics
from dataclasses import asdict, dataclass

import numpy as np

from .features import COMPOUNDS, N_GLOBAL, TEMP_REF, Frame, design


MODEL_VERSION = 2   # bump when the way the model is fitted changes: cached reports and logs from older versions are stale


@dataclass(frozen=True)
class Params:
    half_life: float = 180.0      # days: a race this old counts half as much
    lam_driver: float = 100.0     # ridge strength, in "pseudo-laps": prior pulling a driver effect to 0
    lam_circuit: float = 1000.0   # same, for per-circuit deviations from the global tyre/compound values
    lam_global: float = 1.0       # barely regularised: fuel, compound, degradation shared by all circuits
    within: bool = True           # tyre / fuel effects from laps compared within the same driver and race

    def as_dict(self) -> dict:
        return asdict(self)


class PaceModel:
    def __init__(self, frame: Frame, params: Params | None = None):
        self.f, self.p = frame, params or Params()
        self.beta: np.ndarray | None = None
        self.fe: dict[int, float] = {}       # race index -> race effect (log seconds)
        self.train: list[int] = []
        self.as_of = 0.0

    # ---- fitting ---------------------------------------------------------------------------
    def _penalty(self) -> np.ndarray:
        pen = np.full(self.f.n_features, self.p.lam_global)
        pen[N_GLOBAL:self.f.driver_col] = self.p.lam_circuit
        pen[self.f.driver_col:] = self.p.lam_driver
        # floor: the driver columns of a race sum to one, so after demeaning they are exactly collinear
        # and a (near) zero penalty would make the system singular
        return np.maximum(pen, 1e-3)

    def fit(self, as_of: float | None = None) -> "PaceModel":
        f = self.f
        self.as_of = as_of if as_of is not None else max(r["date"] for r in f.races) + 1.0
        self.train = [i for i, r in enumerate(f.races) if r["date"] < self.as_of]
        if not self.train:
            raise ValueError("no races before the cut-off")
        w = np.array([0.5 ** ((self.as_of - f.races[i]["date"]) / self.p.half_life) for i in self.train])
        if self.p.within:
            # stage 1: tyre, age, fuel and circuit effects from laps compared within a driver's own race
            q = f.driver_col
            pen = self._penalty()
            beta_nd = np.linalg.solve(np.tensordot(w, f.gram_w[self.train], axes=1) + np.diag(pen[:q]), w @ f.xty_w[self.train])
            # stage 2: driver effects from what is left, with the race level removed as before
            g = f.gram[self.train]
            gd, cd = np.tensordot(w, g[:, q:, q:], axes=1), np.tensordot(w, g[:, q:, :q], axes=1)
            bd = w @ f.xty[self.train][:, q:]
            delta = np.linalg.solve(gd + np.diag(pen[q:]), bd - cd @ beta_nd)
            self.beta = np.concatenate([beta_nd, delta])
        else:
            A = np.tensordot(w, f.gram[self.train], axes=1) + np.diag(self._penalty())
            b = w @ f.xty[self.train]
            self.beta = np.linalg.solve(A, b)
        self.fe = {i: float(f.ybar[i] - f.xbar[i] @ self.beta) for i in self.train}
        return self

    # ---- base level of a race --------------------------------------------------------------
    def base_log(self, circuit_key: int, year: int) -> float | None:
        """Expected race effect (log s) at a circuit: its latest dry edition, plus the season-to-season
        pace shift seen at circuits already raced this year. None if the circuit has no history."""
        f = self.f
        eds = [i for i in self.train if f.races[i]["circuit_key"] == circuit_key]
        if not eds:
            return None
        ed = max(eds, key=lambda i: f.races[i]["date"])
        base = self.fe[ed]
        if f.races[ed]["year"] < year:
            deltas = []
            for c in {f.races[i]["circuit_key"] for i in self.train}:
                hist = sorted((i for i in self.train if f.races[i]["circuit_key"] == c), key=lambda i: f.races[i]["date"])
                cur = [i for i in hist if f.races[i]["year"] == year]
                prev = [i for i in hist if f.races[i]["year"] < year]
                if cur and prev:
                    deltas.append(self.fe[cur[-1]] - self.fe[prev[-1]])
            if deltas:
                base += statistics.median(deltas)
        return base

    def last_edition_median(self, circuit_key: int) -> float | None:
        """Median clean lap time (s) of the circuit's latest trained edition: the naive baseline."""
        f = self.f
        eds = [i for i in self.train if f.races[i]["circuit_key"] == circuit_key]
        if not eds:
            return None
        a, b = f.sl[max(eds, key=lambda i: f.races[i]["date"])]
        return float(np.median(f.t[a:b]))

    # ---- prediction ------------------------------------------------------------------------
    def row_effects(self, rows: slice | np.ndarray) -> np.ndarray:
        """x . beta for frame rows (everything except the race effect)."""
        return self.f.X[rows] @ self.beta

    def driver_effect(self, driver_id: str) -> float:
        """Log-pace effect of a driver (negative = faster than the field); 0 if never seen."""
        try:
            return float(self.beta[self.f.driver_col + self.f.drivers.index(driver_id)])
        except ValueError:
            return 0.0

    def effect(self, driver: str, circuit_key: int | None, compound: str, tyre_age: float, lap_frac: float,
               track_temp: float = TEMP_REF) -> float:
        """x . beta for one car in one state: log lap time relative to the race level."""
        f = self.f
        circ = f.circuits.index(circuit_key) if circuit_key in f.circuits else -1
        drv = f.drivers.index(driver) if driver in f.drivers else -1
        x = design(np.array([COMPOUNDS.index(compound)]), np.array([float(tyre_age)]), np.array([lap_frac]),
                   np.array([track_temp]), np.array([circ]), np.array([drv]), len(f.circuits), len(f.drivers))
        return float((x @ self.beta)[0])

    def effects(self, drivers: list[str], circuit_key: int | None, compounds: list, ages, fracs, temps) -> np.ndarray:
        """``effect`` for many laps at once (NaN where the compound is not a slick)."""
        f = self.f
        n = len(compounds)
        ok = np.array([c in COMPOUNDS for c in compounds])
        comp = np.array([COMPOUNDS.index(c) if c in COMPOUNDS else 1 for c in compounds])
        circ = np.full(n, f.circuits.index(circuit_key) if circuit_key in f.circuits else -1)
        didx = {d: i for i, d in enumerate(f.drivers)}
        drv = np.array([didx.get(d, -1) for d in drivers])
        x = design(comp, np.asarray(ages, float), np.asarray(fracs, float), np.asarray(temps, float), circ, drv,
                   len(f.circuits), len(f.drivers))
        out = x @ self.beta
        out[~ok] = np.nan
        return out

    def predict(self, base_log: float, driver: str, circuit_key: int, compound: str, tyre_age: float,
                lap_frac: float, track_temp: float = TEMP_REF) -> float:
        """Predicted lap time (s) for one car in one state."""
        return float(np.exp(base_log + self.effect(driver, circuit_key, compound, tyre_age, lap_frac, track_temp)))

    @staticmethod
    def calibrate(base_log: float, log_times: np.ndarray, effects: np.ndarray) -> float:
        """Race effect that makes predictions match laps already driven (median, so outliers don't matter)."""
        if len(log_times) == 0:
            return base_log
        return float(np.median(log_times - effects))

    # ---- readable results ------------------------------------------------------------------
    def fuel_seconds_per_race(self) -> float:
        """Pooled effect of burning a full race distance of fuel (and of track rubbering in), in seconds."""
        return float(self.beta[0] * np.median(self.f.t))

    def _rows(self, races: list[int]) -> np.ndarray:
        return np.concatenate([np.arange(*self.f.sl[i]) for i in races])

    def degradation_table(self, min_laps: int = 150) -> list[dict]:
        """Per circuit and compound: seconds lost per lap of tyre age (laps 5 to 15) and the offset to the
        medium at age 5, read at the circuit's average track temperature. First row = all circuits."""
        f = self.f
        out = [self._deg_row("All circuits", None, self._rows(self.train), float(np.median(f.t[self._rows(self.train)])))]
        for k, ck in enumerate(f.circuits):
            idx = [i for i in self.train if f.races[i]["circuit_key"] == ck]
            if not idx:
                continue
            latest = max(idx, key=lambda i: f.races[i]["date"])
            ref = float(np.median(f.t[np.arange(*f.sl[latest])]))
            row = self._deg_row(f.races[latest]["circuit"] or str(ck), k, self._rows(idx), ref, min_laps)
            row["circuit_key"], row["last_year"] = ck, f.races[latest]["year"]
            out.append(row)
        return out

    def _deg_row(self, name: str, circ: int | None, rows: np.ndarray, ref: float, min_laps: int = 0) -> dict:
        f = self.f
        temp = float(np.mean(f.temp[rows]))

        def log_pace(comp: int, age: float) -> float:
            x = design(np.array([comp]), np.array([age]), np.array([0.5]), np.array([temp]),
                       np.array([-1 if circ is None else circ]), np.array([-1]), len(f.circuits), len(f.drivers))
            return float((x @ self.beta)[0])

        row = {"circuit": name, "ref_lap": ref, "track_temp": temp, "compounds": {}}
        for c, comp in enumerate(COMPOUNDS):
            n = int(np.sum(f.comp[rows] == c))
            row["compounds"][comp] = None if n < min_laps else {
                "deg": ref * (log_pace(c, 15) - log_pace(c, 5)) / 10.0,
                "offset": ref * (log_pace(c, 5) - log_pace(1, 5)),
                "laps": n}
        return row

    def driver_table(self, since_days: float = 400.0, min_laps: int = 100) -> list[dict]:
        """Drivers who raced in the last ``since_days`` days with at least ``min_laps`` laps, fastest first
        (percent vs the field). Fewer laps than that give an effect that is mostly the prior."""
        f = self.f
        recent = [i for i in self.train if f.races[i]["date"] >= self.as_of - since_days]
        seen: dict[int, int] = {}
        for i in recent:
            a, b = f.sl[i]
            for d, n in zip(*np.unique(f.drv[a:b], return_counts=True)):
                seen[int(d)] = seen.get(int(d), 0) + int(n)
        out = []
        for d, n in seen.items():
            if n < min_laps:
                continue
            did = f.drivers[d]
            eff = float(self.beta[f.driver_col + d])
            info = f.names.get(did, {})
            out.append({"driver": did, "name": info.get("name"), "team": info.get("team"),
                        "effect_pct": 100.0 * (float(np.exp(eff)) - 1.0), "laps": n})
        return sorted(out, key=lambda r: r["effect_pct"])
