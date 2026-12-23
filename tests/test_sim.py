"""The closed-loop simulator (sim/, CONTRACT.md): truth, radicals, families, loop, parity, determinism."""

import csv
import hashlib
import json
import math
import os
import subprocess
import sys
from pathlib import Path

import numpy as np
import pytest

from dynamic_cache.cache_dispatcher import START_THETA, TelemetryTrials, Trial, scored
from dynamic_cache.generators import generate
from sim import analysis, families, gate_study, recovery
from sim.analysis import summarize
from sim.closed_loop import PROBE_LEVEL, Config, TrialLog, run
from sim.families import f1
from sim.gate_study import complete_pairs, replicate
from sim.learners import PRESETS, Learner, make_learner
from dynamic_cache.generators.matrix import radicals
from sim.run import pip_freeze, write_csv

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
    assert learning == pytest.approx([-1.0 + 1.5 * (1 - math.exp(-t / 120)) for t in range(0, 400, 40)])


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
    from sim.families import f2

    rad = {"n_vary": 3, "n_dist": 3, "n_options": 6}
    assert f2.p_correct(-30.0, rad, "matrix-1-a") == pytest.approx(1 / 6, abs=1e-6)
    assert f2.difficulty(rad) != f1.difficulty(rad)


def test_heldout_family_is_sealed():
    # CRLF-normalised, so a Windows checkout hashes like CI's.
    digest = hashlib.sha256((ROOT / "sim/families/f2.py").read_bytes().replace(b"\r\n", b"\n")).hexdigest()
    assert digest == (ROOT / "sim/families/HELDOUT.sha256").read_text().strip()


def test_heldout_family_runs_only_after_a_filed_preregistration(monkeypatch, tmp_path):
    # A stand-in file under the seal, so this test draws nothing from the real F2.
    body, prereg, seal = tmp_path / "f2.py", tmp_path / "PREREGISTRATION.md", tmp_path / "seal"
    body.write_bytes(b"x = 1\n")
    seal.write_text(hashlib.sha256(b"x = 1\n").hexdigest() + "\n")
    monkeypatch.setattr(families, "PREREGISTRATION", prereg)
    monkeypatch.setattr(families, "SEAL", seal)
    monkeypatch.setitem(families.HELD_OUT, "f2", body)
    with pytest.raises(PermissionError, match="pre-registration"):
        run(Config(users_per_preset=1, trials=1, family="f2"), seed=1)
    prereg.write_text("# Draft\nFiled: not yet\n")
    with pytest.raises(PermissionError, match="pre-registration"):
        families.response_family("f2")
    prereg.write_text("# Plan\nFiled: https://osf.io/abcde\n")
    assert families.response_family("f2") is families.FAMILIES["f2"]
    body.write_bytes(b"x = 2\n")
    with pytest.raises(PermissionError, match="no longer matches"):
        families.response_family("f2")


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
    rows = run(cfg, seed=9)
    assert rows == run(cfg, seed=9, log=JsonlLog(tmp_path))
    for user in {r["user"] for r in rows}:  # equal because it stepped alike, not because it never stepped
        assert len({r["served_level"] for r in rows if r["user"] == user}) > 1


def test_in_memory_trials_skip_llm_variants_like_real_telemetry(tmp_path):
    memory, real = TrialLog(), JsonlLog(tmp_path)
    for k, task_id in enumerate(["matrix-7-abcdef0123", "matrix-llm-0123456789abcdef"] * 10):
        trial = Trial(True, f"2027-01-04T09:00:{k:02d}+00:00|s0|{task_id}|{k}")
        memory.add("u", trial)
        real.add("u", trial)
    assert memory("u", "matrix") == real("u", "matrix")
    assert len(memory("u", "matrix")) == 10


