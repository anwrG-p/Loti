"""The front-door docs make no claim the code does not back (Phase 0 honesty pass)."""

import re
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
DOCS = ["README.md", "docs/README.md", "docs/Loti_System_Whitepaper.md"]
# Each phrase described something that does not exist: fitted IRT, LayerNorm in the twin, striped
# locks, automated retention, verified production status, legal compliance percentages.
BANNED = r"calibrated (item response|irt)|irt staircas|layernorm|production verified|100% art|striped|automated daily|calibrated conformal|automated 30-day"


@pytest.mark.parametrize("doc", DOCS)
def test_no_unbacked_claims(doc):
    text = (ROOT / doc).read_text(encoding="utf-8")
    assert re.findall(BANNED, text, re.I) == []
