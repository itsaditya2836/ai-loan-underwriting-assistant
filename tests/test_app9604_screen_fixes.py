"""APP9604 live test: progress panel, AI case summary and the eight screen fixes.

The decision was right (REJECT); these tests pin the display and wording
changes made after the review of Aditya's screenshots.
"""

from __future__ import annotations

from types import SimpleNamespace
from unittest.mock import MagicMock

from app.agents.decision_agent import UnderwritingDecisionAgent
from app.agents.risk_agent import CreditRiskAgent
from app.api.workflow_summaries import _advisory_call_status
from app.document_processing.field_comparator import FieldComparator
from app.fraud.rules import name_spelling_variant
from app.llm.schemas import AdvisoryCallAudit, SpecialistProviderRoute
from app.schemas.applicant import RiskResult
from app.ui.api_client import ApiClientError
from app.ui.viewmodels import (
    ai_advisory_note,
    ai_summary_view,
    applicant_facts,
    eligibility_subtitle,
    evaluation_progress,
    flag_summary,
)
from app.ui.workflow_progress import workflow_error_message
from tests.test_hybrid_agents_part3 import (
    _base_state,
    _make_gemini_response,
    _mock_provider_manager,
    _run_upstream_specialists,
    _sample_applicant,
)

# --- progress panel -------------------------------------------------------


def test_progress_marks_finished_running_and_waiting_steps():
    rows = dict(
        evaluation_progress(
            {
                "document_intake": "completed",
                "extraction_evaluation": "completed",
                "verification": "requires_review",
                "fraud_investigation": "failed",
            }
        )
    )
    assert rows["Reading the documents"] == "done"
    assert rows["Cross-checking the documents against the form"] == "done"
    assert rows["Screening for anomalies"] == "failed"
    assert rows["Analysing income and obligations"] == "running"
    assert rows["Writing the recommendation"] == "todo"


def test_progress_before_the_thread_exists_starts_at_step_one():
    rows = evaluation_progress({})
    assert rows[0][1] == "running" and all(s == "todo" for _, s in rows[1:])


def test_api_failures_get_plain_messages():
    down = workflow_error_message(ApiClientError("x", kind="connection_error"))
    assert "not reachable" in down[0] and "nothing was evaluated" in down[1]
    crash = workflow_error_message(
        ApiClientError("Internal error", status_code=500, kind="server_error")
    )
    assert crash[0] == "The evaluation failed on the server"
    assert "No recommendation was recorded" in crash[1]


# --- AI advisory status and summary ----------------------------------------


def _meta(valid=True, error_code=None, call=True):
    return SimpleNamespace(
        advisory_call=(
            AdvisoryCallAudit(
                requested=SpecialistProviderRoute(provider="groq", model="m"),
                structured_output_valid=valid,
                degraded=not valid,
            )
            if call
            else None
        ),
        error_code=error_code,
    )


def test_advisory_call_status_covers_answered_failed_and_none():
    assert _advisory_call_status(_meta()) == "ANSWERED"
    assert _advisory_call_status(_meta(valid=False)) == "FAILED"
    assert _advisory_call_status(_meta(call=False, error_code="RATE_LIMIT")) == "FAILED"
    assert _advisory_call_status(_meta(call=False)) is None


def test_advisory_note_says_the_decision_is_unaffected_by_ai_failures():
    details = {
        "verification": {"llm_status": "ANSWERED", "llm_model": "gpt-oss-20b"},
        "credit_risk": {
            "llm_status": "FAILED",
            "agent_name": "Credit Risk Agent",
        },
        "document_intake": {"llm_status": None},
    }
    text, tone = ai_advisory_note(details)
    assert tone == "warn" and "1 of 2 agents" in text and "unaffected" in text
    ok, tone = ai_advisory_note({"verification": details["verification"]})
    assert tone == "ok" and "gpt-oss-20b" in ok
    assert ai_advisory_note({"document_intake": {"llm_status": None}}) is None