def test_a_learner_does_not_depend_on_who_else_is_in_the_run():
    alone = run(Config(users_per_preset=1, trials=40, presets=("leap",), probe_every=10), seed=6)
    crowd = run(Config(users_per_preset=2, trials=40, presets=("learning", "leap"), probe_every=10), seed=6)
    assert alone == [r for r in crowd if r["user"] == "leap-0"]
    assert len({r["true_ability"] for r in crowd if r["t"] == 0}) == 4  # and no two learners share a stream


def test_probe_items_are_shared_but_their_order_is_not():
    rows = run(Config(users_per_preset=3, trials=100, presets=("stationary",), probe_every=10), seed=6)
    orders = [[r["task_id"] for r in rows if r["probe"] and r["user"] == f"stationary-{i}"] for i in range(3)]
    assert len(orders[0]) == 10 and sorted(orders[0]) == sorted(orders[1]) == sorted(orders[2])
    assert orders[0] != orders[1] and orders[1] != orders[2]
    assert {r["served_level"] for r in rows if r["probe"]} == {PROBE_LEVEL}


def test_steps_are_collected():
    steps = []
    rows = run(Config(users_per_preset=1, trials=60, presets=("stationary",)), seed=5, steps=steps)
    levels = [r["served_level"] for r in rows]
    assert levels[0] == START_THETA["matrix"]
    assert [(s["old_level"], s["new_level"]) for s in steps] == [(a, b) for a, b in zip(levels, levels[1:]) if a != b] != []


@pytest.mark.parametrize("bad", [
    {"presets": ["leap", "leap"]}, {"presets": []}, {"presets": ["nope"]}, {"family": "f9"}, {"users_per_preset": 0},
    {"trials": 0}, {"session_trials": 0}, {"probe_every": -1}, {"trials": 10.5}, {"trials": True}, {"typo": 1},
])
def test_bad_configs_are_refused(bad):
    with pytest.raises(ValueError):
        Config.from_json(bad)


def test_same_seed_same_bytes_and_the_cli_runs_outside_pytest(tmp_path):
    config = tmp_path / "tiny.json"
    config.write_text(json.dumps({"users_per_preset": 1, "trials": 48, "probe_every": 12}))

    def cli(seed, out):
        subprocess.run([sys.executable, "-m", "sim.run", "--config", str(config), "--seed", str(seed), "--out", str(out)], cwd=ROOT, check=True, capture_output=True)
        return (out / "trials.csv").read_bytes()

    first = cli(1, tmp_path / "a")
    assert first == cli(1, tmp_path / "b")
    assert first != cli(2, tmp_path / "c")
    with pytest.raises(subprocess.CalledProcessError):  # never a new run beside an old summary
        cli(2, tmp_path / "a")
    assert (tmp_path / "a" / "trials.csv").read_bytes() == first
    manifest = json.loads((tmp_path / "a" / "manifest.json").read_text())
    assert {"git_sha", "seed", "config_sha256", "contract_sha256", "f2_sha256", "env_sha256"} <= set(manifest)
    # The hashed inputs are kept beside the hashes, so the run can be repeated from its folder.
    for name, key in (("config.json", "config_sha256"), ("environment.txt", "env_sha256")):
        assert hashlib.sha256((tmp_path / "a" / name).read_bytes()).hexdigest() == manifest[key]
    assert b"numpy" in (tmp_path / "a" / "environment.txt").read_bytes()
    assert (tmp_path / "a" / "steps.csv").read_text().startswith("user,at,old_level,new_level")


def test_a_failed_environment_listing_stops_the_run(monkeypatch):
    monkeypatch.setattr(sys, "executable", str(ROOT / "no-such-python"))
    with pytest.raises((OSError, subprocess.CalledProcessError)):
        pip_freeze()


def test_analysis_reports_every_signal_per_preset():
    summary = summarize(run(Config(users_per_preset=2, trials=120, probe_every=10), seed=4))
    assert set(summary) == {"stationary", "learning", "plateau", "leap"}
    assert summary["stationary"]["true_ability"]["mean"] == pytest.approx(0.0, abs=1e-9)
    assert {"accuracy", "served_level", "probe_accuracy"} <= set(summary["learning"])


