"""Group-sequential equivalence test for paired template and procedural items."""

from dataclasses import dataclass
from functools import lru_cache

import numpy as np
from scipy.optimize import brentq
from scipy.special import expit, logit, ndtr, roots_legendre
from scipy.stats import norm

from . import _person_ids


@dataclass(frozen=True)
class GateResult:
    decision: str
    look: int
    n: int
    delta: float | None = None
    ci: tuple[float, float] | None = None


@lru_cache(maxsize=32)
def _boundaries(looks, alpha):
    """Lan and DeMets (1983), doi:10.1093/biomet/70.3.659, spending α₁."""
    fractions = np.array([int(n) / int(looks[-1]) for n in looks])
    if fractions[0] <= 0 or np.any(np.diff(fractions) <= 0):
        raise ValueError("look fractions must be positive and distinct")
    spending = 2 * norm.sf(norm.isf(alpha / 2) / np.sqrt(fractions))
    spending[-1] = alpha
    correlations = np.sqrt(fractions[:-1] / fractions[1:])
    spreads = np.sqrt(1 - correlations**2)
    # Resolve the narrowest Gaussian transition when looks are close together.
    if np.any(~np.isfinite(spreads)) or np.any(spreads < 24 / 1024):
        raise ValueError("looks are too close for supported quadrature order (1024)")
    order = max(96, int(np.ceil(24 / min(spreads, default=1))))
    nodes, weights = roots_legendre(order)
    boundaries = [norm.isf(spending[0])]
    grid = mass = None
    for i, (rho, spread) in enumerate(zip(correlations, spreads)):
        bound = boundaries[-1]
        # shortcut: truncate normal tails at ±12, revisit for extreme alpha levels.
        width = (min(bound, 12) + 12) / 2
        next_grid = -12 + width * (1 + nodes)
        density = norm.pdf(next_grid) if i == 0 else (
            norm.pdf((next_grid[:, None] - correlations[i-1]*grid) / spreads[i-1]) @ mass / spreads[i-1]
        )
        grid, mass = next_grid, width * weights * density
        increment = spending[i+1] - spending[i]
        if increment == 0:
            boundaries.append(np.inf)
        else:
            def crossing(z):
                return mass @ ndtr((rho*grid - z) / spread) - increment

            upper = max(12, norm.isf(increment) + 1)
            boundaries.append(brentq(crossing, -12, upper))
    return tuple(boundaries)


def _offset_fit(y, offset, group):
    if (not np.isin(y, (0, 1)).all() or np.all(y == y[0])
            or not np.isfinite(offset).all()):
        return None
    g = int(group.max()) + 1
    if g < 2:
        return None
    center = logit(y.mean())
    xtol = 2e-12
    delta = brentq(lambda d: np.sum(expit(offset + d) - y),
                   center - offset.max() - 1, center - offset.min() + 1, xtol=xtol)
    z = offset + delta
    weights = expit(z) * expit(-z)
    information = weights.sum()
    scores = np.bincount(group, weights=y - expit(z))
    eps = np.finfo(float).eps
    # The logistic derivative is at most 1/4; include root and summation error.
    score_tol = abs(scores.sum()) + len(y) * ((xtol + 4*eps*abs(delta))/4 + eps)
    if information <= eps or np.linalg.norm(scores) <= score_tol:
        return None
    return delta, scores / information, weights / information, score_tol / information


def _paired_fit(variant, control, offset, group, ability_se):
    if not np.isfinite(ability_se).all() or np.any(ability_se < 0):
        return None
    v = _offset_fit(variant, offset, group)
    p = _offset_fit(control, offset, group)
    if v is None or p is None:
        return None
    delta_v, scores_v, a_v, tol_v = v
    delta_p, scores_p, a_p, tol_p = p
    scores = scores_v - scores_p
    if np.linalg.norm(scores) <= tol_v + tol_p:
        return None
    g = len(scores)
    variance = g / (g - 1) * (scores @ scores)
    person_error = np.bincount(group, weights=(a_v - a_p) * ability_se)
    return delta_v - delta_p, np.sqrt(variance + person_error @ person_error)


