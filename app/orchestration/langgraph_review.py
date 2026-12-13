"""Human review interrupt, reviewer authorization and review events."""

from __future__ import annotations

import hashlib
import json
import os
import uuid
from datetime import datetime, timezone
from typing import Any, Dict, List, Optional, Tuple

from langgraph.types import interrupt

from app.agents.verification_agent import (
    _AUTHORIZED_HUMAN_VERIFICATION_ROLES,
)
from app.auth.models import Role, User
from app.auth.permissions import (
    MakerCheckerError,
    Permission,
    check_permission,
    enforce_correction_requires_supervisor,
    enforce_not_self_review,
)
from app.database.applications import get_submitted_application
from app.database.audit import get_audit_run_by_id
from app.database.reviews import (
    find_duplicate_review_submission,
    get_correction_by_parent_review_id,
    get_human_review_by_id,
    insert_human_review_event,
)
from app.database.workflow_store import (
    get_workflow_thread,
    open_sqlite_connection,
)
from app.document_processing.document_package import (
    aggregate_fields_with_reconciliation,
)
from app.orchestration.langgraph_common import (
    _REVIEW_ACTION_PERMISSION_MAP,
    InvalidHumanReviewResumeError,
    WorkflowConflictError,
)
from app.orchestration.langgraph_state import (
    UnderwritingGraphState,
    graph_state_to_loan_case_state,
    scrub_and_mask_sensitive_text,
)
from app.review.override import OverrideReasonError, validate_override_reason
from app.review.service import validate_review_transition
from app.schemas import (
    AgentExecutionMetadata,
    AgentIdentifier,
    AgentLifecycleStatus,
    CaseWorkflowStatus,
    EvidenceReference,
    EvidenceSourceType,
    HumanReviewAction,
    HumanReviewEvent,
    HumanReviewSubmission,
    LoanCaseState,
    validate_workflow_status_transition,
)
from app.schemas.review import ACTION_TO_TARGET_STATUS, ReviewStatus
from app.utils.helpers import get_logger

logger = get_logger("app.orchestration.langgraph_workflow")


