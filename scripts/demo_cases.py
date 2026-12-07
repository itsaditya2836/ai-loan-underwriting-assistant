"""Build and rehearse three deterministic cases in an isolated synthetic workspace."""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import sqlite3
from contextlib import closing
from pathlib import Path

import httpx
from reportlab.pdfgen.canvas import Canvas

PROFILES = {
    "A": ("APP9401", "Synthetic Avery Example"),
    "B": ("APP9402", "Synthetic Blake Example"),
    "C": ("APP9403", "Synthetic Casey Example"),
}
FIXTURES = Path("fixture-pdfs")
API = "/api/v1"


def write_pdf(path: Path, *lines: str) -> None:
    document = Canvas(str(path), invariant=True)
    for index, text in enumerate(lines):
        document.drawString(50, 780 - index * 18, text)
    document.save()


def prepare() -> None:
    for code, (case_id, name) in PROFILES.items():
        folder = FIXTURES / code
        folder.mkdir(parents=True)
        profile = {
            "applicant_id": case_id,
            "name": name,
            "age": 34,
            "employment_type": "salaried",
            "employer_name": "Synthetic Workflow Employer",
            "employment_years": 6,
            "monthly_income": 85000,
            "existing_emi": 5000,
            "monthly_expenses": 15000,
            "loan_amount": 350000,
            "loan_tenure": 36,
            "credit_score": 760,
            "bank_balance": 240000,
            "number_of_dependents": 1,
        }
        (folder / "applicant.json").write_text(json.dumps(profile, indent=2) + "\n")
        write_pdf(
            folder / "loan_application.pdf",
            "SYNTHETIC LOAN APPLICATION FORM",
            f"Applicant ID: {case_id}",
            f"Full Name: {name}",
            "Gender / Age: Male / 34 Years",
            "Employment Type: SALARIED",
            "Employer / Business: Synthetic Workflow Employer",
            "Declared Monthly Income: INR 85,000.00",
            "Existing Monthly EMI: INR 5,000.00",
            "Declared Bank Balance: INR 240,000.00",
            "Self-Reported Credit Score: 760",
            "Requested Amount: INR 350,000.00",
            "Requested Tenure: 36 Months",
        )
        write_pdf(
            folder / "identity_proof.pdf",
            "SYNTHETIC IDENTITY VERIFICATION RECORD",
            f"Synthetic ID Ref: SYN-ID-{case_id}-02451",
            f"Applicant ID: {case_id}",
            f"Full Legal Name: {name}",
        )
        bank = folder
        if code == "C":
            bank = folder / "follow-up"
            bank.mkdir()
        write_pdf(
            bank / "bank_statement.pdf",
            "ACCOUNT STATEMENT FOR SOFTWARE EVALUATION",
            f"Applicant ID: {case_id}",
            f"Account Holder: {name}",
            f"Account Number: SYN-ACC-9041-{case_id}-82",
            "Statement Period: 01-Oct-2026 to 31-Oct-2026",
            "Closing Balance: INR 240,000.00",
            "RECURRING LOAN EMI AUTO-DEBIT 5,000.00",
        )
        common = (
            f"Employee Name: {name}",
            "Employer Name: Synthetic Workflow Employer",
        )
        write_pdf(
            folder / "salary_slip.pdf",
            "PAYSLIP FOR THE MONTH OF OCTOBER 2026",
            *common,
            "Total Gross Earnings: 95,000.00",
            f"NET SALARY PAYABLE: INR {'45,000.00' if code == 'B' else '85,000.00'}",
        )
        if code == "B":
            follow = folder / "follow-up"
            follow.mkdir()
            write_pdf(
                follow / "salary_slip_corrected.pdf",
                "PAYSLIP FOR THE MONTH OF NOVEMBER 2026",
                *common,
                "Total Gross Earnings: 95,000.00",
                "NET SALARY PAYABLE: INR 85,000.00",
            )


