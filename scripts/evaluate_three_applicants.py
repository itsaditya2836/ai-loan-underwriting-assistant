"""Run three synthetic applicants through the full workflow and report the outcome.

Case A has consistent details and documents. Case B has one income mismatch.
Case C has several wrong values and names. Each case runs twice: once offline
(deterministic only) and once with live Gemini advice when ``--live`` is given,
so the report can show that the advisory layer never changes the decision.

Usage:
    .venv/bin/python scripts/evaluate_three_applicants.py --out OUT_DIR [--live]

``--live`` needs GEMINI_API_KEY in the process environment. Every document is
synthetic. Nothing is written to the project database or document tree.
"""

from __future__ import annotations

import argparse
import asyncio
import io
import json
import os
import shutil
import sys
import tempfile
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

GEMINI_MODEL = "gemini-3.1-flash-lite"

BASE = {
    "gender": "Female",
    "employment_type": "SALARIED",
    "city": "Pune",
    "number_of_dependents": 1,
}

CASES = {
    "A": {
        "label": "Clean: details and documents agree",
        "applicant": BASE
        | {
            "applicant_id": "APP9501",
            "name": "Priya Raghavan",
            "age": 32,
            "employer_name": "Synthetic Orion Systems Pvt Ltd",
            "employment_years": 7,
            "monthly_income": 95000.0,
            "existing_emi": 8000.0,
            "monthly_expenses": 25000.0,
            "loan_amount": 600000.0,
            "loan_tenure": 48,
            "credit_score": 780,
            "bank_balance": 320000.0,
        },
        "documents": {},
        "expected": "Approve-level recommendation with no discrepancies or fraud flags",
    },
    "B": {
        "label": "One mismatch: declared income higher than payslip and bank credit",
        "applicant": BASE
        | {
            "applicant_id": "APP9502",
            "name": "Rohan Mehta",
            "gender": "Male",
            "age": 36,
            "employer_name": "Synthetic Vertex Logistics Ltd",
            "employment_years": 9,
            "monthly_income": 110000.0,
            "existing_emi": 12000.0,
            "monthly_expenses": 30000.0,
            "loan_amount": 800000.0,
            "loan_tenure": 60,
            "credit_score": 745,
            "bank_balance": 280000.0,
        },
        "documents": {
            "salary": {"income_override": 82000.0},
            "bank": {"salary_credit_override": 82000.0},
        },
        "expected": "Manual review that names the income mismatch (110,000 declared vs 82,000 documented)",
    },
    "C": {
        "label": "Many errors: income, EMI, balance, name and tenure all wrong",
        "applicant": BASE
        | {
            "applicant_id": "APP9503",
            "name": "Arjun Patil",
            "gender": "Male",
            "age": 29,
            "employer_name": "Synthetic Crescent Retail Pvt Ltd",
            "employment_years": 18,
            "monthly_income": 150000.0,
            "existing_emi": 4000.0,
            "monthly_expenses": 20000.0,
            "loan_amount": 1500000.0,
            "loan_tenure": 60,
            "credit_score": 790,
            "bank_balance": 600000.0,
        },
        "documents": {
            "salary": {"income_override": 62000.0, "name_override": "Arun Patil"},
            "bank": {
                "salary_credit_override": 62000.0,
                "closing_balance_override": 38000.0,
                "emi_debit_override": 21000.0,
            },
        },
        "expected": "Never approve; reject or manual review listing every mismatch, with fraud indicators",
    },
}


def _estimated_emi(principal: float, months: int, annual_rate: float = 0.11) -> float:
    r = annual_rate / 12
    return round(principal * r * (1 + r) ** months / ((1 + r) ** months - 1), 2)


def build_pdfs(case: dict, folder: Path) -> dict[str, bytes]:
    from scripts.generate_documents import (
        generate_bank_statement_pdf,
        generate_identity_pdf,
        generate_loan_application_pdf,
        generate_salary_slip_pdf,
        get_styles,
    )

    folder.mkdir(parents=True, exist_ok=True)
    data = dict(case["applicant"])
    data["estimated_new_emi"] = _estimated_emi(data["loan_amount"], data["loan_tenure"])
    styles = get_styles()
    overrides = case["documents"]
    generate_loan_application_pdf(data, str(folder / "loan_application.pdf"), styles)
    generate_identity_pdf(
        data,
        str(folder / "identity_proof.pdf"),
        styles,
        **overrides.get("identity", {}),
    )
    generate_salary_slip_pdf(
        data, str(folder / "salary_slip.pdf"), styles, **overrides.get("salary", {})
    )
    generate_bank_statement_pdf(
        data, str(folder / "bank_statement.pdf"), styles, **overrides.get("bank", {})
    )
    return {path.name: path.read_bytes() for path in sorted(folder.glob("*.pdf"))}


