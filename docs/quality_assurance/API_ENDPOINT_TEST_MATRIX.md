# FastAPI endpoint test matrix

**39 business operations** from the application-generated OpenAPI schema. The Phase 5 boundary test exercised every listed method and path with a synthetic request. Successful, invalid-input and error-path evidence below points to subsystem suites. Group-level references do not establish complete branch, ownership or authenticated role coverage for every operation.

Development also exposes `GET /api/docs`, `GET /api/redoc`, `GET /api/openapi.json` and Swagger OAuth redirect. They are framework documentation routes and disabled by the non-development app factory. Browser behavior for these routes is unverified.

| Method | Path | Source | Request schema | Declared response schema | Role from dependencies | Ownership or in-handler checks | Phase 5 boundary result | Broader success/error evidence |
| --- | --- | --- | --- | --- | --- | --- | --- | --- |
| GET | /api/v1/applicants | app/api/routes/applicants.py:53 | limit (query) | 200 array of object, 422 HTTPValidationError | ADMINISTRATOR, LOAN_OFFICER, UNDERWRITER, SUPERVISOR | Case owner or broader visibility. Create sets ownership. Patch uses owner and case stage. | 401 unauthenticated | test_phase2e_api.py, test_phase3c_remediation.py, test_phase2f_d_remediation.py |
| POST | /api/v1/applicants | app/api/routes/applicants.py:121 | application/json Applicant | 201 object, 422 HTTPValidationError | ADMINISTRATOR, LOAN_OFFICER | Case owner or broader visibility. Create sets ownership. Patch uses owner and case stage. | 401 unauthenticated | test_phase2e_api.py, test_phase3c_remediation.py, test_phase2f_d_remediation.py |
| GET | /api/v1/applicants/{applicant_id} | app/api/routes/applicants.py:84 | applicant_id (path) | 200 object, 422 HTTPValidationError | ADMINISTRATOR, LOAN_OFFICER, UNDERWRITER, SUPERVISOR | Case owner or broader visibility. Create sets ownership. Patch uses owner and case stage. | 401 unauthenticated | test_phase2e_api.py, test_phase3c_remediation.py, test_phase2f_d_remediation.py |
| PATCH | /api/v1/applicants/{applicant_id} | app/api/routes/applicants.py:164 | applicant_id (path) · application/json ApplicantUpdate | 200 object, 422 HTTPValidationError | ADMINISTRATOR, LOAN_OFFICER | Case owner or broader visibility. Create sets ownership. Patch uses owner and case stage. | 401 unauthenticated | test_phase2e_api.py, test_phase3c_remediation.py, test_phase2f_d_remediation.py |
| GET | /api/v1/applicants/{applicant_id}/documents | app/api/routes/documents.py:728 | applicant_id (path) | 200 array of object, 422 HTTPValidationError | ADMINISTRATOR, LOAN_OFFICER, UNDERWRITER, SUPERVISOR | Case owner or authorized visibility. Upload checks role and dossier stage. | 401 unauthenticated | test_phase3a_supplementary_lifecycle.py, test_phase3d_upload_integrity.py, test_phase3e_reliability.py |
| POST | /api/v1/applicants/{applicant_id}/documents | app/api/routes/documents.py:521 | applicant_id (path), idempotency-key (header) · multipart/form-data Body_upload_documents_api_v1_applicants__applicant_id__documents_post | 201 object, 422 HTTPValidationError | ADMINISTRATOR, LOAN_OFFICER | Case owner or authorized visibility. Upload checks role and dossier stage. | 401 unauthenticated | test_phase3a_supplementary_lifecycle.py, test_phase3d_upload_integrity.py, test_phase3e_reliability.py |
| GET | /api/v1/audit/reviews | app/api/routes/audit.py:88 | application_id_prefix (query), reviewer_id (query), new_review_status (query), action (query), human_decision (query), start_date (query), end_date (query), limit (query), offset (query) | 200 array of object, 422 HTTPValidationError | ADMINISTRATOR, UNDERWRITER, SUPERVISOR | Owner-scoped or broad privileged access by operation. | 401 unauthenticated | test_dashboard_audit.py, test_stage7_auth_api.py, test_phase2e_api.py |
| GET | /api/v1/audit/runs | app/api/routes/audit.py:35 | application_id (query), recommendation (query), pipeline_status (query), risk_category (query), start_date (query), end_date (query), limit (query), offset (query) | 200 array of object, 422 HTTPValidationError | ADMINISTRATOR, LOAN_OFFICER, UNDERWRITER, SUPERVISOR | Owner-scoped or broad privileged access by operation. | 401 unauthenticated | test_dashboard_audit.py, test_stage7_auth_api.py, test_phase2e_api.py |
| GET | /api/v1/audit/runs/{run_id} | app/api/routes/audit.py:63 | run_id (path) | 200 object, 422 HTTPValidationError | ADMINISTRATOR, LOAN_OFFICER, UNDERWRITER, SUPERVISOR | Owner-scoped or broad privileged access by operation. | 401 unauthenticated | test_dashboard_audit.py, test_stage7_auth_api.py, test_phase2e_api.py |
| GET | /api/v1/audit/summary | app/api/routes/audit.py:123 | — | 200 object | ADMINISTRATOR, SUPERVISOR | Owner-scoped or broad privileged access by operation. | 401 unauthenticated | test_dashboard_audit.py, test_stage7_auth_api.py, test_phase2e_api.py |
| GET | /api/v1/audit/trends | app/api/routes/audit.py:131 | — | 200 array of object | ADMINISTRATOR, SUPERVISOR | Owner-scoped or broad privileged access by operation. | 401 unauthenticated | test_dashboard_audit.py, test_stage7_auth_api.py, test_phase2e_api.py |
| POST | /api/v1/auth/login | app/api/routes/auth.py:15 | application/json LoginRequest | 200 TokenPair, 422 HTTPValidationError | Public | Current token/session for me and logout. | 422 empty request | test_stage7_auth_api.py, test_stage8_hardening.py, test_phase3e_reliability.py |
| POST | /api/v1/auth/logout | app/api/routes/auth.py:47 | — | 204 | All authenticated, subject to route checks | Current token/session for me and logout. | 401 unauthenticated | test_stage7_auth_api.py, test_stage8_hardening.py, test_phase3e_reliability.py |
| GET | /api/v1/auth/me | app/api/routes/auth.py:56 | — | 200 UserPublic | All authenticated, subject to route checks | Current token/session for me and logout. | 401 unauthenticated | test_stage7_auth_api.py, test_stage8_hardening.py, test_phase3e_reliability.py |
| POST | /api/v1/auth/refresh | app/api/routes/auth.py:32 | application/json RefreshRequest | 200 TokenPair, 422 HTTPValidationError | Refresh token in body | Current token/session for me and logout. | 422 empty request | test_stage7_auth_api.py, test_stage8_hardening.py, test_phase3e_reliability.py |
| GET | /api/v1/health | app/api/main.py:— | — | 200 object | Public | No case ownership gate. | 200 public | Loopback HTTP health and the application-wide endpoint contract |
| GET | /api/v1/integrations/status | app/api/routes/integrations.py:18 | — | 200 array of object | ADMINISTRATOR | No case ownership gate. | 401 unauthenticated | test_stage7_auth_api.py, test_phase3dd1_groq.py, loopback statuses |
| GET | /api/v1/reviews/case/{application_id} | app/api/routes/reviews.py:117 | application_id (path), run_id (query) | 200 object, 422 HTTPValidationError | ADMINISTRATOR, UNDERWRITER, SUPERVISOR | Assignment or broad review scope. Maker-Checker protects writes. | 401 unauthenticated | test_human_review.py, test_stage7_auth_api.py, test_phase2e_api.py |
| GET | /api/v1/reviews/history/{run_id} | app/api/routes/reviews.py:343 | run_id (path) | 200 array of object, 422 HTTPValidationError | ADMINISTRATOR, UNDERWRITER, SUPERVISOR | Assignment or broad review scope. Maker-Checker protects writes. | 401 unauthenticated | test_human_review.py, test_stage7_auth_api.py, test_phase2e_api.py |
| GET | /api/v1/reviews/queue | app/api/routes/reviews.py:86 | application_id (query), ai_recommendation (query), pipeline_status (query), risk_category (query), review_status (query), reviewer_user_id (query), assignment (query), start_date (query), end_date (query), limit (query), offset (query) | 200 object, 422 HTTPValidationError | ADMINISTRATOR, UNDERWRITER, SUPERVISOR | Assignment or broad review scope. Maker-Checker protects writes. | 401 unauthenticated | test_human_review.py, test_stage7_auth_api.py, test_phase2e_api.py |
| POST | /api/v1/reviews/submit | app/api/routes/reviews.py:138 | application/json ReviewSubmissionRequest | 200 object, 422 HTTPValidationError | ADMINISTRATOR, UNDERWRITER, SUPERVISOR | Assignment or broad review scope. Maker-Checker protects writes. | 401 unauthenticated | test_human_review.py, test_stage7_auth_api.py, test_phase2e_api.py |
| POST | /api/v1/underwriting/{applicant_id}/run | app/api/routes/underwriting.py:43 | applicant_id (path) | 201 object, 422 HTTPValidationError | ADMINISTRATOR, LOAN_OFFICER | Case/run ownership or authorized visibility. | 401 unauthenticated | test_stage7_auth_api.py, test_phase2e_api.py, test_phase2f_b_readiness.py |
| GET | /api/v1/underwriting/{run_id} | app/api/routes/underwriting.py:193 | run_id (path) | 200 object, 422 HTTPValidationError | ADMINISTRATOR, LOAN_OFFICER, UNDERWRITER, SUPERVISOR | Case/run ownership or authorized visibility. | 401 unauthenticated | test_stage7_auth_api.py, test_phase2e_api.py, test_phase2f_b_readiness.py |
| GET | /api/v1/underwriting/{run_id}/status | app/api/routes/underwriting.py:203 | run_id (path) | 200 object, 422 HTTPValidationError | ADMINISTRATOR, LOAN_OFFICER, UNDERWRITER, SUPERVISOR | Case/run ownership or authorized visibility. | 401 unauthenticated | test_stage7_auth_api.py, test_phase2e_api.py, test_phase2f_b_readiness.py |
| GET | /api/v1/users | app/api/routes/users.py:18 | — | 200 array of UserPublic | ADMINISTRATOR | Administrative permission and operation-specific protections. | 401 unauthenticated | test_stage7_auth_api.py, test_stage8_hardening.py |
| POST | /api/v1/users | app/api/routes/users.py:27 | application/json UserCreate | 201 UserPublic, 422 HTTPValidationError | ADMINISTRATOR | Administrative permission and operation-specific protections. | 401 unauthenticated | test_stage7_auth_api.py, test_stage8_hardening.py |
| DELETE | /api/v1/users/{user_id} | app/api/routes/users.py:79 | user_id (path) | 204, 422 HTTPValidationError | ADMINISTRATOR | Administrative permission and operation-specific protections. | 401 unauthenticated | test_stage7_auth_api.py, test_stage8_hardening.py |
| GET | /api/v1/users/{user_id} | app/api/routes/users.py:40 | user_id (path) | 200 UserPublic, 422 HTTPValidationError | ADMINISTRATOR | Administrative permission and operation-specific protections. | 401 unauthenticated | test_stage7_auth_api.py, test_stage8_hardening.py |
| PATCH | /api/v1/users/{user_id} | app/api/routes/users.py:55 | user_id (path) · application/json UserUpdate | 200 UserPublic, 422 HTTPValidationError | ADMINISTRATOR | Administrative permission and operation-specific protections. | 401 unauthenticated | test_stage7_auth_api.py, test_stage8_hardening.py |
| GET | /api/v1/workflows/applications/{applicant_id}/budget | app/api/routes/workflows.py:135 | applicant_id (path) | 200 WorkflowBudgetSummaryResponse, 422 HTTPValidationError | ADMINISTRATOR, LOAN_OFFICER, UNDERWRITER, SUPERVISOR | Case/thread scope and action permissions. Review mutations also use Maker-Checker. | 401 unauthenticated | test_phase2d_langgraph.py, test_phase2e_api.py, test_phase3a_supplementary_lifecycle.py, test_phase3c_remediation.py |
| POST | /api/v1/workflows/applications/{applicant_id}/start | app/api/routes/workflows.py:56 | applicant_id (path) · application/json WorkflowStartRequest | 201 WorkflowExecutionResponse, 422 HTTPValidationError | ADMINISTRATOR, LOAN_OFFICER | Case/thread scope and action permissions. Review mutations also use Maker-Checker. | 401 unauthenticated | test_phase2d_langgraph.py, test_phase2e_api.py, test_phase3a_supplementary_lifecycle.py, test_phase3c_remediation.py |
| GET | /api/v1/workflows/threads | app/api/routes/workflows.py:73 | application_id (query), workflow_status (query), human_review_status (query), limit (query) | 200 WorkflowThreadListResponse, 422 HTTPValidationError | ADMINISTRATOR, LOAN_OFFICER, UNDERWRITER, SUPERVISOR | Case/thread scope and action permissions. Review mutations also use Maker-Checker. | 401 unauthenticated | test_phase2d_langgraph.py, test_phase2e_api.py, test_phase3a_supplementary_lifecycle.py, test_phase3c_remediation.py |
| GET | /api/v1/workflows/threads/{thread_id} | app/api/routes/workflows.py:100 | thread_id (path) | 200 WorkflowStateResponse, 422 HTTPValidationError | ADMINISTRATOR, LOAN_OFFICER, UNDERWRITER, SUPERVISOR | Case/thread scope and action permissions. Review mutations also use Maker-Checker. | 401 unauthenticated | test_phase2d_langgraph.py, test_phase2e_api.py, test_phase3a_supplementary_lifecycle.py, test_phase3c_remediation.py |
| POST | /api/v1/workflows/threads/{thread_id}/conflicts/resolve | app/api/routes/workflows.py:217 | thread_id (path) · application/json DocumentConflictResolutionRequest | 200 WorkflowExecutionResponse, 422 HTTPValidationError | ADMINISTRATOR, UNDERWRITER, SUPERVISOR | Case/thread scope and action permissions. Review mutations also use Maker-Checker. | 401 unauthenticated | test_phase2d_langgraph.py, test_phase2e_api.py, test_phase3a_supplementary_lifecycle.py, test_phase3c_remediation.py |
| POST | /api/v1/workflows/threads/{thread_id}/correct | app/api/routes/workflows.py:174 | thread_id (path) · application/json WorkflowCorrectionRequest | 200 WorkflowExecutionResponse, 422 HTTPValidationError | ADMINISTRATOR, SUPERVISOR | Case/thread scope and action permissions. Review mutations also use Maker-Checker. | 401 unauthenticated | test_phase2d_langgraph.py, test_phase2e_api.py, test_phase3a_supplementary_lifecycle.py, test_phase3c_remediation.py |
| GET | /api/v1/workflows/threads/{thread_id}/history | app/api/routes/workflows.py:115 | thread_id (path) | 200 WorkflowHistoryResponse, 422 HTTPValidationError | ADMINISTRATOR, LOAN_OFFICER, UNDERWRITER, SUPERVISOR | Case/thread scope and action permissions. Review mutations also use Maker-Checker. | 401 unauthenticated | test_phase2d_langgraph.py, test_phase2e_api.py, test_phase3a_supplementary_lifecycle.py, test_phase3c_remediation.py |
| POST | /api/v1/workflows/threads/{thread_id}/recover | app/api/routes/workflows.py:234 | thread_id (path) | 200 WorkflowExecutionResponse, 422 HTTPValidationError | ADMINISTRATOR, LOAN_OFFICER, UNDERWRITER, SUPERVISOR | Case/thread scope and action permissions. Review mutations also use Maker-Checker. | 401 unauthenticated | test_phase2d_langgraph.py, test_phase2e_api.py, test_phase3a_supplementary_lifecycle.py, test_phase3c_remediation.py |
| POST | /api/v1/workflows/threads/{thread_id}/reprocess | app/api/routes/workflows.py:192 | thread_id (path) · application/json WorkflowReprocessRequest | 200 WorkflowExecutionResponse, 422 HTTPValidationError | ADMINISTRATOR, LOAN_OFFICER, UNDERWRITER, SUPERVISOR | Case/thread scope and action permissions. Review mutations also use Maker-Checker. | 401 unauthenticated | test_phase2d_langgraph.py, test_phase2e_api.py, test_phase3a_supplementary_lifecycle.py, test_phase3c_remediation.py |
| POST | /api/v1/workflows/threads/{thread_id}/resume | app/api/routes/workflows.py:150 | thread_id (path) · application/json WorkflowResumeRequest | 200 WorkflowExecutionResponse, 422 HTTPValidationError | ADMINISTRATOR, UNDERWRITER, SUPERVISOR | Case/thread scope and action permissions. Review mutations also use Maker-Checker. | 401 unauthenticated | test_phase2d_langgraph.py, test_phase2e_api.py, test_phase3a_supplementary_lifecycle.py, test_phase3c_remediation.py |

