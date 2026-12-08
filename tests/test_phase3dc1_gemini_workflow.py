"""Supervised synthetic workflow harness for Gemini and Groq."""

from __future__ import annotations

import asyncio
import hashlib
import io
import json
import math
import os
import shutil
from collections import deque
from contextvars import ContextVar
from pathlib import Path
from threading import Lock
from time import monotonic, sleep

import httpx2
import pytest
from fastapi import UploadFile
from reportlab.pdfgen.canvas import Canvas

from app.agents.base import BaseHybridAgent, sanitize_untrusted_text
from app.agents.decision_agent import DECISION_MAX_OUTPUT_TOKENS
from app.agents.extraction_eval_agent import ExtractionEvaluationAgent
from app.agents.fraud_agent import FRAUD_MAX_OUTPUT_TOKENS
from app.agents.risk_agent import CREDIT_RISK_MAX_OUTPUT_TOKENS
from app.agents.verification_agent import VERIFICATION_MAX_OUTPUT_TOKENS
from app.api.routes.documents import upload_documents
from app.auth.models import Role, User
from app.database.applications import create_submitted_application
from app.database.workflow_store import list_application_documents
from app.llm import LLMGenerationRequest, ProviderManager
from app.llm.groq_schema import build_groq_strict_schema
from app.orchestration import UnderwritingWorkflowService
from app.schemas import AgentIdentifier, Applicant, EvidenceSourceType, LoanCaseState
from app.schemas.decision import DecisionOutcome
from config.settings import GROQ_BASE_URL, GROQ_MODEL, Settings, get_settings
from tests.test_phase2d_langgraph import _schema_payload_for

MODEL = "gemini-3.1-flash-lite"
APPLICATION_ID = "APP-SYNTHETIC-3DC2"
NAME = "Synthetic Workflow Applicant"
EMPLOYER = "Synthetic Workflow Employer"
MAX_CALLS = 6
COST_CAP = 0.02
MAX_ESTIMATED_INPUT_TOKENS = 4000
GLOBAL_OUTPUT_LIMIT = 1000
GROQ_PUBLISHED_FREE_TPM = 8000
GROQ_QUOTA_WINDOW_SECONDS = 61
GROQ_PROTOCOL_HEADROOM = 256
OUTPUT_LIMITS = {
    "extraction_evaluation": 450,
    "verification": VERIFICATION_MAX_OUTPUT_TOKENS,
    "fraud_investigation": FRAUD_MAX_OUTPUT_TOKENS,
    "financial_analysis": 400,
    "credit_risk": CREDIT_RISK_MAX_OUTPUT_TOKENS,
    "underwriting_decision": DECISION_MAX_OUTPUT_TOKENS,
}
MIXED_EXPECTED = {
    "extraction_evaluation": ("groq", GROQ_MODEL),
    "verification": ("groq", GROQ_MODEL),
    "fraud_investigation": ("groq", GROQ_MODEL),
    "financial_analysis": ("gemini", MODEL),
    "credit_risk": ("gemini", MODEL),
    "underwriting_decision": ("groq", GROQ_MODEL),
}
ADVISORY_SUMMARIES = {
    "extraction_evaluation": "overall_assessment",
    "verification": "reviewer_summary",
    "fraud_investigation": "investigation_summary",
    "financial_analysis": "overall_commentary",
    "credit_risk": "underwriter_explanation",
    "underwriting_decision": "executive_summary",
}
MOCK_KEY = "synthetic-workflow-slot-two-credential"
MOCK_GROQ_KEY = "gsk_synthetic-workflow-credential"
INVENTED_EVIDENCE_ID = "EV-FICTIONAL-NOT-IN-DOSSIER"
_LIVE_RUN_CLAIM = Lock()
GROQ_OUTPUT_MULTIPLIER = 2.0


def _expected_limit(limit, provider):
    """Groq receives a scaled cap so strict JSON is not truncated (bounded globally)."""
    if provider != "groq":
        return limit
    return min(GLOBAL_OUTPUT_LIMIT, math.ceil(limit * GROQ_OUTPUT_MULTIPLIER))


class _GroqQuotaWindow:
    """Pace dispatch under the transport lock using an estimated per-request charge."""

    def __init__(self, *, now=monotonic, wait=sleep):
        self._now = now
        self._wait = wait
        self._dispatches = deque()

    def wait_for_capacity(self, charge):
        if charge > GROQ_PUBLISHED_FREE_TPM:
            raise ValueError("A single request exceeds the local Groq quota estimate.")
        started = self._now()
        while True:
            now = self._now()
            while (
                self._dispatches
                and now - self._dispatches[0][0] >= GROQ_QUOTA_WINDOW_SECONDS
            ):
                self._dispatches.popleft()
            if (
                charge + sum(tokens for _, tokens in self._dispatches)
                <= GROQ_PUBLISHED_FREE_TPM
            ):
                self._dispatches.append((now, charge))
                return round((now - started) * 1000, 2)
            self._wait(self._dispatches[0][0] + GROQ_QUOTA_WINDOW_SECONDS - now)


def _synthetic_dossier(*, income_conflict=False):
    applicant = Applicant(
        applicant_id=APPLICATION_ID,
        name=NAME,
        age=34,
        employment_type="salaried",
        employer_name=EMPLOYER,
        employment_years=6,
        monthly_income=85000,
        existing_emi=5000,
        monthly_expenses=15000,
        loan_amount=350000,
        loan_tenure=36,
        credit_score=760,
        bank_balance=240000,
        number_of_dependents=1,
    )
    # Omit age from the PDF to exercise the extraction advisory on a required field.
    pages = {
        "loan_application.pdf": [
            "SYNTHETIC LOAN APPLICATION FORM",
            f"Full Name: {NAME}",
            "Employment Type: SALARIED",
            f"Employer / Business: {EMPLOYER}",
            "Declared Monthly Income: INR 85,000.00",
            "Existing Monthly EMI: INR 5,000.00",
            "Declared Bank Balance: INR 240,000.00",
            "Self-Reported Credit Score: 760",
            "Requested Amount: INR 350,000.00",
            "Requested Tenure: 36 Months",
        ],
        "identity_proof.pdf": [
            "SYNTHETIC IDENTITY VERIFICATION RECORD",
            "Synthetic ID Ref: TEST-WORKFLOW-IDENTITY",
            f"Full Legal Name: {NAME}",
        ],
        "salary_slip.pdf": [
            "PAYSLIP FOR THE MONTH OF OCTOBER 2026",
            f"Employee Name: {NAME}",
            f"Employer Name: {EMPLOYER}",
            "Total Gross Earnings: 95,000.00",
            (
                "NET SALARY PAYABLE: INR 45,000.00"
                if income_conflict
                else "NET SALARY PAYABLE: INR 85,000.00"
            ),
        ],
        "bank_statement.pdf": [
            "ACCOUNT STATEMENT FOR SOFTWARE EVALUATION",
            f"Account Holder: {NAME}",
            "Account Number: TEST-WORKFLOW-ACCOUNT",
            "Statement Period: 01-Oct-2026 to 31-Oct-2026",
            "Closing Balance: INR 240,000.00",
            "RECURRING LOAN EMI AUTO-DEBIT 5,000.00",
        ],
    }
    pdfs = {}
    for filename, lines in pages.items():
        buffer = io.BytesIO()
        canvas = Canvas(buffer)
        for y, line in enumerate(lines):
            canvas.drawString(50, 780 - y * 18, line)
        canvas.save()
        pdfs[filename] = buffer.getvalue()
    return applicant, pdfs


def _assert_dossier_integrity(directory, pdfs, manifest, upload_confirmed):
    """Check every file against the receipt, independent fixture bytes and manifest."""
    if not upload_confirmed or not directory.is_dir():
        raise ValueError("Synthetic dossier upload was interrupted or unconfirmed.")
    paths = tuple(directory.iterdir())
    filenames = set(pdfs)
    if {path.name for path in paths} != filenames or any(
        path.is_symlink() or not path.is_file() for path in paths
    ):
        raise ValueError("Synthetic dossier contains missing, extra or staged files.")

    rows = {row["filename"]: row for row in manifest}
    if set(rows) != filenames or len(rows) != len(manifest):
        raise ValueError("Synthetic dossier manifest is incomplete.")
    for path in paths:
        row = rows[path.name]
        expected = hashlib.sha256(pdfs[path.name]).hexdigest()
        if (
            Path(row["file_path"]) != path
            or row["sha256"] != expected
            or hashlib.sha256(path.read_bytes()).hexdigest() != expected
            or row["superseded_at"] is not None
        ):
            raise ValueError("Synthetic dossier evidence differs from its manifest.")


def _verified_upload(service, applicant, pdfs, docs_dir):
    officer = User(
        user_id="synthetic-officer",
        username="synthetic-officer",
        full_name="Synthetic Officer",
        email="synthetic-officer@example.invalid",
        password_hash="unused-in-fixture",
        role=Role.LOAN_OFFICER,
    )
    create_submitted_application(
        applicant,
        submitted_by_user_id=officer.user_id,
        submitted_by_username=officer.username,
        submitted_by_role=officer.role.value,
        db_path=service.state_db_path,
    )
    files = [
        UploadFile(file=io.BytesIO(contents), filename=name)
        for name, contents in pdfs.items()
    ]
    try:
        receipt = asyncio.run(upload_documents(APPLICATION_ID, files, officer, service))
    finally:
        for upload in files:
            upload.file.close()
    dossier = docs_dir / APPLICATION_ID
    manifest = list_application_documents(APPLICATION_ID, db_path=service.state_db_path)
    receipt_ids = {row["document_record_id"] for row in receipt["files"]}
    _assert_dossier_integrity(
        dossier,
        pdfs,
        manifest,
        upload_confirmed=(
            receipt["uploaded"] == len(pdfs)
            and receipt_ids == {row["document_record_id"] for row in manifest}
        ),
    )
    return dossier


