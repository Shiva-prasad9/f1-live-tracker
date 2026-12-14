"""In-race learning: how one driver differs from the model, estimated lap by lap.

The pace model (trained on earlier races) predicts a lap from tyre, tyre age, fuel and circuit. Within a race each
driver deviates from that in two ways it can learn from their own laps:

    offset  (delta)   the driver is simply quicker or slower than the model thinks today
    wear    (gamma)   their tyres wear faster or slower than the model thinks (per 10 laps of tyre age)

``DriverFilter`` is a small Bayesian linear regression (a Kalman filter on two parameters). It starts from a prior
centred on the model, so the first laps are predicted by the model alone; each representative lap then moves the
estimate, and a fresh set of tyres keeps what was learned about the driver but forgets the old wear estimate.

The prediction for a lap is always made *before* the lap is seen, so the errors it produces are real forecasting errors.
"""
from __future__ import annotations

import json
from dataclasses import asdict, dataclass
from pathlib import Path

import numpy as np

ADAPT_FILE = Path(__file__).resolve().parents[2] / "data" / "analysis" / "adapt.json"
GATE_SIGMAS = 4.0     # a lap this many standard deviations off is an outlier (a pit lap that slipped through), not learning


@dataclass(frozen=True)
class Adapt:
    """Settings for the learning. ``Adapt.off()`` disables it (the model alone predicts)."""
    sd_delta: float = 0.005      # prior spread of a driver's offset, in log lap time (0.005 is about 0.4 s on a 80 s lap)
    sd_gamma: float = 0.003      # prior spread of the wear correction, per 10 laps of tyre age
    sd_noise: float = 0.0075     # lap-to-lap noise assumed in a representative lap (about 0.6 s)
    q_delta: float = 1e-6        # how fast the offset may drift between laps
    q_gamma: float = 1e-6
    new_set_sd_delta: float = 0.002   # extra doubt about the offset when a new set of tyres goes on

    @classmethod
    def off(cls) -> "Adapt":
        return cls(sd_delta=0.0, sd_gamma=0.0)

    def as_dict(self) -> dict:
        return asdict(self)

    @property
    def active(self) -> bool:
        return self.sd_delta > 0 or self.sd_gamma > 0


class DriverFilter:
    def __init__(self, hp: Adapt):
        self.hp = hp
        self.m = np.zeros(2)                                   # [offset, wear correction]
        self.P = np.diag([hp.sd_delta ** 2, hp.sd_gamma ** 2])
        self.compound: str | None = None
        self.age: float | None = None
        self.laps_learned = 0

    @staticmethod
    def _x(age: float) -> np.ndarray:
        return np.array([1.0, age / 10.0])

    def new_stint(self) -> None:
        """New tyres: keep the offset, forget the wear correction, and be a little less sure of the offset."""
        hp = self.hp
        self.m[1] = 0.0
        p = self.P.copy()
        p[0, 0] += hp.new_set_sd_delta ** 2
        p[1, :] = 0.0
        p[:, 1] = 0.0
        p[1, 1] = hp.sd_gamma ** 2
        self.P = p

    def predict(self, age: float) -> float:
        """Learned correction (log lap time) to add to the model for a lap at this tyre age."""
        if not self.hp.active:
            return 0.0
        return float(self._x(age) @ self.m)

    def update(self, compound: str, age: float, residual: float) -> None:
        """Learn from a representative lap: ``residual`` = log lap time minus the model's prediction (field level included)."""
        hp = self.hp
        if not hp.active:
            return
        if self.age is not None and (age < self.age or compound != self.compound):
            self.new_stint()
        self.compound, self.age = compound, age
        x = self._x(age)
        self.P = self.P + np.diag([hp.q_delta, hp.q_gamma])      # slow drift
        s = float(x @ self.P @ x) + hp.sd_noise ** 2
        innovation = residual - float(x @ self.m)
        if abs(innovation) > GATE_SIGMAS * s ** 0.5:
            return                                             # outlier: do not let it move the estimate
        k = self.P @ x / s
        self.m = self.m + k * innovation
        self.P = self.P - np.outer(k, x @ self.P)
        self.laps_learned += 1

    def summary(self) -> dict:
        """What has been learned, in seconds on a typical 90 s lap (for display)."""
        return {"offset_s": float(self.m[0] * 90.0), "wear_s_per_lap": float(self.m[1] * 90.0 / 10.0), "laps": self.laps_learned}


def load_adapt(path: Path | None = None) -> Adapt:
    """The tuned learning settings (written by ``tune``), else the defaults."""
    try:
        d = json.loads((path or ADAPT_FILE).read_text())["adapt"]
        return Adapt(**{k: float(v) for k, v in d.items() if k in Adapt.__dataclass_fields__})
    except (OSError, ValueError, KeyError, TypeError):
        return Adapt()


def save_adapt(a: Adapt, info: dict | None = None, path: Path | None = None) -> None:
    path = path or ADAPT_FILE
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps({"adapt": a.as_dict(), "info": info or {}}, indent=1))