class HumanReviewMixin:
    """Methods of LangGraphUnderwritingOrchestrator split out by responsibility (audit F-22)."""

    @staticmethod
    def _waiting_workflow_status(case_state: LoanCaseState) -> CaseWorkflowStatus:
        """Return paused interrupt workflow status distinguishing escalation waits."""
        rev_st = case_state.workflow.human_review_status
        if rev_st in (
            ReviewStatus.ADDITIONAL_INFO_REQUESTED,
            ReviewStatus.INVESTIGATION_REQUIRED,
        ):
            return CaseWorkflowStatus.ESCALATED
        if (
            case_state.workflow.workflow_status
            == CaseWorkflowStatus.AWAITING_ADDITIONAL_INFORMATION
        ):
            return CaseWorkflowStatus.ESCALATED
        return CaseWorkflowStatus.AWAITING_HUMAN_REVIEW

    @staticmethod
    def _latest_escalation_context(
        case_state: LoanCaseState,
    ) -> Tuple[Optional[str], Optional[str]]:
        """Extract latest non-empty additional-info request and investigation instructions."""
        add_req: Optional[str] = None
        inv_instr: Optional[str] = None
        if (
            case_state.workflow.human_review_status
            == ReviewStatus.ADDITIONAL_INFO_REQUESTED
        ):
            for ev in reversed(case_state.workflow.human_review_events):
                if ev.additional_info_request:
                    add_req = ev.additional_info_request
                    break
        if (
            case_state.workflow.human_review_status
            == ReviewStatus.INVESTIGATION_REQUIRED
        ):
            for ev in reversed(case_state.workflow.human_review_events):
                if ev.investigation_instructions:
                    inv_instr = ev.investigation_instructions
                    break
        return add_req, inv_instr

    def _node_human_review_interrupt(
        self, state: UnderwritingGraphState
    ) -> Dict[str, Any]:
        """Persist review checkpoint, pause via LangGraph interrupt(), and validate authorized resume."""
        case_state = graph_state_to_loan_case_state(state)
        run_id = state["run_id"]
        thread_id = state["thread_id"]
        app_id = case_state.identity.application_id

        dec = case_state.decision_reasoning
        ai_rec_cond = next(
            (
                c.split("=", 1)[1]
                for c in dec.conditions
                if c.startswith("AI_RECOMMENDATION=")
            ),
            dec.recommendation.value if dec.recommendation else "MANUAL_REVIEW",
        )
        waiting_wf_status = self._waiting_workflow_status(case_state)
        latest_add_req, latest_inv_instr = self._latest_escalation_context(case_state)
        cur_rev_status = case_state.workflow.human_review_status
        esc_substatus = (
            CaseWorkflowStatus.AWAITING_ADDITIONAL_INFORMATION.value
            if cur_rev_status == ReviewStatus.ADDITIONAL_INFO_REQUESTED
            else (
                "investigation_required"
                if cur_rev_status == ReviewStatus.INVESTIGATION_REQUIRED
                else None
            )
        )
        interrupt_payload = {
            "application_id": app_id,
            "case_id": case_state.identity.case_id,
            "thread_id": thread_id,
            "run_id": run_id,
            "workflow_status": waiting_wf_status.value,
            "human_review_status": cur_rev_status.value,
            "escalation_substatus": esc_substatus,
            "ai_recommendation": ai_rec_cond,
            "core_decision": dec.recommendation.value if dec.recommendation else None,
            "human_review_required": True,
            "final_loan_execution_authorized": False,
            "proof_of_fraud_claimed": False,
            "additional_info_request": latest_add_req,
            "investigation_instructions": latest_inv_instr,
            "outstanding_review_requirements": list(
                dec.outstanding_review_requirements
            ),
            "discrepancies": list(case_state.verification.discrepancies),
            "fraud_concerns": list(case_state.fraud_investigation.unresolved_concerns),
            "missing_documents": list(case_state.documents.documents_missing),
        }

        awaiting_wf = case_state.workflow.model_copy(
            update={
                "workflow_status": waiting_wf_status,
                "human_review_required": True,
                "last_transition_reason": esc_substatus or waiting_wf_status.value,
                "updated_at": datetime.now(timezone.utc),
            }
        )
        # During resume() or recover(), never overwrite an active in-flight lock.
        existing_thread = get_workflow_thread(thread_id, db_path=self.state_db_path)
        if not existing_thread or existing_thread.get("workflow_status") not in (
            "resuming",
            "recovering",
        ):
            interrupt_reason = (
                latest_add_req
                or latest_inv_instr
                or "; ".join(dec.outstanding_review_requirements[:3])
                or "Human underwriter review required"
            )
            self._persist_snapshot_safe(
                case_state.model_copy(update={"workflow": awaiting_wf}),
                run_id=run_id,
                thread_id=thread_id,
                current_node="human_review_interrupt",
                interrupt_reason=interrupt_reason,
                initiated_by_user_id=state.get("initiated_by_user_id"),
                initiated_by_username=state.get("initiated_by_username"),
                initiated_by_role=state.get("initiated_by_role"),
            )

        # LangGraph suspends execution durably until Command(resume=...) is provided
        resume_data = interrupt(interrupt_payload)

        if (
            isinstance(resume_data, dict)
            and resume_data.get("_trusted_reprocess_trigger")
            and str(resume_data.get("action") or "").upper()
            == "SUPPLEMENTARY_REPROCESS"
        ):
            reprocess_run_id = str(resume_data.get("reprocess_run_id") or run_id)
            return_to_pending = bool(resume_data.get("return_to_pending", False))
            target_rev_status = case_state.workflow.human_review_status
            if return_to_pending and target_rev_status in (
                ReviewStatus.ADDITIONAL_INFO_REQUESTED,
                ReviewStatus.INVESTIGATION_REQUIRED,
            ):
                validate_review_transition(target_rev_status, ReviewStatus.PENDING)
                target_rev_status = ReviewStatus.PENDING

            now_utc = datetime.now(timezone.utc)
            sync_wf = case_state.workflow.model_copy(
                update={
                    "workflow_status": CaseWorkflowStatus.EVALUATING,
                    "state_version": case_state.workflow.state_version + 1,
                    "human_review_required": True,
                    "human_review_status": target_rev_status,
                    "last_transition_reason": (
                        "reprocessing_cycle:reset_to_pending"
                        if return_to_pending
                        else "reprocessing_cycle:supplementary_reprocess"
                    ),
                    "updated_at": now_utc,
                }
            )
            sync_state = case_state.model_copy(update={"workflow": sync_wf})
            sync_meta = AgentExecutionMetadata(
                agent_id=AgentIdentifier.ORCHESTRATOR,
                status=AgentLifecycleStatus.COMPLETED,
                attempt_number=1,
                started_at=now_utc,
                completed_at=now_utc,
            )
            self._audit_node_execution(
                case_state=sync_state,
                run_id=reprocess_run_id,
                thread_id=thread_id,
                node_name="human_review_interrupt",
                agent_id="workflow_synchronization",
                attempt_number=1,
                meta=sync_meta,
                status=AgentLifecycleStatus.COMPLETED,
                routing_decision=f"workflow_synchronization:supplementary_reprocess->run={reprocess_run_id}",
            )
            self._persist_snapshot_safe(
                sync_state,
                run_id=reprocess_run_id,
                thread_id=thread_id,
                current_node="human_review_interrupt",
                interrupt_reason=str(
                    resume_data.get("reason") or "Supplementary document reprocessing"
                ),
                initiated_by_user_id=state.get("initiated_by_user_id"),
                initiated_by_username=state.get("initiated_by_username"),
                initiated_by_role=state.get("initiated_by_role"),
            )
            return {
                "run_id": reprocess_run_id,
                "workflow": sync_wf,
                "last_review_action": "SUPPLEMENTARY_REPROCESS",
                "reprocess_preserve_review_status": not return_to_pending,
                "supplementary_reprocess_requested": True,
                "routing_decisions": [
                    "human_review_resumed:SUPPLEMENTARY_REPROCESS->supplementary_intake"
                ],
            }

        if (
            isinstance(resume_data, dict)
            and resume_data.get("_trusted_conflict_resolution_trigger")
            and str(resume_data.get("action") or "").upper() == "CONFLICT_RESOLUTION"
        ):
            recon_run_id = str(resume_data.get("recon_run_id") or run_id)
            return_to_pending = bool(resume_data.get("return_to_pending", False))
            target_rev_status = case_state.workflow.human_review_status
            if return_to_pending and target_rev_status in (
                ReviewStatus.ADDITIONAL_INFO_REQUESTED,
                ReviewStatus.INVESTIGATION_REQUIRED,
            ):
                validate_review_transition(target_rev_status, ReviewStatus.PENDING)
                target_rev_status = ReviewStatus.PENDING

            sup_name = str(resume_data.get("superseded_filename") or "")
            sup_sha = str(resume_data.get("superseded_sha256") or "")
            corr_name = str(resume_data.get("corrective_filename") or "")
            rec_fields = list(resume_data.get("reconciled_fields") or [])
            res_entry = dict(resume_data.get("resolution_entry") or {})
            sup_ts = str(
                res_entry.get("timestamp") or datetime.now(timezone.utc).isoformat()
            )

            updated_refs: List[Any] = []
            superseded_rules_map: Dict[str, Dict[str, Any]] = {}
            for ref in case_state.documents.document_references:
                r_name = os.path.basename(str(ref.filename or ref.document_id or ""))
                r_sha = str(ref.content_sha256 or "")
                new_ref = ref
                if r_name == sup_name and (
                    not sup_sha or not r_sha or r_sha == sup_sha
                ):
                    merged_sf = list(
                        dict.fromkeys([*list(ref.superseded_fields or []), *rec_fields])
                    )
                    new_ref = ref.model_copy(
                        update={
                            "superseded_by_filename": corr_name,
                            "superseded_fields": merged_sf,
                            "superseded_at": sup_ts,
                        }
                    )
                if new_ref.superseded_fields and r_name:
                    superseded_rules_map[r_name] = {
                        "sha256": str(new_ref.content_sha256 or ""),
                        "fields": list(new_ref.superseded_fields),
                        "superseded_by": new_ref.superseded_by_filename,
                    }
                updated_refs.append(new_ref)

            active_agg_fields, active_conflicts, hist_resolved = (
                aggregate_fields_with_reconciliation(
                    updated_refs, superseded_rules=superseded_rules_map
                )
            )
            ext_val_cur = dict(case_state.documents.extraction_validation_results or {})
            ext_val_cur["field_conflicts"] = active_conflicts
            ext_val_cur["historical_resolved_conflicts"] = hist_resolved
            has_mat_issues = bool(
                ext_val_cur.get("invalid_fields")
                or ext_val_cur.get("ambiguous_fields")
                or active_conflicts
                or ext_val_cur.get("unclassified_documents")
                or (ext_val_cur.get("package_metadata") or {}).get("processing_errors")
                or case_state.documents.processing_status == "completed_with_errors"
                or any(
                    ref.classification_status in ("UNCLASSIFIED", "AMBIGUOUS")
                    for ref in updated_refs
                )
            )
            new_doc_lifecycle = (
                AgentLifecycleStatus.FAILED
                if case_state.documents.processing_status == "failed"
                else (
                    AgentLifecycleStatus.REQUIRES_REVIEW
                    if has_mat_issues
                    else (
                        AgentLifecycleStatus.PARTIAL
                        if case_state.documents.documents_missing
                        else AgentLifecycleStatus.COMPLETED
                    )
                )
            )
            new_doc_state = case_state.documents.model_copy(
                update={
                    "document_references": updated_refs,
                    "extracted_fields": active_agg_fields,
                    "extraction_validation_results": ext_val_cur,
                    "status": new_doc_lifecycle,
                }
            )
            updated_resolved = [
                *list(case_state.verification.resolved_conflicts or []),
                res_entry,
            ]
            updated_ver = case_state.verification.model_copy(
                update={
                    "resolved_conflicts": updated_resolved,
                    "verified_fields": {},
                }
            )

            now_utc = datetime.now(timezone.utc)
            sync_wf = case_state.workflow.model_copy(
                update={
                    "workflow_status": CaseWorkflowStatus.EVALUATING,
                    "state_version": case_state.workflow.state_version + 1,
                    "human_review_required": True,
                    "human_review_status": target_rev_status,
                    "last_transition_reason": (
                        "reprocessing_cycle:conflict_reconciliation:reset_to_pending"
                        if return_to_pending
                        else "conflict_reconciliation:resolved"
                    ),
                    "updated_at": now_utc,
                }
            )
            return {
                "run_id": recon_run_id,
                "documents": new_doc_state,
                "verification": updated_ver,
                "workflow": sync_wf,
                "last_review_action": "CONFLICT_RESOLUTION",
                "reprocess_preserve_review_status": not return_to_pending,
                "reprocess_affected_agents": [
                    "extraction_evaluation",
                    "verification",
                    "fraud_investigation",
                    "financial_analysis",
                    "credit_risk",
                    "underwriting_decision",
                ],
                "routing_decisions": [
                    f"human_review_resumed:CONFLICT_RESOLUTION({','.join(rec_fields)})->extraction_evaluation"
                ],
            }

        review_event, next_wf_status = self._validate_and_build_human_review_event(
            case_state=case_state,
            resume_data=resume_data,
            run_id=run_id,
            thread_id=thread_id,
            state_initiated_by_user_id=state.get("initiated_by_user_id"),
            use_prepared_identity=True,
        )
        validate_workflow_status_transition(waiting_wf_status, next_wf_status)

        all_events = [*case_state.workflow.human_review_events, review_event]
        updated_add_info_ev = list(case_state.workflow.additional_info_evidence)
        updated_verification = self._apply_explicit_verified_fields(
            case_state=case_state,
            review_event=review_event,
            verification=case_state.verification,
        )
        if review_event.additional_info_response:
            ev_entry = {
                "application_id": app_id,
                "thread_id": thread_id,
                "review_id": review_event.review_id,
                "recorded_by": review_event.reviewer_username
                or review_event.reviewer_id,
                "response_summary": review_event.additional_info_response,
                "recorded_at": review_event.review_timestamp.isoformat(),
                "verified": False,
            }
            updated_add_info_ev.append(ev_entry)
            new_ev_ref = EvidenceReference(
                evidence_id=f"EV-INFO-{review_event.review_id}",
                source_type=EvidenceSourceType.ORIGINAL_DOCUMENT,
                source_document="applicant_additional_info_followup",
                document_id=review_event.review_id,
                field_or_section="additional_info_response",
                extracted_value_ref=review_event.additional_info_response[:240],
                extraction_method="human",
                verification_status="unverified",
            )
            updated_verification = updated_verification.model_copy(
                update={
                    "evidence_references": [
                        *updated_verification.evidence_references,
                        new_ev_ref,
                    ]
                }
            )

        # Ensure investigation requests never assert proof of fraud or authorize disbursement
        updated_fraud = case_state.fraud_investigation.model_copy(
            update={"proof_of_fraud_claimed": False}
        )

        next_reason = (
            CaseWorkflowStatus.AWAITING_ADDITIONAL_INFORMATION.value
            if review_event.action == HumanReviewAction.REQUEST_ADDITIONAL_INFO
            else (
                "investigation_required"
                if review_event.action == HumanReviewAction.RETURN_FOR_INVESTIGATION
                else (
                    "approved"
                    if review_event.action == HumanReviewAction.APPROVE
                    else (
                        "rejected"
                        if review_event.action == HumanReviewAction.REJECT
                        else review_event.action.value.lower()
                    )
                )
            )
        )
        updated_wf = case_state.workflow.model_copy(
            update={
                "workflow_status": next_wf_status,
                "state_version": case_state.workflow.state_version + 1,
                "human_review_required": True,
                "human_review_status": review_event.new_review_status,
                "human_review_events": all_events,
                "additional_info_evidence": updated_add_info_ev,
                "last_transition_reason": next_reason,
                "updated_at": datetime.now(timezone.utc),
            }
        )
        resumed_state = case_state.model_copy(
            update={
                "workflow": updated_wf,
                "verification": updated_verification,
                "fraud_investigation": updated_fraud,
            }
        )
        self._persist_snapshot_safe(
            resumed_state,
            run_id=run_id,
            thread_id=thread_id,
            current_node="human_review_interrupt",
            interrupt_reason=(
                review_event.additional_info_request
                or review_event.investigation_instructions
                or (
                    "Human underwriter review required"
                    if next_wf_status != CaseWorkflowStatus.HUMAN_REVIEWED
                    else None
                )
            ),
            initiated_by_user_id=state.get("initiated_by_user_id"),
            initiated_by_username=state.get("initiated_by_username"),
            initiated_by_role=state.get("initiated_by_role"),
        )
        self._audit_node_execution(
            case_state=resumed_state,
            run_id=run_id,
            thread_id=thread_id,
            node_name="human_review_interrupt",
            agent_id=AgentIdentifier.ORCHESTRATOR.value,
            attempt_number=1,
            meta=None,
            status=AgentLifecycleStatus.COMPLETED,
            routing_decision=f"human_review:{review_event.action.value}->{review_event.new_review_status.value}",
            idempotent=True,
            operation_id=review_event.review_id,
        )
        # Optionally mirror into Stage 6 `human_review_events` table when legacy/projected run exists
        try:
            if (
                get_audit_run_by_id(run_id, db_path=self.state_db_path) is not None
                and find_duplicate_review_submission(
                    review_event.submission_hash, db_path=self.state_db_path
                )
                is None
            ):
                insert_human_review_event(
                    review_event.model_dump(mode="json"),
                    db_path=self.state_db_path,
                )
        except Exception as exc:
            logger.warning(
                "Skipping legacy human_review_events mirror for '%s': %s", run_id, exc
            )

        if (
            review_event.action == HumanReviewAction.RETURN_TO_PENDING
            and self._detect_unincorporated_documents(case_state=resumed_state)[
                "has_unincorporated"
            ]
        ):
            review_key = hashlib.sha256(review_event.review_id.encode()).hexdigest()[
                :16
            ]
            reprocess_run_id = f"RUN-{app_id}-{review_key}"
            reproc_wf = updated_wf.model_copy(
                update={
                    "workflow_status": CaseWorkflowStatus.EVALUATING,
                    "last_transition_reason": "reprocessing_cycle:return_to_pending",
                    "updated_at": datetime.now(timezone.utc),
                }
            )
            reproc_state = resumed_state.model_copy(update={"workflow": reproc_wf})
            sync_meta = AgentExecutionMetadata(
                agent_id=AgentIdentifier.ORCHESTRATOR,
                status=AgentLifecycleStatus.COMPLETED,
                attempt_number=1,
            )
            self._audit_node_execution(
                case_state=reproc_state,
                run_id=reprocess_run_id,
                thread_id=thread_id,
                node_name="human_review_interrupt",
                agent_id="workflow_synchronization",
                attempt_number=1,
                meta=sync_meta,
                status=AgentLifecycleStatus.COMPLETED,
                routing_decision=f"workflow_synchronization:return_to_pending_with_supplementary->run={reprocess_run_id}",
                idempotent=True,
            )
            self._persist_snapshot_safe(
                reproc_state,
                run_id=reprocess_run_id,
                thread_id=thread_id,
                current_node="human_review_interrupt",
                interrupt_reason="Reprocessing supplementary evidence on RETURN_TO_PENDING",
                initiated_by_user_id=state.get("initiated_by_user_id"),
                initiated_by_username=state.get("initiated_by_username"),
                initiated_by_role=state.get("initiated_by_role"),
            )
            return {
                "run_id": reprocess_run_id,
                "verification": updated_verification,
                "fraud_investigation": updated_fraud,
                "workflow": reproc_wf,
                "last_review_action": review_event.action.value,
                "review_interrupt_payload": interrupt_payload,
                "reprocess_preserve_review_status": False,
                "supplementary_reprocess_requested": True,
                "routing_decisions": [
                    f"human_review_resumed:{review_event.action.value}->supplementary_intake"
                ],
            }

        return {
            "verification": updated_verification,
            "fraud_investigation": updated_fraud,
            "workflow": updated_wf,
            "last_review_action": review_event.action.value,
            "review_interrupt_payload": interrupt_payload,
            "routing_decisions": [f"human_review_resumed:{review_event.action.value}"],
        }

    def _existing_legacy_tables(self) -> set[str]:
        conn = open_sqlite_connection(self.state_db_path)
        try:
            rows = conn.execute(
                "SELECT name FROM sqlite_master WHERE type='table';"
            ).fetchall()
            return {str(r[0]) for r in rows}
        finally:
            conn.close()

    @staticmethod
    def _resolve_authenticated_reviewer(
        reviewer_user: Optional[User],
    ) -> Tuple[str, str, Role]:
        """Validate authenticated server-side reviewer identity without trusting request-body identity."""
        if reviewer_user is None:
            raise InvalidHumanReviewResumeError(
                "Authenticated reviewer user is required to resume a workflow; unauthenticated or request-body reviewer identity is rejected."
            )
        if not getattr(reviewer_user, "is_active", True) or getattr(
            reviewer_user, "is_locked", False
        ):
            raise InvalidHumanReviewResumeError(
                "Authenticated reviewer account is inactive or locked."
            )
        uid = str(getattr(reviewer_user, "user_id", "") or "").strip()
        uname = str(getattr(reviewer_user, "username", "") or "").strip()
        if not uid or not uname:
            raise InvalidHumanReviewResumeError(
                "Authenticated reviewer user is missing required user_id or username."
            )
        raw_role = getattr(reviewer_user, "role", None)
        try:
            role_enum = (
                raw_role
                if isinstance(raw_role, Role)
                else Role(str(raw_role or "").strip().upper())
            )
        except ValueError as exc:
            raise InvalidHumanReviewResumeError(
                f"Invalid reviewer role '{raw_role}'."
            ) from exc
        if role_enum.value not in _AUTHORIZED_HUMAN_VERIFICATION_ROLES:
            raise InvalidHumanReviewResumeError(
                f"Role '{role_enum.value}' is not authorized to perform human underwriting reviews."
            )
        return uid, uname, role_enum

    @staticmethod
    def _apply_explicit_verified_fields(
        *,
        case_state: LoanCaseState,
        review_event: HumanReviewEvent,
        verification: Any,
    ) -> Any:
        """Promote explicitly approved fields safely without allowing incomplete/inconsistent overclaim."""
        if (
            review_event.action != HumanReviewAction.APPROVE
            or not review_event.verified_fields
            or case_state.documents.documents_missing
        ):
            return verification
        val_res = case_state.documents.extraction_validation_results or {}
        if (
            val_res.get("invalid_fields")
            or val_res.get("ambiguous_fields")
            or val_res.get("unclassified_documents")
        ):
            return verification

        disc_fields = {
            str(d.get("field_id") or "").strip()
            for d in (verification.discrepancies or [])
            if isinstance(d, dict)
        }
        selected_set = set(review_event.verified_fields)
        verified_copy = dict(verification.verified_fields or {})
        updated_findings: List[str] = []
        matched_selected: set[str] = set()
        blocked_fields: set[str] = set()

        for entry in verification.verification_findings or []:
            text = str(entry)
            matched_fid: Optional[str] = None
            for fid in selected_set:
                if f"] {fid}:" in text:
                    matched_fid = fid
                    break
            if matched_fid is None:
                updated_findings.append(text)
                continue

            matched_selected.add(matched_fid)
            upper_pfx = text.split("]", 1)[0].upper()
            if (
                matched_fid in disc_fields
                or "INCONSISTENT" in upper_pfx
                or "UNAVAILABLE" in upper_pfx
                or "UNVERIFIED" in upper_pfx
            ):
                blocked_fields.add(matched_fid)
                updated_findings.append(text)
                continue

            if "CONSISTENT" in upper_pfx and "[DETERMINISTIC" in upper_pfx:
                updated_findings.append(text.replace("CONSISTENT", "HUMAN_VERIFIED", 1))
            else:
                updated_findings.append(text)

        changed = False
        app_prof = case_state.applicant_profile
        for fid in review_event.verified_fields:
            if fid in disc_fields or fid in blocked_fields:
                continue
            if fid not in matched_selected:
                updated_findings.append(
                    f"[DETERMINISTIC | HUMAN_VERIFIED] {fid}: Explicitly verified during authorized human review."
                )
            if app_prof is not None:
                attr_name = "name" if fid == "applicant_name" else fid
                val = getattr(app_prof, attr_name, None)
                verified_copy[fid] = val if val is not None else True
            else:
                verified_copy[fid] = True
            changed = True

        if not changed:
            return verification
        return verification.model_copy(
            update={
                "verified_fields": verified_copy,
                "verification_findings": updated_findings,
            }
        )

    def _validate_and_build_human_review_event(
        self,
        *,
        case_state: LoanCaseState,
        resume_data: Any,
        run_id: str,
        thread_id: Optional[str] = None,
        reviewer_user: Optional[User] = None,
        state_initiated_by_user_id: Optional[str] = None,
        use_prepared_identity: bool = False,
    ) -> Tuple[HumanReviewEvent, CaseWorkflowStatus]:
        """Strictly validate authenticated reviewer, permissions, Maker-Checker, concurrency, and transition."""
        if isinstance(resume_data, HumanReviewSubmission):
            raw = resume_data.model_dump()
        elif isinstance(resume_data, dict):
            raw = dict(resume_data)
        else:
            raise InvalidHumanReviewResumeError(
                "Human review resume requires an explicit authorized review payload; generic resume rejected."
            )

        if reviewer_user is not None:
            uid, uname, role_enum = self._resolve_authenticated_reviewer(reviewer_user)
            reviewer_id = f"{uname} ({uid})"
            role_norm = role_enum.value
        elif isinstance(resume_data, dict) and raw.get("_trusted_server_auth") is True:
            uid = str(raw.get("reviewer_user_id") or "").strip()
            uname = str(raw.get("reviewer_username") or "").strip()
            raw_role = raw.get("reviewer_role")
            try:
                role_enum = Role(str(raw_role or "").strip().upper())
            except ValueError as exc:
                raise InvalidHumanReviewResumeError(
                    f"Unauthorized reviewer role '{raw_role}'."
                ) from exc
            if (
                not uid
                or not uname
                or role_enum.value not in _AUTHORIZED_HUMAN_VERIFICATION_ROLES
            ):
                raise InvalidHumanReviewResumeError(
                    "Invalid server-authenticated reviewer context on workflow resume."
                )
            reviewer_id = f"{uname} ({uid})"
            role_norm = role_enum.value
        else:
            raise InvalidHumanReviewResumeError(
                "Authenticated reviewer user is required to resume a workflow; unauthenticated or request-body reviewer identity is rejected."
            )

        target_app_id = case_state.identity.application_id
        payload_app_id = str(raw.get("application_id") or target_app_id).strip()
        if payload_app_id != target_app_id:
            raise InvalidHumanReviewResumeError(
                f"Review payload application_id '{payload_app_id}' does not match '{target_app_id}'."
            )

        raw_action = raw.get("action")
        try:
            action = (
                raw_action
                if isinstance(raw_action, HumanReviewAction)
                else HumanReviewAction(str(raw_action or "").strip().upper())
            )
        except ValueError as exc:
            raise InvalidHumanReviewResumeError(
                f"Invalid human review action '{raw_action}'."
            ) from exc

        required_perm = _REVIEW_ACTION_PERMISSION_MAP[action]
        if not check_permission(role_enum, required_perm):
            raise InvalidHumanReviewResumeError(
                f"Permission '{required_perm.value}' required for action '{action.value}'. "
                f"Role '{role_norm}' is not authorized."
            )

        is_correction = bool(raw.get("is_correction", False))
        if is_correction:
            try:
                enforce_correction_requires_supervisor(role_enum)
            except MakerCheckerError as exc:
                raise InvalidHumanReviewResumeError(str(exc)) from exc

        reason = str(raw.get("decision_reason") or "").strip()
        if len(reason) < 5 or len(reason) > 500:
            raise InvalidHumanReviewResumeError(
                "Descriptive decision_reason (5–500 characters) is required."
            )

        add_info_req_raw = raw.get("additional_info_request")
        add_info_req = (
            str(add_info_req_raw).strip() if add_info_req_raw is not None else None
        )
        if action == HumanReviewAction.REQUEST_ADDITIONAL_INFO and (
            not add_info_req or len(add_info_req) < 5
        ):
            raise InvalidHumanReviewResumeError(
                "Requesting additional information requires a clear description (at least 5 characters)."
            )

        inv_instr_raw = raw.get("investigation_instructions")
        inv_instr = str(inv_instr_raw).strip() if inv_instr_raw is not None else None
        if action == HumanReviewAction.RETURN_FOR_INVESTIGATION and (
            not inv_instr or len(inv_instr) < 5
        ):
            raise InvalidHumanReviewResumeError(
                "Returning a case for investigation requires investigation instructions (at least 5 characters)."
            )

        requires_confirm = action in {
            HumanReviewAction.APPROVE,
            HumanReviewAction.REJECT,
            HumanReviewAction.REQUEST_ADDITIONAL_INFO,
            HumanReviewAction.RETURN_FOR_INVESTIGATION,
        }
        if "confirmed" in raw and requires_confirm and not bool(raw.get("confirmed")):
            raise InvalidHumanReviewResumeError(
                "Explicit confirmation is required before recording this review decision."
            )

        # Maker-Checker: reject self-review against workflow initiator, submitted application, and legacy run
        existing_tables = self._existing_legacy_tables()
        initiator_ids: List[Tuple[str, str]] = []
        if state_initiated_by_user_id:
            initiator_ids.append(
                (state_initiated_by_user_id, "review their own workflow initiation")
            )
        if thread_id:
            thread_row = get_workflow_thread(thread_id, db_path=self.state_db_path)
            if thread_row and thread_row.get("initiated_by_user_id"):
                initiator_ids.append(
                    (
                        str(thread_row["initiated_by_user_id"]),
                        "review their own workflow initiation",
                    )
                )
        if "submitted_applications" in existing_tables:
            app_row = get_submitted_application(
                target_app_id, db_path=self.state_db_path
            )
            if app_row and app_row.get("submitted_by_user_id"):
                initiator_ids.append(
                    (
                        str(app_row["submitted_by_user_id"]),
                        "approve or review their own submitted application",
                    )
                )
        if "underwriting_runs" in existing_tables and run_id:
            run_row = get_audit_run_by_id(run_id, db_path=self.state_db_path)
            if run_row and run_row.get("initiated_by_user_id"):
                initiator_ids.append(
                    (
                        str(run_row["initiated_by_user_id"]),
                        "review their own underwriting submission",
                    )
                )

        parent_review_id_raw = str(raw.get("parent_review_id") or "").strip() or None
        if is_correction:
            if not check_permission(role_enum, Permission.REVIEW_CORRECT_DECISION):
                raise InvalidHumanReviewResumeError(
                    f"Permission '{Permission.REVIEW_CORRECT_DECISION.value}' required for correction."
                )
            if parent_review_id_raw:
                parent_ev = next(
                    (
                        ev
                        for ev in case_state.workflow.human_review_events
                        if ev.review_id == parent_review_id_raw
                    ),
                    None,
                )
                parent_db_row = (
                    get_human_review_by_id(
                        parent_review_id_raw, db_path=self.state_db_path
                    )
                    if (parent_ev is None and "human_review_events" in existing_tables)
                    else None
                )
                if parent_ev is None and parent_db_row is None:
                    raise InvalidHumanReviewResumeError(
                        f"Referenced parent_review_id '{parent_review_id_raw}' not found for application '{target_app_id}'."
                    )
                if (
                    parent_db_row is not None
                    and str(parent_db_row.get("application_id") or "") != target_app_id
                ):
                    raise InvalidHumanReviewResumeError(
                        f"Referenced parent_review_id '{parent_review_id_raw}' belongs to another application."
                    )
                parent_rev_uid = (
                    parent_ev.reviewer_user_id
                    if parent_ev is not None
                    else parent_db_row.get("reviewer_user_id")  # type: ignore[union-attr]
                )
                if parent_rev_uid:
                    initiator_ids.append(
                        (
                            str(parent_rev_uid),
                            "authorize a correction of their own review decision",
                        )
                    )
                for prior_ev in case_state.workflow.human_review_events:
                    if (
                        prior_ev.new_review_status
                        in (ReviewStatus.APPROVED, ReviewStatus.REJECTED)
                        and prior_ev.reviewer_user_id
                    ):
                        initiator_ids.append(
                            (
                                str(prior_ev.reviewer_user_id),
                                "authorize a correction of their own finalized decision",
                            )
                        )

        for owner_uid, operation_desc in initiator_ids:
            try:
                enforce_not_self_review(uid, owner_uid, operation=operation_desc)
            except MakerCheckerError as exc:
                raise InvalidHumanReviewResumeError(str(exc)) from exc

        prev_status = case_state.workflow.human_review_status
        expected_prev_raw = raw.get("expected_previous_status")
        expected_prev: Optional[ReviewStatus] = None
        if expected_prev_raw is not None:
            try:
                expected_prev = (
                    expected_prev_raw
                    if isinstance(expected_prev_raw, ReviewStatus)
                    else ReviewStatus(str(expected_prev_raw).strip().upper())
                )
            except ValueError as exc:
                raise InvalidHumanReviewResumeError(
                    f"Invalid expected_previous_status '{expected_prev_raw}'."
                ) from exc

        reason_clean = scrub_and_mask_sensitive_text(reason)
        comments_clean = (
            scrub_and_mask_sensitive_text(str(raw["comments"]))
            if raw.get("comments")
            else None
        )
        add_info_req_clean = (
            scrub_and_mask_sensitive_text(add_info_req) if add_info_req else None
        )
        add_info_resp_clean = (
            scrub_and_mask_sensitive_text(str(raw["additional_info_response"]))
            if raw.get("additional_info_response")
            else None
        )
        inv_instr_clean = (
            scrub_and_mask_sensitive_text(inv_instr) if inv_instr else None
        )
        corr_expl_clean = (
            scrub_and_mask_sensitive_text(str(raw["correction_explanation"]))
            if raw.get("correction_explanation")
            else None
        )

        computed_hash = hashlib.sha256(
            json.dumps(
                {
                    "application_id": target_app_id,
                    "source_run_id": run_id,
                    "action": action.value,
                    "reviewer_user_id": uid,
                    "reviewer_role": role_norm,
                    "decision_reason": reason_clean,
                    "comments": comments_clean,
                    "additional_info_request": add_info_req_clean,
                    "additional_info_response": add_info_resp_clean,
                    "investigation_instructions": inv_instr_clean,
                    "previous_review_status": prev_status.value,
                    "is_correction": is_correction,
                    "parent_review_id": raw.get("parent_review_id"),
                    "correction_explanation": corr_expl_clean,
                },
                sort_keys=True,
            ).encode("utf-8")
        ).hexdigest()

        client_hash = str(raw.get("submission_hash") or "").strip() or None
        candidate_hashes = [computed_hash]
        if client_hash and client_hash != computed_hash:
            candidate_hashes.insert(0, client_hash)

        # Backend idempotency / duplicate submission protection runs BEFORE state transition
        # checks so identical double-submits fail cleanly with 409 Conflict instead of 422.
        if any(
            ev.submission_hash in candidate_hashes
            or (
                ev.new_review_status == prev_status
                and ev.action == action
                and (ev.reviewer_user_id or "") == uid
                and (ev.decision_reason or "") == (reason_clean or "")
                and (ev.comments or "") == (comments_clean or "")
                and (ev.additional_info_request or "") == (add_info_req_clean or "")
                and (ev.additional_info_response or "") == (add_info_resp_clean or "")
                and (ev.investigation_instructions or "") == (inv_instr_clean or "")
                and bool(ev.is_correction) == is_correction
                and (ev.parent_review_id or "") == (parent_review_id_raw or "")
                and (ev.correction_explanation or "") == (corr_expl_clean or "")
            )
            for ev in case_state.workflow.human_review_events
        ):
            raise WorkflowConflictError(
                f"Duplicate review submission blocked for thread '{thread_id or run_id}'."
            )
        prepared = (
            raw.get("_prepared_review_identity") if use_prepared_identity else None
        )
        if "human_review_events" in existing_tables:
            for candidate_hash in candidate_hashes:
                existing_dup = find_duplicate_review_submission(
                    candidate_hash, db_path=self.state_db_path
                )
                if existing_dup is not None and (
                    not prepared or existing_dup["review_id"] != prepared["review_id"]
                ):
                    raise WorkflowConflictError(
                        f"Duplicate review submission blocked: identical decision already recorded as '{existing_dup['review_id']}'."
                    )

        if is_correction and parent_review_id_raw:
            if any(
                ev.is_correction and ev.parent_review_id == parent_review_id_raw
                for ev in case_state.workflow.human_review_events
            ):
                raise WorkflowConflictError(
                    f"Duplicate correction blocked: parent review '{parent_review_id_raw}' already has a linked correction."
                )
            if "human_review_events" in existing_tables:
                existing_corr = get_correction_by_parent_review_id(
                    parent_review_id_raw, db_path=self.state_db_path
                )
                if existing_corr is not None:
                    raise WorkflowConflictError(
                        f"Duplicate correction blocked: parent review '{parent_review_id_raw}' already corrected by '{existing_corr['review_id']}'."
                    )

        # Optimistic concurrency guard on expected_previous_status
        if expected_prev is not None and expected_prev != prev_status:
            raise WorkflowConflictError(
                f"Stale review submission: expected previous status '{expected_prev.value}', "
                f"current status is '{prev_status.value}'."
            )

        target_status = ACTION_TO_TARGET_STATUS[action]
        try:
            validate_review_transition(
                previous_status=prev_status,
                target_status=target_status,
                is_correction=is_correction,
                parent_review_id=raw.get("parent_review_id"),
                correction_explanation=raw.get("correction_explanation"),
            )
        except InvalidHumanReviewResumeError:
            raise
        except Exception as exc:
            raise InvalidHumanReviewResumeError(str(exc)) from exc

        dec = case_state.decision_reasoning
        ai_rec = next(
            (
                c.split("=", 1)[1]
                for c in dec.conditions
                if c.startswith("AI_RECOMMENDATION=")
            ),
            dec.recommendation.value if dec.recommendation else "MANUAL_REVIEW",
        )
        human_dec = (
            "APPROVE"
            if action == HumanReviewAction.APPROVE
            else ("REJECT" if action == HumanReviewAction.REJECT else None)
        )
        try:
            validate_override_reason(ai_rec, action, reason)
        except OverrideReasonError as exc:
            raise InvalidHumanReviewResumeError(str(exc)) from exc

        sub_hash = client_hash or computed_hash

        try:
            from app.schemas.review import normalize_verified_fields

            validated_verified_fields = normalize_verified_fields(
                raw.get("verified_fields")
            )
        except Exception as exc:
            raise InvalidHumanReviewResumeError(str(exc)) from exc

        if validated_verified_fields and action != HumanReviewAction.APPROVE:
            raise InvalidHumanReviewResumeError(
                "verified_fields may only be supplied with an APPROVE decision."
            )

        event = HumanReviewEvent(
            review_id=(
                prepared["review_id"]
                if prepared
                else f"REV-{target_app_id}-{uuid.uuid4().hex[:8]}"
            ),
            source_run_id=str(raw.get("source_run_id") or run_id),
            application_id=target_app_id,
            applicant_id=case_state.identity.applicant_id,
            original_ai_recommendation=ai_rec,
            original_pipeline_status=case_state.workflow.workflow_status.value,
            action=action,
            human_decision=human_dec,
            reviewer_id=reviewer_id,
            reviewer_user_id=uid,
            reviewer_username=uname,
            reviewer_role=role_norm,
            decision_reason=reason_clean,
            comments=comments_clean,
            additional_info_request=add_info_req_clean,
            additional_info_response=add_info_resp_clean,
            investigation_instructions=inv_instr_clean,
            previous_review_status=prev_status,
            new_review_status=target_status,
            is_correction=is_correction,
            parent_review_id=raw.get("parent_review_id"),
            correction_explanation=corr_expl_clean,
            verified_fields=validated_verified_fields,
            submission_hash=sub_hash,
            review_timestamp=(
                datetime.fromisoformat(prepared["review_timestamp"])
                if prepared
                else datetime.now(timezone.utc)
            ),
        )

        next_wf_status = (
            CaseWorkflowStatus.HUMAN_REVIEWED
            if action in (HumanReviewAction.APPROVE, HumanReviewAction.REJECT)
            else (
                CaseWorkflowStatus.ESCALATED
                if action
                in (
                    HumanReviewAction.REQUEST_ADDITIONAL_INFO,
                    HumanReviewAction.RETURN_FOR_INVESTIGATION,
                )
                else CaseWorkflowStatus.AWAITING_HUMAN_REVIEW
            )
        )
        return event, next_wf_status

    def _route_after_human_review(self, state: UnderwritingGraphState) -> str:
        """Selectively run ONLY stages needed after an authorized review event."""
        action = state.get("last_review_action")
        if action == "CONFLICT_RESOLUTION":
            return "extraction_evaluation"
        if (
            state.get("supplementary_reprocess_requested")
            or action == "SUPPLEMENTARY_REPROCESS"
        ):
            return "supplementary_intake"
        if action == HumanReviewAction.APPROVE.value:
            return "post_review_verification"
        if action in (
            HumanReviewAction.START_REVIEW.value,
            HumanReviewAction.RETURN_TO_PENDING.value,
            HumanReviewAction.REQUEST_ADDITIONAL_INFO.value,
            HumanReviewAction.RETURN_FOR_INVESTIGATION.value,
        ):
            return "human_review_interrupt"
        return "finalize_workflow"

    def _node_post_review_verification(
        self, state: UnderwritingGraphState
    ) -> Dict[str, Any]:
        """Selectively re-run VerificationAgent after authorized human review without re-running intake/ML."""
        return self._run_hybrid_agent_step(
            state=state,
            node_name="post_review_verification",
            agent=self.verification_agent,
            section_attr="verification",
            allow_duplicate_in_same_run=True,
        )