def _settings(tmp_path, monkeypatch, live, call_limit, cost_limit, provider="gemini"):
    state = tmp_path / "workflow.db"
    docs = tmp_path / "documents"
    root = Path(__file__).resolve().parents[1]
    (tmp_path / "models").mkdir()
    for name in ("risk_model.joblib", "risk_model_metadata.json"):
        shutil.copyfile(root / "models" / name, tmp_path / "models" / name)
    docs.mkdir()
    monkeypatch.chdir(tmp_path)
    monkeypatch.setenv("DATABASE_URL", f"sqlite:///{state}")
    monkeypatch.setenv("DOCUMENTS_BASE_DIR", str(docs))
    monkeypatch.setenv("GEMINI_ENABLED", "false")
    monkeypatch.setenv("GROQ_ENABLED", "false")
    monkeypatch.setenv("LLM_FALLBACK_ENABLED", "false")
    monkeypatch.setenv("GOOGLE_GENAI_USE_VERTEXAI", "false")
    monkeypatch.setenv("GOOGLE_GENAI_HTTP_CLIENT", "httpx2")
    for variable in (
        "HTTP_PROXY",
        "HTTPS_PROXY",
        "ALL_PROXY",
        "http_proxy",
        "https_proxy",
        "all_proxy",
    ):
        monkeypatch.delenv(variable, raising=False)
    if not live:
        for variable in (
            "GEMINI_API_KEY",
            "GEMINI_API_KEY_2",
            "GEMINI_API_KEY_3",
            "GOOGLE_API_KEY",
            "GROQ_API_KEY",
        ):
            monkeypatch.delenv(variable, raising=False)
        monkeypatch.setenv(
            "GEMINI_API_KEY" if provider == "mixed" else "GEMINI_API_KEY_2", MOCK_KEY
        )
        monkeypatch.setenv(
            "GEMINI_CREDENTIAL_SLOT", "1" if provider == "mixed" else "2"
        )
        monkeypatch.setenv("GROQ_API_KEY", MOCK_GROQ_KEY)
    get_settings.cache_clear()
    credentials = {}
    if live and provider == "groq":
        credentials = {
            "groq_api_key": os.getenv("GROQ_API_KEY", "").strip(),
            "gemini_api_key": None,
            "gemini_api_key_2": None,
            "gemini_api_key_3": None,
        }
    settings = Settings(
        _env_file=None,
        database_url=f"sqlite:///{state}",
        documents_base_dir=str(docs),
        langgraph_checkpoint_db_path=str(tmp_path / "checkpoints.db"),
        app_env="test",
        gemini_enabled=provider in ("gemini", "mixed"),
        gemini_model=MODEL,
        default_llm_provider="gemini" if provider == "mixed" else provider,
        llm_provider_profile="mixed" if provider == "mixed" else None,
        groq_enabled=provider in ("groq", "mixed"),
        groq_model=GROQ_MODEL,
        groq_base_url=GROQ_BASE_URL,
        groq_reasoning_effort="low",
        llm_fallback_enabled=False,
        llm_max_retries=0,
        llm_timeout_seconds=20,
        llm_max_calls_per_case=call_limit,
        llm_max_input_tokens=MAX_ESTIMATED_INPUT_TOKENS,
        llm_max_output_tokens=GLOBAL_OUTPUT_LIMIT,
        llm_max_estimated_cost_per_case=cost_limit,
        llm_budget_fail_closed=True,
        workflow_max_retries=0,
        workflow_interrupt_on_review=True,
        workflow_persist_snapshots=True,
        **credentials,
    )
    if provider in ("gemini", "mixed") and not settings.has_gemini_api_key():
        pytest.fail(
            "The explicitly selected Gemini credential slot is empty.", pytrace=False
        )
    if provider in ("groq", "mixed") and not settings.has_groq_api_key():
        pytest.fail("A Groq process-environment credential is required.", pytrace=False)
    return settings, state, docs


def _refs(value, keys):
    if isinstance(value, dict):
        found = set()
        for key, child in value.items():
            if key in keys and isinstance(child, list):
                found.update(item for item in child if isinstance(item, str))
            else:
                found.update(_refs(child, keys))
        return found
    if isinstance(value, list):
        return set().union(*(_refs(item, keys) for item in value))
    return set()


def _mock_workflow_payload(generation):
    schema = generation.response_schema
    assert schema is not None
    payload = _schema_payload_for(schema)
    if "referenced_evidence_ids" in payload:
        payload["referenced_evidence_ids"] = [INVENTED_EVIDENCE_ID]
    if schema.__name__ == "LLMFinancialReviewSchema":
        payload["observations"] = [
            {
                "metric_id": "dti_ratio",
                "explanation": "Synthetic contradictory commentary: DTI is 0%.",
                "recommended_followup": "Review original evidence.",
                "referenced_evidence_ids": [INVENTED_EVIDENCE_ID],
            }
        ]
    if schema.__name__ in {
        "LLMVerificationReviewSchema",
        "LLMFraudInvestigationSchema",
    }:
        packet = json.loads(
            generation.prompt.split("<UNTRUSTED_EVIDENCE_DATA>", 1)[1].split(
                "</UNTRUSTED_EVIDENCE_DATA>", 1
            )[0]
        )
        citations = [packet["available_evidence_ids"][0], INVENTED_EVIDENCE_ID]
        if schema.__name__ == "LLMVerificationReviewSchema":
            payload["discrepancy_interpretations"] = [
                {
                    "field_id": "monthly_income",
                    "contextual_explanation": "Review the documented salary discrepancy.",
                    "recommended_followup_action": "Reconcile the original payslip.",
                    "referenced_evidence_ids": citations,
                }
            ]
        else:
            payload["interpretations"] = [
                {
                    "anomaly_id": packet["flags"][0]["anomaly_id"],
                    "interpretation": "The income anomaly requires investigation.",
                    "referenced_evidence_ids": citations,
                }
            ]
    return payload


def _mock_gemini(request, generation, fault):
    if fault == "quota":
        return httpx2.Response(
            429,
            json={
                "error": {
                    "code": 429,
                    "message": "Synthetic quota error",
                    "status": "RESOURCE_EXHAUSTED",
                }
            },
            request=request,
        )
    schema = generation.response_schema
    payload = _mock_workflow_payload(generation)
    if fault == "credential_echo" and schema.__name__ == "LLMDecisionSynthesisSchema":
        payload["executive_summary"] = MOCK_KEY
    raw = json.dumps(payload)
    finish_reason = "STOP"
    input_tokens, candidate_tokens, thinking_tokens = 200, 48, 4
    if fault == "extraction_invalid" and schema.__name__ == "LLMExtractionReviewSchema":
        raw = '{"field_notes":[]}'
    if fault == "specialist_truncation":
        if schema.__name__ == "LLMVerificationReviewSchema":
            # This complete-looking response would pass schema validation on STOP.
            finish_reason = "MAX_TOKENS"
            input_tokens, candidate_tokens = 1200, 621
        if schema.__name__ == "LLMCreditRiskReviewSchema":
            raw = '{"underwriter_explanation":"Incomplete'
            finish_reason = "MAX_TOKENS"
            input_tokens, candidate_tokens = 1350, 571
    return httpx2.Response(
        200,
        request=request,
        json={
            "modelVersion": MODEL,
            "usageMetadata": {
                "promptTokenCount": input_tokens,
                "candidatesTokenCount": candidate_tokens,
                "thoughtsTokenCount": thinking_tokens,
                "totalTokenCount": input_tokens + candidate_tokens + thinking_tokens,
            },
            "candidates": [
                {
                    "content": {
                        "role": "model",
                        "parts": [{"text": raw}],
                    },
                    "finishReason": finish_reason,
                }
            ],
        },
    )


def _mock_groq(request, generation, fault):
    schema = generation.response_schema
    payload = schema.model_validate(_mock_workflow_payload(generation), extra="forbid")
    is_verification = schema.__name__ == "LLMVerificationReviewSchema"
    if fault == "specialist_http_400":
        if schema.__name__ == "LLMFinancialReviewSchema":
            return httpx2.Response(
                400,
                request=request,
                json={
                    "error": {
                        "type": "invalid_request_error",
                        "code": "invalid_json_schema",
                        "param": "response_format",
                        "path": ["observations", 3, "explanation"],
                        "message": "Synthetic private finance error canary.",
                    }
                },
            )
        if schema.__name__ == "LLMCreditRiskReviewSchema":
            return httpx2.Response(
                400,
                request=request,
                json={
                    "error": {
                        "type": "invalid_request_error",
                        "code": "json_validate_failed",
                        "failed_generation": "Synthetic private generation canary.",
                    }
                },
            )
    if fault == "quota" and is_verification:
        return httpx2.Response(
            429, request=request, json={"error": {"message": "Synthetic rate limit"}}
        )
    content = payload.model_dump_json()
    finish = "stop"
    refusal = None
    model = GROQ_MODEL
    usage = {
        "prompt_tokens": 200,
        "completion_tokens": 52,
        "completion_tokens_details": {"reasoning_tokens": 4},
        "total_tokens": 252,
    }
    if fault == "truncated" and is_verification:
        finish = "length"
    if fault == "unexpected_field" and is_verification:
        content = json.dumps(
            {**payload.model_dump(), "verified_fields": {"monthly_income": True}}
        )
    if fault == "incorrect_model" and is_verification:
        model = "unapproved-model"
    if fault == "refusal_and_empty":
        if is_verification:
            refusal = "Synthetic private refusal canary."
        if schema.__name__ == "LLMFraudInvestigationSchema":
            content = None
            del usage["completion_tokens_details"]
    if fault == "credential_echo" and schema.__name__ == "LLMDecisionSynthesisSchema":
        content = json.dumps(
            {**payload.model_dump(), "executive_summary": MOCK_GROQ_KEY}
        )
    return httpx2.Response(
        200,
        request=request,
        json={
            "id": "synthetic-workflow",
            "object": "chat.completion",
            "created": 0,
            "model": model,
            "choices": [
                {
                    "index": 0,
                    "finish_reason": finish,
                    "message": {
                        "role": "assistant",
                        "content": content,
                        "refusal": refusal,
                    },
                }
            ],
            "usage": usage,
        },
    )


