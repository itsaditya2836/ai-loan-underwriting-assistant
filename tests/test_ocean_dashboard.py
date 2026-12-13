"""Ocean restyle: palette, Home board pieces, case stages, Risk-o-meter and
the monthly-income breakdown."""

from __future__ import annotations

from app.ui.components import (
    attention_row_html,
    board_card_html,
    glance_html,
    risk_gauge_html,
)
from app.ui.theme import _STYLESHEET, THEME_PALETTES, _variables
from app.ui.viewmodels import foir_breakdown
from app.ui.views_portfolio import _case_stage


def test_dark_mode_is_graphite_with_new_tokens():
    assert THEME_PALETTES["dark"]["bg"] == "#3A3D43"
    for theme in ("light", "dark"):
        css = _variables(THEME_PALETTES[theme])
        for name in ("badge", "toggle-on", "toggle-off"):
            assert f"--bank-{name}:" in css
    assert "st-key-home_quick" in _STYLESHEET and ".risk-legend" in _STYLESHEET


def test_case_stage_follows_the_case():
    assert _case_stage(None, "", None)[:2] == ("Not evaluated", 1)
    assert _case_stage(None, "running", None)[0] == "Evaluating"
    assert _case_stage(None, "awaiting_human_review", None)[0] == "With underwriter"
    assert _case_stage({"pipeline_status": "FAILED"}, "", None)[0] == "Needs attention"
    run = {"pipeline_status": "SUCCESS", "documents_missing_count": 0}
    assert _case_stage(run, "", None)[:2] == ("With underwriter", 3)
    assert _case_stage(run, "", "APPROVED") == ("Decided", 5, "Closed · approved")
    assert _case_stage(run, "", "REJECT")[2] == "Closed · rejected"


def test_risk_o_meter_highlights_the_band_and_legend():
    html = risk_gauge_html(51.3, "Medium", "On documents")
    assert "Medium<small> · 51.3 / 100</small>" in html
    assert '<span class="on">' in html and html.count("<path") == 4
    assert "Not scored yet" in risk_gauge_html(None, "", "Evaluating…")


def test_foir_breakdown_uses_documents_and_recomputes_capacity():
    record = {
        "monthly_income": 125000,
        "existing_emi": 8000,
        "loan_amount": 1500000,
        "loan_tenure": 60,
    }
    ctx = {
        "risk": {
            "documentary_basis": {
                "documentary_values": {"monthly_income": 98000, "existing_emi": 21000}
            }
        },
        "eligibility": {"max_eligible_amount": 3117163.42},
    }
    out = foir_breakdown(record, ctx)
    assert out["on_documents"] and out["income"] == 98000
    labels = [seg["label"] for seg in out["segments"]]
    assert labels == ["Existing EMIs", "New EMI", "Left after EMIs"]
    assert round(out["segments"][1]["value"]) == 32241
    # The form-based policy capacity is replaced by one on the document figures.
    assert 1_700_000 < out["capacity"] < 1_800_000 and not out["over_capacity"]
    short = foir_breakdown({**record, "loan_amount": 5000000}, ctx)
    assert short["short"] and short["over_capacity"]
    assert short["segments"][2]["text"].startswith("−")
    assert foir_breakdown({}, None) is None


def test_home_fragments_escape_user_text():
    row = attention_row_html("<b>x</b>", "APP1", "Workflow Failed", "why")
    assert "&lt;b&gt;x&lt;/b&gt;" in row and "tone-danger" in row
    card = board_card_html(
        "Priya", "APP9605", "₹15,00,000", 60, "AI: Approve", "success"
    )
    assert "₹15,00,000 · 60 months" in card
    assert "At a glance" in glance_html([("Applications", 8, "8 submitted")])
