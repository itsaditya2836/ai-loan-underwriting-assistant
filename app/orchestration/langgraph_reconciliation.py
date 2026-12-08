"""Supplementary reprocessing, conflict reconciliation and linked correction."""

from __future__ import annotations

import hashlib
import json
import os
import uuid
from datetime import datetime, timezone
from typing import Any, Dict, Optional, Sequence

from langgraph.types import Command

from app.agents.base import sanitize_untrusted_text
from app.auth.models import Role, User
from app.auth.permissions import (
    MakerCheckerError,
    Permission,
    check_permission,
    enforce_correction_requires_supervisor,
    enforce_not_self_review,
)
from app.database.applications import get_submitted_application
from app.database.reconciliation_store import (
    ReconciliationAuthorityError,
    begin_reconciliation_dispatch,
    complete_reconciliation,
    get_matching_reconciliation,
    lock_reconciliation,
    prepare_reconciliation,
)
from app.database.workflow_store import (
    WorkflowThreadConflictError,
    claim_linked_correction_slot,
    claim_workflow_thread_for_resume,
    get_latest_case_state_snapshot,
    get_workflow_thread,
    list_application_documents,
    list_workflow_threads,
    pending_document_reconciliation,
    release_linked_correction_slot,
    release_workflow_thread_resume_claim,
    run_begin_immediate,
)
from app.orchestration.langgraph_common import (
    InvalidHumanReviewResumeError,
    WorkflowConflictError,
    WorkflowResumptionError,
)
from app.orchestration.langgraph_state import (
    graph_state_to_loan_case_state,
    loan_case_state_to_graph_state,
    scrub_and_mask_sensitive_text,
)
from app.schemas import (
    AgentIdentifier,
    AgentLifecycleStatus,
    CaseWorkflowStatus,
    HumanReviewAction,
    HumanReviewSubmission,
    LoanCaseState,
)
from app.schemas.case_state import expand_reconciled_fields
from app.schemas.review import ReviewStatus
from app.utils.helpers import get_logger

logger = get_logger("app.orchestration.langgraph_workflow")