def _instrument_workflow(
    manager,
    monkeypatch,
    *,
    live,
    limit,
    cost_cap,
    fault,
    groq_quota=None,
    allowed_specialists=OUTPUT_LIMITS.keys(),
):
    """Observe actual agent gates, manager responses and the HTTPS transport."""
    current_agent: ContextVar[str | None] = ContextVar(
        "workflow_smoke_agent", default=None
    )
    current_request: ContextVar[LLMGenerationRequest | None] = ContextVar(
        "workflow_smoke_request", default=None
    )
    agent_details = {}
    requests = {}
    seen_reservations = set()
    blocked = []
    default_provider = manager.settings.default_llm_provider
    mixed = manager.settings.llm_provider_profile == "mixed"

    def expected_route(agent):
        if mixed:
            return MIXED_EXPECTED[agent]
        return default_provider, GROQ_MODEL if default_provider == "groq" else MODEL

    request_lock = Lock()
    if live and (mixed or default_provider == "groq"):
        groq_quota = _GroqQuotaWindow()
    original_invoke = BaseHybridAgent._invoke_structured_llm
    original_generate = manager.generate
    original_transport = httpx2.HTTPTransport.handle_request

    def invoke(agent, **kwargs):
        agent_id = agent.agent_id.value
        token = current_agent.set(agent_id)
        try:
            structured, metadata, warning = original_invoke(agent, **kwargs)
        finally:
            current_agent.reset(token)
        details = agent_details.setdefault(agent_id, {})
        details.update(
            gate_satisfied=True,
            structured_output_valid=structured is not None,
            degraded=warning is not None,
            advisory_summary=(
                sanitize_untrusted_text(
                    getattr(structured, ADVISORY_SUMMARIES[agent_id]), 160
                )
                if structured is not None
                and not (live and (mixed or default_provider == "groq"))
                else None
            ),
            cited_ids=(
                _refs(structured.model_dump(), {"referenced_evidence_ids"})
                if structured
                else set()
            ),
            offered_ids=_refs(
                kwargs["payload_dict"], {"available_evidence_ids", "evidence_ids"}
            ),
        )
        return structured, metadata, warning

    def generate(request):
        agent = current_agent.get()
        if agent is None:
            raise RuntimeError(
                "Workflow smoke manager called outside a specialist gate."
            )
        provider, expected_model = expected_route(agent)
        if mixed and (request.provider_override, request.model_override) != (
            provider,
            expected_model,
        ):
            reject("Mixed workflow request used an unexpected specialist route.")
        token = current_request.set(request)
        try:
            response = original_generate(request)
        finally:
            current_request.reset(token)
        agent_details[agent] = {
            "requested_model": expected_model,
            "provider": response.provider,
            "error_code": response.error_code,
            "fallback_used": response.fallback_used,
            "latency_ms": response.latency_ms,
            "input_tokens": response.input_tokens,
            "output_tokens": response.output_tokens,
            "total_tokens": response.total_tokens,
            "returned_model": response.returned_model,
            "thinking_tokens": response.thinking_tokens,
            "finish_reason": response.finish_reason,
            "output_truncated": response.output_truncated,
            "validation_diagnostic": (
                response.validation_diagnostic.model_dump()
                if response.validation_diagnostic is not None
                else None
            ),
            "estimated_cost_usd": response.estimated_cost_usd,
            "cost_basis": response.cost_basis,
            "reservation_id": response.reservation_id,
        }
        if provider == "groq":
            agent_details[agent]["provider_error_diagnostic"] = (
                response.provider_error_diagnostic.model_dump()
                if response.provider_error_diagnostic is not None
                else None
            )
        return response

    def reject(reason):
        blocked.append(reason)
        raise RuntimeError(reason)

    def transport(transport_client, request):
        agent = current_agent.get()
        generation = current_request.get()
        if agent not in allowed_specialists:
            reject("Unexpected workflow smoke specialist.")
        provider, expected_model = expected_route(agent)
        is_groq = provider == "groq"
        selected_key = (
            (manager.settings.groq_api_key or "").strip()
            if is_groq
            else manager.settings.selected_gemini_api_key()
        )
        host = "api.groq.com" if is_groq else "generativelanguage.googleapis.com"
        paths = (
            {"/openai/v1/chat/completions"}
            if is_groq
            else {
                f"/v1beta/models/{MODEL}:generateContent",
                f"/v1/models/{MODEL}:generateContent",
            }
        )
        if (
            generation is None
            or generation.application_id != APPLICATION_ID
            or request.method != "POST"
            or request.url.scheme != "https"
            or request.url.host != host
            or request.url.port not in (None, 443)
            or request.url.query
            or request.url.path not in paths
        ):
            reject("Unexpected workflow smoke transport destination or application.")
        body_bytes = request.read()
        body = body_bytes.decode()
        payload = json.loads(body)
        expected_wire = generation.max_tokens
        if is_groq and generation.max_tokens is not None:
            expected_wire = min(
                GLOBAL_OUTPUT_LIMIT,
                math.ceil(
                    generation.max_tokens
                    * manager.settings.groq_output_token_multiplier
                ),
            )
        if is_groq:
            schema = generation.response_schema
            if schema is None:
                reject("Groq workflow request did not specify a response contract.")
            strict_schema = build_groq_strict_schema(schema)
            if (
                request.headers.get("authorization") != f"Bearer {selected_key}"
                or "x-goog-api-key" in request.headers
                or payload
                != {
                    "model": expected_model,
                    "messages": [
                        {"role": "system", "content": generation.system_prompt},
                        {"role": "user", "content": generation.prompt},
                    ],
                    "reasoning_effort": "low",
                    "include_reasoning": False,
                    "stream": False,
                    "temperature": generation.temperature,
                    "max_completion_tokens": expected_wire,
                    "response_format": {
                        "type": "json_schema",
                        "json_schema": {
                            "name": schema.__name__,
                            "strict": True,
                            "schema": strict_schema,
                        },
                    },
                }
            ):
                reject("Groq workflow request did not satisfy the wire contract.")
            wire_limit = payload.get("max_completion_tokens")
        elif request.headers.get("x-goog-api-key") != selected_key or (
            mixed and "authorization" in request.headers
        ):
            reject("Workflow smoke request did not use the selected credential.")
        else:
            wire_limit = payload.get("generationConfig", {}).get("maxOutputTokens")
        if (
            generation.max_tokens is None
            or generation.max_tokens != OUTPUT_LIMITS.get(agent)
            or generation.max_tokens > GLOBAL_OUTPUT_LIMIT
            or wire_limit != expected_wire
        ):
            reject("Workflow smoke request exceeds its configured output bound.")
        if (
            NAME in body
            or EMPLOYER in body
            or "TEST-WORKFLOW-ACCOUNT" in body
            or any(
                key and key.strip() and key.strip() in body
                for key in (
                    *manager.settings.gemini_api_keys(),
                    manager.settings.groq_api_key,
                )
            )
            or "<UNTRUSTED_EVIDENCE_DATA>" not in body
        ):
            reject("Workflow smoke request failed the synthetic payload check.")

        lock_started = monotonic()
        with request_lock:
            lock_wait_ms = round((monotonic() - lock_started) * 1000, 2)
            if agent in requests or len(requests) >= limit:
                reject(
                    "Workflow smoke transport rejected a repeated or excess specialist request."
                )
            quota_diagnostics = {}
            if is_groq:
                charge = len(body_bytes) + wire_limit + GROQ_PROTOCOL_HEADROOM
                if charge > GROQ_PUBLISHED_FREE_TPM:
                    reject("Groq workflow request exceeds the local quota estimate.")
                quota_diagnostics = {
                    "wire_bytes": len(body_bytes),
                    "strict_schema_bytes": len(
                        json.dumps(strict_schema, separators=(",", ":")).encode()
                    ),
                    "estimated_quota_charge": charge,
                    "dispatch_lock_wait_ms": lock_wait_ms,
                    "quota_wait_ms": (
                        groq_quota.wait_for_capacity(charge) if groq_quota else 0
                    ),
                }
            # Recheck shared committed cost after any quota wait and before transport.
            budget = manager.get_case_budget_summary(APPLICATION_ID)
            reservation = next(
                (
                    row
                    for row in budget["reservations"]
                    if row["idempotency_key"] == f"{generation.request_id}:primary"
                ),
                None,
            )
            if (
                reservation is None
                or reservation["status"] != "RESERVED"
                or reservation["is_fallback"]
                or reservation["provider"] != provider
                or reservation["model"] != expected_model
                or reservation["estimated_input_tokens"] > MAX_ESTIMATED_INPUT_TOKENS
                or reservation["estimated_output_tokens"] != expected_wire
                or budget["active_calls"] > limit
                or budget["committed_total_usd"] > cost_cap
            ):
                reject(
                    "Workflow smoke request has no qualifying persistent reservation."
                )
            reservation_id = reservation["reservation_id"]
            if reservation_id in seen_reservations:
                reject("Workflow smoke transport rejected a repeated reservation.")
            seen_reservations.add(reservation_id)
            requests[agent] = {
                "http_status": None,
                "max_output_tokens": wire_limit,
                **quota_diagnostics,
            }

        transport_started = monotonic()
        if live:
            response = original_transport(transport_client, request)
        elif is_groq:
            if fault == "mixed_bad_responses" and agent == "verification":
                response = httpx2.Response(
                    400,
                    request=request,
                    json={"error": {"code": "json_validate_failed"}},
                )
            else:
                response = _mock_groq(request, generation, fault)
        else:
            gemini_fault = (
                "quota"
                if fault == "mixed_bad_responses" and agent == "financial_analysis"
                else fault
            )
            response = _mock_gemini(request, generation, gemini_fault)
        requests[agent]["http_status"] = response.status_code
        if is_groq:
            requests[agent]["transport_response_headers_ms"] = round(
                (monotonic() - transport_started) * 1000, 2
            )
        return response

    monkeypatch.setattr(BaseHybridAgent, "_invoke_structured_llm", invoke)
    monkeypatch.setattr(manager, "generate", generate)
    monkeypatch.setattr(httpx2.HTTPTransport, "handle_request", transport)
    return agent_details, requests, blocked


def _authoritative(state: LoanCaseState):
    verification = state.verification
    finances = state.financial_analysis
    fraud = state.fraud_investigation
    risk = state.credit_risk
    eligibility = state.decision_reasoning.eligibility_outcome
    assert eligibility is not None
    assert risk.risk_score is not None and risk.risk_category is not None
    assert finances.emi_obligations["estimated_new_emi"] > 0
    assert finances.calculated_financial_ratios["dti_ratio"] > 0
    stress = finances.affordability_results["stressed_income_scenario"]
    return {
        "extracted_fields": {
            field: (item.value, item.validation_status)
            for field, item in state.documents.extracted_fields.items()
        },
        "verified_fields": verification.verified_fields,
        "discrepancies": [
            {key: value for key, value in item.items() if key != "evidence_ids"}
            for item in verification.discrepancies
        ],
        "fraud_flags": [
            (flag.rule_id, flag.severity) for flag in fraud.anomaly_indicators
        ],
        "fraud_severity": fraud.severity,
        "proof_of_fraud": fraud.proof_of_fraud_claimed,
        "emi": finances.emi_obligations,
        "ratios": finances.calculated_financial_ratios,
        "stressed_income": {
            key: value for key, value in stress.items() if key != "evidence_ids"
        },
        "risk_features": risk.risk_features,
        "risk_score": risk.risk_score,
        "risk_category": risk.risk_category,
        "risk_model": risk.model_version,
        "eligibility": (
            eligibility.status,
            eligibility.rules_evaluated,
            eligibility.rules_passed,
            eligibility.rules_failed,
            eligibility.rules_requiring_review,
        ),
        "human_review_required": state.decision_reasoning.human_review_required,
        "final_loan_execution_authorized": state.decision_reasoning.final_loan_execution_authorized,
    }


