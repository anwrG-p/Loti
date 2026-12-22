"""Simulated learners: true ability (logits) as a deterministic function of the trial index."""

from __future__ import annotations

import math
from dataclasses import dataclass

import numpy as np

PRESETS = ("stationary", "learning", "plateau", "leap")


@dataclass(frozen=True)
class Learner:
    preset: str
    a0: float  # starting ability, logits
    gain: float = 0.0  # asymptotic practice gain, logits
    tau: float = 120.0  # practice time constant, trials
    plateau: tuple[int, int] | None = None  # [start, end) trials with practice frozen
    leap_at: int | None = None
    leap: float = 0.0

    def ability(self, t: int) -> float:
        practice = t
        if self.plateau is not None:
            start, end = self.plateau
            practice = t - max(0, min(t, end) - start)  # practice time does not advance inside the window
        a = self.a0 + self.gain * (1.0 - math.exp(-practice / self.tau))
        if self.leap_at is not None and t >= self.leap_at:
            a += self.leap
        return a


def make_learner(preset: str, rng: np.random.Generator, trials: int) -> Learner:
    """One learner of `preset`, its parameters drawn from `rng` (a per-user stream)."""
    if preset not in PRESETS:
        raise ValueError(f"preset must be one of {PRESETS}, got {preset!r}")
    a0 = float(rng.normal(0.0, 1.0))
    if preset == "stationary":
        return Learner(preset, a0)
    gain = float(rng.uniform(1.0, 2.0))
    if preset == "learning":
        return Learner(preset, a0, gain)
    if preset == "plateau":
        start = int(trials * 0.3)
        return Learner(preset, a0, gain, plateau=(start, start + int(trials * 0.4)))
    return Learner(preset, a0, gain * 0.5, leap_at=int(trials * 0.5), leap=float(rng.uniform(0.8, 1.2)))