## Authenticated request boundary

A separate isolated request run exercised 36 protected operations with each of the four roles. All 41 expected role denials returned 403. The 103 remaining samples used empty bodies or nonexistent synthetic resources as applicable. Their status codes reflect later validation, lookup and record-scope checks. Successful mutation, populated ownership and each validation branch require separate evidence.

| Method and path | Administrator | Loan Officer | Underwriter | Supervisor |
| --- | --- | --- | --- | --- |
| GET /api/v1/applicants | 200 | 200 | 200 | 200 |
| POST /api/v1/applicants | 422 | 422 | 403 | 403 |
| GET /api/v1/applicants/{applicant_id} | 404 | 404 | 404 | 404 |
| PATCH /api/v1/applicants/{applicant_id} | 422 | 422 | 403 | 403 |
| GET /api/v1/applicants/{applicant_id}/documents | 404 | 404 | 404 | 404 |
| POST /api/v1/applicants/{applicant_id}/documents | 422 | 422 | 403 | 403 |
| GET /api/v1/audit/reviews | 200 | 403 | 200 | 200 |
| GET /api/v1/audit/runs | 200 | 200 | 200 | 200 |
| GET /api/v1/audit/runs/{run_id} | 404 | 404 | 404 | 404 |
| GET /api/v1/audit/summary | 200 | 403 | 403 | 200 |
| GET /api/v1/audit/trends | 200 | 403 | 403 | 200 |
| GET /api/v1/auth/me | 200 | 200 | 200 | 200 |
| GET /api/v1/integrations/status | 200 | 403 | 403 | 403 |
| GET /api/v1/reviews/case/{application_id} | 200 | 403 | 200 | 200 |
| GET /api/v1/reviews/history/{run_id} | 200 | 403 | 200 | 200 |
| GET /api/v1/reviews/queue | 200 | 403 | 200 | 200 |
| POST /api/v1/reviews/submit | 422 | 403 | 422 | 422 |
| POST /api/v1/underwriting/{applicant_id}/run | 404 | 404 | 403 | 403 |
| GET /api/v1/underwriting/{run_id} | 404 | 404 | 404 | 404 |
| GET /api/v1/underwriting/{run_id}/status | 404 | 404 | 404 | 404 |
| GET /api/v1/users | 200 | 403 | 403 | 403 |
| POST /api/v1/users | 422 | 403 | 403 | 403 |
| DELETE /api/v1/users/{user_id} | 404 | 403 | 403 | 403 |
| GET /api/v1/users/{user_id} | 404 | 403 | 403 | 403 |
| PATCH /api/v1/users/{user_id} | 404 | 403 | 403 | 403 |
| GET /api/v1/workflows/applications/{applicant_id}/budget | 404 | 404 | 404 | 404 |
| POST /api/v1/workflows/applications/{applicant_id}/start | 404 | 404 | 403 | 403 |
| GET /api/v1/workflows/threads | 200 | 200 | 200 | 200 |
| GET /api/v1/workflows/threads/{thread_id} | 404 | 404 | 404 | 404 |
| POST /api/v1/workflows/threads/{thread_id}/conflicts/resolve | 422 | 403 | 422 | 422 |
| POST /api/v1/workflows/threads/{thread_id}/correct | 422 | 403 | 403 | 422 |
| GET /api/v1/workflows/threads/{thread_id}/history | 404 | 404 | 404 | 404 |
| POST /api/v1/workflows/threads/{thread_id}/recover | 404 | 404 | 404 | 404 |
| POST /api/v1/workflows/threads/{thread_id}/reprocess | 404 | 404 | 404 | 404 |
| POST /api/v1/workflows/threads/{thread_id}/resume | 422 | 403 | 422 | 422 |
| POST /api/v1/auth/logout | 204 | 204 | 204 | 204 |

