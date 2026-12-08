"""P2 remediation tests (audit F-11, F-14, F-18, F-19, F-20, F-21, F-22).

All tests run offline with every LLM provider disabled. Pipeline builders are
shared with the Phase 1 decision-correctness suite.
"""

from __future__ import annotations

import os
import shutil
import subprocess
import sys
from pathlib import Path
from typing import Any, Dict, List, Optional

import pymupdf
import pytest

from app.agents.decision_agent import (
    AIUnderwritingRecommendation,
    recommendation_for_outcome,
)
from app.decision.rules import DecisionRulesEngine
from app.document_processing.forensics import inspect_pdf_forensics, parse_pdf_date
from app.fraud.integrity import check_document_integrity
from app.risk.risk_model import MLRiskModel
from app.schemas import DocumentProcessingState, ExtractedField
from app.schemas.case_state import DocumentReferenceSummary
from app.schemas.decision import DecisionOutcome
from app.ui.components import risk_explanation_rows
from tests.test_phase1_decision_correctness import (  # noqa: F401  (fixture)
    MISMATCH_MATRIX,
    _applicant,
    _clean_documents,
    _offline_isolated,
    _run_pipeline,
    _state,
)

ROOT = Path(__file__).resolve().parents[1]
SAMPLE_STATEMENT = ROOT / "data" / "documents" / "APP0001" / "bank_statement.pdf"


# ---------------------------------------------------------------------------
# F-11: one engine, one outcome
# ---------------------------------------------------------------------------


def _capture_analysis(monkeypatch, documents_override=None, **app_overrides):
    """Run the pipeline and return (payload, the analysis the engine judged)."""
    captured: Dict[str, Any] = {}
    original = DecisionRulesEngine.evaluate_decision

    def spy(self, analysis):
        captured["analysis"] = analysis.model_copy(deep=True)
        return original(self, analysis)

    monkeypatch.setattr(DecisionRulesEngine, "evaluate_decision", spy)
    app = _applicant(**app_overrides)
    documents = _clean_documents(app)
    if documents_override:
        documents_override(documents)
    _, payload, _ = _run_pipeline(_state(app, documents))
    return payload, captured["analysis"]


def test_clean_case_engine_and_advisory_agree_on_approval(monkeypatch):
    payload, analysis = _capture_analysis(monkeypatch)
    assert payload.decision_result.recommendation == DecisionOutcome.APPROVE
    assert payload.ai_recommendation == AIUnderwritingRecommendation.RECOMMEND_APPROVAL
    assert analysis.fraud_concerns == []
    assert analysis.orphan_fields == []


@pytest.mark.parametrize(
    ("field_id", "doc_type", "doc_field", "value"), MISMATCH_MATRIX
)
def test_advisory_is_always_the_projection_of_the_engine_outcome(
    monkeypatch, field_id, doc_type, doc_field, value
):
    def mutate(documents):
        documents[doc_type][doc_field] = value

    payload, analysis = _capture_analysis(monkeypatch, mutate)
    outcome = payload.decision_result.recommendation
    assert payload.ai_recommendation == recommendation_for_outcome(outcome, analysis)
    assert outcome != DecisionOutcome.APPROVE


@pytest.mark.parametrize(
    ("update", "code"),
    [
        ({"fraud_concerns": ["[X] indicator"]}, "DEC-FRAUD-002"),
        ({"orphan_fields": ["net_salary"]}, "DEC-DOC-002"),
        ({"incomplete_specialists": ["credit_risk"]}, "DEC-SYS-003"),
        ({"verification_discrepancies": ["monthly_income"]}, "DEC-VER-001"),
        ({"missing_evidence": ["bank_statement"]}, "DEC-INFO-001"),
    ],
)
def test_former_overlay_inputs_are_engine_rules(monkeypatch, update, code):
    _, analysis = _capture_analysis(monkeypatch)
    gapped = analysis.model_copy(update=update)
    outcome, reasons, *_ = DecisionRulesEngine().evaluate_decision(gapped)
    assert outcome == DecisionOutcome.MANUAL_REVIEW
    assert code in {r.code for r in reasons}


