"""Same-origin API for the Folio underwriting workbench."""

from pathlib import Path
from tempfile import TemporaryDirectory
from typing import Literal

from fastapi import APIRouter, Depends, HTTPException, Request, Response, UploadFile
from pydantic import BaseModel, Field
from starlette.concurrency import run_in_threadpool

from app.agents.document_agent import DocumentIntakeAgent
from app.api.dependencies import (
    get_auth_service,
    get_workflow_service,
    require_permission,
    sanitize_applicant_id,
    sanitize_thread_id,
)
from app.api.routes import applicants, audit, auth, documents, workflows
from app.api.workflow_coordinator import (
    coordinate_workflow_list_threads,
    coordinate_workflow_state,
    resolve_owned_thread,
)
from app.api.workflow_summaries import build_thread_summary
from app.auth.models import LoginRequest
from app.auth.permissions import Permission, get_role_permissions
from app.database.workflow_store import pending_document_reconciliation
from app.decision.explainer import explain_verdict
from app.decision.what_if import Scenario, compare
from app.document_processing.field_mismatch import document_field_rows, is_money_field
from app.document_processing.security import DEFAULT_MAX_FILE_SIZE_BYTES
from app.reports.decision_report import build_decision_report
from app.review.override import OVERRIDE_MIN_REASON_LENGTH, normalize_recommendation
from app.schemas.applicant import Applicant, EmploymentType
from app.schemas.review import (
    ACTION_TO_TARGET_STATUS,
    ALLOWED_REVIEW_TRANSITIONS,
    CORRECTION_ALLOWED_TARGETS,
    VERIFIABLE_FIELD_IDS,
)
from app.ui.results_context import (
    _context_from_db_record,
    _context_from_workflow_state,
    workflow_execution_summary,
)
from app.ui.services import (
    dossier_allows_supplementary_upload,
    expected_documents_for_employment,
    validate_applicant_form_input,
    validate_uploaded_pdf,
)
from app.ui.viewmodels import (
    bento_figures,
    credited_positive_factors,
    foir_breakdown,
    reason_code_label,
    reason_headline,
)
from config.settings import get_settings

DIST_DIR = Path(__file__).parent / "dist"
WORKBENCH_PATH = "/folio/"

router = APIRouter(prefix="/api/v1/folio", tags=["Folio"])
read = require_permission(Permission.UNDERWRITING_VIEW_RESULTS)


@router.get("/config")
def configuration():
    return {"demo": get_settings().is_public_demo_account("demo_officer")}


@router.post("/demo/{role}")
async def demo(
    role: Literal["officer", "underwriter", "supervisor"],
    request: Request,
    service=Depends(get_auth_service),
):
    name = "demo_" + role
    settings = get_settings()
    if not settings.is_public_demo_account(name):
        raise HTTPException(404)
    return await auth.login(
        LoginRequest(username=name, password=settings.public_demo_password),
        request,
        service,
    )


@router.get("/session")
def session(user=Depends(read)):
    return {
        "name": user.full_name or user.username,
        "username": user.username,
        "role": user.role,
        "permissions": get_role_permissions(user.role),
        "fields": VERIFIABLE_FIELD_IDS,
        "documents": {
            e.value: expected_documents_for_employment(e.value) for e in EmploymentType
        },
        "override_min": OVERRIDE_MIN_REASON_LENGTH,
    }


@router.post("/validate")
def validate(data: dict, user=Depends(require_permission(Permission.APPLICANT_CREATE))):
    record, errors, warnings = validate_applicant_form_input(data)
    if errors:
        raise HTTPException(422, " ".join(errors))
    return {"record": record, "warnings": warnings}


@router.post("/preview/{applicant_id}")
async def preview(
    applicant_id: str,
    files: list[UploadFile],
    user=Depends(require_permission(Permission.DOCUMENT_UPLOAD)),
):
    safe = sanitize_applicant_id(applicant_id)
    if len(files) > documents.MAX_FILES_PER_UPLOAD:
        raise HTTPException(422, "Select up to ten PDFs.")
    names, hashes, warnings = set(), set(), []
    with TemporaryDirectory(prefix="folio-preview-") as directory:
        for file in files:
            data = await file.read(DEFAULT_MAX_FILE_SIZE_BYTES + 1)
            item = await run_in_threadpool(
                validate_uploaded_pdf, file.filename or "", data, hashes
            )
            if item["status"] != "VALID":
                raise HTTPException(422, item["validation_error"])
            name = item["safe_filename"]
            if name in names:
                raise HTTPException(422, "Use distinct filenames.")
            await run_in_threadpool((Path(directory) / name).write_bytes, data)
            names.add(name)
            hashes.add(item["sha256"])
            warnings.extend(item["security_warnings"])
            # Release this file before reading the next one.
            del data, item
        package = await run_in_threadpool(
            DocumentIntakeAgent().process_package, safe, directory
        )
    if len(package.documents_found) != len(names) or package.processing_errors:
        raise HTTPException(
            422,
            "One or more PDFs could not be processed. Check the files and try again.",
        )
    return {
        "found": [
            {
                "type": d.document_type,
                "filename": Path(d.file_path).name,
                "pages": d.page_count,
                "confidence": d.classification_confidence,
            }
            for d in package.documents_found
        ],
        "missing": package.documents_missing,
        "warnings": warnings,
    }


