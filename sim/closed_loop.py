"""The closed loop: seeded learners answer the matrix tasks Loti's real Dispatcher serves.

Each simulated trial asks `Dispatcher.next_task` for a matrix task, reads the served payload's
radicals, draws a response from the learner's true ability under a response family, and hands the
trial back to the dispatcher the way telemetry would (a `Trial` with a received_at|session|task|index
marker). tests/test_sim.py checks that this in-memory path steps the staircase exactly as the real
JSONL telemetry path does.
"""

from __future__ import annotations

import json
import sys
import tempfile
from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone
from pathlib import Path

import numpy as np

# The 85% rule lives in the API server's package (`app`), which pytest.ini puts on the path; the CLI
# does the same so the simulator runs the real rule outside pytest.
_BACKEND = str(Path(__file__).resolve().parents[1] / "backend")
if _BACKEND not in sys.path:
    sys.path.append(_BACKEND)

from app.tools.exercise_generator import ExerciseGenerator  # noqa: E402
from dynamic_cache.cache_dispatcher import KEEP_TRIALS, Dispatcher, Trial, scored  # noqa: E402
from dynamic_cache.generators import generate  # noqa: E402

from .families import FAMILIES, response_family  # noqa: E402
from .learners import PRESETS, Learner, make_learner  # noqa: E402
from dynamic_cache.generators.matrix import radicals  # noqa: E402

SCHEMA = "matrix"
EPOCH = datetime(2027, 1, 4, 9, 0, tzinfo=timezone.utc)
TRIAL_S = 20  # seconds between trials inside a session
PROBE_LEVEL = 0.5  # the fixed evaluation probe level (CONTRACT.md: same items for every learner)


@dataclass
class Config:
    users_per_preset: int = 5
    trials: int = 240
    presets: tuple[str, ...] = PRESETS
    family: str = "f1"
    session_trials: int = 12  # one matrix block (generators/matrix.py DEFAULT_BLOCK_SIZE)
    probe_every: int = 0  # 0: no probes

    def __post_init__(self) -> None:
        self.presets = tuple(self.presets)
        if self.family not in FAMILIES or not self.presets or not set(self.presets) <= set(PRESETS):
            raise ValueError(f"family must be one of {sorted(FAMILIES)}, presets from {PRESETS}")
        if len(set(self.presets)) != len(self.presets):
            raise ValueError(f"duplicate presets in {self.presets}")
        for name, least in (("users_per_preset", 1), ("trials", 1), ("session_trials", 1), ("probe_every", 0)):
            value = getattr(self, name)
            if type(value) is not int or value < least:
                raise ValueError(f"{name} must be an integer of at least {least}, got {value!r}")

    @classmethod
    def from_json(cls, doc: dict) -> "Config":
        unknown = set(doc) - set(cls.__dataclass_fields__)
        if unknown:
            raise ValueError(f"unknown config keys {sorted(unknown)}")
        return cls(**doc)


@dataclass
class FakeClock:
    now: datetime = EPOCH

    def __call__(self) -> float:
        return self.now.timestamp()


@dataclass
class TrialLog:
    """The trials the dispatcher sees, per user: what TelemetryTrials would return."""

    rows: dict[str, list[Trial]] = field(default_factory=dict)

    def __call__(self, key: str, schema_type: str) -> list[Trial]:
        return self.rows.get(key, [])[-KEEP_TRIALS:] if schema_type == SCHEMA else []

    def add(self, key: str, trial: Trial) -> None:
        if scored(trial.marker.split("|")[2]):  # the production reader's rule (trials_by_schema)
            self.rows.setdefault(key, []).append(trial)


def make_dispatcher(registry: Path, trials, clock, seed: int, on_step=None) -> Dispatcher:
    seeds = np.random.default_rng(seed)
    return Dispatcher(
        registry_dir=lambda: registry,
        trials=trials,
        difficulty_rule=ExerciseGenerator.apply_85_percent_rule,
        clock=clock,
        seed_source=lambda: int(seeds.integers(2**32)),
        on_step=on_step,
        background=False,  # no worker processes: no LLM pool, no nondeterministic refill timing
    )