def test_missing_evidence_maps_to_insufficient_information(monkeypatch):
    _, analysis = _capture_analysis(monkeypatch)
    gapped = analysis.model_copy(update={"missing_evidence": ["bank_statement"]})
    outcome, *_ = DecisionRulesEngine().evaluate_decision(gapped)
    assert (
        recommendation_for_outcome(outcome, gapped)
        == AIUnderwritingRecommendation.INSUFFICIENT_INFORMATION
    )
    assert (
        recommendation_for_outcome(DecisionOutcome.REJECT, gapped)
        == AIUnderwritingRecommendation.RECOMMEND_REJECTION
    )


# ---------------------------------------------------------------------------
# F-19: per-applicant explanations
# ---------------------------------------------------------------------------


def test_local_attributions_differ_per_applicant_while_global_does_not():
    model = MLRiskModel()
    strong = _applicant(credit_score=800)
    weak = _applicant(credit_score=600, existing_emi=40000.0)
    a, b = model.local_attributions(strong), model.local_attributions(weak)
    assert a and b and a != b
    assert set(a) <= set(model.feature_names)
    assert model.explain_prediction(strong)["feature_importances"] == (
        model.explain_prediction(weak)["feature_importances"]
    )


def test_counterfactuals_name_the_tier_change_and_hold_when_rescored():
    model = MLRiskModel()
    app = _applicant()
    _, tier, _ = model.predict_risk(app)
    lines = model.counterfactuals(app)
    assert lines, "a counterfactual should exist for the base profile"
    assert all(line.startswith(f"{tier.value} would become ") for line in lines)
    credit = [line for line in lines if "credit_score were" in line]
    if credit:
        value = float(credit[0].split("credit_score were ")[1].split(" ")[0])
        _, new_tier, _ = model.predict_risk(
            app.model_copy(update={"credit_score": value})
        )
        assert new_tier != tier


def test_risk_result_carries_local_explanation_and_global_label():
    from app.agents.risk_agent import RiskAgent

    res = RiskAgent().assess(_applicant())
    assert res.local_attributions
    assert "Largest drivers for this applicant" in res.explanation
    view = risk_explanation_rows(res.model_dump(mode="json"))
    assert view["local_rows"] and view["global_rows"]


# ---------------------------------------------------------------------------
# F-20: documentary-basis risk score
# ---------------------------------------------------------------------------


def test_documentary_basis_agrees_on_clean_documents():
    app = _applicant()
    state, _, _ = _run_pipeline(_state(app, _clean_documents(app)))
    doc = state.credit_risk.ml_risk_result.documentary_basis
    assert doc["scoring_basis"] == "DOCUMENTARY"
    assert doc["substituted_fields"] == {} and doc["score_delta"] == 0.0


def test_documentary_basis_scores_document_values_and_flags_a_worse_tier():
    app = _applicant()

    documents = _clean_documents(app)
    documents["salary_slip"]["net_salary"] = 30000.0
    state, payload, _ = _run_pipeline(_state(app, documents))
    risk = state.credit_risk.ml_risk_result
    doc = risk.documentary_basis
    assert "monthly_income" in doc["substituted_fields"]
    assert doc["score_delta"] > 0
    # The declared score stays authoritative.
    assert risk.scoring_basis == "DECLARED"
    if doc["tier_worse"]:
        assert state.credit_risk.status.value == "requires_review"
    assert payload.decision_result.recommendation != DecisionOutcome.APPROVE


# ---------------------------------------------------------------------------
# F-14: document integrity
# ---------------------------------------------------------------------------


def _ref(
    name: str, doc_type: str = "salary_slip", **kw: Any
) -> DocumentReferenceSummary:
    return DocumentReferenceSummary(
        document_id=name, document_type=doc_type, filename=name, **kw
    )


def _meta(**kw: Any) -> Dict[str, Any]:
    base = {
        "inspected": True,
        "producer": "ReportLab",
        "creator": "x",
        "creation_date": "2026-09-21T23:44:31+05:00",
        "mod_date": "2026-09-21T23:44:31+05:00",
        "eof_markers": 1,
    }
    base.update(kw)
    return base


def _bank_fields(opening, credits, debits, closing) -> Dict[str, ExtractedField]:
    vals = {
        "opening_balance": opening,
        "total_credits": credits,
        "total_debits": debits,
        "closing_balance": closing,
    }
    return {
        k: ExtractedField(
            field_name=k,
            value=v,
            confidence=0.9,
            source_document="bank.pdf",
            evidence=f"{k}: {v}",
        )
        for k, v in vals.items()
        if v is not None
    }


