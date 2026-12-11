"""Guided 4-Step Application Intake Wizard (Applicant Details -> Financials -> Documents -> Review & Submit)."""

from __future__ import annotations

import re
from typing import Any, Dict, List, Optional, Tuple

import streamlit as st

from app.auth.permissions import Permission, check_permission
from app.document_processing.security import DEFAULT_MAX_FILE_SIZE_MIB
from app.review.service import get_case_review_summary
from app.schemas.review import ReviewStatus
from app.ui.api_client import (
    ApiClientError,
    build_ui_api_client,
    is_api_mode_enabled,
)
from app.ui.components import (
    format_inr,
    render_alert_box,
    render_banking_table,
    render_kv_grid,
    render_page_title,
    render_section_heading,
    render_wizard_progress,
)
from app.ui.services import (
    CANONICAL_DOCUMENT_CATEGORIES,
    EMPLOYMENT_TYPE_OPTIONS,
    dossier_allows_supplementary_upload,
    expected_documents_for_employment,
    generate_applicant_reference,
    get_applicant_record,
    mask_extracted_value,
    preview_uploaded_documents,
    submit_application_and_underwrite,
    upload_signature_key,
    validate_applicant_form_input,
    validate_uploaded_pdf,
)
from app.ui.state import (
    STATE_DOC_PREVIEW_CACHE,
    STATE_INTAKE_DRAFT,
    STATE_INTAKE_SEED_REF,
    STATE_INTAKE_WIZARD_STEP,
    STATE_LAST_SUBMISSION_RECEIPT,
    STATE_SELECTED_RUN_ID,
    STATE_STAGED_UPLOADS,
    STATE_SUBMISSION_IN_PROGRESS,
    STATE_SUBMITTED_HASHES,
    STATE_UPLOAD_COUNTER,
    can_role_access_page,
    clear_intake_after_submission,
    clear_workflow_draft_thread_id,
    default_intake_draft,
    get_authenticated_ui_user,
    get_or_create_workflow_draft_thread_id,
    navigate_to,
    queue_new_applicant_ref,
    queue_wizard_step,
    store_live_result,
    store_workflow_snapshot,
)
from app.ui.workflow_progress import (
    start_workflow_with_progress,
    workflow_error_message,
)

_WIZARD_STEPS: Tuple[Tuple[int, str, str], ...] = (
    (1, "Applicant Details", "Reference ID and personal applicant particulars"),
    (2, "Financial Information", "Employment, income, liabilities, and loan terms"),
    (3, "Supporting Documents", "Attach PDFs and inspect upload validation"),
    (4, "Review & Submit", "Confirm dossier details and run underwriting"),
)


def _validate_step1_fields(applicant_id: str, name: str, age: int) -> List[str]:
    """Validate Step 1 identity inputs cleanly before advancing."""
    errors: List[str] = []
    clean_id = applicant_id.strip()
    if not clean_id:
        errors.append("Application ID is required.")
    elif not re.fullmatch(r"[A-Za-z0-9_-]{3,40}", clean_id):
        errors.append(
            "Application ID must be 3–40 alphanumeric, hyphen, or underscore characters."
        )
    if not name.strip():
        errors.append("Applicant Full Name is required.")
    if int(age) < 18 or int(age) > 100:
        errors.append("Applicant age must be between 18 and 100 years.")
    return errors


_ESCALATED_REVIEW_STATUSES = frozenset(
    {"ADDITIONAL_INFO_REQUESTED", "INVESTIGATION_REQUIRED"}
)
_FINALIZED_WORKFLOW_STATUSES = frozenset(
    {"human_reviewed", "approved", "rejected", "corrected", "completed"}
)


def _inspect_api_applicant_context(
    client: Any,
    app_id: str,
    active_role: Optional[Any],
) -> Dict[str, Any]:
    """Inspect existing backend thread/review state for an applicant ID safely."""
    ctx: Dict[str, Any] = {
        "exists": False,
        "is_escalated": False,
        "is_active_locked": False,
        "is_finalized": False,
        "latest_thread": None,
        "human_review_status": "",
        "workflow_status": "",
        "latest_review": {},
    }
    clean_id = str(app_id or "").strip()
    if client is None or not clean_id:
        return ctx

    threads: List[Dict[str, Any]] = []
    try:
        resp = client.list_threads(application_id=clean_id, limit=5)
        threads = list(resp.get("threads") or [])
    except ApiClientError:
        threads = []

    if threads:
        latest_thread = threads[0]
        ctx["exists"] = True
        ctx["latest_thread"] = latest_thread
        wf_status = str(latest_thread.get("workflow_status") or "").strip().lower()
        rev_status = str(latest_thread.get("human_review_status") or "").strip().upper()
        ctx["workflow_status"] = wf_status
        ctx["human_review_status"] = rev_status
        if dossier_allows_supplementary_upload(latest_thread):
            ctx["is_escalated"] = True
        elif wf_status in _FINALIZED_WORKFLOW_STATUSES or rev_status in {
            "APPROVED",
            "REJECTED",
        }:
            ctx["is_finalized"] = True
        else:
            ctx["is_active_locked"] = True

    if active_role is not None and (
        check_permission(active_role, Permission.REVIEW_VIEW_ASSIGNED)
        or check_permission(active_role, Permission.REVIEW_VIEW_ALL)
        or check_permission(active_role, Permission.AUDIT_VIEW_ALL)
    ):
        try:
            case_rev = client.get_case_review_summary(clean_id)
            if isinstance(case_rev, dict) and case_rev:
                ctx["latest_review"] = dict(case_rev.get("latest_review") or {})
                sum_rev_st = str(case_rev.get("human_review_status") or "").upper()
                if sum_rev_st and not ctx["human_review_status"]:
                    ctx["human_review_status"] = sum_rev_st
                if sum_rev_st in _ESCALATED_REVIEW_STATUSES and ctx["is_escalated"]:
                    ctx["exists"] = True
                    ctx["is_escalated"] = True
                    ctx["is_active_locked"] = False
        except ApiClientError:
            pass

    if not ctx["exists"]:
        try:
            app_rec = client.get_applicant(clean_id)
            if isinstance(app_rec, dict) and app_rec.get("applicant_id"):
                ctx["exists"] = True
        except ApiClientError as exc:
            if exc.status_code == 403:
                ctx["exists"] = True

    return ctx


