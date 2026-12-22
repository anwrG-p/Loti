"""Response families: P(correct | true ability, served item). F1 tunes; F2 is held out (CONTRACT.md)."""

from __future__ import annotations

from collections.abc import Callable

from . import f1, f2

FAMILIES: dict[str, Callable[[float, dict, str], float]] = {"f1": f1.p_correct, "f2": f2.p_correct}