def _docs(*refs: DocumentReferenceSummary) -> DocumentProcessingState:
    return DocumentProcessingState(document_references=list(refs))


def _rules(flags) -> List[str]:
    return sorted(f.rule_id for f in flags)


def test_clean_documents_raise_no_integrity_flags():
    flags, skipped = check_document_integrity(
        _docs(
            _ref("a.pdf", pdf_forensics=_meta()),
            _ref("b.pdf", pdf_forensics=_meta()),
            _ref(
                "bank.pdf",
                "bank_statement",
                pdf_forensics=_meta(),
                extracted_fields=_bank_fields(1000.0, 500.0, 200.0, 1300.0),
            ),
        ),
        _applicant(),
    )
    assert flags == [] and skipped == []


def test_modification_before_creation_and_incremental_saves_are_flagged():
    flags, _ = check_document_integrity(
        _docs(
            _ref(
                "a.pdf",
                pdf_forensics=_meta(mod_date="2026-09-20T10:00:00+05:00"),
            ),
            _ref("b.pdf", pdf_forensics=_meta(eof_markers=3)),
        )
    )
    assert _rules(flags) == ["INTEG-PDF-001", "INTEG-PDF-002"]


def test_single_producer_outlier_is_flagged():
    flags, _ = check_document_integrity(
        _docs(
            _ref("a.pdf", pdf_forensics=_meta()),
            _ref("b.pdf", pdf_forensics=_meta()),
            _ref("c.pdf", pdf_forensics=_meta(producer="Online PDF Editor")),
        )
    )
    assert _rules(flags) == ["INTEG-PDF-003"]
    assert flags[0].source_documents == ["c.pdf"]


@pytest.mark.parametrize(
    ("closing", "flagged"), [(1300.0, False), (1300.9, False), (1450.0, True)]
)
def test_bank_statement_arithmetic(closing, flagged):
    flags, _ = check_document_integrity(
        _docs(
            _ref(
                "bank.pdf",
                "bank_statement",
                pdf_forensics=_meta(),
                extracted_fields=_bank_fields(1000.0, 500.0, 200.0, closing),
            )
        )
    )
    assert ("INTEG-BANK-001" in _rules(flags)) is flagged


def test_checks_that_cannot_run_are_reported_not_skipped():
    flags, skipped = check_document_integrity(
        _docs(
            _ref("a.pdf"),
            _ref(
                "bank.pdf",
                "bank_statement",
                extracted_fields=_bank_fields(None, 500.0, 200.0, 1300.0),
            ),
        )
    )
    assert flags == []
    assert any("PDF metadata not inspected" in s for s in skipped)
    assert any("missing opening_balance" in s for s in skipped)


def test_implausible_employment_years_is_flagged():
    flags, _ = check_document_integrity(
        _docs(), _applicant(age=25, employment_years=12.0)
    )
    assert _rules(flags) == ["INTEG-PLAUS-001"]


def test_parse_pdf_date_handles_offsets():
    assert parse_pdf_date("D:20260921234431+05'00'") == "2026-09-21T23:44:31+05:00"
    assert parse_pdf_date("D:20260921") == "2026-09-21T00:00:00+00:00"
    assert parse_pdf_date("garbage") is None


@pytest.mark.skipif(not SAMPLE_STATEMENT.exists(), reason="sample dossier absent")
def test_forensics_detect_an_incremental_edit(tmp_path):
    original = inspect_pdf_forensics(str(SAMPLE_STATEMENT))
    assert original["inspected"] and original["eof_markers"] == 1
    edited = tmp_path / "edited.pdf"
    shutil.copy(SAMPLE_STATEMENT, edited)
    with pymupdf.open(str(edited)) as doc:
        doc.set_metadata({**doc.metadata, "producer": "Online PDF Editor"})
        doc.saveIncr()
    after = inspect_pdf_forensics(str(edited))
    assert after["eof_markers"] >= 2
    assert after["producer"] == "Online PDF Editor"
    assert inspect_pdf_forensics(str(tmp_path / "missing.pdf"))["inspected"] is False


