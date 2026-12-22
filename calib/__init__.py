"""Array-based calibration for binary responses."""

import numpy as np


def _person_ids(person_ids):
    ids = np.asarray(person_ids, dtype=object)
    if ids.ndim != 1 or not (
        all(isinstance(person, str) for person in ids)
        or all(isinstance(person, (int, np.integer)) and not isinstance(person, bool) for person in ids)
    ):
        raise ValueError("person IDs must be all strings or all integers")
    return ids