def test_ai_summary_view_explains_every_missing_summary():
    text, caption = ai_summary_view(
        {
            "ai_case_summary": "Reject: three policy rules fail.",
            "ai_case_summary_status": "GENERATED",
            "ai_case_summary_model": "openai/gpt-oss-20b",
        }
    )
    assert text.startswith("Reject") and "openai/gpt-oss-20b" in caption
    for status, phrase in (
        ("DISABLED", "off"),
        ("UNAVAILABLE", "did not return"),
        ("WITHHELD", "withheld"),
        (None, "Re-run"),
    ):
        text, caption = ai_summary_view({"ai_case_summary_status": status})
        assert text is None and phrase in caption


def test_decision_agent_keeps_the_full_ai_summary_in_state(
    tmp_path, monkeypatch, request
):
    # A fresh database, so the LLM budget left in a local dev database cannot
    # withhold the mocked call.
    from config.settings import get_settings

    monkeypatch.setenv("DATABASE_URL", f"sqlite:///{tmp_path / 'budget.db'}")
    get_settings.cache_clear()
    request.addfinalizer(get_settings.cache_clear)
    app = _sample_applicant(
        income=15000.0,
        emi=8000.0,
        loan_amount=800000.0,
        credit_score=520,
        employment_years=0.2,
    )
    state = _run_upstream_specialists(_base_state(applicant=app))
    long_summary = (
        "The AI recommends rejection because the applicant is ineligible under "
        "policy: the credit score of 520 is below the threshold and the post-loan "
        "FOIR exceeds the cap. Risk is high. The underwriter should confirm the "
        "income and existing obligations against the documents before deciding."
    )
    assert len(long_summary) > 140  # the evidence reference keeps only 140
    client = MagicMock()
    client.models.generate_content.return_value = _make_gemini_response(
        '{"executive_summary":"' + long_summary + '",'
        '"cross_agent_conflicts":[],"underwriter_questions":[],'
        '"referenced_evidence_ids":[]}'
    )
    agent = UnderwritingDecisionAgent(
        provider_manager=_mock_provider_manager(client), enable_llm=True
    )
    updated, _ = agent.execute_on_state(state)
    dec = updated.decision_reasoning
    assert dec.ai_case_summary_status == "GENERATED"
    assert dec.ai_case_summary == long_summary

    offline, _ = UnderwritingDecisionAgent(enable_llm=False).execute_on_state(state)
    assert offline.decision_reasoning.ai_case_summary is None
    assert offline.decision_reasoning.ai_case_summary_status == "DISABLED"


# --- the eight screen fixes -------------------------------------------------


def _ctx():
    return {
        "eligibility": {
            "dti_ratio": 15.52,
            "documentary_status": "INELIGIBLE",
            "documentary_rules_failed": ["MAX_POST_LOAN_DTI"],
        },
        "risk": {
            "documentary_basis": {
                "substituted_fields": {"monthly_income": "bank_statement.pdf"},
                "documentary_values": {
                    "monthly_income": 39000.0,
                    "existing_emi": 17500.0,
                    "bank_balance": 12500.0,
                },
            }
        },
    }


def test_summary_card_shows_form_and_document_figures_side_by_side():
    record = {
        "monthly_income": 58000,
        "existing_emi": 9000,
        "bank_balance": 85000,
        "credit_score": 595,
        "employment_years": 2,
        "employment_type": "Salaried",
    }
    facts = {label: (form, doc) for label, form, doc in applicant_facts(record, _ctx())}
    assert facts["Monthly income"] == ("₹58,000", "₹39,000")
    assert facts["Existing EMI"] == ("₹9,000", "₹17,500")
    assert facts["Bank balance"] == ("₹85,000", "₹12,500")
    assert facts["Debt-to-income, existing EMIs only"] == ("15.5%", "44.9%")
    assert facts["Credit score"] == ("595 (self-declared)", None)
    plain = applicant_facts(record, {})
    assert all(doc is None for _, _, doc in plain)