def pick(record, keys):
    return {k: record.get(k) for k in keys.split()}


def compact(state):
    t = state["thread"]
    s = state.get("state_summary") or {}
    doc = (s.get("risk") or {}).get("documentary_basis") or {}
    return {
        **pick(
            t, "thread_id workflow_status human_review_status updated_at latest_run_id"
        ),
        **workflow_execution_summary(state),
        **pick(
            s,
            "risk_score risk_category fraud_severity document_verification_status documents_missing",
        ),
        "recommendation": (
            normalize_recommendation(s["recommendation"])
            if s.get("recommendation")
            else None
        ),
        "doc_score": doc.get("risk_score"),
        "doc_risk": doc.get("risk_category"),
        "blocking": len(s.get("blocking_factors") or []),
        "follow": dossier_allows_supplementary_upload(t),
    }


@router.get("/directory")
async def directory(user=Depends(read), service=Depends(get_workflow_service)):
    # One compact reply. Never send entire profiles, transcripts or checkpoints for a list.
    records = await applicants.list_applicants(limit=500, user=user)
    runs = await audit.list_audit_runs(
        limit=500,
        offset=0,
        summary=True,
        user=user,
        application_id=None,
        recommendation=None,
        pipeline_status=None,
        risk_category=None,
        start_date=None,
        end_date=None,
    )

    def project():
        threads = coordinate_workflow_list_threads(
            user=user, workflow_service=service, limit=500
        ).threads
        by_id = {t.application_id: t for t in reversed(threads)}
        legacy = {r["application_id"]: r for r in reversed(runs)}
        rows = []
        for record in records:
            row = pick(
                record,
                "name applicant_id loan_amount loan_tenure source created_at employment_type",
            )
            aid = row["applicant_id"]
            if aid in by_id:
                thread = by_id[aid]
                try:
                    state = coordinate_workflow_state(
                        thread_id=thread.thread_id, user=user, workflow_service=service
                    )
                    row.update(compact(state.model_dump()))
                except HTTPException as exc:
                    if exc.status_code != 409:
                        raise
                    row.update(compact({"thread": thread.model_dump()}))
                    row["execution_status"] = "Recovery required"
            elif aid in legacy:
                run = legacy[aid]
                row.update(
                    pick(
                        run,
                        "recommendation risk_category human_review_status document_verification_status",
                    )
                )
                row["recommendation"] = (
                    normalize_recommendation(row.get("recommendation")) or None
                )
                row.update(
                    updated_at=run["timestamp"],
                    latest_run_id=run["run_id"],
                    execution_status=run["pipeline_status"],
                )
            rows.append(row)
        return {
            "rows": rows,
            "limited": max(len(records), len(threads), len(runs)) >= 500,
        }

    return await run_in_threadpool(project)


def actions(status, can_correct):
    allowed = ALLOWED_REVIEW_TRANSITIONS.get(status, set())
    if can_correct and status in ("APPROVED", "REJECTED"):
        allowed = CORRECTION_ALLOWED_TARGETS
    return [
        action
        for action, target in ACTION_TO_TARGET_STATUS.items()
        if target in allowed
    ]