## Role and permission matrix

| Role | Permission identifiers |
| --- | --- |
| ADMINISTRATOR | APPLICANT_CREATE, APPLICANT_VIEW_ALL, APPLICANT_VIEW_OWN, AUDIT_VIEW_ALL, AUDIT_VIEW_OWN, DOCUMENT_UPLOAD, DOCUMENT_VIEW, REVIEW_CORRECT_DECISION, REVIEW_REQUEST_INFO, REVIEW_RETURN_INVESTIGATION, REVIEW_SUBMIT_DECISION, REVIEW_VIEW_ALL, REVIEW_VIEW_ASSIGNED, ROLE_ASSIGN, SETTINGS_MODIFY, SETTINGS_VIEW, UNDERWRITING_INITIATE, UNDERWRITING_VIEW_RESULTS, USER_CREATE, USER_DEACTIVATE, USER_UPDATE, USER_VIEW |
| LOAN_OFFICER | APPLICANT_CREATE, APPLICANT_VIEW_OWN, AUDIT_VIEW_OWN, DOCUMENT_UPLOAD, DOCUMENT_VIEW, UNDERWRITING_INITIATE, UNDERWRITING_VIEW_RESULTS |
| UNDERWRITER | APPLICANT_VIEW_ALL, AUDIT_VIEW_OWN, DOCUMENT_VIEW, REVIEW_REQUEST_INFO, REVIEW_RETURN_INVESTIGATION, REVIEW_SUBMIT_DECISION, REVIEW_VIEW_ASSIGNED, UNDERWRITING_VIEW_RESULTS |
| SUPERVISOR | APPLICANT_VIEW_ALL, AUDIT_VIEW_ALL, DOCUMENT_VIEW, REVIEW_CORRECT_DECISION, REVIEW_REQUEST_INFO, REVIEW_RETURN_INVESTIGATION, REVIEW_SUBMIT_DECISION, REVIEW_VIEW_ALL, UNDERWRITING_VIEW_RESULTS |