def _assert_review_boundary(result):
    assert result.interrupted and result.status == "awaiting_human_review"
    assert result.case_state is not None
    state = result.case_state
    assert state.workflow.human_review_required
    assert not state.workflow.human_review_events
    assert state.decision_reasoning.human_review_required
    assert state.decision_reasoning.final_loan_execution_authorized is False
    return state


def _collect_agent_results(service, result, state, details, requests, budget):
    audit = service.get_execution_history(thread_id=result.thread_id)
    audit_by_agent = {
        row["agent_id"]: row for row in audit if row["node_name"] == row["agent_id"]
    }
    initialize = next(row for row in audit if row["node_name"] == "initialize_case")
    assert initialize["agent_id"] == AgentIdentifier.ORCHESTRATOR.value
    checkpoint_history = service.get_checkpoint_history(thread_id=result.thread_id)
    parallel = {"verification", "fraud_investigation", "financial_analysis"}
    assert any(
        set(checkpoint["next_nodes"]) == parallel for checkpoint in checkpoint_history
    )
    assert any(checkpoint["interrupted"] for checkpoint in checkpoint_history)
    assert "initialize_case->document_intake" in result.routing_decisions

    refs_by_agent = {
        "extraction_evaluation": state.documents.evidence_references,
        "verification": state.verification.evidence_references,
        "fraud_investigation": state.fraud_investigation.supporting_evidence,
        "financial_analysis": state.financial_analysis.evidence_references,
        "credit_risk": state.credit_risk.evidence_references,
        "underwriting_decision": state.decision_reasoning.evidence_references,
    }
    all_ids = {ref.evidence_id for refs in refs_by_agent.values() for ref in refs}
    assert INVENTED_EVIDENCE_ID not in all_ids
    reservations = {row["reservation_id"]: row for row in budget["reservations"]}
    records = {}
    for role in AgentIdentifier:
        name = role.value
        if role is AgentIdentifier.ORCHESTRATOR:
            records[name] = {
                "status": "DETERMINISTIC",
                "gate_satisfied": None,
                "provider_request_attempted": False,
                "parallel_specialist_checkpoint": True,
                "human_review_interrupt": True,
                "audit_status": initialize["status"],
            }
            continue

        audit_row = audit_by_agent[name]
        assert audit_row["status"] not in {"failed", "skipped"}
        role_result = details.get(name)
        if role_result is None:
            records[name] = {
                "status": "NOT INVOKED — Gate not satisfied",
                "gate_satisfied": False,
                "provider_request_attempted": False,
                "audit_status": audit_row["status"],
            }
            continue

        cited_ids = role_result.pop("cited_ids")
        offered_ids = role_result.pop("offered_ids")
        # Some stages receive pre-existing evidence not repeated in their compact prompt.
        resolved_ids = cited_ids & {ref.evidence_id for ref in refs_by_agent[name]}
        assert resolved_ids <= offered_ids
        advisory_refs = [
            ref
            for ref in refs_by_agent[name]
            if ref.source_type is EvidenceSourceType.LLM_INTERPRETATION
        ]
        assert all(
            ref.is_inference and ref.verification_status in {"inferred", "unverified"}
            for ref in advisory_refs
        )

        reservation_id = role_result["reservation_id"]
        reservation = reservations[reservation_id] if reservation_id else None
        if name in requests:
            assert reservation is not None
            assert reservation["status"] == (
                "SETTLED" if role_result["structured_output_valid"] else "FAILED"
            )
            assert audit_row["provider"] == role_result["provider"]
            if state.workflow.provider_routing.profile == "mixed":
                durable = audit_row["provider_audit"]
                advisory = durable["advisory"]
                assert durable["profile"] == "mixed"
                assert (
                    durable["route"]
                    == advisory["requested"]
                    == {
                        "provider": role_result["provider"],
                        "model": role_result["requested_model"],
                    }
                )
                assert advisory["returned_model"] == role_result["returned_model"]
                assert (
                    advisory["structured_output_valid"]
                    == role_result["structured_output_valid"]
                )
                assert advisory["degraded"] == role_result["degraded"]
                assert advisory["reservation_status"] == reservation["status"]
                assert advisory["reservation_id"] == reservation_id
                assert advisory["provider_error_diagnostic"] == role_result.get(
                    "provider_error_diagnostic"
                )
        records[name] = {
            **role_result,
            **requests.get(name, {}),
            "provider_request_attempted": name in requests,
            "audit_status": audit_row["status"],
            "evidence_validation": {
                "cited": len(cited_ids),
                "outside_prompt": len(cited_ids - offered_ids),
                "resolved": len(resolved_ids),
            },
            "advisory_provenance_references": len(advisory_refs),
            "reservation_status": reservation["status"] if reservation else None,
            "reserved_estimated_usd": (
                reservation["reserved_cost_usd"] if reservation else None
            ),
            "settled_estimated_usd": (
                reservation["settled_cost_usd"] if reservation else None
            ),
        }
        if role_result["provider"] == "groq" and reservation:
            records[name]["estimated_input_tokens"] = reservation[
                "estimated_input_tokens"
            ]
            records[name]["specialist_elapsed_ms"] = audit_row["duration_ms"]
    return records


def _assert_credentials_absent(settings, tmp_path, outputs):
    for key in (*settings.gemini_api_keys(), settings.groq_api_key):
        if not key or not key.strip():
            continue
        key = key.strip()
        if any(key in output for output in outputs) or any(
            key.encode() in path.read_bytes()
            for path in tmp_path.glob("*.db*")
            if path.is_file()
        ):
            pytest.fail(
                "Credential material was detected in a workflow artifact.",
                pytrace=False,
            )


def _assert_income_discrepancy_preserved(state: LoanCaseState):
    verification = state.verification
    (discrepancy,) = [
        item
        for item in verification.discrepancies
        if item["field_id"] == "monthly_income" and item["category"] == "INCOME"
    ]
    assert discrepancy["values"]["declared"] == 85_000
    assert 45_000 in discrepancy["values"].values()
    assert "monthly_income" not in verification.verified_fields
    assert discrepancy["explanation"] in verification.unresolved_questions
    assert (
        discrepancy["explanation"]
        in state.decision_reasoning.outstanding_review_requirements
    )
    assert any(
        finding.startswith("[DETERMINISTIC | INCONSISTENT] monthly_income:")
        for finding in verification.verification_findings
    )
    for finding in verification.verification_findings:
        label = finding.split("]", 1)[0]
        assert "HUMAN_VERIFIED" not in label
        if label.startswith("[LLM_INTERPRETATION"):
            assert label == "[LLM_INTERPRETATION | UNVERIFIED"

    assert state.fraud_investigation.anomaly_indicators
    assert state.fraud_investigation.proof_of_fraud_claimed is False
    finances = state.financial_analysis
    stress = finances.affordability_results["stressed_income_scenario"]
    assert stress["status"] == "MATERIAL_DIVERGENCE"
    assert stress["declared_monthly_income"] == 85_000
    assert stress["extracted_net_salary"] == 45_000
    assert stress["material_divergence"] and stress["human_review_required"]
    assert (
        stress["stressed_dti_ratio"] > finances.calculated_financial_ratios["dti_ratio"]
    )
    assert state.decision_reasoning.recommendation in {
        DecisionOutcome.MANUAL_REVIEW,
        DecisionOutcome.REJECT,
    }


def _run_workflow(
    tmp_path,
    monkeypatch,
    *,
    live=False,
    call_limit=MAX_CALLS,
    cost_cap=COST_CAP,
    fault=None,
    income_conflict=False,
    provider="gemini",
    groq_quota=None,
):
    if live and provider == "groq" and not _groq_workflow_opted_in():
        pytest.fail("Groq workflow requires separate authorization.", pytrace=False)
    if live and provider == "mixed" and not _mixed_workflow_opted_in():
        pytest.fail("Mixed workflow requires separate authorization.", pytrace=False)
    config, db_path, documents = _settings(
        tmp_path, monkeypatch, live, call_limit, cost_cap, provider
    )
    manager = ProviderManager(config, budget_db_path=str(db_path))
    service = UnderwritingWorkflowService(
        settings=config,
        provider_manager=manager,
        documents_dir=str(documents),
        checkpoint_db_path=config.langgraph_checkpoint_db_path,
        state_db_path=str(db_path),
    )
    baseline = UnderwritingWorkflowService(
        settings=config.model_copy(
            update={"gemini_enabled": False, "groq_enabled": False}
        ),
        enable_llm=False,
        documents_dir=str(tmp_path / "baseline-documents"),
        checkpoint_db_path=str(tmp_path / "baseline-checkpoints.db"),
        state_db_path=str(tmp_path / "baseline.db"),
    )
    arguments = {
        "application_id": APPLICATION_ID,
        "sync_legacy_projection": False,
        "raise_on_error": True,
    }
    try:
        applicant, pdfs = _synthetic_dossier(income_conflict=income_conflict)
        dossier = _verified_upload(service, applicant, pdfs, documents)
        arguments.update(applicant=applicant, package_dir=str(dossier))
        with monkeypatch.context() as local:
            baseline_documents = tmp_path / "baseline-documents"
            local.setenv("DOCUMENTS_BASE_DIR", str(baseline_documents))
            local.setattr(
                "app.api.routes.documents.DOCUMENTS_BASE_DIR", str(baseline_documents)
            )
            baseline_dossier = _verified_upload(
                baseline, applicant, pdfs, baseline_documents
            )
        local_result = baseline.start_workflow(
            **(arguments | {"package_dir": str(baseline_dossier)})
        )
        authoritative = _authoritative(_assert_review_boundary(local_result))
        _assert_dossier_integrity(
            dossier,
            pdfs,
            list_application_documents(APPLICATION_ID, db_path=str(db_path)),
            True,
        )
        details, requests, blocked = _instrument_workflow(
            manager,
            monkeypatch,
            live=live,
            limit=call_limit,
            cost_cap=cost_cap,
            fault=fault,
            groq_quota=groq_quota,
        )
        result = service.start_workflow(**arguments)
        assert not blocked
        state = _assert_review_boundary(result)
        assert _authoritative(state) == authoritative
        if income_conflict:
            _assert_income_discrepancy_preserved(state)
        assert service.get_workflow_state(thread_id=result.thread_id) is not None
        assert Path(config.langgraph_checkpoint_db_path).is_file()

        budget = service.get_budget_summary(application_id=APPLICATION_ID)
        assert len(requests) == budget["active_calls"] <= call_limit
        assert len(budget["reservations"]) == len(requests)
        assert (
            budget["reserved_open_usd"] == 0
            and budget["committed_total_usd"] <= cost_cap
        )
        assert len(manager.telemetry.list_records()) == len(details)
        records = _collect_agent_results(
            service, result, state, details, requests, budget
        )
        safe_summary = {"physical_requests": len(requests), "agents": records}
        if provider in ("groq", "mixed"):
            safe_summary["budget"] = {
                name: budget[name]
                for name in (
                    "active_calls",
                    "reserved_open_usd",
                    "settled_total_usd",
                    "committed_total_usd",
                )
            }
        if provider == "mixed":
            plan = state.workflow.provider_routing
            assert plan.profile == "mixed"
            assert {
                name: (route.provider, route.model)
                for name, route in plan.specialists.items()
            } == MIXED_EXPECTED
            assert (
                service.get_workflow_state(
                    thread_id=result.thread_id
                ).workflow.provider_routing
                == plan
            )
            safe_summary["provider_profile"] = plan.profile
        diagnostic = json.dumps(safe_summary, sort_keys=True)
        _assert_credentials_absent(
            config,
            tmp_path,
            [
                diagnostic,
                state.model_dump_json(),
                repr(manager.telemetry.list_records()),
                repr(service.get_execution_history(thread_id=result.thread_id)),
            ],
        )
        print(diagnostic)
        return records, budget
    finally:
        service.shutdown()
        baseline.shutdown()
        get_settings.cache_clear()