def _plain_label(value: object) -> str:
    """MANUAL_REVIEW -> Manual review, for receipts and notices."""
    text = str(value or "").replace("_", " ").strip()
    return text[:1].upper() + text[1:].lower() if text else ""


def _render_intake_receipt() -> None:
    """Display completion confirmation banner cleanly after a successful submission."""
    receipt = st.session_state.get(STATE_LAST_SUBMISSION_RECEIPT)
    if not receipt:
        return

    mode = str(receipt.get("mode") or "new_workflow")
    rec = receipt.get("recommendation", "MANUAL_REVIEW")
    app_id = receipt.get("applicant_id", "")
    run_id = receipt.get("run_id")
    thread_id = receipt.get("thread_id")
    wf_status = receipt.get("workflow_status")
    legacy_sync_status = receipt.get("legacy_sync_status")
    persisted = receipt.get("audit_persisted", False)
    err = receipt.get("audit_error")

    with st.container(border=True):
        if mode == "followup_upload":
            uploaded_names = list(receipt.get("uploaded_files") or [])
            files_preview = (
                ", ".join(uploaded_names) if uploaded_names else "document(s)"
            )
            reprocessed_ok = bool(receipt.get("reprocessed"))
            reproc_warn = receipt.get("reprocess_warning")
            st.success(
                f"Uploaded {len(uploaded_names) or 1} supplementary document(s) (`{files_preview}`) "
                f"for escalated case `{app_id}`."
                + (
                    f" Supplementary evidence reprocessed & incorporated (Run `{run_id}`)."
                    if reprocessed_ok and run_id
                    else ""
                )
            )
            if reproc_warn:
                st.warning(
                    f"Automatic reprocessing note: {reproc_warn}. You can re-trigger reprocessing from Document Verification or Underwriting Results."
                )
            st.caption(
                (f"LangGraph Thread `{thread_id}` · " if thread_id else "")
                + f"Status `{wf_status or 'ESCALATED'}` — Open Human Review, Document Verification, or App Workspace to review updated evidence."
            )
        elif thread_id:
            st.success(
                f"Application {app_id} was evaluated. AI recommendation: "
                f"**{_plain_label(rec)}** · {_plain_label(wf_status or 'active')}."
            )
            if legacy_sync_status not in (None, "", "NOT_APPLICABLE", "SYNCED"):
                st.caption(f"Audit record: {_plain_label(legacy_sync_status)}")
        else:
            st.success(
                f"Submitted `{app_id}` in {receipt.get('duration_ms', 0.0):.1f} ms — "
                f"AI Recommendation: **{rec}**"
            )
            if persisted and run_id:
                st.caption(f"Audit Record Verified: `{run_id}`")
            else:
                st.warning(
                    f"Underwriting completed, but audit persistence reported an issue: {err or 'Unavailable'}"
                )

        b1, b2, b3, b4 = st.columns(4)
        with b1:
            if st.button(
                "Open case",
                key="receipt_goto_workspace",
                type="primary",
                width="stretch",
            ):
                navigate_to(
                    "Application Details",
                    applicant_id=app_id,
                    run_id=run_id,
                    thread_id=thread_id,
                )
                st.rerun()
        with b2:
            if st.button(
                "Underwriting Results",
                key="receipt_goto_results",
                width="stretch",
            ):
                navigate_to(
                    "Underwriting Results",
                    applicant_id=app_id,
                    run_id=run_id,
                    thread_id=thread_id,
                )
                st.rerun()
        with b3:
            if st.button(
                "Human Review",
                key="receipt_goto_review_queue",
                width="stretch",
            ):
                navigate_to(
                    "Underwriter Review Queue",
                    applicant_id=app_id,
                    run_id=run_id,
                    thread_id=thread_id,
                )
                st.rerun()
        with b4:
            if st.button(
                "Document Verification",
                key="receipt_goto_docs",
                width="stretch",
            ):
                navigate_to(
                    "Document Review",
                    applicant_id=app_id,
                    run_id=run_id,
                    thread_id=thread_id,
                )
                st.rerun()