def _settings(workspace: Path, live: bool):
    from config.settings import Settings

    return Settings(
        _env_file=None,
        database_url=f"sqlite:///{workspace / 'workflow.db'}",
        documents_base_dir=str(workspace / "documents"),
        langgraph_checkpoint_db_path=str(workspace / "checkpoints.db"),
        app_env="test",
        gemini_enabled=live,
        gemini_model=GEMINI_MODEL,
        gemini_credential_slot="1",
        gemini_api_key=os.environ.get("GEMINI_API_KEY") if live else None,
        gemini_api_key_2=os.environ.get("GEMINI_API_KEY_2") if live else None,
        gemini_api_key_3=os.environ.get("GEMINI_API_KEY_3") if live else None,
        gemini_api_key_4=os.environ.get("GEMINI_API_KEY_4") if live else None,
        default_llm_provider="gemini",
        # Groq takes over when Gemini is overloaded or every key is rate-limited.
        groq_enabled=live and bool(os.environ.get("GROQ_API_KEY")),
        groq_api_key=os.environ.get("GROQ_API_KEY") if live else None,
        llm_fallback_enabled=live and bool(os.environ.get("GROQ_API_KEY")),
        llm_fallback_provider=(
            "groq" if live and os.environ.get("GROQ_API_KEY") else None
        ),
        llm_max_retries=1,
        llm_retry_base_delay_seconds=2.0,
        llm_timeout_seconds=30,
        llm_max_calls_per_case=24,
        llm_max_input_tokens=4000,
        llm_max_output_tokens=1000,
        llm_max_estimated_cost_per_case=0.05,
        llm_budget_fail_closed=True,
        workflow_max_retries=0,
        workflow_interrupt_on_review=True,
        workflow_persist_snapshots=True,
    )