@pytest.mark.skipif(not SAMPLE_STATEMENT.exists(), reason="sample dossier absent")
def test_extractor_reads_all_statement_summary_values():
    from app.document_processing.document_package import DocumentPackageProcessor

    pkg = DocumentPackageProcessor().process_package(
        "APP0001", str(SAMPLE_STATEMENT.parent)
    )
    bank = next(d for d in pkg.documents_found if d.document_type == "bank_statement")
    for key in ("opening_balance", "total_credits", "total_debits", "closing_balance"):
        assert key in bank.extracted_fields, key
    assert bank.pdf_forensics.get("inspected") is True
    flags, skipped = check_document_integrity(
        DocumentProcessingState.from_document_package_result(pkg)
    )
    assert flags == [] and skipped == []


def test_fraud_agent_reports_statement_arithmetic_and_blocks_approval():
    app = _applicant()
    documents = _clean_documents(app)
    documents["bank_statement"].update(
        opening_balance=100000.0,
        total_credits=120000.0,
        total_debits=20000.0,
    )  # 100,000 + 120,000 - 20,000 = 200,000, but closing is 350,000
    state, payload, _ = _run_pipeline(_state(app, documents))
    rules = {f.rule_id for f in state.fraud_investigation.anomaly_indicators}
    assert "INTEG-BANK-001" in rules
    assert payload.decision_result.recommendation != DecisionOutcome.APPROVE


# ---------------------------------------------------------------------------
# F-21: Alembic and runtime schemas match
# ---------------------------------------------------------------------------


def test_alembic_and_runtime_schema_parity(tmp_path):
    env = {**os.environ, "GEMINI_ENABLED": "false", "GROQ_ENABLED": "false"}
    proc = subprocess.run(
        [sys.executable, str(ROOT / "scripts" / "check_schema_parity.py")],
        cwd=str(tmp_path),
        env=env,
        capture_output=True,
        text=True,
        timeout=300,
    )
    assert proc.returncode == 0, proc.stdout + proc.stderr
    assert "schemas match" in proc.stdout


# ---------------------------------------------------------------------------
# F-18: benchmark machinery (small and fast; the full run is a script)
# ---------------------------------------------------------------------------


def test_benchmark_produces_baselines_and_intervals():
    sys.path.insert(0, str(ROOT / "scripts"))
    try:
        import benchmark_risk_models as bench
    finally:
        sys.path.pop(0)
    X, y = bench.make_cohort(200, seed=7)
    assert len(y) == 200 and set(y) == {"LOW", "MEDIUM", "HIGH", "BORDERLINE"}
    results = bench.repeated_cv(X, y, random_state=1, repeats=1)
    assert set(results) == {
        "majority_class",
        "credit_score_tree_depth3",
        "logistic_regression",
        "random_forest_shipped_config",
    }
    for res in results.values():
        lo, hi = res["accuracy"]["ci95"]
        assert 0.0 <= lo <= res["accuracy"]["mean"] <= hi <= 1.0
        assert "recall_HIGH" in res
    assert results["majority_class"]["recall_HIGH"]["mean"] == 0.0


# ---------------------------------------------------------------------------
# F-22: module splits keep the public surface
# ---------------------------------------------------------------------------


def test_split_modules_keep_existing_import_paths():
    from app.api import review_queue, workflow_coordinator, workflow_summaries
    from app.database import document_ledger, llm_budget_store, workflow_store
    from app.orchestration import langgraph_workflow
    from app.ui import results_context, views_results

    assert (
        workflow_store.mark_application_documents_processed
        is document_ledger.mark_application_documents_processed
    )
    assert workflow_store.reserve_llm_budget is llm_budget_store.reserve_llm_budget
    assert (
        workflow_coordinator.build_safe_state_summary
        is workflow_summaries.build_safe_state_summary
    )
    assert (
        workflow_coordinator.build_unified_review_queue_response
        is review_queue.build_unified_review_queue_response
    )
    assert views_results.workflow_execution_summary is (
        results_context.workflow_execution_summary
    )
    orch = langgraph_workflow.LangGraphUnderwritingOrchestrator
    for method in (
        "_node_document_intake",
        "_node_human_review_interrupt",
        "reconcile_document_conflict",
    ):
        assert callable(getattr(orch, method))


def _line_count(path: Path) -> int:
    with open(path, encoding="utf-8") as fh:
        return sum(1 for _ in fh)


def test_no_application_module_exceeds_two_thousand_lines():
    big: List[Optional[str]] = [
        f"{p.relative_to(ROOT)} ({_line_count(p)})"
        for p in (ROOT / "app").rglob("*.py")
        if _line_count(p) > 2000
    ]
    assert big == []
