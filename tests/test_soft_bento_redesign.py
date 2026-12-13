"""Soft bento redesign: palette, tiles, case bento figures and the risk gauge."""

from __future__ import annotations

import re

from app.ui.components import risk_gauge_html
from app.ui.theme import _STYLESHEET, THEME_PALETTES, _variables
from app.ui.viewmodels import RISK_BANDS, bento_figures


def _ctx(doc_values=None, foir=32.2, foir_doc=54.3):
    return {
        "eligibility": {
            "post_loan_dti_ratio": foir,
            "documentary_post_loan_dti_ratio": foir_doc,
        },
        "risk": {"documentary_basis": {"documentary_values": doc_values or {}}},
    }


RECORD = {"monthly_income": 125000, "existing_emi": 8000, "bank_balance": 420000}
DOCS = {"monthly_income": 98000, "existing_emi": 21000, "bank_balance": 145000}


def test_palettes_share_keys_and_primary_text_contrasts():
    assert set(THEME_PALETTES["light"]) == set(THEME_PALETTES["dark"])
    # Ocean, from the Loan Officer Dashboard mockups.
    assert THEME_PALETTES["light"]["bg"] == "#F3F5F8"
    assert THEME_PALETTES["light"]["primary"] == "#2453C9"
    assert THEME_PALETTES["light"]["on_primary"] == "#FFFFFF"
    assert THEME_PALETTES["light"]["sidebar_bg"] == "#0F1B33"
    # Dark mode's primary is a light ocean blue, so its button text must be dark.
    assert THEME_PALETTES["dark"]["on_primary"] == "#14181F"
    css = _variables(THEME_PALETTES["dark"])
    for name in ("on-primary", "accent", "hero-bg", "hero-text", "peach", "sidebar-bg"):
        assert f"--bank-{name}:" in css


def test_no_hard_coded_white_text_on_primary_buttons():
    assert "color: #fff" not in _STYLESHEET
    assert "var(--bank-on-primary)" in _STYLESHEET


def test_bordered_containers_are_tiles_keyed_on_the_marker():
    assert ".bento-mark" in _STYLESHEET
    assert "display: none !important" in _STYLESHEET


def test_bento_figures_lead_with_documents_and_list_only_differences():
    fig = bento_figures(RECORD, _ctx(DOCS))
    foir = fig["foir"]
    assert foir["value"] == 54.3 and foir["on_documents"] and foir["form"] == 32.2
    assert foir["cap"] == 60.0 and not foir["over_cap"]
    labels = [row["label"] for row in fig["compare"]]
    assert labels == ["Monthly income", "Existing EMIs", "Bank balance"]
    income, emi, balance = fig["compare"]
    assert income["delta"] == "−21.6%" and income["form_pct"] == 100.0
    assert emi["delta"] == "+₹13,000" and emi["doc_pct"] == 100.0
    assert balance["delta"] == "−65.5%"


def test_bento_figures_without_documents():
    fig = bento_figures(RECORD, _ctx(foir_doc=None))
    assert fig["compare"] == []
    assert fig["foir"]["value"] == 32.2 and not fig["foir"]["on_documents"]
    assert bento_figures(RECORD, None) == {"foir": None, "compare": []}


def test_foir_over_cap_is_flagged():
    fig = bento_figures(RECORD, _ctx(DOCS, foir=40.0, foir_doc=71.0))
    assert fig["foir"]["over_cap"] is True


def test_risk_gauge_places_the_needle_by_score():
    assert [b[2] for b in RISK_BANDS] == ["Low", "Medium", "Borderline", "High"]
    low = risk_gauge_html(10.0, "Low")
    high = risk_gauge_html(90.0, "High")

    def needle_x(markup):
        return float(re.search(r'<line x1="120" y1="120" x2="([\d.]+)"', markup)[1])

    assert needle_x(low) < 120 < needle_x(high)
    assert "Risk score 10.0 out of 100, Low" in low
    empty = risk_gauge_html(None, "", "Not evaluated")
    assert "<line" not in empty and "Not evaluated" in empty


def test_summary_parts_splits_verdict_and_points():
    from app.ui.viewmodels import summary_parts

    bulleted = (
        "Manual review: the documents contradict three financial figures.\n"
        "- Eligible on both figure sets; risk Medium 51.3 on the documents.\n"
        "- Income, existing EMIs and balance differ.\n"
        "- Verify salary slips and the second loan."
    )
    verdict, points = summary_parts(bulleted)
    assert verdict.startswith("Manual review")
    assert len(points) == 3 and points[2].startswith("Verify")
    older = "Manual review is advised. Risk is Medium 51.3. Income differs. Check EMIs. Extra."
    verdict, points = summary_parts(older)
    assert verdict == "Manual review is advised."
    assert points == ["Risk is Medium 51.3.", "Income differs.", "Check EMIs."]
    assert summary_parts("") == ("", [])


def test_policy_and_documentary_lines_are_short():
    from app.ui.components import risk_explanation_rows

    line = risk_explanation_rows(
        {
            "documentary_basis": {
                "risk_category": "MEDIUM",
                "risk_score": 51.3,
                "score_delta": 18.3,
                "substituted_fields": {"monthly_income": "slip"},
            }
        }
    )["documentary_line"]
    assert (
        line
        == "Document score MEDIUM 51.3 (+18.3 vs form), using the documents' monthly income."
    )