class Rehearsal:
    def __init__(self, client: httpx.Client) -> None:
        self.client = client
        self.headers: dict[str, dict] = {}

    def call(self, method, path, *, actor=None, expected=200, **options):
        response = self.client.request(
            method, path, headers=self.headers.get(actor), **options
        )
        if response.status_code != expected:
            detail = (
                response.json().get("detail")
                if response.headers.get("content-type", "").startswith(
                    "application/json"
                )
                else None
            )
            raise RuntimeError(
                f"{method} {path}: expected {expected}, got {response.status_code}. {detail}"
            )
        return response.json() if response.content else {}

    def login(self) -> None:
        passwords = json.loads(Path("demo-passwords.json").read_text())
        self.call(
            "POST",
            f"{API}/auth/login",
            expected=401,
            json={
                "username": "demo_officer",
                "password": "incorrect synthetic password",
            },
        )
        for role in ("admin", "officer", "underwriter", "supervisor"):
            signed_in = self.call(
                "POST",
                f"{API}/auth/login",
                json={
                    "username": f"demo_{role}",
                    "password": passwords[f"DEMO_{role.upper()}_PASSWORD"],
                },
            )
            self.headers[role] = {
                "Authorization": f"Bearer {signed_in['access_token']}"
            }

    def upload(self, case_id, directory):
        path = f"{API}/applicants/{case_id}/documents"
        pdfs = {pdf.name: pdf.read_bytes() for pdf in sorted(directory.glob("*.pdf"))}
        receipt = self.call(
            "POST",
            path,
            actor="officer",
            expected=201,
            files=[
                ("files", (name, body, "application/pdf"))
                for name, body in pdfs.items()
            ],
        )
        rows = {row["filename"]: row for row in self.call("GET", path, actor="officer")}
        for name, body in pdfs.items():
            assert rows[name]["sha256"] == hashlib.sha256(body).hexdigest()
            assert (Path("documents") / case_id / name).read_bytes() == body
            assert rows[name]["integrity_status"] == "MANIFEST_BACKED"
        assert receipt["uploaded"] == len(pdfs)

    def review(self, thread, action, *, actor="underwriter", expected=200, **fields):
        return self.call(
            "POST",
            f"{thread}/resume",
            actor=actor,
            expected=expected,
            json={"action": action, "confirmed": True, **fields},
        )

    def run_case(self, code):
        case_id, _ = PROFILES[code]
        fixture = FIXTURES / code
        app = f"{API}/applicants/{case_id}"
        thread_id = f"phase4a-demo-{code.lower()}"
        thread = f"{API}/workflows/threads/{thread_id}"
        profile = json.loads((fixture / "applicant.json").read_text())
        self.call(
            "POST",
            f"{API}/applicants",
            actor="officer",
            expected=422,
            json=profile | {"monthly_income": -1},
        )
        self.call(
            "POST", f"{API}/applicants", actor="officer", expected=201, json=profile
        )
        self.upload(case_id, fixture)
        duplicate = self.call(
            "POST",
            f"{app}/documents",
            actor="officer",
            expected=409,
            files={
                "files": (
                    "salary_slip.pdf",
                    (fixture / "salary_slip.pdf").read_bytes(),
                    "application/pdf",
                )
            },
        )
        assert duplicate["detail"]["error_code"] == "DOCUMENT_FILENAME_CONFLICT"
        if code == "C":
            path = Path("documents") / case_id / "salary_slip.pdf"
            original = path.read_bytes()
            try:
                path.write_bytes(original + b"\nsynthetic mutation")
                failure = self.call(
                    "POST",
                    f"{API}/workflows/applications/{case_id}/start",
                    actor="officer",
                    expected=409,
                    json={"thread_id": f"{thread_id}-integrity-probe"},
                )
                assert failure["detail"]["error_code"] == "DOCUMENT_HASH_MISMATCH"
                assert str(Path.cwd()) not in str(failure)
            finally:
                path.write_bytes(original)

        started = self.call(
            "POST",
            f"{API}/workflows/applications/{case_id}/start",
            actor="officer",
            expected=201,
            json={"thread_id": thread_id},
        )
        assert started["interrupted"] and not started["final_loan_execution_authorized"]
        initial = self.summarize(thread, thread_id)
        reason = (
            "Synthetic reviewer confirmed the applicable evidence and policy checks."
        )
        self.review(
            thread, "APPROVE", actor="officer", expected=403, decision_reason=reason
        )
        if code == "A":
            assert initial["verification"] == "CONSISTENT"
            self.review(thread, "APPROVE", expected=422, decision_reason="")
            self.review(thread, "APPROVE", decision_reason=reason)
        else:
            if code == "B":
                stress = initial["stressed_income"]
                assert (
                    stress["declared_monthly_income"] == 85000
                    and stress["extracted_net_salary"] == 45000
                )
                assert (
                    stress["stressed_dti_ratio"]
                    > initial["financial_ratios"]["dti_ratio"]
                )
                original_salary = (
                    Path("documents") / case_id / "salary_slip.pdf"
                ).read_bytes()
            else:
                assert "bank_statement" in initial["missing_documents"]
                assert initial["verification"] == "INCOMPLETE"
            self.review(
                thread,
                "REQUEST_ADDITIONAL_INFO",
                decision_reason="Synthetic dossier requires additional evidence.",
                additional_info_request="Provide corrected payroll or the missing bank statement.",
            )
            self.upload(case_id, fixture / "follow-up")
            self.call(
                "POST",
                f"{thread}/reprocess",
                actor="officer",
                json={
                    "return_to_pending": code == "C",
                    "reason": "Incorporate supplementary synthetic evidence.",
                },
            )
            if code == "B":
                pre_resolution = self.summarize(thread, thread_id)
                assert pre_resolution["verification"] == "CONFLICT"
                self.call(
                    "POST",
                    f"{thread}/conflicts/resolve",
                    actor="underwriter",
                    json={
                        "superseded_filename": "salary_slip.pdf",
                        "corrective_filename": "salary_slip_corrected.pdf",
                        "field_ids": ["net_salary"],
                        "reason": "Synthetic payroll correction reconciled against source records.",
                        "return_to_pending": True,
                        "confirmed": True,
                    },
                )
                assert (
                    Path("documents") / case_id / "salary_slip.pdf"
                ).read_bytes() == original_salary
                initial["original_salary_sha256"] = hashlib.sha256(
                    original_salary
                ).hexdigest()
            else:
                assert not self.summarize(thread, thread_id)["missing_documents"]
        current = self.summarize(thread, thread_id)
        assert current["application_id"] == case_id
        budget = self.call(
            "GET", f"{API}/workflows/applications/{case_id}/budget", actor="officer"
        )
        history = self.call("GET", f"{thread}/history", actor="underwriter")
        assert history
        return {
            "initial": initial,
            "current": current,
            "budget": budget,
            "history_keys": sorted(history),
        }

    def summarize(self, thread, thread_id):
        from app.orchestration.service import get_workflow_service

        state = get_workflow_service().get_workflow_state(thread_id=thread_id)
        assert state is not None
        safe = self.call("GET", thread, actor="officer")["state_summary"]
        decision = state.decision_reasoning
        assert not state.fraud_investigation.proof_of_fraud_claimed
        assert not decision.final_loan_execution_authorized
        from app.risk.feature_contract import calculate_emi

        emi = calculate_emi(350000, tenure_months=36)
        ratios = state.financial_analysis.calculated_financial_ratios
        assert state.financial_analysis.emi_obligations["estimated_new_emi"] == emi
        assert abs(ratios["dti_ratio"] - (5000 + emi) / 85000 * 100) < 0.02
        assert state.credit_risk.risk_features["monthly_income"] == 85000
        assert state.credit_risk.risk_features["loan_amount"] == 350000
        return {
            "application_id": state.identity.application_id,
            "verification": safe["document_verification_status"],
            "recommendation": decision.recommendation.value,
            "eligibility": safe["eligibility_status"],
            "review": state.workflow.human_review_status.value,
            "missing_documents": state.documents.documents_missing,
            "document_count": len(state.documents.document_references),
            "citations": len(
                {
                    evidence.evidence_id
                    for section in (
                        state.documents,
                        state.verification,
                        state.financial_analysis,
                        state.credit_risk,
                        decision,
                    )
                    for evidence in section.evidence_references
                }
            ),
            "emi_obligations": state.financial_analysis.emi_obligations,
            "fraud_severity": safe["fraud_severity"],
            "human_decision": safe["human_decision_outcome"],
            "financial_ratios": state.financial_analysis.calculated_financial_ratios,
            "stressed_income": state.financial_analysis.affordability_results.get(
                "stressed_income_scenario"
            ),
            "risk_score": state.credit_risk.risk_score,
            "risk_category": state.credit_risk.risk_category,
            "risk_features": state.credit_risk.risk_features,
            "fraud_indicators": [
                item.model_dump(mode="json") if hasattr(item, "model_dump") else item
                for item in state.fraud_investigation.anomaly_indicators
            ],
            "resolved_conflicts": safe["resolved_conflicts"],
        }


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--prepare", action="store_true")
    args = parser.parse_args()
    if not Path(".synthetic-demo.json").is_file():
        parser.error("Use the synthetic demo launcher.")
    if args.prepare:
        prepare()
        return
    with httpx.Client(
        base_url=os.environ["API_BASE_URL"], trust_env=False, timeout=45
    ) as client:
        rehearsal = Rehearsal(client)
        rehearsal.call("GET", f"{API}/health")
        rehearsal.login()
        statuses = rehearsal.call("GET", f"{API}/integrations/status", actor="admin")
        rehearsal.call(
            "GET", f"{API}/integrations/status", actor="officer", expected=403
        )
        statuses_by_name = {entry["service_name"]: entry for entry in statuses}
        if any(
            statuses_by_name[name]["status"].upper() != "DISABLED"
            for name in ("llm_gemini", "llm_groq")
        ):
            raise RuntimeError(
                "The case rehearsal requires both external providers to be disabled."
            )
        results = {code: rehearsal.run_case(code) for code in PROFILES}
        rehearsal.call("POST", f"{API}/auth/logout", actor="officer", expected=204)
        rehearsal.call("GET", f"{API}/auth/me", actor="officer", expected=401)
    with closing(sqlite3.connect("application.sqlite")) as db:
        assert (
            db.execute("SELECT count(*) FROM llm_budget_reservations").fetchone()[0]
            == 0
        )
    Path("case-acceptance.json").write_text(
        json.dumps(results, indent=2, default=str) + "\n"
    )
    print(
        "Cases A, B and C completed. Measured outcomes saved to case-acceptance.json."
    )


if __name__ == "__main__":
    main()
