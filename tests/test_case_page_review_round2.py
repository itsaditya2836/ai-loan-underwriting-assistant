"""Second live review of the case page: stale strengths, aligned factors,
grouped findings, bento spacing and the sidebar."""

from app.ui.viewmodels import (
    credited_positive_factors,
    factor_rows,
    group_findings,
)

_DOC = {
    "risk_category": "MEDIUM",
    "risk_score": 51.3,
    "tier_worse": True,
    "substituted_fields": {
        "monthly_income": "slip",
        "existing_emi": "stmt",
        "bank_balance": "stmt",
        "credit_score": "median",
    },
}


def test_stale_run_drops_strengths_the_documents_contradict():
    ctx = {
        "risk": {"documentary_basis": _DOC},
        "positive_factors": [
            "All profile eligibility criteria satisfied.",
            "Repayment risk tier assessed as LOW (Score: 33.0/100).",
            "Protective: Prime credit score (790) demonstrates discipline.",
            "Protective: High monthly earnings (INR 125,000.00) provides cash flow.",
            "Protective: Robust liquidity cushion (INR 420,000.00) covers 10 months.",
            "Protective: Conservative loan-to-annual-income exposure (1.00x).",
            "Protective: Comfortable net disposable income (INR 54,759.15).",
            "Protective: Established career tenure (8.0 years).",
        ],
    }
    out = credited_positive_factors(ctx)
    assert not any("125,000" in f or "420,000" in f for f in out)
    assert not any("loan-to-annual" in f or "disposable" in f for f in out)
    assert any(f.startswith("Protective: Prime credit score") for f in out)
    assert any("career tenure" in f for f in out)
    tier = next(f for f in out if f.startswith("Repayment risk tier"))
    assert "on the form figures (Score: 33.0/100)" in tier
    assert tier.endswith("on the document figures it is MEDIUM (51.3/100).")


def test_factors_untouched_when_documents_agree():
    ctx = {"positive_factors": ["Protective: High monthly earnings (INR 1)."]}
    assert credited_positive_factors(ctx) == ctx["positive_factors"]


def test_factor_rows_pairs_and_merges_blocking_duplicates():
    neg = ["Risk factor: income unconfirmed.", "Cross-document discrepancy (A): x."]
    blk = ["Cross-document discrepancy (A): x.", "Eligibility screen passed; review."]
    view = factor_rows(["a", "b", "c"], neg, blk)
    assert view["adverse"] == 3 and view["blocking"] == 2
    assert view["rows"][0] == ("a", ("Cross-document discrepancy (A): x.", True))
    assert view["rows"][1] == ("b", ("Risk factor: income unconfirmed.", False))
    assert view["rows"][2] == ("c", ("Eligibility screen passed; review.", True))


def test_findings_are_grouped_with_one_line_summaries():
    groups = group_findings(
        [
            "Cross-document discrepancy detected (ANOM-INC-001): income exceeds salary.",
            "Declared EMI (8,000.00) diverges from extracted records.",
            "Declared bank balance (420,000.00) diverges from extracted records.",
            "Is the 125,000 figure a cumulative or monthly amount?",
            "Does the 21,000 include additional charges?",
            "Self-declared only, no independent document: credit_score, employment_years.",
            "Supporting documentary evidence UNAVAILABLE for address, dob.",
            "Specialist stages requiring completion/review: verification.",
        ]
    )
    by = {g["key"]: g for g in groups}
    assert [g["key"] for g in groups] == ["mismatch", "questions", "gaps", "other"]
    assert len(by["mismatch"]["items"]) == 3
    assert (
        "income" in by["mismatch"]["summary"]
        and "bank balance" in by["mismatch"]["summary"]
    )
    assert by["questions"]["summary"].startswith("2 questions")
    assert by["gaps"]["summary"] == (
        "Not backed by any document: credit score, employment years, address, date of birth."
    )


def test_bento_rows_and_sidebar_css():
    from app.ui.theme import _STYLESHEET as css

    assert (
        '.st-key-case_decision_summary [data-testid="stMarkdownContainer"] { margin-bottom: 0 !important'
        in css
    )
    assert 'label[data-testid="stRadioOption"] { width: 100% !important' in css
    assert (
        ".factor-grid { display: grid; grid-template-columns: minmax(0, 1fr) minmax(0, 1fr)"
        in css
    )


def test_collapsed_sidebar_takes_no_width_and_hero_follows_the_verdict():
    from app.ui.theme import _STYLESHEET as css
    from app.ui.theme import THEME_PALETTES

    assert (
        '[data-testid="stSidebar"][aria-expanded="false"] { min-width: 0 !important'
        in css
    )
    assert "min-width: 248px !important; max-width: 248px !important;\n}" not in css
    for tone in ("success", "warning", "danger", "neutral"):
        assert f".bento-hero.tone-{tone}" in css or tone == "neutral"
        for pal in THEME_PALETTES.values():
            assert pal[f"hero_tone_{tone}"]