class ReconciliationMixin:
    """Methods of LangGraphUnderwritingOrchestrator split out by responsibility (audit F-22)."""

    def reprocess_supplementary_documents(
        self,
        *,
        thread_id: str,
        actor_user: Optional[User] = None,
        return_to_pending: bool = False,
        reason: Optional[str] = None,
    ) -> Dict[str, Any]:
        """Trigger incremental supplementary document OCR/extraction and downstream workflow cycle."""
        if actor_user is None:
            raise InvalidHumanReviewResumeError(
                "Authenticated user is required to reprocess supplementary documents."
            )
        if not getattr(actor_user, "is_active", True) or getattr(
            actor_user, "is_locked", False
        ):
            raise InvalidHumanReviewResumeError(
                "Inactive or locked user cannot trigger workflow reprocessing."
            )
        uid = str(actor_user.user_id)
        uname = str(actor_user.username)
        role_enum = actor_user.role
        has_review_perm = check_permission(role_enum, Permission.REVIEW_SUBMIT_DECISION)
        has_init_perm = check_permission(role_enum, Permission.UNDERWRITING_INITIATE)
        if not (has_review_perm or has_init_perm):
            raise InvalidHumanReviewResumeError(
                f"Role '{role_enum.value}' is not authorized to trigger supplementary document reprocessing."
            )

        cfg = {"configurable": {"thread_id": thread_id}}
        with self._advancing_checkpoint(thread_id) as cp:
            app = self._graph_builder.compile(checkpointer=cp)
            snap = app.get_state(cfg)
            if snap is None or not snap.values:
                raise WorkflowResumptionError(
                    f"No persisted checkpoint found for thread '{thread_id}'."
                )
            if self._pending_review_resume(cp, snap) is not None:
                raise WorkflowConflictError(
                    "An authorized review is already pending. Use workflow recovery."
                )

            current_state = graph_state_to_loan_case_state(snap.values)
            cur_wf = current_state.workflow.workflow_status
            cur_rev = current_state.workflow.human_review_status
            if (
                cur_wf
                in (
                    CaseWorkflowStatus.HUMAN_REVIEWED,
                    CaseWorkflowStatus.APPROVED,
                    CaseWorkflowStatus.REJECTED,
                    CaseWorkflowStatus.CORRECTED,
                )
                or cur_rev in (ReviewStatus.APPROVED, ReviewStatus.REJECTED)
                or not snap.interrupts
            ):
                raise WorkflowConflictError(
                    f"Workflow thread '{thread_id}' is finalized or not paused for supplementary reprocessing "
                    f"(workflow_status={cur_wf.value}, human_review_status={cur_rev.value})."
                )

            if role_enum == Role.LOAN_OFFICER:
                owner_id = snap.values.get("initiated_by_user_id")
                if owner_id and owner_id != uid:
                    raise InvalidHumanReviewResumeError(
                        "Access denied: loan officers can only reprocess supplementary documents for their own cases."
                    )
            self._verify_persisted_dossier(current_state, snap.values)

            try:
                claimed_row = claim_workflow_thread_for_resume(
                    thread_id=thread_id,
                    expected_human_review_status=cur_rev.value,
                    db_path=self.state_db_path,
                )
            except WorkflowThreadConflictError as exc:
                raise WorkflowConflictError(str(exc)) from exc

            prior_wf_status = (
                str(claimed_row.get("workflow_status")) if claimed_row else cur_wf.value
            )
            prior_rev_status = (
                str(claimed_row.get("human_review_status"))
                if claimed_row
                else cur_rev.value
            )
            reprocess_run_id = (
                f"RUN-{current_state.identity.application_id}-{uuid.uuid4().hex[:8]}"
            )
            try:
                fresh_snap = app.get_state(cfg)
                if (
                    fresh_snap is None
                    or not fresh_snap.values
                    or not fresh_snap.interrupts
                ):
                    raise WorkflowConflictError(
                        f"Workflow thread '{thread_id}' is no longer paused at a review interrupt."
                    )
                reason_clean = sanitize_untrusted_text(
                    reason or "Supplementary document evidence reprocessed", 240
                )
                reprocess_payload = {
                    "_trusted_reprocess_trigger": True,
                    "action": "SUPPLEMENTARY_REPROCESS",
                    "return_to_pending": bool(return_to_pending),
                    "reason": reason_clean,
                    "triggered_by_user_id": uid,
                    "triggered_by_username": uname,
                    "triggered_by_role": role_enum.value,
                    "reprocess_run_id": reprocess_run_id,
                }
                raw_out = app.invoke(
                    Command(resume=reprocess_payload), cfg, durability="sync"
                )
            except Exception:
                if claimed_row is not None:
                    release_workflow_thread_resume_claim(
                        thread_id=thread_id,
                        workflow_status=prior_wf_status,
                        human_review_status=prior_rev_status,
                        db_path=self.state_db_path,
                    )
                raise

        run_id = str(raw_out.get("run_id") or reprocess_run_id)
        formatted = self._format_execution_result(
            raw_out=raw_out,
            thread_id=thread_id,
            run_id=run_id,
        )
        # Ensure thread metadata never stays stuck in transient "resuming" state
        res_state: LoanCaseState = formatted["case_state"]
        self._persist_snapshot_safe(
            res_state,
            run_id=run_id,
            thread_id=thread_id,
            current_node=(
                "human_review_interrupt"
                if formatted["interrupted"]
                else "finalize_workflow"
            ),
            interrupt_reason=(
                (formatted.get("interrupt_payload") or {}).get(
                    "additional_info_request"
                )
                or (formatted.get("interrupt_payload") or {}).get(
                    "investigation_instructions"
                )
                or "Paused awaiting human review after supplementary reprocessing"
                if formatted["interrupted"]
                else None
            ),
            initiated_by_user_id=raw_out.get("initiated_by_user_id"),
            initiated_by_username=raw_out.get("initiated_by_username"),
            initiated_by_role=raw_out.get("initiated_by_role"),
        )
        return formatted

    def reconcile_document_conflict(
        self,
        *,
        thread_id: str,
        superseded_filename: str,
        corrective_filename: str,
        field_ids: Sequence[str],
        reason: str,
        actor_user: Optional[User] = None,
        return_to_pending: bool = False,
    ) -> Dict[str, Any]:
        """Explicitly reconcile a historical document conflict without deleting original evidence."""
        uid, uname, role_enum = self._resolve_authenticated_reviewer(actor_user)
        if not check_permission(role_enum, Permission.REVIEW_SUBMIT_DECISION):
            raise InvalidHumanReviewResumeError(
                f"Role '{role_enum.value}' lacks '{Permission.REVIEW_SUBMIT_DECISION.value}' to reconcile document conflicts."
            )
        reason_clean = scrub_and_mask_sensitive_text(str(reason or "").strip())
        if len(reason_clean) < 5:
            raise InvalidHumanReviewResumeError(
                "A clear reconciliation reason (at least 5 characters) is required."
            )
        sup_name = os.path.basename(str(superseded_filename or "").strip())
        corr_name = os.path.basename(str(corrective_filename or "").strip())
        clean_fields = [str(f).strip() for f in (field_ids or []) if str(f).strip()]
        if not clean_fields or not sup_name or not corr_name or sup_name == corr_name:
            raise InvalidHumanReviewResumeError(
                "Distinct superseded/corrective filenames and at least one conflicting field_id are required."
            )

        thread = get_workflow_thread(thread_id, db_path=self.state_db_path)
        if thread is None:
            raise WorkflowResumptionError(
                "Reconciliation requires a persisted workflow thread."
            )
        app_id = thread["application_id"]
        cfg = {"configurable": {"thread_id": thread_id}}
        try:
            with (
                lock_reconciliation(self.state_db_path, app_id),
                self._checkpointer_scope() as cp,
            ):
                app = self._graph_builder.compile(checkpointer=cp)
                snap = app.get_state(cfg)
                if not snap.values:
                    raise WorkflowResumptionError(
                        "Reconciliation checkpoint is unavailable."
                    )
                current_state = graph_state_to_loan_case_state(snap.values)
                if current_state.identity.application_id != app_id:
                    raise WorkflowConflictError(
                        "Reconciliation thread ownership changed."
                    )

                request_key = hashlib.sha256(
                    json.dumps(
                        [
                            thread_id,
                            uid,
                            sup_name,
                            corr_name,
                            sorted(set(clean_fields)),
                            reason_clean,
                            bool(return_to_pending),
                        ]
                    ).encode()
                ).hexdigest()
                matching = get_matching_reconciliation(self.state_db_path, request_key)
                if matching and matching["stage"] == "COMPLETE":
                    raise WorkflowConflictError(
                        f"Document reconciliation {matching['operation_id']} is already complete."
                    )
                if pending_document_reconciliation(
                    application_id=app_id, db_path=self.state_db_path
                ):
                    raise WorkflowConflictError(
                        "Document reconciliation is pending. Use workflow recovery."
                    )
                operation = self._prepare_conflict_reconciliation(
                    snap=snap,
                    app_id=app_id,
                    thread_id=thread_id,
                    uid=uid,
                    uname=uname,
                    role_enum=role_enum,
                    sup_name=sup_name,
                    corr_name=corr_name,
                    clean_fields=clean_fields,
                    reason_clean=reason_clean,
                    return_to_pending=return_to_pending,
                    request_key=request_key,
                )
                return self._advance_conflict_reconciliation(
                    app, cfg, operation, uid, recovering=False
                )
        except WorkflowThreadConflictError as exc:
            raise WorkflowConflictError(str(exc)) from exc
        except ReconciliationAuthorityError as exc:
            raise InvalidHumanReviewResumeError(str(exc)) from exc

    def _prepare_conflict_reconciliation(
        self,
        *,
        snap,
        app_id,
        thread_id,
        uid,
        uname,
        role_enum,
        sup_name,
        corr_name,
        clean_fields,
        reason_clean,
        return_to_pending,
        request_key,
    ):
        current_state = graph_state_to_loan_case_state(snap.values)
        cur_wf = current_state.workflow.workflow_status
        cur_rev = current_state.workflow.human_review_status
        if (
            cur_wf
            in (
                CaseWorkflowStatus.HUMAN_REVIEWED,
                CaseWorkflowStatus.APPROVED,
                CaseWorkflowStatus.REJECTED,
                CaseWorkflowStatus.CORRECTED,
            )
            or cur_rev in (ReviewStatus.APPROVED, ReviewStatus.REJECTED)
            or not snap.interrupts
        ):
            raise WorkflowConflictError(
                f"Workflow thread '{thread_id}' is finalized or not paused for conflict reconciliation."
            )

        # Maker-Checker: workflow/application initiator cannot resolve conflicts on own case
        submitted = get_submitted_application(app_id, db_path=self.state_db_path)
        for owner_id, op_desc in (
            (
                snap.values.get("initiated_by_user_id"),
                "reconcile conflicts on their own workflow initiation",
            ),
            (
                submitted.get("submitted_by_user_id") if submitted else None,
                "reconcile conflicts on their own submitted application",
            ),
        ):
            try:
                enforce_not_self_review(uid, owner_id, operation=op_desc)
            except MakerCheckerError as exc:
                raise InvalidHumanReviewResumeError(str(exc)) from exc

        manifest_rows = list_application_documents(app_id, db_path=self.state_db_path)
        by_name = {
            str(r.get("filename")): r for r in manifest_rows if r.get("filename")
        }
        sup_row = by_name.get(sup_name)
        corr_row = by_name.get(corr_name)
        if sup_row is None or corr_row is None:
            raise InvalidHumanReviewResumeError(
                f"Both '{sup_name}' and '{corr_name}' must exist in the persisted document manifest."
            )
        if str(corr_row.get("processing_status") or "").upper() != "PROCESSED":
            raise InvalidHumanReviewResumeError(
                f"Corrective document '{corr_name}' must be PROCESSED before resolving conflicts."
            )

        self._verify_persisted_dossier(current_state, snap.values)
        orig_sha = str(sup_row["sha256"])

        selected_hashes = {sup_name: orig_sha, corr_name: str(corr_row["sha256"])}
        fields_by_source = {}
        for reference in current_state.documents.document_references:
            if (
                reference.filename not in selected_hashes
                or reference.content_sha256 != selected_hashes[reference.filename]
            ):
                continue
            fields_by_source[reference.filename] = {
                name
                for key, extracted in reference.extracted_fields.items()
                if extracted.value is not None
                for name in (key, extracted.field_name)
            }
        for field_id in clean_fields:
            linked_fields = expand_reconciled_fields([field_id])
            if any(
                not linked_fields.intersection(fields_by_source.get(source, set()))
                for source in selected_hashes
            ):
                raise InvalidHumanReviewResumeError(
                    "Each reconciliation field must be supported by both selected documents."
                )

        for previous in current_state.verification.resolved_conflicts:
            if (
                previous.get("superseded_sha256") == orig_sha
                and previous.get("corrective_sha256") == corr_row["sha256"]
                and set(previous.get("reconciled_fields", ())) & set(clean_fields)
            ):
                raise WorkflowConflictError(
                    "These fields already have a recorded reconciliation for this evidence."
                )
        requested_fields = expand_reconciled_fields(clean_fields)
        if requested_fields.intersection(
            expand_reconciled_fields(corr_row.get("superseded_fields") or [])
        ):
            raise WorkflowConflictError(
                "Corrective evidence is already superseded for a requested field."
            )
        if requested_fields.intersection(
            expand_reconciled_fields(sup_row.get("superseded_fields") or [])
        ):
            raise WorkflowConflictError(
                "These fields already have a recorded reconciliation for this evidence."
            )
        if sup_row.get("superseded_by_filename") not in (None, "", corr_name):
            raise WorkflowConflictError(
                "This document already points to different corrective evidence."
            )
        checkpoint_id = snap.config["configurable"].get("checkpoint_id")
        if not checkpoint_id or len(snap.interrupts) != 1:
            raise WorkflowConflictError(
                "Reconciliation requires exactly one persisted review interrupt."
            )
        recon_run_id = f"RUN-{app_id}-{uuid.uuid4().hex[:8]}"
        operation_id = f"RECON-{uuid.uuid4().hex}"
        res_entry = {
            "resolution_id": operation_id,
            "case_id": current_state.identity.case_id,
            "application_id": app_id,
            "thread_id": thread_id,
            "run_id": recon_run_id,
            "field_id": clean_fields[0],
            "reconciled_fields": clean_fields,
            "superseded_filename": sup_name,
            "superseded_document_record_id": sup_row["document_record_id"],
            "superseded_sha256": orig_sha,
            "corrective_filename": corr_name,
            "corrective_document_record_id": corr_row["document_record_id"],
            "corrective_sha256": str(corr_row["sha256"]),
            "reviewer_user_id": uid,
            "reviewer_username": uname,
            "reviewer_role": role_enum.value,
            "action": "RESOLVE_DOCUMENT_CONFLICT",
            "reason": reason_clean,
            "timestamp": datetime.now(timezone.utc).isoformat(),
        }
        operation = {
            "operation_id": operation_id,
            "request_key": request_key,
            "anchor_checkpoint_id": checkpoint_id,
            "anchor_interrupt_id": snap.interrupts[0].id,
            "payload": {
                "_trusted_conflict_resolution_trigger": True,
                "action": "CONFLICT_RESOLUTION",
                "return_to_pending": bool(return_to_pending),
                "expected_review_status": (
                    ReviewStatus.PENDING.value
                    if return_to_pending
                    and cur_rev
                    in (
                        ReviewStatus.ADDITIONAL_INFO_REQUESTED,
                        ReviewStatus.INVESTIGATION_REQUIRED,
                    )
                    else cur_rev.value
                ),
                "superseded_filename": sup_name,
                "superseded_sha256": orig_sha,
                "corrective_filename": corr_name,
                "reconciled_fields": clean_fields,
                "resolution_entry": res_entry,
                "recon_run_id": recon_run_id,
            },
        }
        prepare_reconciliation(
            self.state_db_path, operation, snap.values["run_id"], cur_rev.value
        )
        return operation

    def _advance_conflict_reconciliation(
        self, app, cfg, operation: dict, actor_id: str, *, recovering: bool
    ) -> Dict[str, Any]:
        payload = operation["payload"]
        entry = payload["resolution_entry"]
        run_id = entry["run_id"]
        thread_id = entry["thread_id"]
        begin_reconciliation_dispatch(
            self.state_db_path, operation, actor_id, recovering=recovering
        )

        def inspect_checkpoint():
            snap = app.get_state(cfg)
            if not snap.values:
                raise WorkflowConflictError("Reconciliation checkpoint is unavailable.")
            checkpoint_id = snap.config["configurable"].get("checkpoint_id")
            state = graph_state_to_loan_case_state(snap.values)
            if state.identity.application_id != entry["application_id"]:
                raise WorkflowConflictError(
                    "Reconciliation checkpoint belongs to another case."
                )
            self._verify_persisted_dossier(
                state, snap.values, reconciliation_id=operation["operation_id"]
            )
            matches = [
                resolution
                for resolution in state.verification.resolved_conflicts
                if resolution.get("resolution_id") == operation["operation_id"]
            ]
            if matches and (matches != [entry] or snap.values.get("run_id") != run_id):
                raise WorkflowConflictError(
                    "Persisted reconciliation does not match its authorization."
                )
            return snap, checkpoint_id, bool(matches)

        snap, checkpoint_id, applied = inspect_checkpoint()
        if not applied:
            interrupt_id = operation["anchor_interrupt_id"]
            anchor = app.get_state(snap.config)
            if checkpoint_id != operation["anchor_checkpoint_id"] or [
                item.id for item in anchor.interrupts
            ] != [interrupt_id]:
                raise WorkflowConflictError(
                    "Reconciliation cannot establish the original review checkpoint."
                )
            command = (
                Command(resume={interrupt_id: payload}) if snap.interrupts else None
            )
            app.invoke(command, cfg, durability="sync")
        elif not snap.interrupts:
            # The live view may have consumed every task's pending writes without
            # a committed superstep. A normal continuation seals those writes.
            app.invoke(None, cfg, durability="sync")
        snap, checkpoint_id, applied = inspect_checkpoint()
        committed = app.get_state(snap.config)
        committed_state = graph_state_to_loan_case_state(committed.values)
        if (
            not applied
            or not checkpoint_id
            or len(snap.interrupts) != 1
            or snap.interrupts[0].id == operation["anchor_interrupt_id"]
            or entry not in committed_state.verification.resolved_conflicts
            or committed.values.get("run_id") != run_id
            or committed_state.workflow.human_review_status.value
            != payload["expected_review_status"]
            or committed_state.fraud_investigation.proof_of_fraud_claimed
            or committed_state.decision_reasoning.final_loan_execution_authorized
        ):
            raise WorkflowConflictError(
                "Reconciliation has not reached a durable human review checkpoint."
            )

        formatted = self._format_execution_result(
            raw_out={**snap.values, "__interrupt__": list(snap.interrupts)},
            thread_id=thread_id,
            run_id=run_id,
        )

        def persist_state(connection):
            self._persist_snapshot_safe(
                formatted["case_state"],
                run_id=run_id,
                thread_id=thread_id,
                current_node="human_review_interrupt",
                interrupt_reason="Paused awaiting human review after conflict reconciliation",
                initiated_by_user_id=snap.values.get("initiated_by_user_id"),
                initiated_by_username=snap.values.get("initiated_by_username"),
                initiated_by_role=snap.values.get("initiated_by_role"),
                connection=connection,
            )

        complete_reconciliation(
            self.state_db_path, operation, actor_id, checkpoint_id, persist_state
        )
        return formatted

    def recover_document_reconciliation(
        self, *, thread_id: str, actor_user: User
    ) -> Dict[str, Any]:
        actor_id, _, role = self._resolve_authenticated_reviewer(actor_user)
        if not check_permission(role, Permission.REVIEW_SUBMIT_DECISION):
            raise InvalidHumanReviewResumeError(
                "Reconciliation recovery requires Checker permission."
            )
        thread = get_workflow_thread(thread_id, db_path=self.state_db_path)
        if not thread:
            raise WorkflowResumptionError("Reconciliation thread is unavailable.")
        application_id = thread["application_id"]
        try:
            with (
                lock_reconciliation(self.state_db_path, application_id),
                self._checkpointer_scope() as cp,
            ):
                operation = pending_document_reconciliation(
                    application_id=application_id, db_path=self.state_db_path
                )
                if not operation or operation["thread_id"] != thread_id:
                    raise WorkflowConflictError(
                        "There is no pending reconciliation on this thread."
                    )
                operation["payload"] = json.loads(operation["payload_json"])
                app = self._graph_builder.compile(checkpointer=cp)
                cfg = {"configurable": {"thread_id": thread_id}}
                return self._advance_conflict_reconciliation(
                    app, cfg, operation, actor_id, recovering=True
                )
        except WorkflowThreadConflictError as exc:
            raise WorkflowConflictError(str(exc)) from exc
        except ReconciliationAuthorityError as exc:
            raise InvalidHumanReviewResumeError(str(exc)) from exc

    def execute_linked_correction(
        self,
        *,
        parent_thread_id: str,
        correction_submission: HumanReviewSubmission | Dict[str, Any],
        reviewer_user: Optional[User] = None,
        correction_thread_id: Optional[str] = None,
        correction_run_id: Optional[str] = None,
    ) -> Dict[str, Any]:
        """Create an immutable, auditable linked correction workflow for a finalized decision.

        Original finalized checkpoints, workflow_threads, underwriting_runs, and
        human_review_events on `parent_thread_id` are never reopened or mutated.
        """
        uid, uname, role_enum = self._resolve_authenticated_reviewer(reviewer_user)
        try:
            enforce_correction_requires_supervisor(role_enum)
        except MakerCheckerError as exc:
            raise InvalidHumanReviewResumeError(str(exc)) from exc

        raw_sub: Dict[str, Any] = (
            correction_submission.model_dump()
            if isinstance(correction_submission, HumanReviewSubmission)
            else (
                dict(correction_submission)
                if isinstance(correction_submission, dict)
                else {}
            )
        )
        raw_sub["is_correction"] = True
        raw_sub["_trusted_server_auth"] = True
        raw_sub["reviewer_id"] = f"{uname} ({uid})"
        raw_sub["reviewer_user_id"] = uid
        raw_sub["reviewer_username"] = uname
        raw_sub["reviewer_role"] = role_enum.value

        if not bool(raw_sub.get("confirmed")):
            raise InvalidHumanReviewResumeError(
                "Explicit confirmation is required before recording a linked decision correction."
            )

        orig_cfg = {"configurable": {"thread_id": parent_thread_id}}
        with self._checkpointer_scope() as cp:
            app = self._graph_builder.compile(checkpointer=cp)
            orig_snap = app.get_state(orig_cfg)
            if orig_snap is None or not orig_snap.values:
                raise WorkflowResumptionError(
                    f"No persisted checkpoint found for thread '{parent_thread_id}'."
                )
            orig_thread = get_workflow_thread(
                parent_thread_id, db_path=self.state_db_path
            )
            orig_state = graph_state_to_loan_case_state(orig_snap.values)
            orig_run_id = str(orig_snap.values.get("run_id") or "")
            finalized_wf = (
                CaseWorkflowStatus.HUMAN_REVIEWED,
                CaseWorkflowStatus.APPROVED,
                CaseWorkflowStatus.REJECTED,
                CaseWorkflowStatus.CORRECTED,
            )
            if (
                orig_snap.interrupts
                or orig_state.workflow.workflow_status not in finalized_wf
                or orig_state.workflow.human_review_status
                not in (ReviewStatus.APPROVED, ReviewStatus.REJECTED)
            ):
                raise WorkflowConflictError(
                    f"Workflow thread '{parent_thread_id}' is not finalized in APPROVED/REJECTED state; "
                    "submit review updates via /resume instead."
                )

            parent_review_id = str(raw_sub.get("parent_review_id") or "").strip()
            if not parent_review_id:
                raise InvalidHumanReviewResumeError(
                    "Linked decision correction requires parent_review_id referencing the prior review."
                )

            corr_tid = (
                correction_thread_id
                or f"{parent_thread_id}::corr-{uuid.uuid4().hex[:8]}"
            )
            corr_cfg = {"configurable": {"thread_id": corr_tid}}
            if cp.get_tuple(corr_cfg) is not None:
                raise WorkflowConflictError(
                    f"Linked correction checkpoint '{corr_tid}' already exists."
                )
            corr_rid = correction_run_id or f"RUN-CORR-{uuid.uuid4().hex[:10]}"

            corr_event, _ = self._validate_and_build_human_review_event(
                case_state=orig_state,
                resume_data=raw_sub,
                run_id=orig_run_id,
                thread_id=parent_thread_id,
                reviewer_user=reviewer_user,
                state_initiated_by_user_id=orig_snap.values.get("initiated_by_user_id"),
            )
            corr_event = corr_event.model_copy(
                update={
                    "source_run_id": corr_rid,
                    "original_pipeline_status": orig_state.workflow.workflow_status.value,
                }
            )

            self._verify_persisted_dossier(orig_state, orig_snap.values)

            # Atomically reserve linked-correction slot under BEGIN IMMEDIATE before checkpoint writes
            app_id = orig_state.identity.application_id
            orig_init_uid = orig_snap.values.get("initiated_by_user_id") or (
                orig_thread.get("initiated_by_user_id") if orig_thread else None
            )
            orig_init_uname = orig_snap.values.get("initiated_by_username") or (
                orig_thread.get("initiated_by_username") if orig_thread else None
            )
            orig_init_urole = orig_snap.values.get("initiated_by_role") or (
                orig_thread.get("initiated_by_role") if orig_thread else None
            )
            corr_reason_marker = f"Linked correction for thread={parent_thread_id} run={orig_run_id} review={parent_review_id}"
            try:
                claim_linked_correction_slot(
                    correction_thread_id=corr_tid,
                    case_id=orig_state.identity.case_id,
                    application_id=app_id,
                    correction_run_id=corr_rid,
                    parent_thread_id=parent_thread_id,
                    parent_review_id=parent_review_id,
                    human_review_status=corr_event.new_review_status.value,
                    interrupt_reason=corr_reason_marker,
                    checkpoint_db_path=self.checkpoint_db_path,
                    initiated_by_user_id=orig_init_uid,
                    initiated_by_username=orig_init_uname,
                    initiated_by_role=orig_init_urole,
                    db_path=self.state_db_path,
                )
            except WorkflowThreadConflictError as exc:
                raise WorkflowConflictError(str(exc)) from exc

            slot_persisted = False
            child_checkpoint_started = False
            try:
                # Check existing snapshots for duplicate parent_review_id as extra safeguard
                for existing_t in list_workflow_threads(
                    application_id=app_id, db_path=self.state_db_path
                ):
                    if str(existing_t.get("thread_id") or "") == corr_tid:
                        continue
                    t_snap = get_latest_case_state_snapshot(
                        thread_id=str(existing_t["thread_id"]),
                        db_path=self.state_db_path,
                    )
                    if t_snap is not None:
                        snap_state = LoanCaseState.from_json_str(t_snap.state_json)
                        if snap_state.workflow.parent_review_id == parent_review_id:
                            raise WorkflowConflictError(
                                f"Duplicate correction blocked: review '{parent_review_id}' already corrected by thread '{existing_t['thread_id']}'."
                            )

                now_utc = datetime.now(timezone.utc)
                is_terminal = corr_event.action in (
                    HumanReviewAction.APPROVE,
                    HumanReviewAction.REJECT,
                )
                corr_wf_status = (
                    CaseWorkflowStatus.CORRECTED
                    if is_terminal
                    else (
                        CaseWorkflowStatus.ESCALATED
                        if corr_event.action
                        in (
                            HumanReviewAction.REQUEST_ADDITIONAL_INFO,
                            HumanReviewAction.RETURN_FOR_INVESTIGATION,
                        )
                        else CaseWorkflowStatus.AWAITING_HUMAN_REVIEW
                    )
                )
                corr_events = [*orig_state.workflow.human_review_events, corr_event]
                corr_add_info_ev = list(orig_state.workflow.additional_info_evidence)
                corr_verification = self._apply_explicit_verified_fields(
                    case_state=orig_state,
                    review_event=corr_event,
                    verification=orig_state.verification.model_copy(deep=True),
                )
                if corr_event.additional_info_response:
                    corr_add_info_ev.append(
                        {
                            "application_id": app_id,
                            "thread_id": corr_tid,
                            "review_id": corr_event.review_id,
                            "recorded_by": corr_event.reviewer_username
                            or corr_event.reviewer_id,
                            "response_summary": corr_event.additional_info_response,
                            "recorded_at": corr_event.review_timestamp.isoformat(),
                            "verified": False,
                        }
                    )
                corr_dec = orig_state.decision_reasoning.model_copy(
                    update={
                        "human_review_required": True,
                        "final_loan_execution_authorized": False,
                    }
                )
                corr_fraud = orig_state.fraud_investigation.model_copy(
                    update={"proof_of_fraud_claimed": False}
                )
                corr_wf = orig_state.workflow.model_copy(
                    update={
                        "workflow_status": corr_wf_status,
                        "state_version": orig_state.workflow.state_version + 1,
                        "human_review_required": True,
                        "human_review_status": corr_event.new_review_status,
                        "human_review_events": corr_events,
                        "parent_thread_id": parent_thread_id,
                        "parent_run_id": orig_run_id,
                        "parent_review_id": parent_review_id,
                        "additional_info_evidence": corr_add_info_ev,
                        "last_transition_reason": f"linked_correction:{corr_event.action.value}",
                        "updated_at": now_utc,
                        "completed_at": now_utc if is_terminal else None,
                    }
                )
                corr_state = orig_state.model_copy(
                    update={
                        "workflow": corr_wf,
                        "decision_reasoning": corr_dec,
                        "verification": corr_verification,
                        "fraud_investigation": corr_fraud,
                    }
                )
                corr_graph_in = loan_case_state_to_graph_state(
                    corr_state,
                    run_id=corr_rid,
                    thread_id=corr_tid,
                    package_dir=orig_snap.values.get("package_dir"),
                    use_existing_documents=bool(
                        orig_snap.values.get("use_existing_documents")
                    ),
                    interrupt_on_review=True,
                    initiated_by_user_id=orig_init_uid,
                    initiated_by_username=orig_init_uname,
                    initiated_by_role=orig_init_urole,
                )
                corr_graph_in["last_review_action"] = corr_event.action.value
                corr_graph_in["routing_decisions"] = [
                    f"linked_correction:{parent_thread_id}->{corr_tid}"
                ]

                child_checkpoint_started = True
                if is_terminal:
                    app.update_state(
                        corr_cfg, corr_graph_in, as_node="finalize_workflow"
                    )
                    corr_snap = app.get_state(corr_cfg)
                    raw_out = dict(corr_snap.values)
                    node_label = "linked_correction"
                else:
                    app.update_state(
                        corr_cfg, corr_graph_in, as_node="underwriting_decision"
                    )
                    raw_out = app.invoke(None, corr_cfg)
                    node_label = "human_review_interrupt"

                run_begin_immediate(
                    self.state_db_path,
                    lambda connection: self._persist_snapshot_safe(
                        corr_state,
                        run_id=corr_rid,
                        thread_id=corr_tid,
                        current_node=node_label,
                        interrupt_reason=corr_reason_marker,
                        initiated_by_user_id=orig_init_uid,
                        initiated_by_username=orig_init_uname,
                        initiated_by_role=orig_init_urole,
                        connection=connection,
                    ),
                )
                slot_persisted = True
                self._audit_node_execution(
                    case_state=corr_state,
                    run_id=corr_rid,
                    thread_id=corr_tid,
                    node_name="linked_correction",
                    agent_id=AgentIdentifier.ORCHESTRATOR.value,
                    attempt_number=1,
                    meta=None,
                    status=AgentLifecycleStatus.COMPLETED,
                    routing_decision=f"linked_correction:{parent_thread_id}:{parent_review_id}->{corr_event.new_review_status.value}",
                )
            finally:
                if not slot_persisted:
                    uncommitted = get_workflow_thread(
                        corr_tid, db_path=self.state_db_path
                    )
                    if (
                        uncommitted is not None
                        and uncommitted["workflow_status"] == "correcting"
                    ):
                        if child_checkpoint_started:
                            cp.delete_thread(corr_tid)
                        release_linked_correction_slot(
                            correction_thread_id=corr_tid,
                            db_path=self.state_db_path,
                        )

        return self._format_execution_result(
            raw_out=raw_out,
            thread_id=corr_tid,
            run_id=corr_rid,
        )