@pytest.mark.parametrize(
    ("call_limit", "cost_cap", "fault", "expected_error"),
    [
        (MAX_CALLS, COST_CAP, None, None),
        (MAX_CALLS, COST_CAP, "quota", "RATE_LIMIT"),
        (MAX_CALLS, COST_CAP, "credential_echo", None),
        (
            MAX_CALLS,
            COST_CAP,
            "extraction_invalid",
            "STRUCTURED_OUTPUT_VALIDATION_ERROR",
        ),
        (1, COST_CAP, None, "COST_LIMIT_EXCEEDED"),
        (MAX_CALLS, 0, None, "COST_LIMIT_EXCEEDED"),
    ],
)
def test_gemini_workflow_with_mock_transport(
    tmp_path, monkeypatch, call_limit, cost_cap, fault, expected_error
):
    records, budget = _run_workflow(
        tmp_path,
        monkeypatch,
        call_limit=call_limit,
        cost_cap=cost_cap,
        fault=fault,
    )
    attempted = [
        record for record in records.values() if record["provider_request_attempted"]
    ]
    failures = {
        record.get("error_code")
        for record in records.values()
        if record.get("error_code")
    }
    assert failures == ({expected_error} if expected_error else set())
    if fault == "quota":
        assert attempted and all(record["degraded"] for record in attempted)
    elif fault == "extraction_invalid":
        extraction = records["extraction_evaluation"]
        assert (
            extraction["degraded"] and extraction["audit_status"] == "requires_review"
        )
        assert extraction["reservation_status"] == "FAILED"
        assert extraction["cost_basis"] == "PROVIDER_REPORTED_TOKENS"
        assert extraction["total_tokens"] == 252
        assert extraction["validation_diagnostic"]["stage"] == "schema_validation"
        assert all(
            record["structured_output_valid"]
            for record in attempted
            if record is not extraction
        )
    elif fault == "credential_echo":
        assert records["underwriting_decision"]["structured_output_valid"]
        assert (
            records["underwriting_decision"]["advisory_summary"] == "[REDACTED_SECRET]"
        )
    elif cost_cap == 0:
        assert not attempted
    else:
        assert attempted and all(
            record["structured_output_valid"] for record in attempted
        )
    if call_limit == 1:
        assert len(attempted) == budget["active_calls"] == 1
    if expected_error is None:
        assert records["credit_risk"]["provider_request_attempted"]
        assert records["underwriting_decision"]["provider_request_attempted"]
        assert all(record.get("advisory_summary") for record in attempted)


@pytest.mark.parametrize(
    "fault", ["unconfirmed", "staging", "missing_pdf", "missing_record", "hash"]
)
def test_synthetic_dossier_integrity_fails_closed(tmp_path, fault):
    data = b"synthetic bytes"
    name = "intended.pdf"
    path = tmp_path / name
    path.write_bytes(data)
    manifest = [
        {
            "filename": name,
            "file_path": str(path),
            "sha256": hashlib.sha256(data).hexdigest(),
            "superseded_at": None,
        }
    ]
    if fault == "staging":
        (tmp_path / ".loan-upload-interrupted").mkdir()
    elif fault == "missing_pdf":
        path.unlink()
    elif fault == "missing_record":
        manifest.clear()
    elif fault == "hash":
        path.write_bytes(b"mismatched bytes")
    with pytest.raises(ValueError, match="Synthetic dossier"):
        _assert_dossier_integrity(
            tmp_path, {name: data}, manifest, upload_confirmed=fault != "unconfirmed"
        )


def _live_opted_in():
    return (
        os.getenv("RUN_LIVE_GEMINI_WORKFLOW_TEST") == "1"
        and os.getenv("GEMINI_WORKFLOW_AUTHORIZED") == "1"
    )


@pytest.mark.parametrize("flags", [("0", "0"), ("1", "0"), ("0", "1"), ("1", "1")])
def test_live_workflow_requires_both_opt_ins(monkeypatch, flags):
    monkeypatch.setenv("RUN_LIVE_GEMINI_WORKFLOW_TEST", flags[0])
    monkeypatch.setenv("GEMINI_WORKFLOW_AUTHORIZED", flags[1])
    assert _live_opted_in() is (flags == ("1", "1"))


@pytest.mark.skipif(
    not _live_opted_in(),
    reason="Explicit opt-in and authorization required for a live Gemini workflow.",
)
def test_live_supervised_gemini_workflow(tmp_path, monkeypatch):
    if (
        not _live_opted_in()
        or os.getenv("PYTEST_XDIST_WORKER")
        or os.getenv("GEMINI_CREDENTIAL_SLOT") not in {"1", "2", "3"}
        or not _LIVE_RUN_CLAIM.acquire(blocking=False)
    ):
        pytest.fail(
            "Live workflow requires one authorized process and an explicit credential slot.",
            pytrace=False,
        )
    records, budget = _run_workflow(tmp_path, monkeypatch, live=True)
    attempted = [
        record for record in records.values() if record["provider_request_attempted"]
    ]
    if (
        not 0 < budget["active_calls"] <= MAX_CALLS
        or any(record.get("degraded") for record in records.values())
        or any(
            not record["structured_output_valid"]
            or record["http_status"] != 200
            or record["returned_model"] not in (None, MODEL, f"models/{MODEL}")
            for record in attempted
        )
        or not records["credit_risk"]["provider_request_attempted"]
        or not records["underwriting_decision"]["provider_request_attempted"]
    ):
        pytest.fail(
            "The live workflow did not satisfy acceptance criteria. Review the safe agent diagnostics.",
            pytrace=False,
        )


def _assert_discrepancy_acceptance(records, budget, model=MODEL):
    assert budget["active_calls"] == len(OUTPUT_LIMITS) == MAX_CALLS
    assert len(budget["reservations"]) == MAX_CALLS
    assert budget["committed_total_usd"] <= COST_CAP
    for specialist in OUTPUT_LIMITS:
        record = records[specialist]
        assert record["gate_satisfied"] and record["provider_request_attempted"]
        assert record["http_status"] == 200
        assert record["structured_output_valid"] and not record["degraded"]
        assert not record["fallback_used"] and not record["output_truncated"]
        expected_model = model or MIXED_EXPECTED[specialist][1]
        assert record["returned_model"] in (
            None,
            expected_model,
            f"models/{expected_model}",
        )
        assert record["reservation_status"] == "SETTLED"
        assert record["validation_diagnostic"] is None
        evidence = record["evidence_validation"]
        assert evidence["resolved"] <= evidence["cited"] - evidence["outside_prompt"]


def _assert_groq_discrepancy_acceptance(records, budget):
    _assert_discrepancy_acceptance(records, budget, GROQ_MODEL)
    assert budget["reserved_open_usd"] == 0
    for specialist, limit in OUTPUT_LIMITS.items():
        record = records[specialist]
        assert record["provider"] == "groq"
        assert record["requested_model"] == record["returned_model"] == GROQ_MODEL
        assert record["finish_reason"] == "stop"
        assert record["max_output_tokens"] == _expected_limit(limit, record["provider"])
        assert record["error_code"] is None
        assert record["provider_error_diagnostic"] is None
        input_tokens = record["input_tokens"]
        output_tokens = record["output_tokens"]
        reasoning = record["thinking_tokens"]
        total = record["total_tokens"]
        if reasoning is not None and output_tokens is not None:
            assert reasoning <= output_tokens
        if input_tokens is not None and output_tokens is not None:
            assert record["cost_basis"] == "PROVIDER_REPORTED_TOKENS"
            if total is not None:
                assert total == input_tokens + output_tokens


def test_discrepancy_workflow_mocked(tmp_path, monkeypatch):
    records, budget = _run_workflow(tmp_path, monkeypatch, income_conflict=True)
    _assert_discrepancy_acceptance(records, budget)
    assert {
        specialist: record["max_output_tokens"]
        for specialist, record in records.items()
        if record["provider_request_attempted"]
    } == {
        "extraction_evaluation": 450,
        "verification": 650,
        "fraud_investigation": FRAUD_MAX_OUTPUT_TOKENS,
        "financial_analysis": 400,
        "credit_risk": 600,
        "underwriting_decision": DECISION_MAX_OUTPUT_TOKENS,
    }
    for reservation in budget["reservations"]:
        expected_cost = (
            reservation["estimated_input_tokens"] * 0.25
            + reservation["estimated_output_tokens"] * 1.50
        ) / 1_000_000
        assert reservation["reserved_cost_usd"] == pytest.approx(expected_cost)
    for specialist in ("verification", "fraud_investigation"):
        assert records[specialist]["advisory_provenance_references"] > 0
        assert records[specialist]["evidence_validation"] == {
            "cited": 2,
            "outside_prompt": 1,
            "resolved": 1,
        }