def planted(users, level_slope, spread=0.0):
    """Rows whose served level moves `level_slope` per 100 trials, plus or minus `spread` by user."""
    return [
        {"user": f"u{u}", "preset": "p", "t": t, "probe": 0, "correct": t % 2, "true_ability": 0.0,
         "served_level": (level_slope + spread * (-1) ** u) * t / 100}
        for u in range(users) for t in range(160)
    ]


@pytest.mark.parametrize("users,level_slope,spread,verdict", [
    (20, 0.0, 0.01, "flat"), (20, 0.2, 0.01, "changing"), (20, -0.2, 0.01, "changing"),
    (20, 0.05, 0.03, "inconclusive"), (19, 0.0, 0.01, "inconclusive"), (19, 0.2, 0.01, "inconclusive"),
])
def test_verdicts_on_planted_slopes(users, level_slope, spread, verdict):
    got = summarize(planted(users, level_slope, spread))["p"]["served_level"]
    assert got["verdict"] == verdict
    if users % 2 == 0:
        assert got["mean"] == pytest.approx(level_slope, abs=1e-9)


def test_analysis_does_not_depend_on_row_order_or_other_presets():
    rows = run(Config(users_per_preset=3, trials=100, presets=PRESETS[:2]), seed=4)
    users = sorted({r["user"] for r in rows}, reverse=True)
    assert summarize([r for u in users for r in rows if r["user"] == u]) == summarize(rows)
    one = [r for r in rows if r["preset"] == "learning"]
    assert summarize(one)["learning"] == summarize(rows)["learning"]


def test_probes_do_not_change_the_served_trajectory():
    # Probe responses use their own random stream, so arms with and without probes stay paired.
    cfg = dict(users_per_preset=2, trials=60, presets=("learning",))
    served = [r for r in run(Config(**cfg, probe_every=10), seed=3) if not r["probe"]]
    assert served == run(Config(**cfg), seed=3)


# --- variants and the gate study ---------------------------------------------------------------------


def test_variants_are_served_in_matched_pairs_and_never_reach_the_trial_log(monkeypatch, tmp_path):
    mine = tmp_path / "mine.json"  # the app's own list must not reach the simulator
    mine.write_text(json.dumps({"accepted": ["matrix:000000"], "rejected": []}), encoding="utf-8")
    monkeypatch.setenv("TEMPLATE_LIST_PATH", str(mine))
    log = TrialLog()
    rows = run(Config(users_per_preset=1, trials=80, presets=("stationary",), variant_shift=0.0), seed=2, log=log)
    pairs = complete_pairs(rows)
    assert len(pairs) > 20 and sum(r["variant"] for r in rows) >= len(pairs)
    for variant, control in pairs:
        assert variant["variant"] == 1 and control["variant"] == 0
        assert all(variant[k] == control[k] for k in ("served_level", "n_vary", "n_dist", "n_options", "p_true"))
    seen = {t.marker.split("|")[2] for trials in log.rows.values() for t in trials}
    assert seen == {r["task_id"] for r in rows if not r["variant"]}


def test_scored_variants_move_the_staircase_with_no_pairs_and_the_list_is_restored(monkeypatch, tmp_path):
    monkeypatch.setenv("TEMPLATE_LIST_PATH", str(tmp_path / "mine.json"))
    log = TrialLog()
    cfg = Config(users_per_preset=1, trials=40, presets=("stationary",), variant_shift=0.0, variant_scored=True)
    rows = run(cfg, seed=2, log=log)
    assert sum(r["variant"] for r in rows) > 30 and not any(r["pair"] for r in rows)
    assert len(log.rows["stationary-0"]) == 40
    assert os.environ["TEMPLATE_LIST_PATH"] == str(tmp_path / "mine.json")
    assert not scored("matrix-llm-000000-0123456789abcdef")


