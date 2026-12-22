"""The closed loop: seeded learners answer the matrix tasks Loti's real Dispatcher serves.

Each simulated trial asks `Dispatcher.next_task` for a matrix task, reads the served payload's
radicals, draws a response from the learner's true ability under a response family, and hands the
trial back to the dispatcher the way telemetry would (a `Trial` with a received_at|session|task|index
marker). tests/test_sim.py checks that this in-memory path steps the staircase exactly as the real
JSONL telemetry path does.
"""

from __future__ import annotations

import json
import math
import os
import sys
import tempfile
from contextlib import contextmanager, nullcontext
from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone
from functools import partial
from pathlib import Path

import numpy as np

# The 85% rule lives in the API server's package (`app`), which pytest.ini puts on the path; the CLI
# does the same so the simulator runs the real rule outside pytest.
_BACKEND = str(Path(__file__).resolve().parents[1] / "backend")
if _BACKEND not in sys.path:
    sys.path.append(_BACKEND)

from app.tools.exercise_generator import ExerciseGenerator  # noqa: E402
from dynamic_cache.cache_dispatcher import (  # noqa: E402
    KEEP_TRIALS, LLM_SOURCE, NEUTRAL, Dispatcher, Entry, Trial, scored, task_template, template_lists,
)
from dynamic_cache.generators import generate  # noqa: E402

from .families import FAMILIES, response_family  # noqa: E402
from .learners import PRESETS, Learner, make_learner  # noqa: E402
from dynamic_cache.generators.matrix import radicals  # noqa: E402
from dynamic_cache.llm_worker import reference, serialise, variant_id  # noqa: E402

SCHEMA = "matrix"
EPOCH = datetime(2027, 1, 4, 9, 0, tzinfo=timezone.utc)
TRIAL_S = 20  # seconds between trials inside a session
PROBE_LEVEL = 0.5  # the fixed evaluation probe level (CONTRACT.md: same items for every learner)
TEMPLATE = "000000"  # the one fake template every simulated variant belongs to


@dataclass
class Config:
    users_per_preset: int = 5
    trials: int = 240
    presets: tuple[str, ...] = PRESETS
    family: str = "f1"
    session_trials: int = 12  # one matrix block (generators/matrix.py DEFAULT_BLOCK_SIZE)
    probe_every: int = 0  # 0: no probes
    variant_shift: float | None = None  # set: offer AI-style variants, this many logits easier
    variant_scored: bool = False  # their template is already accepted (the "ungated" comparison)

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
        shift = self.variant_shift
        if shift is not None and (type(shift) not in (int, float) or not math.isfinite(shift)):
            raise ValueError(f"variant_shift must be a finite number or null, got {shift!r}")
        if type(self.variant_scored) is not bool:
            raise ValueError(f"variant_scored must be true or false, got {self.variant_scored!r}")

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


def make_dispatcher(registry: Path, trials, clock, seed: int, on_step=None, variants={}.get) -> Dispatcher:
    seeds = np.random.default_rng(seed)
    return Dispatcher(
        registry_dir=lambda: registry,
        trials=trials,
        difficulty_rule=ExerciseGenerator.apply_85_percent_rule,
        clock=clock,
        seed_source=lambda: int(seeds.integers(2**32)),
        on_step=on_step,
        variants=variants,
        background=False,  # no worker processes: no LLM pool, no nondeterministic refill timing
    )


@contextmanager
def _template_list(accepted: list[str]):
    """The dispatcher reads this template list for this block, never the app's own."""
    before = os.environ.get("TEMPLATE_LIST_PATH")
    with tempfile.TemporaryDirectory() as tmp:
        path = Path(tmp) / "templates.json"
        path.write_text(json.dumps({"accepted": accepted, "rejected": []}), encoding="utf-8")
        os.environ["TEMPLATE_LIST_PATH"] = str(path)
        template_lists.cache_clear()
        try:
            yield
        finally:
            if before is None:
                del os.environ["TEMPLATE_LIST_PATH"]
            else:
                os.environ["TEMPLATE_LIST_PATH"] = before
            template_lists.cache_clear()


def _offer_variants(d: Dispatcher, bodies: dict[str, bytes], rng) -> None:
    """One variant in every pool in use that holds none, as the LLM worker would stock it: a new
    matrix item with the level's typical radicals."""
    for (archetype, schema, level), (_, llm) in d.pool_stock().items():
        if llm:
            continue
        cell = radicals(reference(NEUTRAL, SCHEMA, level))
        while radicals(payload := generate(SCHEMA, level, int(rng.integers(2**32)))) != cell:
            pass
        task_id, surface_seed = variant_id(SCHEMA, payload["params"], TEMPLATE)
        payload.update(task_id=task_id, surface_seed=surface_seed)
        bodies[task_id] = serialise(payload)
        d.offer(archetype, schema, level, [Entry(task_id, bodies[task_id], 0, LLM_SOURCE)])


