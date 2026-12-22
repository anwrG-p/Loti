"""Online Elo on the logistic scale for people and difficulty cells."""

import numpy as np
from scipy.special import expit


class Elo:
    """Start from 1-D ability and difficulty arrays indexed by person and cell.

    Each update adds K * (correct - expected) to ability and subtracts it
    from difficulty. Each rating has K = k / sqrt(1 + decay * prior_updates).
    Anchored cells keep their supplied difficulty in every chain.

    With parallel=True, use two person and two cell rating arrays, as in
    Bolsinova et al. (2025, doi:10.1111/bmsp.12395). For a person's first
    response select from chain 1 and update chain 0, then swap roles after
    each response for that person. Use selection_gap() for selection and
    update() once for the chosen cell. The residual uses only the update
    chain's ratings. The split keeps the current selection ratings out of
    the update formula. Each chain still learns from cells chosen by the
    other chain. For reporting, average the two rows of each rating array.
    """

    def __init__(self, abilities, difficulties, *, k=0.4, decay=0.01, anchors=None, parallel=False):
        abilities = np.asarray(abilities, dtype=float)
        difficulties = np.asarray(difficulties, dtype=float)
        if (abilities.ndim != 1 or difficulties.ndim != 1 or not len(abilities) or not len(difficulties)
                or not np.isfinite(abilities).all() or not np.isfinite(difficulties).all()
                or not np.isfinite([k, decay]).all() or k <= 0 or decay < 0):
            raise ValueError("expected finite rating vectors, positive k and nonnegative decay")
        self.anchors = np.zeros(difficulties.shape, dtype=bool) if anchors is None else np.array(anchors, dtype=bool)
        if self.anchors.shape != difficulties.shape:
            raise ValueError("anchors must be a mask with one entry per cell")
        self.chains = 2 if parallel else 1
        self.abilities = np.tile(abilities, (self.chains, 1))
        self.difficulties = np.tile(difficulties, (self.chains, 1))
        self._responses = np.zeros(len(abilities), dtype=int)
        self._cell_updates = np.zeros(self.difficulties.shape, dtype=int)
        self.k, self.decay = k, decay

    def selection_gap(self, person):
        """Ability minus each difficulty in the chain used for selection."""
        chain = (self._responses[person] + 1) % self.chains
        return self.abilities[chain, person] - self.difficulties[chain]

    def update(self, person, cell, correct):
        if correct not in (0, 1):
            raise ValueError("correct must be binary")
        n = self._responses[person]
        chain = n % self.chains
        gap = self.abilities[chain, person] - self.difficulties[chain, cell]
        step = self.k * (correct - expit(gap))
        self.abilities[chain, person] += step / np.sqrt(1 + self.decay * (n // self.chains))
        if not self.anchors[cell]:
            count = self._cell_updates[chain, cell]
            self.difficulties[chain, cell] -= step / np.sqrt(1 + self.decay * count)
            self._cell_updates[chain, cell] += 1
        self._responses[person] += 1
