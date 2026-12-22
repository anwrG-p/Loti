"""Fixed-effect linear logistic test model on a logit scale."""

from dataclasses import dataclass

import numpy as np
from scipy.optimize import minimize
from scipy.special import expit

from . import _person_ids


class UnidentifiedError(ValueError):
    """The design or fitted information cannot resolve the radical effects."""


@dataclass(frozen=True)
class LLTMFit:
    eta: np.ndarray
    covariance: np.ndarray
    abilities: np.ndarray
    person_ids: np.ndarray

    @property
    def se(self):
        return np.sqrt(self.covariance.diagonal())

    def predict_difficulty(self, X):
        """Return X @ eta and its coefficient-uncertainty standard error."""
        X = np.asarray(X, dtype=float)
        variance = np.einsum("...i,ij,...j->...", X, self.covariance, X)
        return X @ self.eta, np.sqrt(np.maximum(variance, 0))


def fit_lltm(X, correct, person_ids, *, ability_sd=5.0, max_eta_se=10.0, min_responses=20):
    """Fit penalized Bernoulli likelihood with N(0, ability_sd²) abilities.

    IDs can identify people or person-blocks and must be homogeneous strings
    or integers. The ability prior sets the scale
    origin when X spans an intercept. Other effects need within-ID variation.
    Fitting one ability per ID incurs the usual incidental-parameter bias.
    In a simulation with true slope 1.2, estimates with 2, 5, 10, 20, 50 and
    100 responses per ID were 1.84, 1.42, 1.31, 1.28, 1.25 and 1.22. The bias
    is roughly n / (n - 1) and the reported SE (about .08 there) does not
    include it, so the default floor limits it to about 6%, not to zero.
    Every ID must have at least min_responses answers (default 20), or
    ValueError is raised. Callers must drop or merge short blocks themselves.
    Covariance is the inverse profiled penalized Hessian at the fit. Raises
    UnidentifiedError for rank failure or an eta SE above max_eta_se in the
    column-normalized units of the fit (logits at the column's largest
    absolute value).
    """
    X = np.asarray(X, dtype=float)
    y = np.asarray(correct, dtype=float)
    ids = _person_ids(person_ids)
    if (X.ndim != 2 or not all(X.shape) or y.shape != (len(X),) or ids.shape != y.shape
            or not np.isfinite(X).all() or not np.isin(y, (0, 1)).all()
            or not np.isfinite([ability_sd, max_eta_se]).all()
            or min(ability_sd, max_eta_se) <= 0):
        raise ValueError("expected finite design, binary outcomes, IDs and positive scales")
    ids, group = np.unique(ids, return_inverse=True)
    if (not isinstance(min_responses, (int, np.integer)) or isinstance(min_responses, bool)
            or min_responses < 2):
        raise ValueError("min_responses must be an integer of at least 2")
    if np.any(np.bincount(group) < min_responses):
        raise ValueError(f"every ID must have at least {min_responses} responses")
    groups, columns = len(ids), X.shape[1]

    # Fit in column-normalized units so rank and optimization are scale-free.
    scale = np.max(np.abs(X), axis=0)
    if np.any(scale == 0):
        raise UnidentifiedError("rank-deficient radical design")
    X = X / scale
    tol = max(X.shape) * np.finfo(float).eps * np.linalg.norm(X, ord=2)
    if np.linalg.matrix_rank(X, tol=tol) < columns:
        raise UnidentifiedError("rank-deficient radical design")

    def group_sum(values):
        return np.column_stack([np.bincount(group, weights=col) for col in values.T])

    centered = X - (group_sum(X) / np.bincount(group)[:, None])[group]
    if np.linalg.matrix_rank(np.column_stack((X, np.ones(len(X)))), tol=tol) == columns:
        centered = np.vstack((centered, X.mean(axis=0)))
    if np.linalg.matrix_rank(centered, tol=tol) < columns:
        raise UnidentifiedError("rank-deficient radical design after accounting for abilities")

    precision = 1 / ability_sd**2
    sign = 1 - 2*y

    def objective(params):
        eta, ability = params[:columns], params[columns:]
        z = ability[group] - X @ eta
        loss = np.logaddexp(0, sign*z).sum() + precision/2 * (ability @ ability)
        residual = sign * expit(sign*z)
        gradient = np.r_[-(X.T @ residual), np.bincount(group, weights=residual) + precision*ability]
        return loss, gradient

    fit = minimize(objective, np.zeros(columns + groups), jac=True, method="L-BFGS-B",
                   options={"ftol": 1e-13, "gtol": 1e-6, "maxiter": 2000})
    if not fit.success:
        raise RuntimeError(f"LLTM optimization failed: {fit.message}")
    eta, ability = fit.x[:columns], fit.x[columns:]
    z = ability[group] - X @ eta
    weights = expit(z) * expit(-z)
    # The residualized form avoids subtracting nearly equal information matrices.
    projection = group_sum(weights[:, None] * X) / (np.bincount(group, weights=weights) + precision)[:, None]
    residual = X - projection[group]
    information = residual.T @ (weights[:, None] * residual) + precision * (projection.T @ projection)
    if np.linalg.matrix_rank(information) < columns:
        raise UnidentifiedError("singular fitted information for eta")
    covariance = np.linalg.inv(information)
    se = np.sqrt(covariance.diagonal())
    if not np.isfinite(se).all() or np.any(se > max_eta_se):
        raise UnidentifiedError("standard errors are too large to identify eta")
    return LLTMFit(eta / scale, covariance / scale[:, None] / scale, ability, ids)
