"""Document intake and dossier handling for the LangGraph orchestrator."""

from __future__ import annotations

import json
import os
import time
import uuid
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Dict, List, Optional, Sequence

from app.database.workflow_store import (
    get_unincorporated_application_documents,
    get_workflow_thread,
    list_application_documents,
    mark_application_documents_processed,
    upsert_workflow_thread,
)
from app.document_processing.applicant_reference import has_legacy_reference_diagnostics
from app.document_processing.dossier import (
    DossierIntegrityError,
    bind_snapshot_provenance,
    dossier_directory,
    verified_dossier,
)
from app.document_processing.security import (
    sanitize_processing_error,
)
from app.llm.exceptions import (
    scrub_sensitive_text,
)
from app.orchestration.consistency import validate_document_output
from app.orchestration.langgraph_common import (
    WorkflowConflictError,
)
from app.orchestration.langgraph_state import (
    UnderwritingGraphState,
    graph_state_to_loan_case_state,
)
from app.schemas import (
    AgentExecutionMetadata,
    AgentIdentifier,
    AgentLifecycleStatus,
    CaseWorkflowStatus,
    DocumentPackageResult,
    DocumentProcessingState,
    LoanCaseState,
    WorkflowMetadataState,
)
from app.utils.helpers import get_logger

logger = get_logger("app.orchestration.langgraph_workflow")