def run(cfg: Config, seed: int, log: TrialLog | None = None, steps: list[dict] | None = None, *,
        variant_trials: dict[tuple[str, int], tuple[float, float]] | None = None) -> list[dict]:
    """One seeded run: a row per trial (served and probe), in serving order. `log` swaps the trial
    store (the parity test passes one backed by real JSONL telemetry). `steps` collects every move of
    the served level. A learner depends only on the seed, its preset and its number, so changing the
    presets or the group size leaves every other learner's rows as they were. `variant_trials`
    captures exact abilities and response draws for gate replay."""
    p_correct = response_family(cfg.family)
    probes = [generate(SCHEMA, PROBE_LEVEL, 10_000 + k) for k in range(cfg.trials // cfg.probe_every)] if cfg.probe_every else []
    clock, log = FakeClock(), (TrialLog() if log is None else log)
    rows: list[dict] = []

    def on_step(key: str, schema_type: str, old: float, new: float) -> None:
        if steps is not None:
            steps.append({"user": key, "at": clock.now.isoformat(), "old_level": old, "new_level": new})

    accepted = [f"{SCHEMA}:{TEMPLATE}"] if cfg.variant_scored else []
    with nullcontext() if cfg.variant_shift is None else _template_list(accepted):
        _run_all(cfg, seed, log, clock, p_correct, probes, on_step, rows, variant_trials)
    return rows


def _run_all(cfg: Config, seed: int, log: TrialLog, clock, p_correct, probes, on_step, rows, variant_trials) -> None:
    for preset in cfg.presets:
        for i in range(cfg.users_per_preset):
            ss = np.random.SeedSequence(seed, spawn_key=(PRESETS.index(preset), i))
            served_ss, probe_ss, dispatcher_ss, variant_ss = ss.spawn(4)  # probes never shift served draws
            rng, probe_rng = np.random.default_rng(served_ss), np.random.default_rng(probe_ss)
            learner = make_learner(preset, rng, cfg.trials)
            # Everyone gets the same probe items, each in their own order: one shared order would put
            # the items' difficulty trend into every learner's probe slope.
            own_probes = [probes[k] for k in probe_rng.permutation(len(probes))]
            key, bodies = f"{preset}-{i}", {}
            offer = None
            with tempfile.TemporaryDirectory() as tmp:
                d = make_dispatcher(Path(tmp), log, clock, int(dispatcher_ss.generate_state(1)[0]), on_step, bodies.get)
                if cfg.variant_shift is not None:
                    offer = partial(_offer_variants, d, bodies, np.random.default_rng(variant_ss))
                try:
                    served = _run_user(d, log, clock, key, learner, rng, probe_rng, cfg, p_correct,
                                       own_probes, offer, variant_trials)
                    pairs = (d.export(key) or {}).get("pairs", [])
                finally:
                    d.close()
            pair_of = {task_id: p["variant"] for p in pairs for task_id in (p["variant"], p["control"])}
            for row in served:
                if not row["probe"]:
                    row["pair"] = pair_of.get(row["task_id"], "")
            rows += served


def _run_user(d, log, clock, key, learner: Learner, rng, probe_rng, cfg: Config, p_correct, probes,
              offer, variant_trials) -> list[dict]:
    rows = []
    clock.now = EPOCH
    for t in range(cfg.trials):
        session, seq = divmod(t, cfg.session_trials)
        if seq == 0 and t:
            clock.now += timedelta(days=1)  # one session a day
        clock.now += timedelta(seconds=TRIAL_S)
        if offer:
            offer()
        served = d.next_task(key, schema_type=SCHEMA, session_id=f"s{session}", seq=seq)
        payload = json.loads(served.body)
        rad = radicals(payload)
        a = learner.ability(t)
        shift = cfg.variant_shift if task_template(served.task_id) else 0.0
        p = p_correct(a + shift, rad, served.task_id)  # a shift on the success logit
        draw = rng.random()
        if variant_trials is not None and task_template(served.task_id):
            variant_trials[key, t] = (a, draw)
        correct = bool(draw < p)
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
        "variant": int(task_template(task_id) is not None),
        "pair": "",
    }