def render_new_application_view() -> None:
    """Render the guided 4-step Application Intake Wizard preserving all 13 Applicant fields."""
    render_page_title(
        "New application",
        "Four steps: applicant, financials, documents, then review and submit.",
    )

    auth_user = get_authenticated_ui_user()
    active_role = auth_user.role if auth_user is not None else None
    role_blocked = not can_role_access_page(active_role, "New Application")
    if role_blocked and auth_user is not None:
        render_alert_box(
            "Read-Only Role Restriction",
            f"Signed-in role '{auth_user.role.value}' is not authorized to submit new loan applications.",
            variant="warning",
        )

    _render_intake_receipt()

    draft = dict(st.session_state.get(STATE_INTAKE_DRAFT) or default_intake_draft())
    if not draft.get("applicant_id"):
        seed_ref = (
            st.session_state.get(STATE_INTAKE_SEED_REF)
            or generate_applicant_reference()
        )
        st.session_state[STATE_INTAKE_SEED_REF] = seed_ref
        draft["applicant_id"] = seed_ref
        st.session_state[STATE_INTAKE_DRAFT] = draft

    current_step = int(st.session_state.get(STATE_INTAKE_WIZARD_STEP, 1))
    current_step = max(1, min(4, current_step))
    render_wizard_progress(current_step, _WIZARD_STEPS)

    # Surface active human-requested escalation / existing dossier instructions cleanly
    api_mode = is_api_mode_enabled()
    draft_app_id = str(draft.get("applicant_id", "")).strip()
    api_case_ctx: Dict[str, Any] = {}
    client = build_ui_api_client() if api_mode else None
    if api_mode and client is not None and draft_app_id:
        api_case_ctx = _inspect_api_applicant_context(client, draft_app_id, active_role)
        if api_case_ctx.get("is_escalated"):
            latest_rev = api_case_ctx.get("latest_review") or {}
            rev_note = (
                latest_rev.get("additional_info_request")
                or latest_rev.get("investigation_instructions")
                or ""
            )
            esc_status_lbl = api_case_ctx.get("human_review_status") or "ESCALATED"
            render_alert_box(
                f"Supplementary Follow-Up Upload Mode ({draft_app_id} — {esc_status_lbl})",
                (f"{rev_note} " if rev_note else "")
                + "Submitting in this mode uploads new supplementary PDFs to the existing case dossier "
                "without creating a duplicate applicant record. Use unique filenames for newly uploaded files.",
                variant="warning",
            )
            if st.button(
                "Start Fresh New Application (Generate New ID)",
                key="intake_switch_fresh_new_app",
            ):
                clear_intake_after_submission(generate_applicant_reference())
                st.session_state.pop("_ui_intake_conflict_app_id", None)
                st.rerun()
        elif api_case_ctx.get("is_active_locked") or api_case_ctx.get("is_finalized"):
            lock_state = (
                api_case_ctx.get("workflow_status")
                or api_case_ctx.get("human_review_status")
                or "LOCKED"
            )
            render_alert_box(
                f"Existing Dossier Locked ({draft_app_id} — {lock_state})",
                "This application currently has an active or finalized workflow and cannot be recreated or overwritten. "
                "Generate a new Application ID to submit a new application.",
                variant="warning",
            )
            if st.button(
                "Start Fresh New Application (Generate New ID)",
                key="intake_switch_fresh_locked_app",
            ):
                clear_intake_after_submission(generate_applicant_reference())
                st.session_state.pop("_ui_intake_conflict_app_id", None)
                st.rerun()
            if st.button("Open Case Workspace", key="intake_open_locked_case"):
                navigate_to("Application Details", applicant_id=draft_app_id)
                st.rerun()
            if current_step > 1:
                return
    elif not api_mode:
        existing_rec = get_applicant_record(draft_app_id)
        if existing_rec:
            case_rev = get_case_review_summary(existing_rec["applicant_id"])
            latest_rev = case_rev.get("latest_review") or {}
            if (
                case_rev.get("human_review_status")
                == ReviewStatus.ADDITIONAL_INFO_REQUESTED.value
            ):
                render_alert_box(
                    f"Additional Information Requested ({existing_rec['applicant_id']})",
                    f"{latest_rev.get('additional_info_request') or 'See review notes.'} "
                    "Submitting updated documents creates a new underwriting run while keeping prior audit history intact.",
                    variant="warning",
                )

    # ==================================================================
    # STEP 1 — Applicant Details
    # ==================================================================
    if current_step == 1:
        with st.container(border=True):
            render_section_heading(
                "Step 1 of 4 — Applicant Details",
                "Assign an application reference ID and enter core personal particulars",
            )
            ref_col1, ref_col2 = st.columns([3.2, 1.1], vertical_alignment="bottom")
            with ref_col1:
                applicant_id = st.text_input(
                    "Application ID *",
                    value=str(draft.get("applicant_id", "")),
                    key="intake_field_applicant_id",
                    help="Internal case ID assigned by the loan officer. You can use the suggested ID or enter your own.",
                )
            with ref_col2:
                if st.button(
                    "Generate New ID",
                    key="btn_gen_applicant_ref",
                    width="stretch",
                ):
                    queue_new_applicant_ref(generate_applicant_reference())
                    st.rerun()

            p1, p2 = st.columns([2.2, 1])
            with p1:
                name = st.text_input(
                    "Applicant Full Name *",
                    value=str(draft.get("name", "")),
                    key="intake_field_name",
                    placeholder="e.g., Ananya Sharma",
                )
            with p2:
                age = st.number_input(
                    "Age (Years) *",
                    min_value=18,
                    max_value=100,
                    value=int(draft.get("age", 30)),
                    step=1,
                    key="intake_field_age",
                )

            draft["applicant_id"] = applicant_id
            draft["name"] = name
            draft["age"] = int(age)
            st.session_state[STATE_INTAKE_DRAFT] = draft

            step1_errors = _validate_step1_fields(applicant_id, name, int(age))
            if st.session_state.get("_intake_step1_tried") and step1_errors:
                for err in step1_errors:
                    st.error(err)

            st.caption(
                "Next: Capture employment details, income, existing obligations, and requested loan facility."
            )

        nav_l, nav_c, nav_r = st.columns([1.1, 2.2, 1.3], vertical_alignment="center")
        with nav_l:
            if st.button("Reset Draft", key="btn_reset_draft", width="stretch"):
                st.session_state.pop("_intake_step1_tried", None)
                clear_intake_after_submission(generate_applicant_reference())
                st.session_state[STATE_LAST_SUBMISSION_RECEIPT] = None
                st.rerun()
        with nav_r:
            if st.button(
                "Continue to Financials",
                type="primary",
                icon=":material/arrow_forward:",
                key="wizard_next_1",
                width="stretch",
            ):
                if step1_errors:
                    st.session_state["_intake_step1_tried"] = True
                    st.rerun()
                st.session_state.pop("_intake_step1_tried", None)
                queue_wizard_step(2)
                st.rerun()

    # ==================================================================
    # STEP 2 — Financial Information
    # ==================================================================
    elif current_step == 2:
        with st.container(border=True):
            render_section_heading(
                "Step 2 of 4 — Financial Information",
                f"Applicant {draft.get('applicant_id')} ({draft.get('name') or 'Draft'}) — employment, income, liabilities, and credit terms",
            )

            e1, e2, e3 = st.columns([1.2, 1, 1.2])
            with e1:
                emp_default = str(draft.get("employment_type", "Salaried"))
                emp_idx = (
                    EMPLOYMENT_TYPE_OPTIONS.index(emp_default)
                    if emp_default in EMPLOYMENT_TYPE_OPTIONS
                    else 0
                )
                employment_type = st.selectbox(
                    "Employment Type *",
                    options=list(EMPLOYMENT_TYPE_OPTIONS),
                    index=emp_idx,
                    key="intake_field_employment_type",
                )
            with e2:
                employment_years = st.number_input(
                    "Employment / Business Years *",
                    min_value=0.0,
                    max_value=80.0,
                    value=float(draft.get("employment_years", 3.0)),
                    step=0.5,
                    key="intake_field_employment_years",
                )
            with e3:
                monthly_income = st.number_input(
                    "Monthly Income (INR) *",
                    min_value=0.0,
                    value=float(draft.get("monthly_income", 75000.0)),
                    step=1000.0,
                    key="intake_field_monthly_income",
                )

            f1, f2 = st.columns(2)
            with f1:
                existing_emi = st.number_input(
                    "Existing Monthly EMI (INR)",
                    min_value=0.0,
                    value=float(draft.get("existing_emi", 0.0)),
                    step=500.0,
                    key="intake_field_existing_emi",
                    help="Valid zero (0.0) values are preserved faithfully.",
                )
            with f2:
                bank_balance = st.number_input(
                    "Verifiable Bank Balance (INR)",
                    min_value=0.0,
                    value=float(draft.get("bank_balance", 100000.0)),
                    step=5000.0,
                    key="intake_field_bank_balance",
                )

            l1, l2, l3 = st.columns(3)
            with l1:
                loan_amount = st.number_input(
                    "Requested Loan Amount (INR) *",
                    min_value=1.0,
                    value=float(draft.get("loan_amount", 300000.0)),
                    step=10000.0,
                    key="intake_field_loan_amount",
                )
            with l2:
                loan_tenure = st.number_input(
                    "Loan Tenure (Months) *",
                    min_value=1,
                    max_value=360,
                    value=int(draft.get("loan_tenure", 36)),
                    step=6,
                    key="intake_field_loan_tenure",
                )
            with l3:
                credit_score = st.number_input(
                    "Credit Score, self-declared (300–900) *",
                    min_value=300,
                    max_value=900,
                    value=int(draft.get("credit_score", 720)),
                    step=5,
                    key="intake_field_credit_score",
                )

            o1, o2 = st.columns(2)
            with o1:
                exp_raw = st.text_input(
                    "Declared Monthly Expenses (INR, optional)",
                    value=(
                        ""
                        if draft.get("monthly_expenses") is None
                        else str(draft.get("monthly_expenses"))
                    ),
                    key="intake_field_monthly_expenses",
                    placeholder="Leave blank if unknown (or enter 0+)",
                )
            with o2:
                dep_raw = st.text_input(
                    "Number of Dependents (0–20, optional)",
                    value=(
                        ""
                        if draft.get("number_of_dependents") is None
                        else str(draft.get("number_of_dependents"))
                    ),
                    key="intake_field_number_of_dependents",
                    placeholder="Leave blank if unknown (or enter 0–20)",
                )

        parse_errors: List[str] = []
        parsed_expenses = None
        if exp_raw.strip():
            try:
                parsed_expenses = float(exp_raw.strip())
            except ValueError:
                parse_errors.append(
                    "Monthly expenses must be a valid non-negative number."
                )

        parsed_dependents = None
        if dep_raw.strip():
            try:
                parsed_dependents = int(dep_raw.strip())
            except ValueError:
                parse_errors.append(
                    "Number of dependents must be a whole integer (0–20)."
                )

        draft.update(
            {
                "employment_type": employment_type,
                "employment_years": float(employment_years),
                "monthly_income": float(monthly_income),
                "existing_emi": float(existing_emi),
                "bank_balance": float(bank_balance),
                "loan_amount": float(loan_amount),
                "loan_tenure": int(loan_tenure),
                "credit_score": int(credit_score),
                "monthly_expenses": parsed_expenses,
                "number_of_dependents": parsed_dependents,
            }
        )
        st.session_state[STATE_INTAKE_DRAFT] = draft

        _, schema_errors, domain_warnings = validate_applicant_form_input(draft)
        all_step2_errors = parse_errors + schema_errors
        if all_step2_errors:
            for err in all_step2_errors:
                st.error(err)
        for warn in domain_warnings:
            st.warning(f"Profile Plausibility Notice: {warn}")

        nav_l, nav_c, nav_r = st.columns([1.2, 2.0, 1.4], vertical_alignment="center")
        with nav_l:
            if st.button(
                "Previous",
                icon=":material/arrow_back:",
                key="wizard_prev_2",
                width="stretch",
            ):
                queue_wizard_step(1)
                st.rerun()
        with nav_r:
            if st.button(
                "Continue to Documents",
                type="primary",
                icon=":material/arrow_forward:",
                key="wizard_next_2",
                disabled=bool(all_step2_errors),
                width="stretch",
            ):
                queue_wizard_step(3)
                st.rerun()

    # ==================================================================
    # STEP 3 — Supporting Documents
    # ==================================================================
    elif current_step == 3:
        staged = list(st.session_state.get(STATE_STAGED_UPLOADS, []))
        employment_type = str(draft.get("employment_type", "Salaried"))
        expected_docs = expected_documents_for_employment(employment_type)

        with st.container(border=True):
            render_section_heading(
                "Step 3 of 4 — Supporting Documents (PDF Only)",
                f"Upload required evidence for {employment_type} profile verification",
            )
            st.markdown(
                "**Required Categories:** "
                + " · ".join(f"`{d}`" for d in expected_docs)
            )
            st.caption(f"Use PDFs issued for applicant reference {draft_app_id}.")

            u_col1, u_col2 = st.columns([1.1, 2.2], vertical_alignment="top")
            with u_col1:
                default_upload_cat = st.selectbox(
                    "Document Category Tag",
                    options=list(CANONICAL_DOCUMENT_CATEGORIES),
                    index=0,
                    key="intake_upload_category_tag",
                    help="Keep 'auto' to rely on automated content classification, or tag an explicit category.",
                )
            with u_col2, st.container(key="intake_pdf_dropzone"):
                upload_counter = int(st.session_state.get(STATE_UPLOAD_COUNTER, 0))
                uploaded_widgets = st.file_uploader(
                    f"Upload Supporting PDFs (Max {DEFAULT_MAX_FILE_SIZE_MIB} MiB per file)",
                    type=["pdf"],
                    accept_multiple_files=True,
                    key=f"intake_pdf_uploader_{upload_counter}",
                    max_upload_size=DEFAULT_MAX_FILE_SIZE_MIB,
                )

            if uploaded_widgets:
                existing_hashes = {
                    item["sha256"] for item in staged if item.get("sha256")
                }
                existing_file_ids = {item["file_id"] for item in staged}
                added_any = False
                for uf in uploaded_widgets:
                    raw_bytes = uf.getvalue()
                    res = validate_uploaded_pdf(
                        filename=uf.name,
                        file_bytes=raw_bytes,
                        existing_hashes=existing_hashes,
                        declared_category=default_upload_cat,
                    )
                    if res["file_id"] not in existing_file_ids:
                        staged.append(res)
                        existing_file_ids.add(res["file_id"])
                        if res["status"] == "VALID":
                            existing_hashes.add(res["sha256"])
                        added_any = True
                if added_any:
                    st.session_state[STATE_STAGED_UPLOADS] = staged

            if staged:
                st.markdown("**Uploaded & Validated Files**")
                render_banking_table(
                    headers=[
                        "Filename",
                        "Category",
                        "Size",
                        "Validation Status",
                        "Details",
                    ],
                    rows=[
                        [
                            str(u["original_filename"]),
                            str(u.get("category", "auto")),
                            f"{u['size_bytes'] / 1024:.1f} KB",
                            str(u["status"]),
                            u.get("validation_error")
                            or (
                                "; ".join(u["security_warnings"])
                                if u.get("security_warnings")
                                else f"Detected hint: {u.get('detected_hint', 'auto')}"
                            ),
                        ]
                        for u in staged
                    ],
                    pill_columns={3},
                )

                # Category override & file removal row controls
                for idx, item in enumerate(list(staged)):
                    rc1, rc2, rc3 = st.columns(
                        [2.5, 1.5, 0.9], vertical_alignment="center"
                    )
                    with rc1:
                        st.caption(
                            f"`{item['original_filename']}` ({item['sha256'][:10]})"
                        )
                    with rc2:
                        if item["status"] == "VALID":
                            cur_cat = item.get("category", "auto")
                            cat_idx = (
                                CANONICAL_DOCUMENT_CATEGORIES.index(cur_cat)
                                if cur_cat in CANONICAL_DOCUMENT_CATEGORIES
                                else 0
                            )
                            new_cat = st.selectbox(
                                f"Category for {item['original_filename']}",
                                options=list(CANONICAL_DOCUMENT_CATEGORIES),
                                index=cat_idx,
                                key=f"staged_cat_{idx}_{item['file_id']}",
                                label_visibility="collapsed",
                            )
                            if new_cat != cur_cat:
                                staged[idx]["category"] = new_cat
                                st.session_state[STATE_STAGED_UPLOADS] = staged
                    with rc3:
                        if st.button(
                            "Remove",
                            key=f"remove_staged_{idx}_{item['file_id']}",
                            width="stretch",
                        ):
                            staged.pop(idx)
                            st.session_state[STATE_STAGED_UPLOADS] = staged
                            st.rerun()

                valid_items = [u for u in staged if u.get("status") == "VALID"]
                if valid_items:
                    p_btn_col, clear_btn_col = st.columns([2, 1])
                    with p_btn_col:
                        run_preview_btn = st.button(
                            "Validate & Extract Document Preview (OCR)",
                            key="btn_preview_staged_docs",
                            width="stretch",
                        )
                    with clear_btn_col:
                        if st.button(
                            "Clear All Uploads",
                            key="btn_clear_uploads",
                            width="stretch",
                        ):
                            st.session_state[STATE_STAGED_UPLOADS] = []
                            st.session_state[STATE_DOC_PREVIEW_CACHE] = {}
                            st.session_state[STATE_UPLOAD_COUNTER] = upload_counter + 1
                            st.rerun()

                    sig = (draft_app_id, upload_signature_key(staged))
                    preview_cache = st.session_state.get(STATE_DOC_PREVIEW_CACHE, {})
                    if run_preview_btn:
                        if sig not in preview_cache:
                            with st.spinner(
                                "Validating and extracting uploaded PDFs..."
                            ):
                                pkg = preview_uploaded_documents(
                                    applicant_id=str(
                                        draft.get("applicant_id") or "PREVIEW"
                                    ),
                                    staged_uploads=staged,
                                )
                                preview_cache[sig] = pkg
                                st.session_state[STATE_DOC_PREVIEW_CACHE] = (
                                    preview_cache
                                )
                        else:
                            st.info(
                                "Loaded cached extraction preview for identical uploaded files."
                            )

                    if sig in preview_cache:
                        pkg = preview_cache[sig]
                        render_kv_grid(
                            [
                                ("Processing Status", pkg.processing_status),
                                ("Detected Docs", str(len(pkg.documents_found))),
                                ("Missing Mandatory", str(len(pkg.documents_missing))),
                                ("OCR Used", "Yes" if pkg.ocr_used else "No"),
                            ],
                            columns=4,
                        )
                        if pkg.all_extracted_fields:
                            with st.expander(
                                "Preview Masked Extracted Fields", expanded=False
                            ):
                                for fn, ef in sorted(pkg.all_extracted_fields.items()):
                                    st.write(
                                        f"- `{fn}`: **{mask_extracted_value(fn, ef.value, ef.masked_value)}** "
                                        f"(source=`{ef.source_document}`, page={ef.page_number})"
                                    )
            else:
                render_alert_box(
                    "Optional Document Skip",
                    "You may proceed without uploading PDFs; applications missing mandatory documents fail closed to Manual Review.",
                    variant="info",
                )

        has_invalid_staged = any(u.get("status") == "INVALID" for u in staged)
        if has_invalid_staged:
            st.error("Remove INVALID files before continuing to Review & Submit.")

        nav_l, nav_c, nav_r = st.columns([1.2, 2.0, 1.4], vertical_alignment="center")
        with nav_l:
            if st.button(
                "Previous",
                icon=":material/arrow_back:",
                key="wizard_prev_3",
                width="stretch",
            ):
                queue_wizard_step(2)
                st.rerun()
        with nav_r:
            if st.button(
                "Continue to Review",
                type="primary",
                icon=":material/arrow_forward:",
                key="wizard_next_3",
                disabled=has_invalid_staged,
                width="stretch",
            ):
                queue_wizard_step(4)
                st.rerun()

    # ==================================================================
    # STEP 4 — Review & Submit
    # ==================================================================
    else:
        staged = list(st.session_state.get(STATE_STAGED_UPLOADS, []))
        valid_uploads = [u for u in staged if u.get("status") == "VALID"]
        has_invalid_staged = any(u.get("status") == "INVALID" for u in staged)
        validated_applicant, schema_errors, domain_warnings = (
            validate_applicant_form_input(draft)
        )

        with st.container(border=True):
            render_section_heading(
                "Step 4 of 4 — Review & Submit",
                "Verify all applicant fields and uploaded PDFs before initiating multi-agent underwriting",
            )

            h1_l, h1_r = st.columns([3.2, 1], vertical_alignment="center")
            with h1_l:
                st.markdown("**Applicant & Financial Summary**")
            with h1_r:
                if st.button("Edit Details", key="wizard_edit_1", width="stretch"):
                    queue_wizard_step(1)
                    st.rerun()

            dep = draft.get("number_of_dependents")
            m_exp = draft.get("monthly_expenses")
            render_kv_grid(
                [
                    ("Application ID", str(draft.get("applicant_id", ""))),
                    ("Full Name", str(draft.get("name", ""))),
                    ("Age", f"{draft.get('age', '')} yrs"),
                    ("Employment Type", str(draft.get("employment_type", ""))),
                    ("Tenure", f"{draft.get('employment_years', '')} yrs"),
                    ("Monthly Income", format_inr(draft.get("monthly_income"))),
                    ("Existing Monthly EMI", format_inr(draft.get("existing_emi"))),
                    ("Bank Balance", format_inr(draft.get("bank_balance"))),
                    ("Requested Loan Amount", format_inr(draft.get("loan_amount"))),
                    ("Loan Tenure", f"{draft.get('loan_tenure', '')} months"),
                    (
                        "Credit Score (self-declared)",
                        str(draft.get("credit_score", "")),
                    ),
                    (
                        "Monthly Expenses",
                        format_inr(m_exp) if m_exp is not None else "Not Provided",
                    ),
                    ("Dependents", str(dep) if dep is not None else "Not Provided"),
                ],
                columns=4,
            )

            h2_l, h2_r = st.columns([3.2, 1], vertical_alignment="center")
            with h2_l:
                st.markdown(
                    f"**Supporting Documents ({len(valid_uploads)} valid file(s))**"
                )
            with h2_r:
                if st.button("Edit Documents", key="wizard_edit_3", width="stretch"):
                    queue_wizard_step(3)
                    st.rerun()

            if valid_uploads:
                render_banking_table(
                    headers=["Filename", "Category", "Size", "Status"],
                    rows=[
                        [
                            str(u["original_filename"]),
                            str(u.get("category", "auto")),
                            f"{u['size_bytes'] / 1024:.1f} KB",
                            str(u["status"]),
                        ]
                        for u in valid_uploads
                    ],
                    pill_columns={3},
                )
            else:
                render_alert_box(
                    "No PDFs Attached",
                    "Proceeding without documents preserves incomplete-package state and routes to Manual Review.",
                    variant="warning",
                )

            if schema_errors:
                for err in schema_errors:
                    st.error(err)
            for warn in domain_warnings:
                st.warning(f"Profile Plausibility Notice: {warn}")

            allow_dup = st.checkbox(
                "Allow intentional re-submission of identical applicant & document payload",
                value=False,
                key="intake_allow_resubmit",
            )
            confirmed_submit = st.checkbox(
                "I confirm the applicant details and attached documents are ready for automated underwriting.",
                value=True,
                key="intake_confirm_submit",
            )

        submit_disabled = (
            bool(schema_errors)
            or has_invalid_staged
            or role_blocked
            or bool(
                api_case_ctx.get("is_active_locked") or api_case_ctx.get("is_finalized")
            )
            or not confirmed_submit
            or st.session_state.get(STATE_SUBMISSION_IN_PROGRESS, False)
        )

        nav_l, nav_mid, nav_r = st.columns([1.0, 1.0, 1.8], vertical_alignment="center")
        with nav_l:
            if st.button(
                "Previous",
                icon=":material/arrow_back:",
                key="wizard_prev_4",
                width="stretch",
            ):
                queue_wizard_step(3)
                st.rerun()
        with nav_mid:
            if st.button(
                "Reset Draft",
                key="btn_reset_draft",
                width="stretch",
            ):
                clear_intake_after_submission(generate_applicant_reference())
                st.session_state[STATE_LAST_SUBMISSION_RECEIPT] = None
                st.rerun()
        is_escalated_mode = bool(api_mode and api_case_ctx.get("is_escalated"))
        submit_label = (
            "Upload Supplementary Documents"
            if is_escalated_mode
            else "Submit & Run Underwriting"
        )
        with nav_r:
            if st.button(
                submit_label,
                type="primary",
                icon=":material/send:",
                disabled=submit_disabled,
                width="stretch",
                key="btn_submit_underwriting",
            ):
                if validated_applicant is None:
                    st.error("Fix validation errors before submitting.")
                    return

                if role_blocked and auth_user is not None:
                    st.error(
                        f"Role '{auth_user.role.value}' is not authorized to submit and run underwriting applications."
                    )
                    return

                st.session_state[STATE_SUBMISSION_IN_PROGRESS] = True
                if api_mode:
                    client = build_ui_api_client()
                    if client is None:
                        st.session_state[STATE_SUBMISSION_IN_PROGRESS] = False
                        render_alert_box(
                            "Backend API Client Unavailable",
                            "API_BASE_URL is configured, but an authenticated client session is missing.",
                            variant="danger",
                        )
                        return
                    valid_files = [
                        (
                            str(u.get("safe_filename") or u["original_filename"]),
                            bytes(u["content_bytes"]),
                        )
                        for u in staged
                        if u.get("status") == "VALID" and u.get("content_bytes")
                    ]
                    if is_escalated_mode:
                        if not valid_files:
                            st.session_state[STATE_SUBMISSION_IN_PROGRESS] = False
                            render_alert_box(
                                "Supplementary PDF Required",
                                "Attach at least one valid new PDF file in Step 3 before uploading supplementary evidence, "
                                "or click 'Start Fresh New Application (Generate New ID)' above.",
                                variant="warning",
                            )
                            return
                        esc_thread = api_case_ctx.get("latest_thread") or {}
                        esc_tid = str(esc_thread.get("thread_id") or "")
                        try:
                            with st.spinner(
                                f"Uploading & reprocessing supplementary documents for escalated case {validated_applicant.applicant_id}..."
                            ):
                                up_resp = client.upload_documents(
                                    validated_applicant.applicant_id, valid_files
                                )
                                reproc_resp: Optional[Dict[str, Any]] = None
                                reproc_err: Optional[str] = None
                                if esc_tid:
                                    try:
                                        reproc_resp = client.reprocess_thread(
                                            esc_tid,
                                            return_to_pending=False,
                                            reason="Supplementary evidence uploaded via Intake Follow-Up",
                                        )
                                        store_workflow_snapshot(
                                            validated_applicant.applicant_id,
                                            esc_tid,
                                            reproc_resp,
                                        )
                                    except ApiClientError as rep_exc:
                                        reproc_err = rep_exc.message
                                        try:
                                            state_resp = client.get_thread_state(
                                                esc_tid
                                            )
                                            store_workflow_snapshot(
                                                validated_applicant.applicant_id,
                                                esc_tid,
                                                state_resp,
                                            )
                                        except ApiClientError:
                                            pass
                            st.session_state[STATE_SUBMISSION_IN_PROGRESS] = False
                            st.session_state.pop("_ui_intake_conflict_app_id", None)
                            uploaded_names = [
                                str(
                                    d.get("filename")
                                    or d.get("original_filename")
                                    or fn
                                )
                                for d, (fn, _) in zip(
                                    up_resp.get("files", []), valid_files
                                )
                            ] or [fn for fn, _ in valid_files]
                            new_run_id = (reproc_resp or {}).get(
                                "run_id"
                            ) or esc_thread.get("latest_run_id")
                            if new_run_id:
                                st.session_state[STATE_SELECTED_RUN_ID] = new_run_id
                            st.session_state[STATE_LAST_SUBMISSION_RECEIPT] = {
                                "mode": "followup_upload",
                                "applicant_id": validated_applicant.applicant_id,
                                "thread_id": esc_tid or None,
                                "workflow_status": (
                                    (reproc_resp or {}).get("human_review_status")
                                    or api_case_ctx.get("human_review_status")
                                    or api_case_ctx.get("workflow_status")
                                    or "ESCALATED"
                                ),
                                "run_id": new_run_id,
                                "uploaded_files": uploaded_names,
                                "reprocessed": bool(reproc_resp is not None),
                                "reprocess_warning": reproc_err,
                                "audit_persisted": True,
                            }
                            clear_intake_after_submission(
                                generate_applicant_reference()
                            )
                            st.rerun()
                        except ApiClientError as esc_exc:
                            st.session_state[STATE_SUBMISSION_IN_PROGRESS] = False
                            if esc_exc.kind == "conflict":
                                render_alert_box(
                                    "Supplementary Document Conflict (409)",
                                    f"{esc_exc.message} Existing dossier files are immutable; rename new evidence files (e.g. 'salary_slip_followup.pdf').",
                                    variant="warning",
                                )
                            else:
                                render_alert_box(
                                    "Supplementary Document Upload Failed",
                                    esc_exc.message,
                                    variant="danger",
                                )
                            return

                    sig_hash = upload_signature_key(staged)
                    submitted_hashes = st.session_state.get(STATE_SUBMITTED_HASHES, {})
                    api_payload_key = (
                        f"api:{validated_applicant.applicant_id}:{sig_hash}"
                    )
                    if (not allow_dup) and api_payload_key in submitted_hashes:
                        st.session_state[STATE_SUBMISSION_IN_PROGRESS] = False
                        st.warning(
                            "Duplicate submission blocked cleanly: identical applicant & document payload "
                            f"was already initiated in this session (Thread/Run: `{submitted_hashes[api_payload_key]}`)."
                        )
                        return
                    if allow_dup:
                        clear_workflow_draft_thread_id(validated_applicant.applicant_id)
                    draft_tid = get_or_create_workflow_draft_thread_id(
                        validated_applicant.applicant_id
                    )
                    api_ok = True
                    try:
                        with st.spinner("Saving the application and documents…"):
                            client.create_applicant(
                                validated_applicant.model_dump(mode="json")
                            )
                            if valid_files:
                                client.upload_documents(
                                    validated_applicant.applicant_id, valid_files
                                )
                        try:
                            wf_resp = start_workflow_with_progress(
                                client,
                                validated_applicant.applicant_id,
                                thread_id=draft_tid,
                                use_existing_documents=bool(valid_files),
                            )
                        except ApiClientError as start_exc:
                            if start_exc.kind not in {"conflict", "timeout"}:
                                raise
                            threads_list = client.list_threads(
                                application_id=validated_applicant.applicant_id,
                                limit=5,
                            ).get("threads", [])
                            existing_tid = (
                                threads_list[0]["thread_id"]
                                if threads_list
                                else draft_tid
                            )
                            state_resp = client.get_thread_state(existing_tid)
                            if start_exc.kind == "timeout":
                                # The server keeps evaluating; open the case page,
                                # which shows progress and updates when it ends.
                                st.session_state[STATE_SUBMISSION_IN_PROGRESS] = False
                                store_workflow_snapshot(
                                    validated_applicant.applicant_id,
                                    existing_tid,
                                    state_resp,
                                    queue_nav=True,
                                )
                                st.session_state["_ui_results_workflow_notice"] = (
                                    "The evaluation is still running on the server. "
                                    "This page updates when it finishes."
                                )
                                navigate_to(
                                    "Application Details",
                                    applicant_id=validated_applicant.applicant_id,
                                    thread_id=existing_tid,
                                )
                                st.rerun()
                            store_workflow_snapshot(
                                validated_applicant.applicant_id,
                                existing_tid,
                                state_resp,
                            )
                            st.session_state[STATE_SUBMISSION_IN_PROGRESS] = False
                            st.warning(
                                f"Existing workflow `{existing_tid}` detected (409 conflict); refreshed existing thread instead of starting a duplicate."
                            )
                            api_ok = False
                    except ApiClientError as exc:
                        st.session_state[STATE_SUBMISSION_IN_PROGRESS] = False
                        api_ok = False
                        if exc.error_code == "DOCUMENT_FILENAME_CONFLICT":
                            render_alert_box(
                                "Document Filename Already Exists",
                                exc.message,
                                variant="warning",
                            )
                        elif exc.kind == "conflict":
                            st.session_state["_ui_intake_conflict_app_id"] = (
                                validated_applicant.applicant_id
                            )
                            render_alert_box(
                                "Applicant / Workflow Conflict (409)",
                                f"{exc.message} Click 'Generate New ID' in Step 1 (or 'Generate Fresh Applicant ID' below) to create a new application.",
                                variant="warning",
                            )
                        else:
                            title, message = workflow_error_message(exc)
                            render_alert_box(title, message, variant="danger")

                    if api_ok:
                        st.session_state[STATE_SUBMISSION_IN_PROGRESS] = False
                        st.session_state.pop("_ui_intake_conflict_app_id", None)
                        clear_workflow_draft_thread_id(validated_applicant.applicant_id)
                        store_workflow_snapshot(
                            validated_applicant.applicant_id,
                            wf_resp["thread_id"],
                            wf_resp,
                            queue_nav=True,
                        )
                        submitted_hashes[api_payload_key] = (
                            wf_resp.get("run_id") or wf_resp["thread_id"]
                        )
                        st.session_state[STATE_SUBMITTED_HASHES] = submitted_hashes
                        state_sum = wf_resp.get("state_summary") or {}
                        st.session_state[STATE_LAST_SUBMISSION_RECEIPT] = {
                            "applicant_id": validated_applicant.applicant_id,
                            "thread_id": wf_resp["thread_id"],
                            "workflow_status": wf_resp.get("status"),
                            "run_id": wf_resp.get("legacy_run_id")
                            or wf_resp.get("run_id"),
                            "recommendation": state_sum.get("recommendation")
                            or "MANUAL_REVIEW",
                            "audit_persisted": bool(
                                wf_resp.get("legacy_projection_synced")
                            ),
                            "legacy_sync_status": wf_resp.get("legacy_sync_status"),
                            "audit_error": wf_resp.get("error_message"),
                            "duration_ms": 0.0,
                        }
                        clear_intake_after_submission(generate_applicant_reference())
                        # Open the evaluated case straight away; the receipt
                        # stays for when the officer comes back to this page.
                        st.session_state["_ui_results_workflow_notice"] = (
                            f"Evaluation complete for {validated_applicant.applicant_id}. "
                            "AI recommendation: "
                            f"{_plain_label(state_sum.get('recommendation') or 'MANUAL_REVIEW')}."
                        )
                        navigate_to(
                            "Application Details",
                            applicant_id=validated_applicant.applicant_id,
                            run_id=wf_resp.get("legacy_run_id")
                            or wf_resp.get("run_id"),
                            thread_id=wf_resp["thread_id"],
                        )
                        st.rerun()
                else:
                    try:
                        with st.spinner(
                            "Executing underwriting pipeline (Documents -> Eligibility -> Fraud -> Risk -> Decision)..."
                        ):
                            outcome = submit_application_and_underwrite(
                                applicant=validated_applicant,
                                staged_uploads=staged,
                                use_existing_package_if_empty=False,
                                allow_duplicate=allow_dup,
                                submitted_by_user_id=(
                                    auth_user.user_id if auth_user else None
                                ),
                                submitted_by_username=(
                                    auth_user.username if auth_user else None
                                ),
                                submitted_by_role=(
                                    auth_user.role.value if auth_user else None
                                ),
                            )
                    except Exception as exc:
                        st.session_state[STATE_SUBMISSION_IN_PROGRESS] = False
                        st.error(
                            f"Submission failed safely without corrupting state: {exc}"
                        )
                        return
                    st.session_state[STATE_SUBMISSION_IN_PROGRESS] = False

                    if outcome.get("duplicate_blocked"):
                        dup_app = outcome.get("existing_application", {})
                        st.warning(
                            f"Duplicate submission blocked cleanly: identical profile & uploaded documents were "
                            f"already submitted under `{dup_app.get('applicant_id')}` "
                            f"(Latest Run ID: `{dup_app.get('latest_run_id')}`)."
                        )
                        return

                    store_live_result(validated_applicant.applicant_id, outcome)
                    submitted_hashes = st.session_state.get(STATE_SUBMITTED_HASHES, {})
                    submitted_hashes[outcome["submission_hash"]] = outcome.get("run_id")
                    st.session_state[STATE_SUBMITTED_HASHES] = submitted_hashes

                    decision = outcome["decision"]
                    st.session_state[STATE_LAST_SUBMISSION_RECEIPT] = {
                        "applicant_id": validated_applicant.applicant_id,
                        "run_id": outcome.get("run_id"),
                        "recommendation": decision.recommendation.value,
                        "audit_persisted": outcome.get("audit_persisted", False),
                        "audit_error": outcome.get("audit_error"),
                        "duration_ms": outcome.get("duration_ms", 0.0),
                    }
                    clear_intake_after_submission(generate_applicant_reference())
                    st.rerun()

        if (
            api_mode
            and not is_escalated_mode
            and st.session_state.get("_ui_intake_conflict_app_id") == draft_app_id
        ):
            if st.button(
                "Generate Fresh Applicant ID",
                key="intake_conflict_recover_gen_id",
            ):
                queue_new_applicant_ref(generate_applicant_reference())
                st.session_state.pop("_ui_intake_conflict_app_id", None)
                st.rerun()
