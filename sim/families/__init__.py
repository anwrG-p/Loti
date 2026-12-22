"""Response families: P(correct | true ability, served item). F1 tunes; F2 is held out (CONTRACT.md)."""

from __future__ import annotations

import hashlib
import re
from collections.abc import Callable
from pathlib import Path

from . import f1


def _held_out_probability(ability: float, radicals: dict, task_id: str) -> float:
    from . import f2

    return f2.p_correct(ability, radicals, task_id)


FAMILIES: dict[str, Callable[[float, dict, str], float]] = {"f1": f1.p_correct, "f2": _held_out_probability}
HELD_OUT = {"f2": Path(__file__).with_name("f2.py")}
SEAL = Path(__file__).with_name("HELDOUT.sha256")
PREREGISTRATION = Path(__file__).parents[1] / "PREREGISTRATION.md"


def response_family(name: str) -> Callable[[float, dict, str], float]:
    """The family's P(correct). A held-out family runs only once the pre-registration is filed (a
    `Filed: <url>` line in PREREGISTRATION.md; a draft has none) and only if its file is unchanged."""
    if name in HELD_OUT:
        text = PREREGISTRATION.read_text(encoding="utf-8") if PREREGISTRATION.is_file() else ""
        if not re.search(r"^Filed: https?://\S+\s*$", text, re.MULTILINE):
            raise PermissionError(f"family {name} is held out: file the pre-registration first ({PREREGISTRATION})")
        # CRLF-normalised, so a Windows checkout hashes like CI's.
        if hashlib.sha256(HELD_OUT[name].read_bytes().replace(b"\r\n", b"\n")).hexdigest() != SEAL.read_text().strip():
            raise PermissionError(f"family {name} no longer matches {SEAL.name}")
    return FAMILIES[name]
