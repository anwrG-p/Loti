"""The front-door docs make no claim the code does not back (Phase 0 honesty pass)."""

import re
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
DOCS = ["README.md", "docs/README.md", "docs/Loti_System_Whitepaper.md"]
# Each phrase described something that does not exist: fitted IRT, LayerNorm in the twin, striped
# locks, automated retention, verified production status, legal compliance, a variance-floor anchor.
# Test counts go stale with every commit, so the docs give none.
BANNED = (
    r"calibrated (item response|irt)|irt staircas|layernorm|production verified|100% art|striped|automated daily|calibrated conformal|automated 30-day"
    r"|(full|guarantees?) (gdpr )?compliance|production-ready|completely offline|\d,\d{3}\+ [^\n]*tests|\d+ test files|14 canonical"
    r"|weighs all five|gamma - \\text\{Var\}|(Clarification|Verification|Iteration|Autonomy|Responsible Use) \(\$\d+"
)


@pytest.mark.parametrize("doc", DOCS)
def test_no_unbacked_claims(doc):
    text = (ROOT / doc).read_text(encoding="utf-8")
    assert re.findall(BANNED, text, re.I) == []