def test_eligibility_caption_is_not_provisional_after_document_checks():
    assert (
        eligibility_subtitle({"documentary_status": "INELIGIBLE"}, True)
        == "On form figures. On document figures: INELIGIBLE"
    )
    assert eligibility_subtitle({}, True) == "Provisional until document checks"
    assert eligibility_subtitle({}, False) == "Policy screen"


def test_flag_line_counts_mismatches_and_agent_conflicts_separately():
    conflicts = [
        {"conflict_id": f"VER-{f}"}
        for f in ("APPLICANT_NAME", "MONTHLY_INCOME", "EXISTING_EMI", "BANK_BALANCE")
    ] + [{"conflict_id": "FIN-INCOME-DIVERGENCE"}]
    text, tone = flag_summary(
        {"consistency_conflicts": conflicts, "fraud_status": "HIGH"}
    )
    assert "4 form-vs-document mismatch(es)" in text
    assert "1 conflict(s) between agents" in text
    assert tone == "bad"


def test_one_letter_name_difference_reads_as_a_likely_typo_but_still_conflicts():
    assert name_spelling_variant("Rahul Sawant", "Rahul Sawanth") >= 0.9
    assert name_spelling_variant("Rahul Sawant", "Rahul Patil") is None
    result = FieldComparator().compare(
        "applicant_name", "Rahul Sawant", "Rahul Sawanth"
    )
    assert result.outcome.is_conflict
    assert "likely a spelling variant" in result.detail


def test_income_stability_is_not_credited_when_income_is_contradicted():
    risk = RiskResult(
        applicant_id="APP9604",
        risk_score=71.5,
        protective_factors=[
            "Salaried corporate employment provides predictable recurring monthly cash flows."
        ],
        risk_factors=["Critically low credit score (595)."],
    )
    agent = CreditRiskAgent(enable_llm=False)
    disputed = {"discrepancies": [{"field_id": "monthly_income"}]}
    out = agent._qualify_income_stability(risk, disputed)
    assert out.protective_factors == []
    assert "cash-flow stability is unconfirmed" in out.risk_factors[-1]
    assert out.risk_score == 71.5
    assert agent._qualify_income_stability(risk, {"discrepancies": []}) is risk


def _progress_script():
    import time

    import streamlit as st

    from app.ui.api_client import ApiClientError
    from app.ui.workflow_progress import start_workflow_with_progress

    class FakeClient:
        def __init__(self, fail):
            self.fail = fail
            self.polls = 0

        def start_workflow(self, applicant_id, **_):
            time.sleep(1.8)
            if self.fail:
                raise ApiClientError("boom", status_code=500, kind="server_error")
            return {
                "thread_id": "THR-1",
                "state_summary": {
                    "recommendation": "REJECT",
                    "agent_statuses": {"document_intake": "completed"},
                },
            }

        def get_thread_state(self, thread_id):
            self.polls += 1
            return {
                "state_summary": {"agent_statuses": {"document_intake": "completed"}}
            }

    client = FakeClient(fail=st.session_state.get("fail", False))
    try:
        resp = start_workflow_with_progress(client, "APP9604", thread_id="THR-1")
        st.session_state["result"] = resp["state_summary"]["recommendation"]
    except ApiClientError as exc:
        st.session_state["result"] = f"error:{exc.kind}"
    st.session_state["polls"] = client.polls


def test_progress_panel_polls_while_running_and_returns_the_response():
    from streamlit.testing.v1 import AppTest

    at = AppTest.from_function(_progress_script, default_timeout=20).run()
    assert not at.exception
    assert at.session_state["result"] == "REJECT"
    assert at.session_state["polls"] >= 1
    assert at.status[0].label.startswith("Evaluation complete: AI recommends Reject")


def test_progress_panel_hands_api_errors_back_to_the_caller():
    from streamlit.testing.v1 import AppTest

    at = AppTest.from_function(_progress_script, default_timeout=20)
    at.session_state["fail"] = True
    at.run()
    assert not at.exception
    assert at.session_state["result"] == "error:server_error"
    assert at.status[0].label == "The evaluation failed on the server"
