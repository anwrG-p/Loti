import ast
from pathlib import Path

import numpy as np
import pytest
from scipy.optimize import brentq
from scipy.special import expit, logit, roots_hermitenorm
from scipy.stats import norm

from calib.elo import Elo
from calib.fast import staircase
from calib.gate import _boundaries, replay_gate
from calib.lltm import UnidentifiedError, fit_lltm


def test_calib_has_no_app_imports():
    package = Path(__file__).resolve().parents[1] / "calib"
    allowed = {"dataclasses", "functools", "numpy", "scipy"}
    for path in package.rglob("*.py"):
        for node in ast.walk(ast.parse(path.read_text(encoding="utf-8"))):
            if isinstance(node, ast.Import):
                assert all(alias.name.split(".")[0] in allowed for alias in node.names), path
            if isinstance(node, ast.ImportFrom) and node.level == 0:
                assert node.module.split(".")[0] in allowed, path


def test_lltm_recovers_planted_eta():
    rng = np.random.default_rng(2026)
    users, trials = 500, 200
    ids = np.repeat(np.arange(users), trials)
    ability = rng.normal(size=users)
    ability -= ability.mean()
    vary = rng.integers(1, 4, size=len(ids))
    dist = rng.integers(vary + 1)
    options = rng.integers(0, 2, size=len(ids))
    X = np.column_stack((np.ones(len(ids)), vary - 1, dist, options))
    eta = np.array([-2.5, 1.2, 0.6, 0.4])
    correct = rng.random(len(ids)) < expit(ability[ids] - X @ eta)
    result = fit_lltm(X, correct, ids)
    assert np.corrcoef(eta, result.eta)[0, 1] >= 0.9
    assert (np.abs(eta - result.eta) <= 1.96 * result.se).sum() >= 3
    assert np.array_equal(result.person_ids, np.arange(users))
    assert np.corrcoef(ability, result.abilities)[0, 1] >= 0.95
    np.testing.assert_allclose(result.predict_difficulty(np.eye(len(eta))), (result.eta, result.se))
    z = result.abilities[ids] - X @ result.eta
    fixed_cov = np.linalg.inv(X.T @ ((expit(z) * expit(-z))[:, None] * X))
    assert np.all(result.covariance.diagonal() > fixed_cov.diagonal())

    level = np.tile(np.arange(trials) % 3, users)
    lockstep = np.column_stack((X[:, 0], level, level, level > 0))
    with pytest.raises(UnidentifiedError, match="rank"):
        fit_lltm(lockstep, correct, ids)


def test_lltm_rejects_short_person_blocks():
    ids = np.repeat(["a", "b"], [20, 19])
    X = np.ones((len(ids), 1))
    y = np.arange(len(ids)) % 2
    with pytest.raises(ValueError, match="at least 20 responses"):
        fit_lltm(X, y, ids)
    fit_lltm(X, y, ids, min_responses=np.int64(19))


@pytest.mark.parametrize("min_responses", [1, 0, 20.0, True, np.bool_(True), None])
def test_lltm_validates_min_responses(min_responses):
    with pytest.raises(ValueError, match="min_responses"):
        fit_lltm(np.ones((20, 1)), np.arange(20) % 2, np.zeros(20, dtype=int),
                 min_responses=min_responses)


