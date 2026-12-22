"""The closed-loop simulator (sim/, CONTRACT.md): truth, radicals, families, loop, parity, determinism."""

import hashlib
import json
import math
import subprocess
import sys
from pathlib import Path

import numpy as np
import pytest

from dynamic_cache.cache_dispatcher import TelemetryTrials, Trial
from dynamic_cache.generators import generate
from sim.analysis import summarize
from sim.closed_loop import Config, TrialLog, run
from sim.families import f1, f2
from sim.learners import Learner, make_learner
from sim.matrix_model import radicals

ROOT = Path(__file__).resolve().parents[1]


# --- truth -------------------------------------------------------------------------------------------


def test_planted_dynamics_are_exact():
    assert {Learner("stationary", 0.7).ability(t) for t in range(500)} == {0.7}
    plateau = Learner("plateau", 0.0, gain=1.5, plateau=(100, 200))
    inside = [plateau.ability(t) for t in range(100, 201)]
    assert max(inside) - min(inside) < 1e-12  # practice frozen: zero true slope in the window
    assert plateau.ability(250) > plateau.ability(200)
    leap = Learner("leap", 0.0, gain=0.5, leap_at=120, leap=1.0)
    assert leap.ability(120) - leap.ability(119) == pytest.approx(1.0, abs=0.01)
    learning = [Learner("learning", -1.0, gain=1.5).ability(t) for t in range(0, 400, 40)]
    assert learning == sorted(learning) and learning[-1] < -1.0 + 1.5


def test_learner_draws_are_seeded():
    a = make_learner("leap", np.random.default_rng(3), 240)
    assert a == make_learner("leap", np.random.default_rng(3), 240)
    assert a != make_learner("leap", np.random.default_rng(4), 240)


# --- radicals and families --------------------------------------------------------------------------


@pytest.mark.parametrize("theta,expected", [(0.0, {(1, 0, 4)}), (1.0, {(3, 3, 6)})])
def test_radicals_read_back_the_generator_knobs(theta, expected):
    got = {tuple(radicals(generate("matrix", theta, s)).values()) for s in range(200)}
    assert got == expected


def test_radicals_at_mid_theta_vary_only_where_the_generator_does():
    rads = [radicals(generate("matrix", 0.5, s)) for s in range(400)]
    assert {r["n_vary"] for r in rads} == {2} and {r["n_options"] for r in rads} == {6}
    share = np.mean([r["n_dist"] for r in rads]) / 2  # each varying attribute: distribution with p = theta
    assert share == pytest.approx(0.5, abs=0.07)


def test_f1_is_a_1pl_in_the_radicals():
    rad = {"n_vary": 2, "n_dist": 1, "n_options": 6}
    assert f1.p_correct(f1.difficulty(rad), rad, "x") == pytest.approx(0.5)
    assert f1.p_correct(f1.difficulty(rad) + math.log(0.85 / 0.15), rad, "x") == pytest.approx(0.85)


def test_f2_has_a_guessing_floor_and_differs_from_f1():
    rad = {"n_vary": 3, "n_dist": 3, "n_options": 6}
    assert f2.p_correct(-30.0, rad, "matrix-1-a") == pytest.approx(1 / 6, abs=1e-6)
    assert f2.difficulty(rad) != f1.difficulty(rad)


def test_heldout_family_is_sealed():
    # CRLF-normalised, so a Windows checkout hashes like CI's.
    digest = hashlib.sha256((ROOT / "sim/families/f2.py").read_bytes().replace(b"\r\n", b"\n")).hexdigest()
    assert digest == (ROOT / "sim/families/HELDOUT.sha256").read_text().strip()


# --- the loop ---------------------------------------------------------------------------------------


def test_the_real_staircase_tracks_ability_below_it():
    rows = run(Config(users_per_preset=12, trials=240, presets=("stationary",)), seed=5)
    late = [r for r in rows if r["t"] >= 120]
    users = sorted({r["user"] for r in late})
    ability = np.array([next(r["true_ability"] for r in late if r["user"] == u) for u in users])
    served = np.array([np.mean([r["b_ctrl"] for r in late if r["user"] == u]) for u in users])
    # Stronger learners are served harder items, and served difficulty sits below ability (85% target).
    assert np.corrcoef(ability, served)[0, 1] > 0.8
    assert np.mean(ability - served) > 0
    assert np.mean([r["correct"] for r in late]) == pytest.approx(0.85, abs=0.05)


def test_probes_never_reach_the_dispatcher():
    log = TrialLog()
    rows = run(Config(users_per_preset=1, trials=60, presets=("stationary",), probe_every=10), seed=2, log=log)
    probes = {r["task_id"] for r in rows if r["probe"]}
    seen = {t.marker.split("|")[2] for trials in log.rows.values() for t in trials}
    assert len(probes) == 6 and not probes & seen


class JsonlLog(TrialLog):
    """The trial store as production runs it: JSONL telemetry read back by TelemetryTrials."""

    def __init__(self, directory: Path):
        super().__init__()
        self.directory = directory
        self.real = TelemetryTrials(lambda: directory)

    def __call__(self, key, schema_type):
        return self.real(key, schema_type)

    def add(self, key, trial: Trial):
        received, session, task_id, index = trial.marker.split("|")
        event = {"session_id": session, "task_id": task_id, "trial_index": int(index), "error_flag": not trial.correct, "received_at": received}
        with open(self.directory / f"{key}.jsonl", "a", encoding="utf-8") as f:
            f.write(json.dumps(event) + "\n")


def test_in_memory_trials_step_the_staircase_like_real_telemetry(tmp_path):
    cfg = Config(users_per_preset=2, trials=130, presets=("learning", "leap"))
    assert run(cfg, seed=9) == run(cfg, seed=9, log=JsonlLog(tmp_path))


def test_same_seed_same_bytes_and_the_cli_runs_outside_pytest(tmp_path):
    config = tmp_path / "tiny.json"
    config.write_text(json.dumps({"users_per_preset": 1, "trials": 48, "probe_every": 12}))

    def cli(seed, out):
        subprocess.run([sys.executable, "-m", "sim.run", "--config", str(config), "--seed", str(seed), "--out", str(out)], cwd=ROOT, check=True, capture_output=True)
        return (out / "trials.csv").read_bytes()

    first = cli(1, tmp_path / "a")
    assert first == cli(1, tmp_path / "b")
    assert first != cli(2, tmp_path / "c")
    manifest = json.loads((tmp_path / "a" / "manifest.json").read_text())
    assert {"git_sha", "seed", "config_sha256", "contract_sha256", "f2_sha256", "env_sha256"} <= set(manifest)


def test_analysis_reports_every_signal_per_preset():
    summary = summarize(run(Config(users_per_preset=2, trials=120, probe_every=10), seed=4))
    assert set(summary) == {"stationary", "learning", "plateau", "leap"}
    assert summary["stationary"]["true_ability"]["mean"] == pytest.approx(0.0, abs=1e-9)
    assert {"accuracy", "served_level", "probe_accuracy"} <= set(summary["learning"])


def test_probes_do_not_change_the_served_trajectory():
    # Probe responses use their own random stream, so arms with and without probes stay paired.
    cfg = dict(users_per_preset=2, trials=60, presets=("learning",))
    served = [r for r in run(Config(**cfg, probe_every=10), seed=3) if not r["probe"]]
    assert served == run(Config(**cfg), seed=3)