def test_without_a_shift_there_are_no_variants_and_easier_variants_are_answered_better():
    cfg = dict(users_per_preset=3, trials=60, presets=("stationary",))
    plain = run(Config(**cfg), seed=3)
    assert plain == run(Config(**cfg, variant_scored=True), seed=3)  # no shift: the flag does nothing
    assert not any(r["variant"] or r["pair"] for r in plain)
    pairs = complete_pairs(run(Config(**cfg, variant_shift=3.0), seed=3))
    assert sum(v["correct"] for v, _ in pairs) > sum(c["correct"] for _, c in pairs)


def test_the_gate_study_measures_no_shift_and_rejects_a_large_one():
    same, easier = replicate(0.0, 48, seed=1, looks=(200,)), replicate(3.0, 48, seed=1, looks=(200,))
    # 200 pairs are too few to accept reliably, so no decision is asserted at zero shift
    assert same["pairs"] == 200 and same["p_variant"] == pytest.approx(same["p_control"], abs=0.01)  # learners improve within a pair
    assert same["decision"] in ("accept", "reject") and abs(same["delta"]) < easier["delta"]
    assert easier["decision"] == "reject" and easier["delta"] > 0.43
    assert easier["p_variant"] > easier["p_control"]



def test_gate_calibrates_on_reusable_pairs():
    seed = 5
    looks = (80,)
    pairs = gate_study.collect_pairs(8, seed, "f1", looks[-1])
    p_correct = families.response_family("f1")
    for target in (-0.64, -0.43, 0.43, 0.64):
        shift = gate_study.calibrate(target, pairs, p_correct)
        rerun = gate_study.collect_pairs(8, seed, "f1", looks[-1], shift)
        probabilities = gate_study.variant_probabilities(pairs, shift, p_correct)
        assert len(rerun) == len(pairs) == looks[-1]
        for (v, c, a, draw), p, actual in zip(pairs, probabilities, rerun):
            assert actual == ({**v, "p_true": round(p, 6), "correct": int(draw < p)}, c, a, draw)
        summary = gate_study.summarize([gate_study.replay(pairs, shift, p_correct, looks)])
        assert summary["marginal_shift"] == pytest.approx(target, abs=0.005)
    with pytest.raises(ValueError, match="outside the calibration bracket"):
        gate_study.calibrate(10, pairs, p_correct)


def test_study_seed_branches_are_disjoint():
    calibration, evaluation = gate_study.study_seeds(1, 40, 200)
    assert len(set(calibration + evaluation)) == 240
    assert gate_study.study_seeds(1, 3, 3) == (calibration[:3], evaluation[:3])


@pytest.mark.parametrize("cli, options", [
    (gate_study, []), (recovery, ["--trials", "60"]),
])
def test_paper_studies_refuse_unfiled_family(cli, options, monkeypatch, tmp_path, capsys):
    monkeypatch.setattr(families, "PREREGISTRATION", tmp_path / "absent")

    def unexpected(*args, **kwargs):
        pytest.fail("run setup reached before family guard")

    monkeypatch.setattr(cli, "pip_freeze", unexpected)
    monkeypatch.setattr(cli, "run", unexpected)
    out = tmp_path / "output"
    with pytest.raises(SystemExit, match="2"):
        cli.main(["--family", "f2", "--reps", "1", "--users", "40", "--seed", "1", "--out", str(out), *options])
    assert "pre-registration" in capsys.readouterr().err
    assert not out.exists()