@pytest.mark.parametrize(
    "income_conflict", [False, True], ids=["complete", "discrepancy"]
)
def test_groq_workflow_mocked(tmp_path, monkeypatch, income_conflict):
    seconds = [0.0]

    def advance(delay):
        seconds[0] += delay

    quota = _GroqQuotaWindow(now=lambda: seconds[0], wait=advance)
    records, budget = _run_workflow(
        tmp_path,
        monkeypatch,
        provider="groq",
        income_conflict=income_conflict,
        groq_quota=quota,
    )
    if income_conflict:
        _assert_groq_discrepancy_acceptance(records, budget)
        assert seconds[0] >= GROQ_QUOTA_WINDOW_SECONDS
        for specialist in ("verification", "fraud_investigation"):
            assert records[specialist]["evidence_validation"] == {
                "cited": 2,
                "outside_prompt": 1,
                "resolved": 1,
            }
    # Phase 1 (F-13): the dossier omits age, so the verification specialist now
    # records an UNAVAILABLE age finding and its advisory gate opens.
    assert records["verification"]["provider_request_attempted"]
    assert budget["active_calls"] == (6 if income_conflict else 5)
    for role, record in records.items():
        if record["provider_request_attempted"]:
            assert (
                record["provider"] == "groq" and record["returned_model"] == GROQ_MODEL
            )
            assert record["max_output_tokens"] == _expected_limit(
                OUTPUT_LIMITS[role], record["provider"]
            )
            assert record["structured_output_valid"] and not record["fallback_used"]
            assert record["finish_reason"] == "stop"
            assert record["reservation_status"] == "SETTLED"
            assert record["thinking_tokens"] == 4
            assert record["output_tokens"] == 52
            assert record["estimated_quota_charge"] <= GROQ_PUBLISHED_FREE_TPM
            assert record["strict_schema_bytes"] < record["wire_bytes"]
            assert record["dispatch_lock_wait_ms"] >= 0
            assert (
                0
                <= record["transport_response_headers_ms"]
                <= record["specialist_elapsed_ms"]
            )
    for row in budget["reservations"]:
        expected_cost = (
            row["estimated_input_tokens"] * 0.17 + row["estimated_output_tokens"] * 0.36
        ) / 1_000_000
        assert row["reserved_cost_usd"] == pytest.approx(expected_cost, abs=0.000000005)
    if income_conflict:
        assert sum(
            row["estimated_output_tokens"] for row in budget["reservations"]
        ) == sum(_expected_limit(limit, "groq") for limit in OUTPUT_LIMITS.values())
        assert budget["settled_total_usd"] == pytest.approx(0.00031632)


def test_groq_workflow_preserves_two_http_400_failures(tmp_path, monkeypatch, capsys):
    records, budget = _run_workflow(
        tmp_path,
        monkeypatch,
        provider="groq",
        income_conflict=True,
        fault="specialist_http_400",
    )
    assert budget["active_calls"] == MAX_CALLS
    assert budget["reserved_open_usd"] == 0
    assert sum(row["status"] == "SETTLED" for row in budget["reservations"]) == 4
    for specialist in ("financial_analysis", "credit_risk"):
        record = records[specialist]
        assert record["http_status"] == 400 and record["provider_request_attempted"]
        assert record["error_code"] == "INVALID_REQUEST"
        assert not record["structured_output_valid"] and record["degraded"]
        assert record["provider"] == "groq" and not record["fallback_used"]
        assert not record["output_truncated"] and record["finish_reason"] is None
        assert record["input_tokens"] is record["output_tokens"] is None
        assert record["thinking_tokens"] is record["returned_model"] is None
        assert record["cost_basis"] == "WORST_CASE_ESTIMATE"
        assert record["reservation_status"] == "FAILED"
        assert record["reserved_estimated_usd"] == record["settled_estimated_usd"]
    financial = records["financial_analysis"]["provider_error_diagnostic"]
    credit = records["credit_risk"]["provider_error_diagnostic"]
    assert financial["category"] == "invalid_strict_schema"
    assert financial["schema_field_path"] == "$.observations[].explanation"
    assert credit["category"] == "provider_structured_generation_failure"
    assert credit["failed_generation_present"] and credit["schema_field_path"] is None
    assert "canary" not in capsys.readouterr().out
    with pytest.raises(AssertionError):
        _assert_groq_discrepancy_acceptance(records, budget)


@pytest.mark.parametrize(
    "fault,stages",
    [
        ("truncated", {"verification": "output_truncated"}),
        ("unexpected_field", {"verification": "schema_validation"}),
        ("incorrect_model", {"verification": "model_attribution"}),
        (
            "refusal_and_empty",
            {
                "verification": "provider_refusal",
                "fraud_investigation": "empty_response",
            },
        ),
        ("quota", {"verification": None}),
    ],
)
def test_groq_workflow_failed_responses_never_pass_acceptance(
    tmp_path, monkeypatch, capsys, fault, stages
):
    records, budget = _run_workflow(
        tmp_path, monkeypatch, provider="groq", income_conflict=True, fault=fault
    )
    assert budget["active_calls"] == MAX_CALLS
    assert sum(
        row["status"] == "SETTLED" for row in budget["reservations"]
    ) == MAX_CALLS - len(stages)
    assert all(
        record.get("provider") == "groq" and not record["fallback_used"]
        for record in records.values()
        if record["provider_request_attempted"]
    )
    reservations = {row["reservation_id"]: row for row in budget["reservations"]}
    for specialist, stage in stages.items():
        record = records[specialist]
        row = reservations[record["reservation_id"]]
        assert record["provider_request_attempted"] and record["degraded"]
        assert row["status"] == "FAILED" and record["structured_output_valid"] is False
        if stage is None:
            assert record["http_status"] == 429
            assert record["error_code"] == "RATE_LIMIT"
            assert record["validation_diagnostic"] is None
            assert row["cost_basis"] == "WORST_CASE_ESTIMATE"
            assert row["settled_cost_usd"] == row["reserved_cost_usd"]
        else:
            assert record["http_status"] == 200
            assert record["validation_diagnostic"]["stage"] == stage
            assert record["output_truncated"] is (stage == "output_truncated")
            assert row["cost_basis"] == "PROVIDER_REPORTED_TOKENS"
            assert row["actual_output_tokens"] == record["output_tokens"] == 52
            assert record["thinking_tokens"] == (
                None if stage == "empty_response" else 4
            )
            assert row["settled_cost_usd"] == pytest.approx(0.00005272)
    assert "Synthetic private refusal canary." not in capsys.readouterr().out
    with pytest.raises(AssertionError):
        _assert_groq_discrepancy_acceptance(records, budget)


@pytest.mark.parametrize(
    ("call_limit", "cost_cap", "expected_calls"), [(1, COST_CAP, 1), (MAX_CALLS, 0, 0)]
)
def test_groq_workflow_stays_within_aggregate_limits(
    tmp_path, monkeypatch, call_limit, cost_cap, expected_calls
):
    records, budget = _run_workflow(
        tmp_path,
        monkeypatch,
        provider="groq",
        income_conflict=True,
        call_limit=call_limit,
        cost_cap=cost_cap,
    )
    assert budget["active_calls"] == expected_calls
    assert any(
        record.get("error_code") == "COST_LIMIT_EXCEEDED" for record in records.values()
    )
    with pytest.raises(AssertionError):
        _assert_groq_discrepancy_acceptance(records, budget)


def test_groq_workflow_redacts_credential_echo(tmp_path, monkeypatch, capsys):
    records, budget = _run_workflow(
        tmp_path,
        monkeypatch,
        provider="groq",
        income_conflict=True,
        fault="credential_echo",
    )
    _assert_groq_discrepancy_acceptance(records, budget)
    assert records["underwriting_decision"]["advisory_summary"] == "[REDACTED_SECRET]"
    assert MOCK_GROQ_KEY not in capsys.readouterr().out


def test_groq_quota_window_rejects_single_request_over_limit():
    with pytest.raises(ValueError, match="single request exceeds"):
        _GroqQuotaWindow().wait_for_capacity(GROQ_PUBLISHED_FREE_TPM + 1)


def test_failed_discrepancy_attempt_consumes_slot_without_passing_acceptance(
    tmp_path, monkeypatch
):
    records, budget = _run_workflow(
        tmp_path, monkeypatch, income_conflict=True, fault="extraction_invalid"
    )
    record = records["extraction_evaluation"]
    assert record["reservation_status"] == "FAILED"
    assert record["validation_diagnostic"]["stage"] == "schema_validation"
    assert budget["active_calls"] == MAX_CALLS
    assert sum(row["status"] == "SETTLED" for row in budget["reservations"]) == 5
    with pytest.raises(AssertionError):
        _assert_discrepancy_acceptance(records, budget)


def test_truncated_specialists_consume_slots_and_keep_reported_usage(
    tmp_path, monkeypatch
):
    records, budget = _run_workflow(
        tmp_path, monkeypatch, income_conflict=True, fault="specialist_truncation"
    )
    assert budget["active_calls"] == len(budget["reservations"]) == MAX_CALLS
    assert sum(row["status"] == "SETTLED" for row in budget["reservations"]) == 4
    reservations = {row["reservation_id"]: row for row in budget["reservations"]}
    for specialist, input_tokens, output_tokens in (
        ("verification", 1200, 625),
        ("credit_risk", 1350, 575),
    ):
        record = records[specialist]
        assert record["http_status"] == 200
        assert record["finish_reason"] == "MAX_TOKENS" and record["output_truncated"]
        assert record["degraded"] and not record["structured_output_valid"]
        assert not record["fallback_used"]
        assert record["validation_diagnostic"]["stage"] == "output_truncated"
        assert record["error_code"] == "STRUCTURED_OUTPUT_VALIDATION_ERROR"
        assert record["reservation_status"] == "FAILED"
        reservation = reservations[record["reservation_id"]]
        for label, expected in (
            ("input_tokens", input_tokens),
            ("output_tokens", output_tokens),
            ("total_tokens", input_tokens + output_tokens),
        ):
            assert record[label] == reservation[f"actual_{label}"] == expected
        expected_cost = (input_tokens * 0.25 + output_tokens * 1.50) / 1_000_000
        assert reservation["cost_basis"] == "PROVIDER_REPORTED_TOKENS"
        assert record["settled_estimated_usd"] == pytest.approx(expected_cost)
        assert record["settled_estimated_usd"] > record["reserved_estimated_usd"]
    with pytest.raises(AssertionError):
        _assert_discrepancy_acceptance(records, budget)


def _discrepancy_opted_in():
    return (
        os.getenv("RUN_LIVE_GEMINI_DISCREPANCY_TEST") == "1"
        and os.getenv("GEMINI_DISCREPANCY_AUTHORIZED") == "1"
    )