def detail(record, user, state=None, run=None):
    thread = (state or {}).get("thread", {})
    summary = (state or {}).get("state_summary") or {}
    ctx = (
        _context_from_workflow_state(state)
        if state
        else _context_from_db_record(run) if run else {}
    )
    package = ctx.get("document_package") or {}
    for doc in package.get("documents_found") or []:
        doc["fields"] = document_field_rows(
            doc, record, ctx.get("consistency_conflicts") or [], package
        )
        for field in doc["fields"]:
            field["money"] = is_money_field(field["field"])
        doc.pop("extracted_fields", None)
    explanation = explain_verdict(ctx) if ctx and not ctx.get("in_progress") else None
    status = thread.get("human_review_status") or (run or {}).get("human_review_status")
    owner = user.user_id in (
        record.get("submitted_by_user_id"),
        thread.get("initiated_by_user_id"),
        (run or {}).get("initiated_by_user_id"),
    )
    perms = get_role_permissions(user.role)
    return {
        "profile": Applicant.model_validate(record),
        "source": record.get("source"),
        "maker": owner,
        "thread": thread,
        "status": status,
        "run": ctx.get("run_id"),
        "package": package,
        "execution": workflow_execution_summary(state) if state else {},
        "follow": dossier_allows_supplementary_upload(thread),
        "actions": (
            actions(status, Permission.REVIEW_CORRECT_DECISION in perms)
            if Permission.REVIEW_SUBMIT_DECISION in perms and not owner
            else []
        ),
        "breakdown": (
            foir_breakdown(record, ctx)
            if ctx.get("eligibility") and record.get("loan_tenure", 0) <= 360
            else None
        ),
        "foir": bento_figures(record, ctx)["foir"],
        "headlines": [
            {
                "title": reason_headline(r.get("description")),
                "code": reason_code_label(r.get("code"), r.get("description")),
                "text": r.get("description"),
            }
            for r in ctx.get("reasons", [])
            if isinstance(r, dict)
        ],
        "strengths": credited_positive_factors(ctx),
        "explanation": explanation,
        "data": {
            **pick(
                ctx,
                "risk_score risk_category eligibility_status eligibility negative_factors blocking_factors consistency_conflicts reasons review_reasons agent_execution_details fraud_status anomaly document_verification_status financial_dti_ratio",
            ),
            **pick(
                summary,
                "review_history unincorporated_supplementary_count reprocessed_documents_count additional_info_request investigation_instructions ai_case_summary ai_case_summary_status advisory_summaries human_decision_outcome errors confidence_pct escalation_substatus resolved_conflicts",
            ),
            "risk": pick(
                ctx.get("risk") or {},
                "documentary_basis method model_version counterfactuals",
            ),
            "recommendation": normalize_recommendation(
                summary.get("recommendation") or (run or {}).get("recommendation")
            )
            or None,
        },
    }


@router.get("/thread/{thread_id}")
async def inspect_thread(
    thread_id: str, user=Depends(read), service=Depends(get_workflow_service)
):
    safe_id = sanitize_thread_id(thread_id)
    try:
        state = await run_in_threadpool(
            coordinate_workflow_state,
            thread_id=safe_id,
            user=user,
            workflow_service=service,
        )
    except HTTPException as exc:
        if exc.status_code != 409:
            raise
        metadata, _ = await run_in_threadpool(
            resolve_owned_thread,
            safe_id,
            user,
            service,
            allow_pending_reconciliation=True,
        )
        operation = await run_in_threadpool(
            pending_document_reconciliation,
            application_id=metadata["application_id"],
            db_path=service.state_db_path,
        )
        if not operation:
            raise
        record = await applicants.get_applicant(metadata["application_id"], user)
        return {
            **detail(record, user),
            "thread": build_thread_summary(metadata).model_dump(),
            "reconciliation_pending": True,
            "can_recover_reconciliation": (
                operation["thread_id"] == safe_id
                and Permission.REVIEW_SUBMIT_DECISION in get_role_permissions(user.role)
            ),
        }
    record = await applicants.get_applicant(state.thread.application_id, user)
    return detail(record, user, state=state.model_dump())


@router.get("/run/{run_id}")
async def inspect_run(run=Depends(audit.get_run_detail), user=Depends(read)):
    record = await applicants.get_applicant(run["application_id"], user)
    return detail(record, user, run=run)


@router.get("/profile/{applicant_id}")
def profile(record=Depends(applicants.get_applicant), user=Depends(read)):
    return detail(record, user)


class ScenarioInput(BaseModel, allow_inf_nan=False, extra="forbid"):
    loan_amount: float = Field(gt=0, le=1e12)
    loan_tenure: int = Field(ge=6, le=360)
    monthly_income: float = Field(ge=0, le=1e12)


@router.post("/scenario/{applicant_id}")
def scenario(
    body: ScenarioInput, record=Depends(applicants.get_applicant), user=Depends(read)
):
    return compare(record, Scenario(**body.model_dump()))


@router.get("/report/{thread_id}")
async def report(
    state=Depends(workflows.get_workflow_state_endpoint), user=Depends(read)
):
    if not state.state_summary or not state.state_summary.recommendation:
        raise HTTPException(409, "Assessment unavailable.")
    record = await applicants.get_applicant(state.thread.application_id, user)
    summary = state.state_summary
    pdf = await run_in_threadpool(
        build_decision_report,
        record=record,
        ctx=_context_from_workflow_state(state.model_dump()),
        case_summary={
            "human_decision": summary.human_decision_outcome,
            "human_review_status": state.thread.human_review_status,
            "application_review_history": [
                e.model_dump() for e in summary.review_history
            ],
        },
        generated_by=user.username,
    )
    return Response(pdf, media_type="application/pdf")