## Continuation evidence for reconciliation endpoints

| Method and path | Additional boundary evidence |
| --- | --- |
| POST /api/v1/workflows/threads/{thread_id}/conflicts/resolve | Authorized persisted operation, historical evidence and review transition. Exact and changed-rationale duplicate requests return 409 without a second decision. Simultaneous conflicts during an active operation return 409. |
| POST /api/v1/workflows/threads/{thread_id}/recover | Independent Checker continues the saved operation after both SQLite checkpoint failure and actual worker exit. Officer and inactive original reviewer checks block advancement. Changed or missing evidence returns 409. |
| GET /api/v1/workflows/threads | Flags a pending reconciliation and retains the previous reviewed run until completion. |
| GET /api/v1/workflows/threads/{thread_id} and GET /api/v1/applicants/{applicant_id}/documents | Return 409 while reconciliation is incomplete. |
| POST /api/v1/workflows/threads/{thread_id}/resume | Review mutations return 409 while the dossier has an incomplete reconciliation. |

The Scenario B matrix uses synthetic users and document records. Remaining per-endpoint authorized success, populated ownership and error branches stay open where no direct evidence is listed.

Additional populated checks exercised underwriting result and status across the Officer owner, Underwriter, Supervisor and Administrator, compared their response fields and checked missing resources. A separate Officer was denied access to the other populated run. Review history was fetched through each permitted role, and the missing-run contract returned an empty list. The audit detail route checked owner visibility, scoped denial and 404.