def replay_gate(variant_correct, control_correct, ability, difficulty, person_ids, *,
                ability_se=None, looks=(200, 400, 600), alpha=0.05, margin=0.43, min_people=40):
    """Replay fixed prefixes and return the first stop or latest completed look.

    Delta is the marginal variant-minus-procedural shift among the learners
    served: the difference between logit shifts matching each arm's average
    accuracy. Each row is a complete pair from the same person, difficulty
    cell and pre-response ability estimate. Randomise which item comes first
    and never selectively drop half a pair.
    The two one-sided tests use a common Wald interval with a paired
    person-cluster sandwich SE. Ability SEs are shared within person and
    independent between people; propagate the difference of arm derivatives.
    This can double count ability noise already in the sandwich. An offset
    error common to every row cancels; one that varies between rows does not.

    IDs must be homogeneous strings or integers. At each look the effective
    number of people, n² / sum(n_person²), must be at least min_people for
    acceptance or early futility. It equals the distinct count when all
    people answer equally often. The default 40 is a floor, not a guarantee:
    a small group of people who all fail the variant may be missing from the
    sample. With such a group at the margin (5% to 7% of people, p=.85 or .9)
    false acceptance was 6.6% to 8.2% at 30 people and at most 6% from 40.
    People must be recruited independently and represent the learners served.
    Futility means the interval lies wholly outside equivalence, or the final
    look did not accept.

    The Lan–DeMets boundaries integrate correlated Gaussian looks with
    canonical covariance and sample fraction n / max(looks). This approximates
    information time when information accrues proportionally to pairs
    and score increments are asymptotically independent across looks. A
    sandwich SE alone cannot guarantee that for repeated IDs across looks.
    Control is approximate for discrete outcomes and finite clusters. In
    simulations of 600 pairs (2,000 replicates per cell; p=.85, or .75 with a
    person-specific variant effect; ability error SD 0 to .5; 30 to 600 people)
    false acceptance at a marginal shift of ±.43 was 4.3% to 5.8% against a
    nominal 5%, and acceptance at zero shift was 64% to 81%. A shift of ±.43 for
    each person averages to a smaller marginal one, so it is accepted more often.
    The caller must pass each pair once, in the order the pairs were completed,
    from one template version, and never restart a rejected gate: a repeated or
    reordered replay can manufacture acceptance and cannot be detected here.
    Looks and n count pairs. Look numbers are one-based. Before the first
    look both look and n are zero.
    """
    looks = tuple(looks)
    if (not looks or any(not isinstance(n, (int, np.integer)) for n in looks)
            or any(n <= prev for n, prev in zip(looks, (0,) + looks[:-1]))
            or not 0 < alpha < 0.5 or not np.isfinite(margin) or margin <= 0):
        raise ValueError("expected increasing positive looks, alpha in (0, .5) and a positive margin")
    if (not isinstance(min_people, (int, np.integer)) or isinstance(min_people, bool)
            or min_people < 2):
        raise ValueError("min_people must be an integer of at least 2")
    if any(np.ma.is_masked(a) for a in (variant_correct, control_correct, ability, difficulty,
                                        person_ids, ability_se)):
        raise ValueError("masked entries are missing answers: pass complete pairs only")
    y = np.asarray(variant_correct, dtype=float)
    control = np.asarray(control_correct, dtype=float)
    ability = np.asarray(ability, dtype=float)
    difficulty = np.asarray(difficulty, dtype=float)
    ids = _person_ids(person_ids)
    ability_se = np.zeros_like(y) if ability_se is None else np.asarray(ability_se, dtype=float)
    if y.ndim != 1 or any(a.shape != y.shape for a in (control, ability, difficulty, ids, ability_se)):
        raise ValueError("response arrays must be one-dimensional and the same length")
    with np.errstate(over="ignore", invalid="ignore"):
        offset = ability - difficulty

    result = GateResult("continue", 0, 0)
    for look, (n, boundary) in enumerate(zip(looks, _boundaries(looks, alpha)), 1):
        if len(y) < n:
            break
        decision = "reject" if look == len(looks) else "continue"
        _, group, counts = np.unique(ids[:n], return_inverse=True, return_counts=True)
        fit = _paired_fit(y[:n], control[:n], offset[:n], group, ability_se[:n])
        if fit is None:
            result = GateResult(decision, look, n)
        else:
            delta, se = fit
            low, high = delta - boundary*se, delta + boundary*se
            if int(n)**2 >= int(min_people) * sum(int(count)**2 for count in counts):
                if -margin < low and high < margin:
                    decision = "accept"
                elif high < -margin or low > margin:
                    decision = "reject"
            result = GateResult(decision, look, n, delta, (low, high))
        if decision != "continue":
            break
    return result