def run(cfg: Config, seed: int, log: TrialLog | None = None, steps: list[dict] | None = None) -> list[dict]:
    """One seeded run: a row per trial (served and probe), in serving order. `log` swaps the trial
    store (the parity test passes one backed by real JSONL telemetry). `steps` collects every move of
    the served level. A learner depends only on the seed, its preset and its number, so changing the
    presets or the group size leaves every other learner's rows as they were."""
    p_correct = response_family(cfg.family)
    probes = [generate(SCHEMA, PROBE_LEVEL, 10_000 + k) for k in range(cfg.trials // cfg.probe_every)] if cfg.probe_every else []
    clock, log = FakeClock(), (TrialLog() if log is None else log)
    rows: list[dict] = []

    def on_step(key: str, schema_type: str, old: float, new: float) -> None:
        if steps is not None:
            steps.append({"user": key, "at": clock.now.isoformat(), "old_level": old, "new_level": new})

    for preset in cfg.presets:
        for i in range(cfg.users_per_preset):
            ss = np.random.SeedSequence(seed, spawn_key=(PRESETS.index(preset), i))
            served_ss, probe_ss, dispatcher_ss = ss.spawn(3)  # probes never shift served draws
            rng, probe_rng = np.random.default_rng(served_ss), np.random.default_rng(probe_ss)
            learner = make_learner(preset, rng, cfg.trials)
            # Everyone gets the same probe items, each in their own order: one shared order would put
            # the items' difficulty trend into every learner's probe slope.
            own_probes = [probes[k] for k in probe_rng.permutation(len(probes))]
            with tempfile.TemporaryDirectory() as tmp:
                d = make_dispatcher(Path(tmp), log, clock, int(dispatcher_ss.generate_state(1)[0]), on_step)
                try:
                    rows += _run_user(d, log, clock, f"{preset}-{i}", learner, rng, probe_rng, cfg, p_correct, own_probes)
                finally:
                    d.close()
    return rows


def _run_user(d, log, clock, key, learner: Learner, rng, probe_rng, cfg: Config, p_correct, probes) -> list[dict]:
    rows = []
    clock.now = EPOCH
    for t in range(cfg.trials):
        session, seq = divmod(t, cfg.session_trials)
        if seq == 0 and t:
            clock.now += timedelta(days=1)  # one session a day
        clock.now += timedelta(seconds=TRIAL_S)
        served = d.next_task(key, schema_type=SCHEMA, session_id=f"s{session}", seq=seq)
        payload = json.loads(served.body)
        rad = radicals(payload)
        a = learner.ability(t)
        p = p_correct(a, rad, served.task_id)
        correct = bool(rng.random() < p)
        received = clock.now.isoformat()
        log.add(key, Trial(correct, f"{received}|s{session}|{served.task_id}|0"))
        rows.append(_row(key, learner, t, session, served.task_id, served.theta, rad, a, p, correct, probe=0))
        if cfg.probe_every and (t + 1) % cfg.probe_every == 0:
            item = probes[(t + 1) // cfg.probe_every - 1]
            prad = radicals(item)
            pp = p_correct(a, prad, item["task_id"])
            rows.append(_row(key, learner, t, session, item["task_id"], PROBE_LEVEL, prad, a, pp, bool(probe_rng.random() < pp), probe=1))
    return rows


def _row(key, learner, t, session, task_id, level, rad, a, p, correct, probe) -> dict:
    return {
        "user": key,
        "preset": learner.preset,
        "t": t,
        "session": session,
        "task_id": task_id,
        "probe": probe,
        "served_level": level,
        "b_ctrl": round(5.0 * level - 2.5, 4),
        **rad,
        "true_ability": round(a, 6),
        "p_true": round(p, 6),
        "correct": int(correct),
    }