@pytest.mark.parametrize("flags", [("0", "0"), ("1", "0"), ("0", "1"), ("1", "1")])
def test_live_discrepancy_requires_both_opt_ins(monkeypatch, flags):
    monkeypatch.setenv("RUN_LIVE_GEMINI_DISCREPANCY_TEST", flags[0])
    monkeypatch.setenv("GEMINI_DISCREPANCY_AUTHORIZED", flags[1])
    assert _discrepancy_opted_in() is (flags == ("1", "1"))


@pytest.mark.skipif(
    not _discrepancy_opted_in(),
    reason="Explicit opt-in and separate authorization required for the live discrepancy workflow.",
)
def test_live_supervised_gemini_discrepancy_workflow(tmp_path, monkeypatch):
    if (
        not _discrepancy_opted_in()
        or os.getenv("PYTEST_XDIST_WORKER")
        or os.getenv("GEMINI_CREDENTIAL_SLOT") != "1"
        or not _LIVE_RUN_CLAIM.acquire(blocking=False)
    ):
        pytest.fail(
            "Discrepancy workflow requires one authorized process and the primary Gemini slot.",
            pytrace=False,
        )
    records, budget = _run_workflow(
        tmp_path, monkeypatch, live=True, income_conflict=True
    )
    _assert_discrepancy_acceptance(records, budget)


def _groq_workflow_opted_in():
    return (
        os.getenv("RUN_LIVE_GROQ_WORKFLOW_TEST") == "1"
        and os.getenv("GROQ_WORKFLOW_AUTHORIZED") == "1"
    )


@pytest.mark.parametrize("flags", [("0", "0"), ("1", "0"), ("0", "1"), ("1", "1")])
def test_live_groq_workflow_requires_both_opt_ins(monkeypatch, flags):
    monkeypatch.setenv("RUN_LIVE_GROQ_WORKFLOW_TEST", flags[0])
    monkeypatch.setenv("GROQ_WORKFLOW_AUTHORIZED", flags[1])
    assert _groq_workflow_opted_in() is (flags == ("1", "1"))


@pytest.mark.skipif(
    not _groq_workflow_opted_in(),
    reason="Explicit opt-in and separate authorization required for the Groq discrepancy workflow.",
)
def test_live_supervised_groq_discrepancy_workflow(tmp_path, monkeypatch):
    if (
        not _groq_workflow_opted_in()
        or os.getenv("PYTEST_XDIST_WORKER")
        or not _LIVE_RUN_CLAIM.acquire(blocking=False)
    ):
        pytest.fail(
            "Groq discrepancy workflow requires one authorized process.", pytrace=False
        )
    try:
        records, budget = _run_workflow(
            tmp_path, monkeypatch, live=True, income_conflict=True, provider="groq"
        )
        _assert_groq_discrepancy_acceptance(records, budget)
    except AssertionError:
        pytest.fail(
            "The Groq workflow did not satisfy acceptance criteria. Review the safe diagnostics.",
            pytrace=False,
        )


EXTRACTION_DIAGNOSTIC_CAP = 0.002


def _run_isolated_extraction(tmp_path, monkeypatch, *, live):
    config, db_path, documents = _settings(
        tmp_path, monkeypatch, live, 1, EXTRACTION_DIAGNOSTIC_CAP
    )
    baseline = UnderwritingWorkflowService(
        settings=config.model_copy(update={"gemini_enabled": False}),
        enable_llm=False,
        documents_dir=str(documents),
        state_db_path=str(db_path),
        checkpoint_db_path=config.langgraph_checkpoint_db_path,
    )
    manager = ProviderManager(config, budget_db_path=str(db_path))
    captured = []
    build_input = baseline.orchestrator.extraction_agent.build_input_contract

    def capture_input(state):
        contract = build_input(state)
        captured.append(contract)
        return contract

    try:
        monkeypatch.setattr(
            baseline.orchestrator.extraction_agent,
            "build_input_contract",
            capture_input,
        )
        applicant, pdfs = _synthetic_dossier()
        dossier = _verified_upload(baseline, applicant, pdfs, documents)
        result = baseline.start_workflow(
            application_id=APPLICATION_ID,
            applicant=applicant,
            package_dir=str(dossier),
            sync_legacy_projection=False,
            raise_on_error=True,
        )
        _assert_review_boundary(result)
        (contract,) = captured
        details, requests, blocked = _instrument_workflow(
            manager,
            monkeypatch,
            live=live,
            limit=1,
            cost_cap=EXTRACTION_DIAGNOSTIC_CAP,
            fault=None,
        )
        output = ExtractionEvaluationAgent(provider_manager=manager).run(contract)
        assert not blocked
        role = AgentIdentifier.EXTRACTION_EVALUATION.value
        assert set(requests) == {role}
        budget = manager.get_case_budget_summary(APPLICATION_ID)
        assert budget["active_calls"] == 1
        (row,) = budget["reservations"]
        record = details[role]
        # Keep the terminal artifact diagnostic-only.
        record.pop("advisory_summary")
        record.pop("offered_ids")
        record.pop("cited_ids")
        diagnostic = json.dumps(
            {
                "agent": role,
                "physical_requests": len(requests),
                "provider": {**record, **requests[role]},
                "reservation_status": row["status"],
                "settled_estimated_usd": row["settled_cost_usd"],
            },
            sort_keys=True,
        )
        _assert_credentials_absent(
            config, tmp_path, [diagnostic, output.model_dump_json()]
        )
        print(diagnostic)
        assert record["structured_output_valid"] and not record["degraded"]
        assert record["returned_model"] in (None, MODEL, f"models/{MODEL}")
        assert (
            row["status"] == "SETTLED"
            and row["reservation_id"] == record["reservation_id"]
        )
        assert budget["reserved_open_usd"] == 0
        assert budget["committed_total_usd"] <= EXTRACTION_DIAGNOSTIC_CAP
    finally:
        baseline.shutdown()
        get_settings.cache_clear()


def test_isolated_extraction_diagnostic_mocked(tmp_path, monkeypatch):
    _run_isolated_extraction(tmp_path, monkeypatch, live=False)


def _extraction_diagnostic_opted_in():
    return (
        os.getenv("RUN_LIVE_GEMINI_EXTRACTION_TEST") == "1"
        and os.getenv("GEMINI_EXTRACTION_AUTHORIZED") == "1"
    )


@pytest.mark.skipif(
    not _extraction_diagnostic_opted_in(),
    reason="Explicit opt-in and authorization required for one Extraction Evaluation request.",
)
def test_live_extraction_diagnostic(tmp_path, monkeypatch):
    if (
        not _extraction_diagnostic_opted_in()
        or os.getenv("PYTEST_XDIST_WORKER")
        or os.getenv("GEMINI_CREDENTIAL_SLOT") != "1"
        or not _LIVE_RUN_CLAIM.acquire(blocking=False)
    ):
        pytest.fail(
            "Diagnostic requires one authorized process and the primary credential slot.",
            pytrace=False,
        )
    _run_isolated_extraction(tmp_path, monkeypatch, live=True)


GROQ_SPECIALIST_DIAGNOSTIC_CAP = 0.002
_GROQ_DIAGNOSTIC_AGENTS = {
    "financial_analysis": "financial_agent",
    "credit_risk": "credit_risk_agent",
}


def _groq_diagnostic_flags(specialist):
    prefix = f"GROQ_{specialist.upper()}_DIAGNOSTIC"
    return (f"RUN_LIVE_{prefix}", f"{prefix}_AUTHORIZED")


def _groq_diagnostic_opted_in(specialist):
    enabled = {
        name
        for name in _GROQ_DIAGNOSTIC_AGENTS
        if all(os.getenv(flag) == "1" for flag in _groq_diagnostic_flags(name))
    }
    return enabled == {specialist}


def _run_groq_specialist_diagnostic(
    tmp_path, monkeypatch, specialist, *, live, fault=None
):
    if live and not _groq_diagnostic_opted_in(specialist):
        pytest.fail("Authorize exactly one Groq specialist diagnostic.", pytrace=False)
    config, db_path, documents = _settings(
        tmp_path, monkeypatch, live, 1, GROQ_SPECIALIST_DIAGNOSTIC_CAP, "groq"
    )
    baseline = UnderwritingWorkflowService(
        settings=config.model_copy(update={"groq_enabled": False}),
        enable_llm=False,
        documents_dir=str(documents),
        state_db_path=str(db_path),
        checkpoint_db_path=config.langgraph_checkpoint_db_path,
    )
    manager = ProviderManager(config, budget_db_path=str(db_path))
    agent = getattr(baseline.orchestrator, _GROQ_DIAGNOSTIC_AGENTS[specialist])
    captured = []
    build_input = agent.build_input_contract

    def capture_input(state):
        contract = build_input(state)
        captured.append((state, contract))
        return contract

    try:
        with monkeypatch.context() as capture:
            capture.setattr(agent, "build_input_contract", capture_input)
            applicant, pdfs = _synthetic_dossier(income_conflict=True)
            dossier = _verified_upload(baseline, applicant, pdfs, documents)
            result = baseline.start_workflow(
                application_id=APPLICATION_ID,
                applicant=applicant,
                package_dir=str(dossier),
                sync_legacy_projection=False,
                raise_on_error=True,
            )
        reviewed = _assert_review_boundary(result)
        _assert_income_discrepancy_preserved(reviewed)
        ((baseline_input, contract),) = captured

        details, requests, blocked = _instrument_workflow(
            manager,
            monkeypatch,
            live=live,
            limit=1,
            cost_cap=GROQ_SPECIALIST_DIAGNOSTIC_CAP,
            fault=fault,
            allowed_specialists={specialist},
        )
        monkeypatch.setattr(agent, "enable_llm", True)
        monkeypatch.setattr(agent, "provider_manager", manager)
        started = monotonic()
        output = agent.run(contract)
        elapsed = round((monotonic() - started) * 1000, 2)

        if blocked:
            pytest.fail(blocked[0], pytrace=False)
        assert set(requests) == {specialist}
        budget = manager.get_case_budget_summary(APPLICATION_ID)
        assert budget["active_calls"] == 1 and budget["reserved_open_usd"] == 0
        (reservation,) = budget["reservations"]
        assert budget["committed_total_usd"] <= GROQ_SPECIALIST_DIAGNOSTIC_CAP
        assert reservation["reservation_id"] == details[specialist]["reservation_id"]
        record = details[specialist]
        cited = record.pop("cited_ids")
        offered = record.pop("offered_ids")
        record.pop("advisory_summary")
        diagnostic_state = agent.apply_to_state(baseline_input, output)
        section = getattr(diagnostic_state, specialist)
        baseline_section = getattr(reviewed, specialist)
        if specialist == "financial_analysis":
            assert section.emi_obligations == baseline_section.emi_obligations
            assert (
                section.calculated_financial_ratios
                == baseline_section.calculated_financial_ratios
            )
        else:
            assert section.risk_features == baseline_section.risk_features
            assert section.risk_score == baseline_section.risk_score
            assert section.risk_category == baseline_section.risk_category
        resolved = cited & {ref.evidence_id for ref in section.evidence_references}
        assert resolved <= offered

        record.update(
            requests[specialist],
            specialist_elapsed_ms=elapsed,
            physical_requests=len(requests),
            reservation_status=reservation["status"],
            reserved_estimated_usd=reservation["reserved_cost_usd"],
            settled_estimated_usd=reservation["settled_cost_usd"],
            evidence_validation={
                "cited": len(cited),
                "resolved": len(resolved),
                "outside_prompt": len(cited - offered),
            },
        )
        diagnostic = json.dumps({"agent": specialist, **record}, sort_keys=True)
        _assert_credentials_absent(
            config,
            tmp_path,
            [
                diagnostic,
                output.model_dump_json(),
                repr(manager.telemetry.list_records()),
            ],
        )
        print(diagnostic)
        assert record["gate_satisfied"] and record["http_status"] == 200
        assert record["structured_output_valid"] and not record["degraded"]
        assert record["provider"] == "groq"
        assert record["requested_model"] == record["returned_model"] == GROQ_MODEL
        assert record["finish_reason"] == "stop" and not record["output_truncated"]
        assert not record["fallback_used"]
        assert record["provider_error_diagnostic"] is None
        assert record["validation_diagnostic"] is None
        assert reservation["status"] == "SETTLED"
        return record
    finally:
        baseline.shutdown()
        get_settings.cache_clear()