## Populated queue and audit verification

The refreshed application OpenAPI has **39 business operations**, with no added or removed method/path pairs since the previous capture. Reconciliation recovery is still part of `POST /api/v1/workflows/threads/{thread_id}/recover`. The previous Checker recovery matrix remains the evidence for operation identity, duplicate handling and rejected recovery attempts.

| Operations | Populated evidence |
| --- | --- |
| GET /api/v1/reviews/queue | Name and ID search include LangGraph and legacy cases. Verified role-visible status, reviewer and assignment filters, page order, stable total and metrics, empty pages and invalid values. Assignment means the recorded reviewer of a nonpending case and adds no new reviewer-assignment workflow. The queue retains its existing bounded candidate windows. |
| GET /api/v1/audit/reviews | Admin and Supervisor saw exact review IDs after action, status, decision, reviewer, date-window and literal prefix filters. Underwriters remained scoped to their own events across filters and offset pages. Officers were denied access to the reviewer-event ledger. |
| GET /api/v1/audit/runs | Two Officers each saw only their initiated run. Underwriter, Supervisor and Admin saw both in timestamp order. An out-of-range Officer page stayed empty. Invalid limits, offsets and dates returned 422. |

Corrective-evidence verification also exercised a legitimate Checker selecting a field unsupported by the nominated documents. The request returned 422 before journal creation. The checkpoint and both manifest rows retained their prior state, and a supported correction then succeeded through the same route.