class DocumentIntakeMixin:
    """Methods of LangGraphUnderwritingOrchestrator split out by responsibility (audit F-22)."""

    def _node_document_intake(self, state: UnderwritingGraphState) -> Dict[str, Any]:
        case_state = graph_state_to_loan_case_state(state)
        app_id = case_state.identity.application_id
        run_id = state["run_id"]
        thread_id = state["thread_id"]
        started_at = datetime.now(timezone.utc)
        start_perf = time.perf_counter()

        # Respect pre-populated document state when caller explicitly provided it
        if (
            state.get("use_existing_documents")
            and (
                case_state.documents.document_references
                or case_state.documents.documents_missing
            )
            and not state.get("package_dir")
        ):
            duration_ms = round((time.perf_counter() - start_perf) * 1000.0, 2)
            meta = AgentExecutionMetadata(
                agent_id=AgentIdentifier.EXTRACTION_EVALUATION,
                status=case_state.documents.status,
                attempt_number=1,
                started_at=started_at,
                completed_at=datetime.now(timezone.utc),
                duration_ms=duration_ms,
            )
            self._audit_node_execution(
                case_state=case_state,
                run_id=run_id,
                thread_id=thread_id,
                node_name="document_intake",
                agent_id="document_intake",
                attempt_number=1,
                meta=meta,
                status=AgentLifecycleStatus.COMPLETED,
                routing_decision="prehydrated_documents_preserved",
            )
            return {
                "documents": case_state.documents,
                "routing_decisions": [
                    "document_intake:prehydrated->extraction_evaluation"
                ],
            }

        doc_dir = str(self._dossier_path(app_id, state.get("package_dir")))
        try:
            with verified_dossier(Path(doc_dir), app_id, self.state_db_path) as (
                snapshot,
                existing_manifest,
            ):
                raw_pkg = bind_snapshot_provenance(
                    self.document_agent.process_package(
                        applicant_id=app_id, package_dir=snapshot
                    ),
                    snapshot,
                    doc_dir,
                )
            origin_by_filename = {
                str(r.get("filename")): str(r.get("origin_type") or "ORIGINAL")
                for r in existing_manifest
                if r.get("filename")
            }
            pkg = validate_document_output(raw_pkg, app_id)
            doc_state = DocumentProcessingState.from_document_package_result(pkg)
            if origin_by_filename:
                updated_refs = [
                    r.model_copy(
                        update={
                            "origin_type": origin_by_filename.get(
                                str(r.filename or r.document_id),
                                r.origin_type or "ORIGINAL",
                            )
                        }
                    )
                    for r in doc_state.document_references
                ]
                doc_state = doc_state.model_copy(
                    update={"document_references": updated_refs}
                )
            intake_status = (
                AgentLifecycleStatus.FAILED
                if pkg.processing_status == "failed"
                else doc_state.status
            )
            err_msg = (
                "; ".join(
                    sanitize_processing_error(e, known_paths=[doc_dir])
                    for e in pkg.processing_errors
                )
                if pkg.processing_errors
                else None
            )
        except DossierIntegrityError:
            self._fail_document_start(thread_id, case_state)
            raise
        except Exception as exc:
            existing_manifest = []
            err_msg = scrub_sensitive_text(
                sanitize_processing_error(exc, known_paths=[doc_dir])
            )
            pkg = DocumentPackageResult(
                applicant_id=app_id,
                package_dir=doc_dir,
                documents_found=[],
                documents_missing=[],
                is_complete=False,
                processing_status="failed",
                processing_errors=[err_msg],
            )
            doc_state = DocumentProcessingState.from_document_package_result(pkg)
            intake_status = AgentLifecycleStatus.FAILED

        duration_ms = round((time.perf_counter() - start_perf) * 1000.0, 2)
        completed_at = datetime.now(timezone.utc)
        classified_names = {
            os.path.basename(str(cd.file_path or cd.document_id))
            for cd in pkg.documents_found
        }
        dup_docs_intake = [
            {
                "filename": str(d.get("duplicate_file") or ""),
                "duplicate_of": str(d.get("original_file") or "existing document"),
                "sha256": d.get("sha256"),
            }
            for d in (pkg.duplicate_documents or [])
            if isinstance(d, dict) and d.get("duplicate_file")
        ]
        dup_names = {d["filename"] for d in dup_docs_intake}
        failed_docs_intake: List[Dict[str, Any]] = []
        if os.path.isdir(doc_dir) and pkg.processing_errors:
            for fname in sorted(os.listdir(doc_dir)):
                if (
                    fname.lower().endswith(".pdf")
                    and fname not in classified_names
                    and fname not in dup_names
                ):
                    matched_err = next(
                        (e for e in pkg.processing_errors if fname in e),
                        None,
                    )
                    if matched_err:
                        failed_docs_intake.append(
                            {
                                "filename": fname,
                                "error": sanitize_processing_error(
                                    matched_err, filename=fname, known_paths=[doc_dir]
                                ),
                            }
                        )
        self._sync_manifest_for_package(
            application_id=app_id,
            package_dir=doc_dir,
            pkg=pkg,
            doc_state=doc_state,
            run_id=run_id,
            thread_id=thread_id,
            incorporated_at=completed_at.isoformat(),
            failed_documents=failed_docs_intake,
            duplicate_documents=dup_docs_intake,
        )
        wf_status = (
            CaseWorkflowStatus.PARTIAL_COMPLETE
            if doc_state.documents_missing
            or intake_status == AgentLifecycleStatus.FAILED
            else CaseWorkflowStatus.INTAKE_COMPLETE
        )
        intake_meta = AgentExecutionMetadata(
            agent_id=AgentIdentifier.ORCHESTRATOR,
            status=intake_status,
            attempt_number=1,
            started_at=started_at,
            completed_at=completed_at,
            duration_ms=duration_ms,
            error_code=(
                "INTAKE_FAILED"
                if intake_status == AgentLifecycleStatus.FAILED
                else None
            ),
            error_message=err_msg,
        )
        wf_delta = WorkflowMetadataState(
            workflow_status=wf_status,
            state_version=case_state.workflow.state_version + 1,
            errors=(
                [err_msg]
                if err_msg and intake_status == AgentLifecycleStatus.FAILED
                else []
            ),
            started_at=case_state.workflow.started_at,
            updated_at=completed_at,
        )
        self._audit_node_execution(
            case_state=case_state,
            run_id=run_id,
            thread_id=thread_id,
            node_name="document_intake",
            agent_id="document_intake",
            attempt_number=1,
            meta=intake_meta,
            status=intake_status,
            routing_decision=f"documents_missing={len(doc_state.documents_missing)}",
            error_code=intake_meta.error_code,
            error_message=err_msg,
        )
        return {
            "documents": doc_state,
            "workflow": wf_delta,
            "routing_decisions": [
                f"document_intake:{intake_status.value}->extraction_evaluation"
            ],
        }

    def _sync_manifest_for_package(
        self,
        *,
        application_id: str,
        package_dir: str,
        pkg: DocumentPackageResult,
        doc_state: DocumentProcessingState,
        run_id: str,
        thread_id: str,
        incorporated_at: str,
        failed_documents: Optional[Sequence[Dict[str, Any]]] = None,
        duplicate_documents: Optional[Sequence[Dict[str, Any]]] = None,
    ) -> None:
        """Keep application_documents manifest synchronized with processed/failed/duplicate files."""
        try:
            existing_rows = list_application_documents(
                application_id, db_path=self.state_db_path
            )
            by_name = {
                str(r.get("filename")): r for r in existing_rows if r.get("filename")
            }
            ref_by_name = {
                str(r.filename or r.document_id): r
                for r in doc_state.document_references
            }
            classified_by_name = {
                os.path.basename(str(cd.file_path or cd.document_id)): cd
                for cd in pkg.documents_found
            }
            failed_map = {
                str(item.get("filename")): sanitize_processing_error(
                    item.get("error") or "Extraction failed",
                    filename=str(item.get("filename")),
                    known_paths=[package_dir],
                )
                for item in (failed_documents or [])
                if item.get("filename")
            }
            dup_map = {
                str(item.get("filename")): item
                for item in (duplicate_documents or [])
                if item.get("filename")
            }

            candidate_names = (
                set(ref_by_name.keys())
                | set(classified_by_name.keys())
                | set(failed_map.keys())
                | set(dup_map.keys())
            )

            updates: List[Dict[str, Any]] = []
            for fname in sorted(candidate_names & by_name.keys()):
                ref = ref_by_name.get(fname)
                cd = classified_by_name.get(fname)

                if fname in dup_map:
                    dup_info = dup_map[fname]
                    orig_ref_name = str(
                        dup_info.get("duplicate_of") or "existing document"
                    )
                    updates.append(
                        {
                            "filename": fname,
                            "processing_status": "DUPLICATE_SKIPPED",
                            "processing_error": f"Duplicate binary content matching '{orig_ref_name}'.",
                            "document_type": (
                                str(cd.document_type) if cd is not None else "duplicate"
                            ),
                            "classification_status": (
                                cd.classification_status
                                if cd is not None
                                else "SKIPPED"
                            ),
                            "incorporated_at": incorporated_at,
                        }
                    )
                elif fname in failed_map:
                    updates.append(
                        {
                            "filename": fname,
                            "processing_status": "FAILED",
                            "processing_error": failed_map[fname],
                            "document_type": (
                                str(cd.document_type) if cd is not None else None
                            ),
                            "classification_status": (
                                cd.classification_status if cd is not None else "FAILED"
                            ),
                            "incorporated_at": incorporated_at,
                        }
                    )
                elif ref is not None or cd is not None:
                    updates.append(
                        {
                            "filename": fname,
                            "processing_status": "PROCESSED",
                            "processing_error": None,
                            "document_type": (
                                str(cd.document_type)
                                if cd is not None
                                else (str(ref.document_type) if ref else None)
                            ),
                            "classification_status": (
                                cd.classification_status
                                if cd is not None
                                else (
                                    ref.classification_status if ref else "CLASSIFIED"
                                )
                            ),
                            "classification_confidence": (
                                cd.classification_confidence
                                if cd is not None
                                else (ref.classification_confidence if ref else None)
                            ),
                            "incorporated_at": incorporated_at,
                        }
                    )

            if updates:
                mark_application_documents_processed(
                    application_id,
                    updates,
                    run_id=run_id,
                    thread_id=thread_id,
                    db_path=self.state_db_path,
                )
        except Exception as exc:
            logger.warning(
                "Manifest sync skipped/partial for '%s': %s", application_id, exc
            )

    def _detect_unincorporated_documents(
        self,
        *,
        case_state: LoanCaseState,
    ) -> Dict[str, Any]:
        """Use committed, unincorporated manifest records to schedule reprocessing."""
        app_id = case_state.identity.application_id
        rows = get_unincorporated_application_documents(
            app_id, db_path=self.state_db_path
        )
        return {"has_unincorporated": bool(rows)}

    def _dossier_path(self, application_id: str, package_dir: Optional[str]) -> Path:
        expected = dossier_directory(self.documents_dir, application_id)
        if package_dir is not None and Path(os.path.abspath(package_dir)) != expected:
            raise DossierIntegrityError(
                "The dossier location does not belong to this application."
            )
        return expected

    @staticmethod
    def _verify_checkpoint_references(
        case_state: LoanCaseState, manifest: list[dict]
    ) -> None:
        by_name = {row["filename"]: row["sha256"] for row in manifest}
        for reference in case_state.documents.document_references:
            if (
                not reference.filename
                or by_name.get(reference.filename) != reference.content_sha256
            ):
                raise DossierIntegrityError(
                    "A checkpoint references evidence that is not in the committed dossier. "
                    "Reconcile historical evidence before continuing."
                )

    def _verify_persisted_dossier(
        self,
        case_state: LoanCaseState,
        graph_state: dict,
        *,
        reconciliation_id: Optional[str] = None,
    ) -> None:
        app_id = case_state.identity.application_id
        directory = self._dossier_path(app_id, graph_state.get("package_dir"))
        with verified_dossier(
            directory, app_id, self.state_db_path, reconciliation_id=reconciliation_id
        ) as (_, manifest):
            if reconciliation_id is None:
                for row in manifest:
                    fields = set(row.get("superseded_fields") or ())
                    if not fields:
                        continue
                    recorded = {
                        field
                        for resolution in case_state.verification.resolved_conflicts
                        if resolution.get("superseded_sha256") == row["sha256"]
                        and resolution.get("superseded_filename") == row["filename"]
                        and resolution.get("corrective_filename")
                        == row["superseded_by_filename"]
                        and resolution.get("reviewer_user_id")
                        for field in resolution.get("reconciled_fields", ())
                    }
                    if not fields.issubset(recorded):
                        raise WorkflowConflictError(
                            "Document supersession does not match the checkpoint. Authorized inspection is required."
                        )
            # A trusted Python caller can supply typed prehydrated input without a persisted
            # PDF package. Public API requests do not accept typed initial state.
            if not graph_state.get("use_existing_documents") or graph_state.get(
                "package_dir"
            ):
                self._verify_checkpoint_references(case_state, manifest)

    def _fail_document_start(self, thread_id: str, case_state: LoanCaseState) -> None:
        """Expose a failed intake without leaving an active thread on a new start."""
        thread = get_workflow_thread(thread_id, db_path=self.state_db_path)
        if thread and str(thread["workflow_status"]).lower() == "evaluating":
            upsert_workflow_thread(
                thread_id=thread_id,
                case_id=case_state.identity.case_id,
                application_id=case_state.identity.application_id,
                latest_run_id=str(thread["latest_run_id"]),
                workflow_status="failed",
                human_review_status=str(thread["human_review_status"]),
                db_path=self.state_db_path,
            )

    def _node_supplementary_intake(
        self, state: UnderwritingGraphState
    ) -> Dict[str, Any]:
        """Incrementally ingest, OCR/extract, and register newly uploaded supplementary evidence."""
        case_state = graph_state_to_loan_case_state(state)
        app_id = case_state.identity.application_id
        run_id = state["run_id"]
        thread_id = state["thread_id"]
        started_at = datetime.now(timezone.utc)
        start_perf = time.perf_counter()

        doc_dir = str(self._dossier_path(app_id, state.get("package_dir")))
        with verified_dossier(Path(doc_dir), app_id, self.state_db_path) as (
            snapshot,
            manifest_rows,
        ):
            origin_by_filename = {
                row["filename"]: row["origin_type"] for row in manifest_rows
            }
            manifest_by_name = {row["filename"]: row for row in manifest_rows}
            superseded_rules = {
                row["filename"]: {
                    "sha256": row["sha256"],
                    "fields": row["superseded_fields"],
                    "superseded_by": row["superseded_by_filename"],
                }
                for row in manifest_rows
                if row.get("superseded_fields")
            }
            self._verify_checkpoint_references(case_state, manifest_rows)
            raw_pkg, telemetry = self.document_agent.process_supplementary_package(
                applicant_id=app_id,
                package_dir=snapshot,
                existing_doc_state=case_state.documents,
                origin_by_filename=origin_by_filename,
                superseded_rules=superseded_rules or None,
            )
            raw_pkg = bind_snapshot_provenance(raw_pkg, snapshot, doc_dir)
        pkg = validate_document_output(raw_pkg, app_id)
        new_doc_state = DocumentProcessingState.from_document_package_result(pkg)
        synced_refs = []
        for r in new_doc_state.document_references:
            r_name = str(r.filename or r.document_id)
            m_row = manifest_by_name.get(r_name) or {}
            s_fields = list(m_row.get("superseded_fields") or [])
            s_sha = str(m_row.get("sha256") or "")
            use_sup = bool(s_fields) and (
                not s_sha or not r.content_sha256 or s_sha == r.content_sha256
            )
            synced_refs.append(
                r.model_copy(
                    update={
                        "origin_type": origin_by_filename.get(
                            r_name,
                            r.origin_type or "ORIGINAL",
                        ),
                        "superseded_by_filename": (
                            m_row.get("superseded_by_filename") if use_sup else None
                        ),
                        "superseded_fields": s_fields if use_sup else [],
                        "superseded_at": (
                            m_row.get("superseded_at") if use_sup else None
                        ),
                    }
                )
            )
        hist_resolved = list(telemetry.get("historical_resolved_conflicts") or [])
        ext_val_updated = dict(new_doc_state.extraction_validation_results or {})
        if hist_resolved:
            ext_val_updated["historical_resolved_conflicts"] = hist_resolved
        new_doc_state = new_doc_state.model_copy(
            update={
                "document_references": synced_refs,
                "extraction_validation_results": ext_val_updated,
            }
        )

        reprocess_at = datetime.now(timezone.utc)
        reprocess_iso = reprocess_at.isoformat()
        duration_ms = round((time.perf_counter() - start_perf) * 1000.0, 2)

        newly_processed = list(telemetry.get("newly_processed_files") or [])
        manifest_updates = list(telemetry.get("manifest_updates") or [])
        failed_docs: List[Dict[str, Any]] = [
            {
                "filename": str(u.get("filename")),
                "error": sanitize_processing_error(
                    u.get("processing_error") or "Extraction failed",
                    filename=str(u.get("filename")),
                    known_paths=[doc_dir],
                ),
            }
            for u in manifest_updates
            if str(u.get("processing_status") or "").upper() == "FAILED"
            and u.get("filename")
        ]
        if not failed_docs and telemetry.get("failed_files"):
            err_summary = (
                "; ".join(
                    sanitize_processing_error(e, known_paths=[doc_dir])
                    for e in pkg.processing_errors
                )
                or "Extraction failed"
            )
            failed_docs = [
                {"filename": str(fn), "error": err_summary}
                for fn in telemetry.get("failed_files", [])
            ]

        dup_docs_raw = list(pkg.duplicate_documents or [])
        duplicate_docs: List[Dict[str, Any]] = []
        seen_dups: set[str] = set()
        for item in dup_docs_raw:
            if isinstance(item, dict):
                df = str(item.get("duplicate_file") or item.get("filename") or "")
                if df and df not in seen_dups:
                    seen_dups.add(df)
                    duplicate_docs.append(
                        {
                            "filename": df,
                            "duplicate_of": str(
                                item.get("original_file")
                                or item.get("duplicate_of")
                                or "existing document"
                            ),
                            "sha256": item.get("sha256"),
                        }
                    )
        for u in manifest_updates:
            if str(u.get("processing_status") or "").upper() == "DUPLICATE_SKIPPED":
                df = str(u.get("filename") or "")
                if df and df not in seen_dups:
                    seen_dups.add(df)
                    duplicate_docs.append(
                        {
                            "filename": df,
                            "duplicate_of": str(
                                u.get("processing_error") or "existing document"
                            ),
                            "sha256": u.get("sha256"),
                        }
                    )
        pkg_changed = (
            bool(telemetry.get("package_changed"))
            or bool(newly_processed)
            or bool(failed_docs)
        )

        self._sync_manifest_for_package(
            application_id=app_id,
            package_dir=doc_dir,
            pkg=pkg,
            doc_state=new_doc_state,
            run_id=run_id,
            thread_id=thread_id,
            incorporated_at=reprocess_iso,
            failed_documents=failed_docs,
            duplicate_documents=duplicate_docs,
        )

        # Re-evaluate saved cases that used the former PDF reference checks.
        reference_refresh = has_legacy_reference_diagnostics(
            case_state.documents.extraction_validation_results or {}
        ) or any(
            finding.get("field_id") == "applicant_id"
            for finding in case_state.verification.discrepancies
        )
        affected: List[str] = []
        if pkg_changed or reference_refresh:
            affected.extend(
                ["extraction_evaluation", "verification", "fraud_investigation"]
            )
            financial_doc_types = {
                "BANK_STATEMENT",
                "SALARY_SLIP",
                "PAYSLIP",
                "TAX_RETURN",
                "ITR",
                "EMPLOYMENT_LETTER",
                "APPLICATION_FORM",
            }
            financial_field_names = {
                "monthly_income",
                "declared_monthly_income",
                "existing_emi",
                "declared_existing_emi",
                "bank_balance",
                "declared_bank_balance",
                "employment_type",
                "employment_years",
            }
            new_name_set = set(newly_processed)
            financial_doc_arrived = any(
                (
                    os.path.basename(str(cd.file_path or cd.document_id))
                    in new_name_set
                    and (
                        str(cd.document_type or "").upper() in financial_doc_types
                        or any(
                            k in financial_field_names
                            for k in cd.extracted_fields.keys()
                        )
                    )
                )
                for cd in pkg.documents_found
            )
            missing_changed = set(new_doc_state.documents_missing) != set(
                case_state.documents.documents_missing
            )
            prev_conflicts = (
                case_state.documents.extraction_validation_results or {}
            ).get("field_conflicts") or {}
            new_conflicts = (new_doc_state.extraction_validation_results or {}).get(
                "field_conflicts"
            ) or {}
            conflicts_changed = set(prev_conflicts.keys()) != set(new_conflicts.keys())
            if (
                reference_refresh
                or financial_doc_arrived
                or missing_changed
                or conflicts_changed
                or case_state.financial_analysis.status
                != AgentLifecycleStatus.COMPLETED
            ):
                affected.extend(["financial_analysis", "credit_risk"])
            affected.append("underwriting_decision")

        # Never auto-inherit prior human field verifications when new evidence arrived
        updated_ver = (
            case_state.verification.model_copy(update={"verified_fields": {}})
            if pkg_changed
            else case_state.verification
        )

        new_ev_entries: List[Dict[str, Any]] = []
        for fname in newly_processed:
            new_ev_entries.append(
                {
                    "application_id": app_id,
                    "thread_id": thread_id,
                    "run_id": run_id,
                    "filename": fname,
                    "origin_type": origin_by_filename.get(fname, "SUPPLEMENTARY"),
                    "processing_status": "PROCESSED",
                    "reprocessed_at": reprocess_iso,
                }
            )
        for item in failed_docs:
            new_ev_entries.append(
                {
                    "application_id": app_id,
                    "thread_id": thread_id,
                    "run_id": run_id,
                    "filename": item.get("filename"),
                    "origin_type": "SUPPLEMENTARY",
                    "processing_status": "FAILED",
                    "error": item.get("error"),
                    "reprocessed_at": reprocess_iso,
                }
            )
        for item in duplicate_docs:
            new_ev_entries.append(
                {
                    "application_id": app_id,
                    "thread_id": thread_id,
                    "run_id": run_id,
                    "filename": item.get("filename"),
                    "origin_type": "SUPPLEMENTARY",
                    "processing_status": "DUPLICATE_SKIPPED",
                    "duplicate_of": item.get("duplicate_of"),
                    "reprocessed_at": reprocess_iso,
                }
            )

        supp_meta = AgentExecutionMetadata(
            execution_id=f"EXE-{uuid.uuid5(uuid.NAMESPACE_OID, json.dumps([thread_id, run_id, 'supplementary_intake'])).hex}",
            agent_id=AgentIdentifier.ORCHESTRATOR,
            status=(
                AgentLifecycleStatus.FAILED
                if (failed_docs or pkg.processing_status == "failed")
                else AgentLifecycleStatus.COMPLETED
            ),
            attempt_number=1,
            started_at=started_at,
            completed_at=reprocess_at,
            duration_ms=duration_ms,
            error_code="EXTRACTION_FAILED" if failed_docs else None,
            error_message=(
                "; ".join(str(x.get("error") or "") for x in failed_docs)
                if failed_docs
                else None
            ),
        )
        wf_delta = WorkflowMetadataState(
            workflow_status=CaseWorkflowStatus.EVALUATING,
            state_version=case_state.workflow.state_version + 1,
            agent_execution_statuses={"supplementary_intake": supp_meta},
            execution_history=[supp_meta],
            human_review_status=case_state.workflow.human_review_status,
            additional_info_evidence=new_ev_entries,
            last_supplementary_reprocess_at=(
                reprocess_at
                if pkg_changed
                else case_state.workflow.last_supplementary_reprocess_at
            ),
            last_transition_reason="reprocessing_cycle:supplementary_intake",
            started_at=case_state.workflow.started_at,
            updated_at=reprocess_at,
        )

        # Explicit lifecycle audit events for supplementary document processing & extraction
        self._audit_node_execution(
            case_state=case_state.model_copy(
                update={"documents": new_doc_state, "workflow": wf_delta}
            ),
            run_id=run_id,
            thread_id=thread_id,
            node_name="supplementary_intake",
            agent_id="supplementary_document_processing",
            attempt_number=1,
            meta=supp_meta,
            status=supp_meta.status,
            routing_decision=f"supplementary_document_processing:new={len(newly_processed)},dup={len(duplicate_docs)},fail={len(failed_docs)}",
            idempotent=True,
            error_code=supp_meta.error_code,
            error_message=supp_meta.error_message,
        )
        ext_event_name = (
            "extraction_failed"
            if (failed_docs or pkg.processing_status == "failed")
            else "extraction_completed"
        )
        self._audit_node_execution(
            case_state=case_state.model_copy(
                update={"documents": new_doc_state, "workflow": wf_delta}
            ),
            run_id=run_id,
            thread_id=thread_id,
            node_name="supplementary_intake",
            agent_id=ext_event_name,
            attempt_number=1,
            meta=supp_meta,
            status=(
                AgentLifecycleStatus.FAILED
                if ext_event_name == "extraction_failed"
                else AgentLifecycleStatus.COMPLETED
            ),
            routing_decision=f"{ext_event_name}:affected={','.join(affected) or 'none'}",
            idempotent=True,
            error_code=supp_meta.error_code,
            error_message=supp_meta.error_message,
        )
        self._persist_snapshot_safe(
            case_state.model_copy(
                update={
                    "documents": new_doc_state,
                    "verification": updated_ver,
                    "workflow": wf_delta,
                }
            ),
            run_id=run_id,
            thread_id=thread_id,
            current_node="supplementary_intake",
            initiated_by_user_id=state.get("initiated_by_user_id"),
            initiated_by_username=state.get("initiated_by_username"),
            initiated_by_role=state.get("initiated_by_role"),
        )
        return {
            "documents": new_doc_state,
            "verification": updated_ver,
            "workflow": wf_delta,
            "reprocess_affected_agents": affected,
            "supplementary_reprocess_at": reprocess_iso,
            "supplementary_reprocess_requested": False,
            "routing_decisions": [
                f"supplementary_intake:new={len(newly_processed)},dup={len(duplicate_docs)},fail={len(failed_docs)}->extraction_evaluation"
            ],
        }