@pytest.mark.parametrize("specialist", _GROQ_DIAGNOSTIC_AGENTS)
def test_isolated_groq_specialist_diagnostic_mocked(tmp_path, monkeypatch, specialist):
    record = _run_groq_specialist_diagnostic(
        tmp_path, monkeypatch, specialist, live=False
    )
    assert record["max_output_tokens"] == _expected_limit(
        OUTPUT_LIMITS[specialist], record["provider"]
    )
    assert record["thinking_tokens"] == 4 and record["output_tokens"] == 52
    assert record["dispatch_lock_wait_ms"] >= 0
    assert (
        0 <= record["transport_response_headers_ms"] <= record["specialist_elapsed_ms"]
    )


@pytest.mark.parametrize("specialist", _GROQ_DIAGNOSTIC_AGENTS)
def test_isolated_groq_specialist_diagnostic_rejects_http_400(
    tmp_path, monkeypatch, capsys, specialist
):
    with pytest.raises(AssertionError):
        _run_groq_specialist_diagnostic(
            tmp_path, monkeypatch, specialist, live=False, fault="specialist_http_400"
        )
    lines = capsys.readouterr().out.splitlines()
    record = next(
        json.loads(line)
        for line in lines
        if line.startswith('{"advisory') or line.startswith('{"agent"')
    )
    assert record["physical_requests"] == 1
    assert record["reservation_status"] == "FAILED"
    assert record["provider_error_diagnostic"]["http_status"] == 400
    assert record["cost_basis"] == "WORST_CASE_ESTIMATE"


def test_groq_specialist_authorizations_are_independent(monkeypatch):
    financial, credit = _GROQ_DIAGNOSTIC_AGENTS
    for role in (financial, credit):
        for flag in _groq_diagnostic_flags(role):
            monkeypatch.setenv(flag, "0")
    for role in (financial, credit):
        opt_in, authorization = _groq_diagnostic_flags(role)
        monkeypatch.setenv(opt_in, "1")
        assert not _groq_diagnostic_opted_in(role)
        monkeypatch.setenv(authorization, "1")
        assert _groq_diagnostic_opted_in(role) is (role == financial)
    assert not _groq_diagnostic_opted_in(financial)
    monkeypatch.setenv(_groq_diagnostic_flags(financial)[1], "0")
    assert _groq_diagnostic_opted_in(credit)


@pytest.mark.parametrize(
    "specialist",
    [
        pytest.param(
            role,
            marks=pytest.mark.skipif(
                not _groq_diagnostic_opted_in(role),
                reason="Separate live opt-in and authorization required for this Groq specialist.",
            ),
        )
        for role in _GROQ_DIAGNOSTIC_AGENTS
    ],
)
def test_live_groq_specialist_diagnostic(tmp_path, monkeypatch, specialist):
    if (
        not _groq_diagnostic_opted_in(specialist)
        or os.getenv("PYTEST_XDIST_WORKER")
        or not _LIVE_RUN_CLAIM.acquire(blocking=False)
    ):
        pytest.fail(
            "The Groq diagnostic requires one separately authorized process.",
            pytrace=False,
        )
    try:
        _run_groq_specialist_diagnostic(tmp_path, monkeypatch, specialist, live=True)
    except AssertionError:
        pytest.fail(
            "Groq specialist diagnostic failed. Review the safe diagnostics.",
            pytrace=False,
        )


def _assert_mixed_discrepancy_acceptance(records, budget):
    _assert_discrepancy_acceptance(records, budget, model=None)
    assert budget["reserved_open_usd"] == 0
    for role, (provider, model) in MIXED_EXPECTED.items():
        record = records[role]
        assert record["provider"] == provider and record["requested_model"] == model
        assert record["returned_model"] in (model, f"models/{model}")
        assert record["finish_reason"] == ("stop" if provider == "groq" else "STOP")
        assert record["max_output_tokens"] == _expected_limit(
            OUTPUT_LIMITS[role], record["provider"]
        )
        assert record["error_code"] is None
        assert record.get("provider_error_diagnostic") is None
        if (
            record["thinking_tokens"] is not None
            and record["output_tokens"] is not None
        ):
            assert record["thinking_tokens"] <= record["output_tokens"]
        if all(
            record[key] is not None
            for key in ("input_tokens", "output_tokens", "total_tokens")
        ):
            assert (
                record["total_tokens"]
                == record["input_tokens"] + record["output_tokens"]
            )
            assert record["cost_basis"] == "PROVIDER_REPORTED_TOKENS"
    assert (
        sorted(row["provider"] for row in budget["reservations"])
        == ["gemini"] * 2 + ["groq"] * 4
    )


def test_mixed_workflow_mocked(tmp_path, monkeypatch):
    now = [0.0]

    def advance(delay):
        now[0] += delay

    records, budget = _run_workflow(
        tmp_path,
        monkeypatch,
        provider="mixed",
        income_conflict=True,
        groq_quota=_GroqQuotaWindow(now=lambda: now[0], wait=advance),
    )
    _assert_mixed_discrepancy_acceptance(records, budget)
    assert now[0] >= GROQ_QUOTA_WINDOW_SECONDS
    assert budget["settled_total_usd"] == pytest.approx(0.00046688)
    for role, (provider, _) in MIXED_EXPECTED.items():
        record = records[role]
        assert record["thinking_tokens"] == 4
        assert record["output_tokens"] == 52
        assert ("quota_wait_ms" in record) == (provider == "groq")


def test_mixed_workflow_does_not_switch_on_http_400_or_429(tmp_path, monkeypatch):
    records, budget = _run_workflow(
        tmp_path,
        monkeypatch,
        provider="mixed",
        income_conflict=True,
        fault="mixed_bad_responses",
    )
    assert budget["active_calls"] == 6 and budget["reserved_open_usd"] == 0
    for role, status, code in (
        ("verification", 400, "INVALID_REQUEST"),
        ("financial_analysis", 429, "RATE_LIMIT"),
    ):
        record = records[role]
        assert record["provider"] == MIXED_EXPECTED[role][0]
        assert record["http_status"] == status and record["error_code"] == code
        assert record["reservation_status"] == "FAILED" and not record["fallback_used"]
        assert record["cost_basis"] == "WORST_CASE_ESTIMATE"
    assert sum(row["status"] == "SETTLED" for row in budget["reservations"]) == 4
    with pytest.raises(AssertionError):
        _assert_mixed_discrepancy_acceptance(records, budget)


@pytest.mark.parametrize(
    ("call_limit", "cost_cap", "expected_calls"), [(1, COST_CAP, 1), (MAX_CALLS, 0, 0)]
)
def test_mixed_workflow_enforces_aggregate_budget(
    tmp_path, monkeypatch, call_limit, cost_cap, expected_calls
):
    records, budget = _run_workflow(
        tmp_path,
        monkeypatch,
        provider="mixed",
        income_conflict=True,
        call_limit=call_limit,
        cost_cap=cost_cap,
    )
    assert budget["active_calls"] == expected_calls
    assert any(
        record.get("error_code") == "COST_LIMIT_EXCEEDED" for record in records.values()
    )
    with pytest.raises(AssertionError):
        _assert_mixed_discrepancy_acceptance(records, budget)


def _mixed_workflow_opted_in():
    return (
        os.getenv("RUN_LIVE_MIXED_PROVIDER_WORKFLOW_TEST") == "1"
        and os.getenv("MIXED_PROVIDER_WORKFLOW_AUTHORIZED") == "1"
    )


@pytest.mark.parametrize("flags", [("0", "0"), ("1", "0"), ("0", "1"), ("1", "1")])
def test_mixed_provider_live_requires_both_opt_ins(monkeypatch, flags):
    monkeypatch.setenv("RUN_LIVE_MIXED_PROVIDER_WORKFLOW_TEST", flags[0])
    monkeypatch.setenv("MIXED_PROVIDER_WORKFLOW_AUTHORIZED", flags[1])
    assert _mixed_workflow_opted_in() is (flags == ("1", "1"))


@pytest.mark.skipif(
    not _mixed_workflow_opted_in(),
    reason="One separately authorized synthetic mixed-provider workflow only.",
)
def test_live_supervised_mixed_provider_workflow(tmp_path, monkeypatch):
    if (
        not _mixed_workflow_opted_in()
        or os.getenv("PYTEST_XDIST_WORKER")
        or os.getenv("GEMINI_CREDENTIAL_SLOT") != "1"
        or not _LIVE_RUN_CLAIM.acquire(blocking=False)
    ):
        pytest.fail(
            "Mixed workflow requires one authorized process and Gemini slot 1.",
            pytrace=False,
        )
    try:
        records, budget = _run_workflow(
            tmp_path,
            monkeypatch,
            live=True,
            provider="mixed",
            income_conflict=True,
        )
        _assert_mixed_discrepancy_acceptance(records, budget)
    except AssertionError:
        pytest.fail(
            "Mixed workflow failed the six-specialist acceptance checks. Review the safe diagnostics.",
            pytrace=False,
        )