## Integrated failure-path additions

| Operation or sequence | Populated behavior exercised | Disposition |
| --- | --- | --- |
| `POST /api/v1/workflows/applications/{applicant_id}/start` | Two Officers on separate applications and same-thread collisions, two starts on one owned application, sequential retry while paused, and a permitted new thread after an independent Checker records a final decision. | P5-17 fixed and retested. |
| `PATCH /api/v1/applicants/{applicant_id}` during and after start | The owner receives 409, the unrelated Officer receives 403, and that Officer can update their own separate application. Checkpoint calculations and the applicant database preserve the same income. | P5-23 fixed and retested. |
| `POST /api/v1/applicants/{applicant_id}/documents` and thread reprocess | An Officer uploads generated bank evidence after a Checker request, restarts against unchanged SQLite files and reprocesses with the original provider profile. Exact replay causes zero repeat provider dispatches. Conflicting raster payroll arrives in both orders and remains unresolved after repeat upload. | Verified for tested synthetic combinations. |
| `POST /api/v1/workflows/threads/{thread_id}/reprocess` and `/recover` | SQLite checkpoint write outage after supplementary processing returns a sanitized 500. Restarted Checker recovery completes the same cycle. An unrelated Officer receives 403. | P5-18 fixed and retested. |
| Thread review resume | A persisted Checker information request survives reprocessing and restart. Checker rejection permits a new run on the same application. Both authorization flags remain false throughout. | Verified for tested synthetic combinations. |
| Thread approval and recovery | Post-approval verification and checkpoint write faults each recover after restart. The original Checker approval projects once and later recovery and approval repeats return 409. Supervisor recovery during live verification also returns 409. | P5-24 fixed and retested. |

