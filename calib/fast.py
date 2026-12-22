"""Batch matrix staircase with one response per user per trial."""

import numpy as np


def staircase(correct, *, start_theta, min_trials, accuracy_window, rule_step,
              bounds, level_step, target_error):
    """Return served levels, including the initial level and the next after each response.

    Rows are users and columns are trials. Assumes the dispatcher is called
    between responses and uses the matrix rule on b = 5 * theta - 2.5.
    """
    correct = np.asarray(correct)
    if correct.ndim != 2 or not np.isin(correct, (0, 1)).all():
        raise ValueError("expected a binary user-by-trial array")
    if min_trials < 1 or accuracy_window < 1 or level_step <= 0 or not 0 <= target_error <= 1:
        raise ValueError("expected positive trial counts and level step, target error in [0, 1]")

    users, trials = correct.shape
    theta = np.clip(np.broadcast_to(np.asarray(start_theta, dtype=float), (users,)), *bounds)
    unsnapped = np.broadcast_to(theta[:, None], (users, trials + 1)).copy()
    for stop in range(min_trials, trials + 1, min_trials):
        accuracy = correct[:, max(stop - min_trials, stop - accuracy_window):stop].mean(axis=1, dtype=np.float64)
        b = np.clip(5*theta - 2.5 + (target_error - (1 - accuracy))*rule_step*2, -2.5, 2.5)
        rounded = np.round(b, 3)
        # Python and NumPy can round decimal half-ties differently.
        ties = np.flatnonzero(np.abs(b*1000 - np.rint(b*1000)) == 0.5)
        rounded[ties] = [round(float(b[i]), 3) for i in ties]
        theta = np.clip((rounded + 2.5) / 5, *bounds)
        unsnapped[:, stop:stop + min_trials] = theta[:, None]
    return np.clip(np.round(np.rint(unsnapped / level_step) * level_step, 4), *bounds)