def run_case(code: str, case: dict, workspace: Path, live: bool) -> dict:
    from fastapi import UploadFile

    import app.api.routes.documents as documents_route
    from app.api.routes.documents import upload_documents
    from app.auth.models import Role, User
    from app.database.applications import create_submitted_application
    from app.llm import ProviderManager
    from app.orchestration import UnderwritingWorkflowService
    from app.schemas import Applicant
    from app.schemas.case_state import EvidenceSourceType

    workspace.mkdir(parents=True, exist_ok=True)
    (workspace / "documents").mkdir(exist_ok=True)
    config = _settings(workspace, live)
    os.environ["DATABASE_URL"] = config.database_url
    os.environ["DOCUMENTS_BASE_DIR"] = config.documents_base_dir
    documents_route.DOCUMENTS_BASE_DIR = config.documents_base_dir
    from config.settings import get_settings

    get_settings.cache_clear()

    applicant_data = case["applicant"]
    applicant = Applicant(
        **{
            key: applicant_data[key]
            for key in (
                "applicant_id",
                "name",
                "age",
                "employer_name",
                "employment_years",
                "monthly_income",
                "existing_emi",
                "monthly_expenses",
                "loan_amount",
                "loan_tenure",
                "credit_score",
                "bank_balance",
                "number_of_dependents",
            )
        },
        employment_type=applicant_data["employment_type"].lower(),
    )
    pdfs = build_pdfs(case, workspace / "fixtures")

    manager = ProviderManager(config, budget_db_path=str(workspace / "workflow.db"))
    calls: list[dict] = []
    original_generate = manager.generate_structured

    def recording_generate(prompt, response_schema, **kwargs):
        started_call = time.perf_counter()
        try:
            response = original_generate(prompt, response_schema, **kwargs)
        except Exception as exc:
            calls.append(
                {
                    "schema": response_schema.__name__,
                    "ok": False,
                    "error": type(exc).__name__,
                    "detail": str(getattr(exc, "error_code", "")),
                    "seconds": round(time.perf_counter() - started_call, 2),
                }
            )
            raise
        output = response.structured_output
        calls.append(
            {
                "schema": response_schema.__name__,
                "ok": bool(response.success),
                "model": response.model,
                "provider": response.provider,
                "fallback_used": response.fallback_used,
                "credential_slot": response.credential_slot,
                "key_rotations": response.key_rotations,
                "error": response.error_code,
                "diagnostic": (
                    (
                        response.provider_error_diagnostic
                        or response.validation_diagnostic
                    ).model_dump(mode="json", exclude_none=True)
                    if (
                        response.provider_error_diagnostic
                        or response.validation_diagnostic
                    )
                    else None
                ),
                "seconds": round(time.perf_counter() - started_call, 2),
                "prompt_chars": len(prompt),
                "output": (
                    output.model_dump(mode="json")
                    if hasattr(output, "model_dump")
                    else output
                ),
            }
        )
        return response

    manager.generate_structured = recording_generate
    service = UnderwritingWorkflowService(
        settings=config,
        provider_manager=manager,
        enable_llm=live,
        documents_dir=config.documents_base_dir,
        checkpoint_db_path=config.langgraph_checkpoint_db_path,
        state_db_path=str(workspace / "workflow.db"),
    )
    officer = User(
        user_id="synthetic-officer",
        username="synthetic-officer",
        full_name="Synthetic Officer",
        email="synthetic-officer@example.invalid",
        password_hash="unused",
        role=Role.LOAN_OFFICER,
    )
    try:
        create_submitted_application(
            applicant,
            submitted_by_user_id=officer.user_id,
            submitted_by_username=officer.username,
            submitted_by_role=officer.role.value,
            db_path=service.state_db_path,
        )
        files = [
            UploadFile(file=io.BytesIO(body), filename=name)
            for name, body in pdfs.items()
        ]
        asyncio.run(upload_documents(applicant.applicant_id, files, officer, service))
        started = time.perf_counter()
        result = service.start_workflow(
            application_id=applicant.applicant_id,
            applicant=applicant,
            package_dir=str(Path(config.documents_base_dir) / applicant.applicant_id),
            sync_legacy_projection=False,
            raise_on_error=True,
        )
        elapsed = round(time.perf_counter() - started, 1)
        state = result.case_state
        audit = service.get_execution_history(thread_id=result.thread_id)
        budget = service.get_budget_summary(application_id=applicant.applicant_id)
    finally:
        service.shutdown()

    sections = {
        "extraction_evaluation": state.documents.evidence_references,
        "verification": state.verification.evidence_references,
        "fraud_investigation": state.fraud_investigation.supporting_evidence,
        "financial_analysis": state.financial_analysis.evidence_references,
        "credit_risk": state.credit_risk.evidence_references,
        "underwriting_decision": state.decision_reasoning.evidence_references,
    }
    advisories = {
        name: [
            ref.extracted_value_ref
            for ref in refs
            if ref.source_type is EvidenceSourceType.LLM_INTERPRETATION
        ]
        for name, refs in sections.items()
    }
    agent_rows = {
        row["agent_id"]: {
            "status": row["status"],
            "provider": row.get("provider"),
            "error": row.get("error_code"),
        }
        for row in audit
        if row["node_name"] == row["agent_id"]
    }
    decision = state.decision_reasoning
    risk = state.credit_risk.ml_risk_result
    fraud = state.fraud_investigation
    eligibility = decision.eligibility_outcome
    return {
        "case": code,
        "label": case["label"],
        "expected": case["expected"],
        "live": live,
        "elapsed_s": elapsed,
        "status": result.status,
        "recommendation": (
            decision.recommendation.value if decision.recommendation else None
        ),
        "reasons": [
            {"code": r.code, "text": r.message if hasattr(r, "message") else str(r)}
            for r in decision.reasons
        ],
        "outstanding_review": decision.outstanding_review_requirements,
        "eligibility": eligibility.status.value if eligibility else None,
        "eligibility_failed": (
            [
                rule.rule_id
                for rule in (eligibility.rule_results if eligibility else [])
                if not rule.passed
            ]
            if eligibility and hasattr(eligibility, "rule_results")
            else None
        ),
        "eligibility_basis": decision.eligibility_basis,
        "discrepancies": state.verification.discrepancies,
        "verified_fields": state.verification.verified_fields,
        "unresolved_questions": state.verification.unresolved_questions,
        "fraud_severity": fraud.severity.value,
        "fraud_flags": [
            {"rule": f.rule_id, "severity": f.severity.value, "text": f.description}
            for f in fraud.anomaly_indicators
        ],
        "ratios": state.financial_analysis.calculated_financial_ratios,
        "risk_score": state.credit_risk.risk_score,
        "risk_category": (
            state.credit_risk.risk_category.value
            if state.credit_risk.risk_category
            else None
        ),
        "documentary_basis": risk.documentary_basis if risk else None,
        "counterfactuals": risk.counterfactuals if risk else None,
        "agents": agent_rows,
        "advisories": advisories,
        "llm_requests": calls,
        "llm_calls": budget.get("active_calls"),
        "llm_cost_usd": budget.get("committed_total_usd"),
    }


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--out", required=True)
    parser.add_argument("--live", action="store_true")
    parser.add_argument("--cases", default="ABC")
    args = parser.parse_args()
    if args.live and not os.environ.get("GEMINI_API_KEY"):
        parser.error("--live needs GEMINI_API_KEY in the environment")
    os.environ.setdefault("GOOGLE_GENAI_USE_VERTEXAI", "false")
    out = Path(args.out)
    out.mkdir(parents=True, exist_ok=True)
    scratch = Path(tempfile.mkdtemp(prefix="three-applicants-")).resolve()
    original_cwd = Path.cwd()
    models = scratch / "models"
    models.mkdir()
    for name in ("risk_model.joblib", "risk_model_metadata.json"):
        shutil.copyfile(ROOT / "models" / name, models / name)
    os.chdir(scratch)
    results = []
    try:
        for code in args.cases:
            for live in ([False, True] if args.live else [False]):
                mode = "live" if live else "offline"
                print(f"Running case {code} ({mode})", file=sys.stderr)
                results.append(
                    run_case(code, CASES[code], scratch / f"{code}-{mode}", live)
                )
                if live:
                    time.sleep(5)
    finally:
        os.chdir(original_cwd)
    (out / "three_applicants.json").write_text(
        json.dumps(results, indent=2, default=str)
    )
    print(f"Wrote {out / 'three_applicants.json'}", file=sys.stderr)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