The remaining populated correction and concurrent review transition combinations remain open. Reviewer attribution is stored on recorded review events and used in queue filtering. Review assignment has no registered mutation endpoint.

## Recovery and competing correction continuation

| Operations | Populated evidence |
| --- | --- |
| Thread resume and recovery | A real subprocess exits at eight boundaries, including after the Checker action was mirrored and before an HTTP acknowledgment. Fresh recovery preserves the original provider pin, the one effective action and the original Checker. Repeated recovery produces no added provider calls, audit outcome or checkpoint. |
| Conflict resolution and thread recovery | Two Checkers compete over the same evidence, another corrective document, partial field overlap and a distinct field request. Concurrent publication, review advancement and recovery fail closed while the first journal operation remains active. The original manifest, receipt and checkpoint identity remain authoritative. |
| User GET, PATCH and DELETE | Admin lookup, wrong-role and missing-record handling, self-deactivation denial, duplicate email rollback, email normalization, soft deletion, old session revocation and reactivation verified. |

Remaining connected checks include UI handling of revoked sessions and competing requests that each resolve a distinct, valid conflict. Reviewer attribution is recorded on review events and available through queue filtering.

## Final offline acceptance additions

The current application-generated OpenAPI inventory matches the 39 business operations in this matrix. The authenticated boundary and previously recorded role probes remain the baseline. Final tests add the following populated contracts.

| Surface | Verified behavior |
| --- | --- |
| Thread recovery and review resume | A separate recovery worker can exit after saving specialist pending writes. A new worker incorporates only the applicable outcome and preserves the one Checker action and persistent ledger. Historical pending authorizations without a durable identity and manifest/checkpoint disagreements return 409 with an inspection requirement. |
| Correction and conflict resolution | Two independent fields reconcile across opposite upload orders. The original and corrective hashes, reviewer identity, journal stage, stored checkpoint and financial ratios agree. Linked correction transaction and child checkpoint faults leave the parent intact and permit an authorized retry. |
| Authentication and invalidation | Account revocation and logout invalidate access and refresh credentials. Connected results clear caches and drafts before another user signs in. A malformed refresh response prevents replay. |
| Audit and controls | Authenticated trends reflect one populated run, review filters preserve reviewer identity and reject an unrelated prefix, and Officer requests for privileged trends and users return 403. Connected administration requests both integration health and the authorized user directory. |

Each endpoint is linked to the available behavior evidence above. Exhaustive payload, role and transaction permutations remain outside the measured breadth.