def test_lltm_recovers_planted_slope_at_response_floor():
    users, trials, slope = 500, 20, 1.2
    ids = np.repeat(np.arange(users), trials)
    X = np.tile([0.0, 1.0], len(ids) // 2)[:, None]
    estimates = []
    for seed in range(2026, 2032):
        rng = np.random.default_rng(seed)
        abilities = rng.normal(size=users)
        y = rng.random(len(ids)) < expit(abilities[ids] - slope * X[:, 0])
        estimates.append(fit_lltm(X, y, ids).eta[0])
    mc_se = np.std(estimates, ddof=1) / np.sqrt(len(estimates))
    print(f"20 responses per ID: mean slope={np.mean(estimates):.4f}, MC SE={mc_se:.4f}")
    assert abs(np.mean(estimates) - slope) <= 3 * mc_se + 0.02 * slope


def test_lltm_prior_keeps_perfect_people_finite():
    X = np.tile([0.0, 1.0, 0.0, 1.0], 3)[:, None]
    ids = np.repeat(["a", "b", "c"], 4)
    correct = [1, 1, 1, 1, 0, 0, 0, 0, 1, 0, 0, 1]
    result = fit_lltm(X, correct, ids, min_responses=4)
    assert np.isfinite(result.abilities).all()
    assert result.abilities[0] > 0 > result.abilities[1]


@pytest.mark.parametrize("scale", [1, 1000, 0.001])
def test_lltm_se_guard_respects_column_units(scale):
    ids = np.repeat(np.arange(30), 20)
    X = np.tile([-1.0, 1.0], len(ids) // 2)[:, None] * scale
    y = X[:, 0] < 0
    with pytest.raises(UnidentifiedError, match="standard errors"):
        fit_lltm(X, y, ids)
    y[::5] = ~y[::5]
    fit_lltm(X, y, ids)


def test_lltm_covariance_matches_full_penalized_hessian():
    ids = np.repeat(np.arange(4), 6)
    X = np.column_stack((np.ones(24), np.tile([0, 1, 2, 0, 1, 2], 4)))
    y = np.array([1, 0, 0, 1, 1, 0, 1, 0, 1, 1, 0, 0,
                  1, 1, 0, 1, 1, 0, 0, 0, 0, 1, 1, 0])
    fit = fit_lltm(X, y, ids, ability_sd=1.5, min_responses=6)
    z = fit.abilities[ids] - X @ fit.eta
    design = np.column_stack((-X, np.eye(4)[ids]))
    hessian = design.T @ ((expit(z) * expit(-z))[:, None] * design)
    hessian[2:, 2:] += np.eye(4) / 1.5**2
    cov = np.linalg.inv(hessian)[:2, :2]
    np.testing.assert_allclose(fit.covariance, cov, rtol=1e-10, atol=1e-12)
    row = np.array([1, 2])
    assert abs(cov[0, 1]) > 0.01
    difficulty, se = fit.predict_difficulty(row)
    assert difficulty == pytest.approx(row @ fit.eta)
    assert se == pytest.approx(np.sqrt(row @ cov @ row))


def test_lltm_rank_respects_column_units_and_person_confounding():
    ids = np.repeat(np.arange(30), 10)
    y = np.tile([1, 0, 1, 1, 0, 1, 0, 1, 0, 1], 30)
    X = np.ones((300, 1))
    fit = fit_lltm(X, y, ids, min_responses=10)
    scaled = fit_lltm(0.1 * X, y, ids, min_responses=10)
    np.testing.assert_allclose(scaled.eta * 0.1, fit.eta)
    np.testing.assert_allclose(scaled.se * 0.1, fit.se)
    X = np.column_stack((X, np.tile(np.arange(10), 30)))
    fit = fit_lltm(X, y, ids, min_responses=10)
    scaled = fit_lltm(X * [0.1, 1000], y, ids, min_responses=10)
    np.testing.assert_allclose(scaled.eta * [0.1, 1000], fit.eta)
    for scale in (0.1, 1, 1000):
        with pytest.raises(UnidentifiedError, match="rank"):
            fit_lltm(np.column_stack((np.ones(300), scale * ids)), y, ids, min_responses=10)


@pytest.mark.parametrize("bad_id", [None, np.nan, 1.0, True, np.bool_(True), "1"])
def test_calib_rejects_invalid_or_mixed_ids(bad_id):
    ids = [1, bad_id, 2, 2]
    y = [0, 1, 1, 0]
    with pytest.raises(ValueError, match="person IDs"):
        fit_lltm(np.ones((4, 1)), y, ids)
    with pytest.raises(ValueError, match="person IDs"):
        replay_gate(y, y, np.zeros(4), np.zeros(4), ids)


@pytest.mark.parametrize("ids, expected", [([np.int64(2), 1], [1, 2]), (["b", "a"], ["a", "b"])])
def test_lltm_preserves_person_id_type_and_order(ids, expected):
    fit = fit_lltm(np.ones((8, 1)), [1, 0, 1, 1, 0, 1, 0, 0], ids * 4, min_responses=4)
    assert fit.person_ids.tolist() == expected
    assert all(isinstance(person, str if isinstance(expected[0], str) else (int, np.integer))
               for person in fit.person_ids)


def test_elo_alternates_selection_and_update_and_keeps_anchors_fixed():
    elo = Elo([0, 0], [0, 0], k=1, decay=3, anchors=[True, False], parallel=True)
    elo.update(0, 1, 1)
    np.testing.assert_allclose(elo.abilities[:, 0], [0.5, 0])
    np.testing.assert_allclose(elo.selection_gap(0), [0.5, 1])
    np.testing.assert_allclose(elo.selection_gap(1), [0, 0])
    elo.update(0, 0, 1)
    np.testing.assert_allclose(elo.difficulties[:, 0], [0, 0])
    np.testing.assert_allclose(elo.selection_gap(0), [0.5, 0.5])
    elo.update(0, 1, 1)
    change = (1 - expit(1)) / 2
    assert elo.abilities[0, 0] == pytest.approx(0.5 + change)
    assert elo.difficulties[0, 1] == pytest.approx(-0.5 - change)


def test_parallel_elo_converges_under_adaptive_selection():
    rng = np.random.default_rng(329)
    ability, difficulty = rng.normal(size=80), rng.normal(size=40)
    success = expit(ability[:, None] - difficulty)
    planted_gap = ability[:, None] - difficulty
    variances = []
    equal_budget = []
    for parallel in (False, True):
        elo = Elo(np.zeros_like(ability), np.zeros_like(difficulty), k=0.6, decay=0.001,
                  parallel=parallel)
        rng = np.random.default_rng(807)
        late = []
        gaps = []
        for epoch in range(600 * elo.chains):
            for person in rng.permutation(len(ability)):
                utility = -8 * np.abs(elo.selection_gap(person) - logit(0.65))
                cell = np.argmax(utility + rng.gumbel(size=len(difficulty)))
                elo.update(person, cell, rng.random() < success[person, cell])
            late.append(elo.abilities.var(axis=1).mean() + elo.difficulties.var(axis=1).mean())
            if parallel and epoch >= 1000:
                gaps.append(elo.abilities.mean(axis=0)[:, None] - elo.difficulties.mean(axis=0))
        equal_budget.append(np.mean(late[500:600]))
        variances.append(np.mean(late[500 * elo.chains:]))
        if parallel:
            early, late_gap = np.mean(gaps[:100], axis=0), np.mean(gaps[100:], axis=0)
            for gap in (early, late_gap):
                assert np.sqrt(np.mean((gap - planted_gap)**2)) < 0.5 * planted_gap.std()
                assert 0.7 < gap.var() / planted_gap.var() < 1.3
            assert np.sqrt(np.mean((early - late_gap)**2)) < 0.3
    print(f"late Elo variances (plain, parallel): {variances}")
    assert variances[0] > variances[1]
    assert equal_budget[0] > equal_budget[1]


def _acceptance(p, delta, seed, replicates=2000):
    rng = np.random.default_rng(seed)
    ids = np.arange(600)
    ability = np.full(600, logit(p))
    difficulty = np.zeros(600)
    variant = rng.random((replicates, 600)) < expit(logit(p) + delta)
    control = rng.random((replicates, 600)) < p
    rate = np.mean([replay_gate(v, c, ability, difficulty, ids).decision == "accept"
                    for v, c in zip(variant, control)])
    print(f"gate p={p:.2f}, delta={delta:+.2f}: {rate:.2%} accepted ({replicates} replicates)")
    return rate


def test_gate_accepts_null_template():
    assert _acceptance(0.55, 0, 550) >= 0.80


@pytest.mark.parametrize("delta, seed", [(0.43, 431), (-0.43, 432)])
def test_gate_type_one_error(delta, seed):
    assert _acceptance(0.55, delta, seed) <= 0.05 + 3 * np.sqrt(0.05 * 0.95 / 2000)


@pytest.mark.parametrize("delta, seed", [(0.64, 641), (-0.64, 642)])
def test_gate_rejects_large_shift(delta, seed):
    assert _acceptance(0.55, delta, seed) <= 0.05


@pytest.mark.parametrize("p, reference", [(0.75, (0.048935, 0.876780, 0.049060)),
                                          (0.85, (0.048655, 0.661725, 0.045135))])
def test_gate_reports_high_accuracy_power(p, reference):
    # Independent 200,000-replicate multinomial reference using closed-form arm fits.
    for i, (delta, expected) in enumerate(zip((-0.43, 0, 0.43), reference)):
        rate = _acceptance(p, delta, int(p * 1000) + i)
        assert abs(rate - expected) <= 3 * np.sqrt(expected * (1 - expected) * (1/2000 + 1/200000))


@pytest.mark.parametrize("delta, seed", [(-0.43, 743), (0.43, 744)])
def test_gate_error_at_marginal_nulls(delta, seed):
    rng = np.random.default_rng(seed)
    nodes, weights = roots_hermitenorm(40)
    baseline = logit(0.75)
    conditional = brentq(lambda shift: weights @ expit(baseline + shift + 0.5*nodes)
                         / np.sqrt(2*np.pi) - expit(baseline + delta), -2, 2)
    ids = np.tile(np.arange(60), 10)
    ability = np.full(600, baseline)
    difficulty = np.zeros(600)
    person_effect = rng.normal(0, 0.5, size=(2000, 60))
    variant = rng.random((2000, 600)) < expit(baseline + conditional + person_effect[:, ids])
    control = rng.random((2000, 600)) < 0.75
    rate = np.mean([replay_gate(v, c, ability, difficulty, ids).decision == "accept"
                    for v, c in zip(variant, control)])
    assert rate <= 0.05 + 3 * np.sqrt(0.05 * 0.95 / 2000)


@pytest.mark.parametrize("delta, seed", [(-0.43, 853), (0.43, 854)])
def test_gate_error_when_difficulty_matches_estimated_ability(delta, seed):
    # Ability error (SD .5) moves both arms. The null is the marginal shift, so solve for the
    # per-person shift that averages to it.
    rng = np.random.default_rng(seed)
    nodes, weights = roots_hermitenorm(40)
    weights = weights / weights.sum()
    baseline = logit(0.85)

    def marginal(shift):
        return logit(weights @ expit(baseline + shift + 0.5*nodes))

    conditional = brentq(lambda shift: marginal(shift) - marginal(0) - delta, -2, 2)
    ids = np.arange(600)
    ability = np.full(600, baseline)
    zero = np.zeros(600)
    true = baseline + rng.normal(0, 0.5, size=(2000, 600))
    variant = rng.random((2000, 600)) < expit(true + conditional)
    control = rng.random((2000, 600)) < expit(true)
    rate = np.mean([replay_gate(v, p, ability, zero, ids, ability_se=zero + 0.5).decision == "accept"
                    for v, p in zip(variant, control)])
    print(f"matched serving, marginal shift {delta:+.2f}: {rate:.2%} accepted")
    assert rate <= 0.05 + 3 * np.sqrt(0.05 * 0.95 / 2000)


def test_gate_error_with_a_rare_group_failing_the_variant():
    # The group's share puts the marginal shift at -.43; a small sample can miss the group.
    rng = np.random.default_rng(940)
    share = 1 - expit(logit(0.9) - 0.43) / 0.9
    ids = np.tile(np.arange(40), 15)
    ability = np.full(600, logit(0.9))
    accepted = 0
    for _ in range(2000):
        fails = rng.random(40) < share
        accepted += replay_gate((rng.random(600) < 0.9) & ~fails[ids], rng.random(600) < 0.9,
                                ability, np.zeros(600), ids).decision == "accept"
    print(f"rare failing group, 40 people: {accepted / 2000:.2%} accepted")
    assert accepted / 2000 <= 0.05 + 3 * np.sqrt(0.05 * 0.95 / 2000)


@pytest.mark.parametrize("index", range(6))
def test_gate_rejects_masked_entries(index):
    arrays = [np.tile([1, 0], 300), np.tile([1, 1, 0, 0], 150), np.zeros(600), np.zeros(600),
              np.arange(600), np.zeros(600)]
    arrays[index] = np.ma.array(arrays[index], mask=np.arange(600) == 5)
    with pytest.raises(ValueError, match="masked"):
        replay_gate(*arrays[:5], ability_se=arrays[5])


def test_gate_matches_lan_demets_table():
    np.testing.assert_allclose(_boundaries((20, 40, 60, 80, 100), 0.05),
                               [4.23, 2.89, 2.30, 1.96, 1.74], atol=0.005)


@pytest.mark.parametrize("looks", [(2**54, 2**54 + 1), (999999, 1000000)])
def test_gate_rejects_unresolvable_looks(looks):
    with pytest.raises(ValueError, match="look"):
        replay_gate([], [], [], [], [], looks=looks)


@pytest.mark.parametrize("margin", [0.43, 1e-10])
@pytest.mark.parametrize("round_robin", [False, True])
@pytest.mark.parametrize("swap", [False, True])
def test_gate_rejects_collapsed_person_scores(margin, round_robin, swap):
    ids = np.repeat(np.arange(5), 20).reshape(5, 20)
    y = np.tile([1]*12 + [0]*8, (5, 1))
    control = y.copy()
    control[0, 0] = 0
    if round_robin:
        ids, y, control = ids.T, y.T, control.T
    if swap:
        y, control = control, y
    result = replay_gate(y.ravel(), control.ravel(), np.full(100, logit(0.6)), np.zeros(100),
                         ids.ravel(), looks=(100,), margin=margin, min_people=2)
    assert (result.decision, result.delta, result.ci) == ("reject", None, None)


@pytest.mark.parametrize("swap_within_person", [False, True])
def test_gate_rejects_zero_paired_variance(swap_within_person):
    ids = np.repeat(np.arange(40), 15)
    variant = np.tile([1, 0], 300)
    variant[1] = 1
    control = variant.copy()
    if swap_within_person:
        control[2:4] = control[2:4][::-1]
    result = replay_gate(variant, control, np.zeros(600), np.zeros(600), ids)
    assert (result.decision, result.delta, result.ci) == ("reject", None, None)


def test_gate_few_people_reports_fit_without_accepting():
    ids = np.repeat(np.arange(29), 10)
    y = np.tile([1, 0], 145)
    control = y.copy()
    control[11] = 1
    y[1] = 1
    zero = np.zeros(290)
    early = replay_gate(y, control, zero, zero, ids, looks=(290, 300))
    final = replay_gate(y, control, zero, zero, ids, looks=(290,))
    assert early.decision == "continue" and final.decision == "reject"
    assert early.delta == pytest.approx(logit(y.mean()) - logit(control.mean()))
    assert -0.43 < final.ci[0] < final.ci[1] < 0.43
    assert replay_gate(y, control, zero, zero, ids, looks=(290,), min_people=29).decision == "accept"


def test_gate_requires_effective_people_at_each_look():
    concentrated = np.r_[np.repeat(np.arange(30), 10), np.zeros(300, dtype=int)]
    balanced = np.repeat(np.arange(40), 15)
    y = np.tile([1, 0], 300)
    control = y.copy()
    control[21] = 1
    y[1] = 1
    ability = np.full(600, logit(y.mean()))
    difficulty = np.zeros(600)
    early = replay_gate(y[:400], control[:400], ability[:400], difficulty[:400], concentrated[:400])
    final = replay_gate(y, control, ability, difficulty, concentrated)
    assert (early.decision, early.n) == ("continue", 400)
    assert (final.decision, final.n) == ("reject", 600)
    assert -0.43 < early.ci[0] < early.ci[1] < 0.43
    assert -0.43 < final.ci[0] < final.ci[1] < 0.43
    assert replay_gate(y, control, ability, difficulty, balanced).decision == "accept"


@pytest.mark.parametrize("min_people", [1, 0, 30.0, True, None])
def test_gate_validates_min_people(min_people):
    with pytest.raises(ValueError, match="min_people"):
        replay_gate([], [], [], [], [], min_people=min_people)


def test_gate_propagates_shared_ability_variance():
    ids = np.tile(np.arange(100), 12)
    ability = np.tile(np.linspace(-0.5, 0.5, 100), 12)
    difficulty = np.zeros(1200)
    rng = np.random.default_rng(71)
    y = rng.random(1200) < expit(ability)
    control = rng.random(1200) < expit(ability)
    ability_se = np.linspace(0.3, 0.5, 1200)
    known = replay_gate(y, control, ability, difficulty, ids, looks=(1200,))
    uncertain = replay_gate(y, control, ability, difficulty, ids, looks=(1200,),
                            ability_se=ability_se)
    boundary = norm.isf(0.05)

    def shift(outcome, offset):
        return brentq(lambda d: np.sum(expit(offset + d) - outcome), -2, 2, xtol=1e-13)

    # Finite differences: how far delta moves when one person's ability moves by its SE.
    expected = ((known.ci[1] - known.delta) / boundary)**2
    for person in range(100):
        step = 1e-3 * ability_se * (ids == person)
        up, down = (shift(y, ability + s) - shift(control, ability + s) for s in (step, -step))
        expected += ((up - down) / 2e-3)**2
    assert uncertain.delta == pytest.approx(known.delta)
    assert (uncertain.ci[1] - uncertain.delta) / boundary == pytest.approx(np.sqrt(expected))
    assert uncertain.decision == "accept"


def test_gate_paired_delta_and_variance_by_hand():
    ids = [0, 0, 0, 1, 1, 2]
    variant = np.array([1, 0, 1, 1, 0, 1])
    control = np.array([0, 1, 0, 1, 1, 0])
    offset = logit([0.25]*3 + [0.75]*3)
    ability_se = np.array([0.2, 0.3, 0.4, 0.5, 0.6, 0.7])
    # Control has three successes and variant four: solve the two
    # fitted probability sums with the given offsets.
    r = (5 + np.sqrt(97)) / 6
    v1, v2 = r / (3 + r), 3*r / (1 + 3*r)
    iv = 3 * (v1*(1-v1) + v2*(1-v2))
    ip = 6 * 0.25 * 0.75
    scores = np.array([(2-3*v1)/iv - (1-3*0.25)/ip,
                       (1-2*v2)/iv - (2-2*0.75)/ip,
                       (1-v2)/iv - (0-0.75)/ip])
    a1 = v1*(1-v1)/iv - 1/6
    a2 = v2*(1-v2)/iv - 1/6
    variance = 1.5 * (scores @ scores)
    extra = (0.9*a1)**2 + (1.1*a2)**2 + (0.7*a2)**2
    boundary = norm.isf(0.05)
    for se, expected in [(None, variance), (ability_se, variance + extra)]:
        fit = replay_gate(variant, control, offset, np.zeros(6), ids,
                          looks=(6,), min_people=2, ability_se=se)
        assert fit.delta == pytest.approx(np.log(r))
        assert fit.ci == pytest.approx((np.log(r) - boundary*np.sqrt(expected),
                                        np.log(r) + boundary*np.sqrt(expected)))


@pytest.mark.parametrize("shift", [0, 0.8])
def test_gate_swapping_arms_mirrors_result(shift):
    rng = np.random.default_rng(559)
    ids = np.tile(np.arange(60), 10)
    ability = np.linspace(-0.5, 0.5, 600)
    difficulty = np.zeros(600)
    variant = rng.random(600) < expit(ability + shift)
    control = rng.random(600) < expit(ability)
    se = np.linspace(0.3, 0.5, 600)
    fit = replay_gate(variant, control, ability, difficulty, ids, ability_se=se)
    swapped = replay_gate(control, variant, ability, difficulty, ids, ability_se=se)
    assert (fit.decision, fit.look, fit.n) == (swapped.decision, swapped.look, swapped.n)
    assert swapped.delta == pytest.approx(-fit.delta)
    assert swapped.ci == pytest.approx((-fit.ci[1], -fit.ci[0]))


def test_gate_models_response_specific_ability_minus_difficulty():
    control = np.r_[np.tile([1, 0], 450), np.tile([1, 1, 1, 1, 0], 180)]
    outcomes = np.r_[np.tile([1]*5 + [0]*4, 100), np.tile([1]*5 + [0], 150)]
    offset = np.repeat(logit([0.5, 0.8]) - 0.2, 900)
    difficulty = np.linspace(-1, 1, len(offset))
    fit = replay_gate(outcomes, control, offset + difficulty, difficulty,
                      np.arange(len(offset)), looks=(1800,))
    assert fit.delta == pytest.approx(np.log(1.25))
    assert fit.decision == "accept"


def test_gate_replays_only_planned_pair_looks_and_stops_at_first_decision():
    y = np.tile([1, 0], 300)
    control = np.tile([1, 1, 0, 0], 150)
    ids = np.arange(len(y))
    zero = np.zeros(len(y))
    first = replay_gate(y[:200], control[:200], zero[:200], zero[:200], ids[:200])
    assert (first.decision, first.look, first.n) == ("continue", 1, 200)
    assert replay_gate(y[:399], control[:399], zero[:399], zero[:399], ids[:399]) == first
    assert replay_gate(y[:199], control[:199], zero[:199], zero[:199], ids[:199]).look == 0
    second = replay_gate(y[:400], control[:400], zero[:400], zero[:400], ids[:400])
    assert (second.decision, second.look, second.n) == ("accept", 2, 400)
    assert replay_gate(y, control, zero, zero, ids) == second
    futile = replay_gate(np.tile([1] + [0]*9, 60), control, zero, zero, ids)
    assert (futile.decision, futile.look, futile.n) == ("reject", 1, 200)
    assert futile.delta == pytest.approx(logit(0.1))
    clustered = replay_gate(np.repeat(y[:60], 10), np.repeat(control[:60], 10),
                            zero, zero, ids // 10, looks=(600,))
    assert clustered.ci[1] > second.ci[1]
    assert clustered.decision == "reject"
    assert replay_gate(y, control, zero, zero, ids, ability_se=zero + 0.3) == second


@pytest.mark.parametrize("bad", ["all_correct", "control_all_correct", "one_person", "nan",
                                 "nonbinary_variant", "nonbinary_control", "invalid_se", "negative_se"])
def test_gate_does_not_accept_degenerate_data(bad):
    ids = np.arange(600)
    y = np.tile([1, 0], 300)
    control = np.tile([1, 1, 0, 0], 150)
    ability = np.zeros(600)
    se = np.zeros(600)
    if bad == "all_correct":
        y[:] = 1
    elif bad == "control_all_correct":
        control[:] = 1
    elif bad == "one_person":
        ids[:] = 0
    elif bad == "nan":
        ability[0] = np.nan
    elif bad == "nonbinary_variant":
        y[0] = 2
    elif bad == "nonbinary_control":
        control[0] = 2
    elif bad == "invalid_se":
        se[0] = np.inf
    else:
        se[0] = -1
    early = replay_gate(y[:200], control[:200], ability[:200], np.zeros(200),
                        ids[:200], ability_se=se[:200])
    assert (early.decision, early.delta) == ("continue", None)
    final = replay_gate(y, control, ability, np.zeros(600), ids, ability_se=se)
    assert (final.decision, final.look, final.n, final.ci) == ("reject", 3, 600, None)


@pytest.mark.parametrize("index", range(6))
def test_gate_rejects_mismatched_pair_lengths(index):
    arrays = [[0, 1], [1, 0], [0, 0], [0, 0], [1, 2], [0, 0]]
    arrays[index] = arrays[index][:1]
    with pytest.raises(ValueError, match="same length"):
        replay_gate(*arrays[:5], ability_se=arrays[5])


def test_fast_staircase_matches_dispatcher(tmp_path):
    from app.tools.exercise_generator import ExerciseGenerator
    from dynamic_cache.cache_dispatcher import ACCURACY_WINDOW, BOUNDS, LEVEL_STEP, MIN_TRIALS, RULE_STEP, START_THETA, Dispatcher, Trial

    rng = np.random.default_rng(20)
    trials = 120
    correct = rng.random((6, trials)) < np.array([0, 1, 0.25, 0.65, 0.85, 0.95])[:, None]
    correct[0, -30:] = True
    correct[1, -30:] = False
    log = {f"u{user}": [] for user in range(len(correct))}
    actual = np.empty((len(correct), trials + 1))
    seeds = np.random.default_rng(23)
    dispatcher = Dispatcher(registry_dir=lambda: tmp_path, trials=lambda key, schema: log[key],
                            difficulty_rule=ExerciseGenerator.apply_85_percent_rule,
                            clock=lambda: 1798761600, seed_source=lambda: int(seeds.integers(2**32)),
                            background=False)
    try:
        for user, responses in enumerate(correct):
            key = f"u{user}"
            for t in range(trials + 1):
                served = dispatcher.next_task(key, schema_type="matrix", session_id="s", seq=t)
                actual[user, t] = served.theta
                if t < trials:
                    log[key].append(Trial(bool(responses[t]), f"2027-01-01T00:00:00+00:00|s|{served.task_id}|0"))
    finally:
        dispatcher.close()
    expected = staircase(correct, start_theta=START_THETA["matrix"], min_trials=MIN_TRIALS,
                         accuracy_window=ACCURACY_WINDOW, rule_step=RULE_STEP,
                         bounds=BOUNDS["matrix"], level_step=LEVEL_STEP, target_error=0.15)
    np.testing.assert_array_equal(actual, expected)
    assert actual[0, 90] == 0 and actual[0, -1] > 0
    assert actual[1, 90] == 1 and actual[1, -1] < 1


@pytest.mark.parametrize("response_dtype", [bool, np.float32])
def test_fast_staircase_float32_grid_matches_real_rule(response_dtype):
    from app.tools.exercise_generator import ExerciseGenerator
    from dynamic_cache.cache_dispatcher import BOUNDS, LEVEL_STEP, RULE_STEP, rule_step, theta_level

    starts = np.repeat(np.linspace(-0.02, 1.02, 10401, dtype=np.float32), 11)
    counts = np.tile(np.arange(11), len(starts) // 11)
    correct = (np.arange(10) < counts[:, None]).astype(response_dtype)
    actual = staircase(correct, start_theta=starts, min_trials=10, accuracy_window=10,
                       rule_step=RULE_STEP, bounds=BOUNDS["matrix"], level_step=LEVEL_STEP,
                       target_error=0.15)
    rule = ExerciseGenerator.apply_85_percent_rule
    expected = [theta_level("matrix", rule_step(rule, float(np.clip(start, 0, 1)), count / 10))
                for start, count in zip(starts, counts)]
    np.testing.assert_array_equal(actual[:, -1], expected)