def test_recovery_reports_estimates_and_failed_fits(monkeypatch):
    cfg = Config(users_per_preset=16, trials=60, presets=("stationary",))
    row = recovery.replicate(cfg, 1)
    redrawn = recovery.replicate(cfg, 1, redraw=True)
    assert redrawn == recovery.replicate(cfg, 1, redraw=True) != row
    assert row["status"] == "ok"

    def unidentified(*args):
        raise recovery.UnidentifiedError("planted rank failure")

    monkeypatch.setattr(recovery, "fit_lltm", unidentified)
    failed = recovery.replicate(Config(users_per_preset=1, trials=2, presets=("stationary",)), 2)
    assert failed == {"status": "UnidentifiedError", "error": "planted rank failure"}
    for effect in recovery.summarize([row, row, failed]):
        assert effect["successful"] == 2 and effect["failed"] == 1
        assert np.isfinite([effect[k] for k in ("mean_estimate", "mean_model_se", "bias", "rmse",
                                               "empirical_se", "coverage95", "bias_mcse", "coverage_mcse")]).all()
    assert all(effect["mean_estimate"] is None for effect in recovery.summarize([failed]))


def test_analysis_writes_user_weighted_curves(tmp_path):
    rows = [
        dict(user=u, preset="p", t=t, probe=probe, correct=y, served_level=level, true_ability=a)
        for u, t, probe, y, level, a in [
            ("u", 0, 0, 0, 0.2, 1), ("u", 39, 0, 0, 0.4, 1), ("v", 39, 0, 1, 0.7, 3),
            ("u", 39, 1, 1, 0.9, 99), ("v", 39, 1, 0, 0.9, 99), ("u", 40, 0, 1, 0.8, 4),
        ]
    ]
    path = tmp_path / "trials.csv"
    write_csv(rows, path, list(rows[0]))
    analysis.main([str(path)])
    with (tmp_path / "curves.csv").open(newline="") as f:
        first, second = csv.DictReader(f)
    assert (first["preset"], first["bin_start"], first["bin_end"]) == ("p", "0", "40")
    assert (second["bin_start"], second["bin_end"]) == ("40", "80")
    for signal, mean, se in (("accuracy", .5, .5), ("served_level", .5, .2),
                             ("probe_accuracy", .5, .5), ("true_ability", 2, 1)):
        assert float(first[signal]) == pytest.approx(mean)
        assert float(first[f"{signal}_se"]) == pytest.approx(se)
    assert float(second["accuracy"]) == 1 and second["accuracy_se"] == second["probe_accuracy"] == ""


def test_llm_matrix_counts_every_requested_puzzle_once():
    from dynamic_cache.cache_dispatcher import NEUTRAL
    from dynamic_cache.llm_worker import reference
    from sim import llm_matrix

    ref = reference(NEUTRAL, "matrix", 0.5)
    want = radicals(ref)
    good = next(p for s in range(1000, 2000) if radicals(p := generate("matrix", 0.5, s)) == want)["params"]
    other = next(p for s in range(1000, 2000) if radicals(p := generate("matrix", 0.5, s))["n_dist"] != want["n_dist"])["params"]
    wrong = {**good, "answer": (good["answer"] + 1) % len(good["options"])}
    replies = [
        {"call": 0, "level": 0.5, "result": json.dumps({"variants": [good, wrong, other, good, ref["params"]]})},
        {"call": 1, "level": 0.5, "result": "sorry"},
    ]
    rows, summary = llm_matrix.analyse(replies)
    assert [r["outcome"] for r in rows] == ["accepted", "solver", "shape", "duplicate", "duplicate", "missing"] + ["parse"] * 6
    assert [r["features_match"] for r in rows[:5]] == [1, "", 0, 1, 1]
    assert summary[0]["requested"] == 12 and summary[0]["accepted"] == 1 and summary[0]["feature_match"] == 0.75
    # the blank may be in any cell, and a level with nothing solvable has no share
    cells = llm_matrix.solved({"params": good})
    moved = {"cells": [None, *cells[1:]], "options": [cells[0]], "answer": 0}
    assert llm_matrix.grid({"params": moved}) == llm_matrix.grid({"params": good})
    assert all(math.isnan(x) for x in llm_matrix.match_ci(rows[6:]))
