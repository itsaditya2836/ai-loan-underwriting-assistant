# Streamlit interaction test matrix

**150 source control call sites** across the UI source and compatibility entry point. Repeated runtime instances may originate from one call site. Structural tabs, forms and expandable regions are listed alongside inputs and actions. Read-only dataframes without selection are omitted.

| Verification | Concrete evidence |
| --- | --- |
| Application and dashboard, intake fields, submission and navigation | `test_streamlit_apptest_full_intake_submission_and_navigation` and `test_applicant_intake_validation_rules_and_zero_preservation` |
| Login empty state and logout state cleanup | `test_empty_login_shows_friendly_warning_without_api_422` and `test_logout_resets_selected_application_and_page` |
| Connected client intake, workflow, review, 409, expiry and unavailable backend | `test_phase2e_streamlit.py` validated these through the client and isolated API |
| Upload receipts and follow-up controls | `test_document_review_honestly_shows_pending_reprocessing_and_duplicates` and `test_followup_intake_receipt_surfaces_reprocess_outcome_and_warning` |
| Results, unavailable risk/fraud state and cross-agent conflicts | `test_streamlit_apptest_unavailable_risk_and_fraud_rendering` and `test_results_context_exposes_consistency_conflicts_and_invalid_doc_fields` |
| Running frontend and backend | Loopback Uvicorn health and Streamlit health responded. Three synthetic journeys exercised the connected backend HTTP routes independently. |
| Browser actions, rendered layout, keyboard interactions and visual acceptance | BLOCKED. The previous browser host was unavailable and headless Chrome exited 134 before DOM access. Current AppTest and HTTP health do not exercise these checks. |

**Navigation** Dashboard, Applications, Application Details, New Application, Document Review, Underwriting Results, Underwriter Review Queue, Portfolio, Audit History, Controls & Administration.

Per-control independent interaction proof remains open where no directly verified journey above exercises it. Role-specific menu behavior is separate from server-side authorization.

| Source | Control | Label or expression | Widget key | Evidence |
| --- | --- | --- | --- | --- |
| app/ui/dashboard.py:182 | toggle | Dark theme | ui_theme_dark_toggle | Source mapped. See directly verified journeys above. |
| app/ui/dashboard.py:220 | button | Sign Out | ui_btn_sign_out | Source mapped. See directly verified journeys above. |
| app/ui/dashboard.py:232 | expander | mode_label | — | Source mapped. See directly verified journeys above. |
| app/ui/dashboard.py:233 | text_input | Username | ui_login_username | Source mapped. See directly verified journeys above. |
| app/ui/dashboard.py:234 | text_input | Password | ui_login_password | Source mapped. See directly verified journeys above. |
| app/ui/dashboard.py:237 | button | Sign In | ui_btn_sign_in | Source mapped. See directly verified journeys above. |
| app/ui/dashboard.py:354 | text_input | Search applications | ui_global_case_search | Source mapped. See directly verified journeys above. |
| app/ui/dashboard.py:382 | selectbox | Search result | ui_global_case_search_result | Source mapped. See directly verified journeys above. |
| app/ui/dashboard.py:389 | button | Open case | ui_global_case_search_open | Source mapped. See directly verified journeys above. |
| app/ui/dashboard.py:456 | button | New Application | sidebar_cta_new_application | Source mapped. See directly verified journeys above. |
| app/ui/dashboard.py:472 | radio | Workspace | sidebar_nav_radio | Source mapped. See directly verified journeys above. |
| app/ui/dashboard.py:494 | selectbox | Active Application | sidebar_app_selector | Source mapped. See directly verified journeys above. |
| app/ui/views_intake.py:255 | button | Open App Workspace | receipt_goto_workspace | Source mapped. See directly verified journeys above. |
| app/ui/views_intake.py:269 | button | Underwriting Results | receipt_goto_results | Source mapped. See directly verified journeys above. |
| app/ui/views_intake.py:282 | button | Human Review | receipt_goto_review_queue | Source mapped. See directly verified journeys above. |
| app/ui/views_intake.py:295 | button | Document Verification | receipt_goto_docs | Source mapped. See directly verified journeys above. |
| app/ui/views_intake.py:366 | button | Start Fresh New Application (Generate New ID) | intake_switch_fresh_new_app | Source mapped. See directly verified journeys above. |
| app/ui/views_intake.py:385 | button | Start Fresh New Application (Generate New ID) | intake_switch_fresh_locked_app | Source mapped. See directly verified journeys above. |
| app/ui/views_intake.py:419 | text_input | Applicant Reference ID * | intake_field_applicant_id | Source mapped. See directly verified journeys above. |
| app/ui/views_intake.py:426 | button | Generate New ID | btn_gen_applicant_ref | Source mapped. See directly verified journeys above. |
| app/ui/views_intake.py:436 | text_input | Applicant Full Name * | intake_field_name | Source mapped. See directly verified journeys above. |
| app/ui/views_intake.py:443 | number_input | Age (Years) * | intake_field_age | Source mapped. See directly verified journeys above. |
| app/ui/views_intake.py:468 | button | Reset Draft | btn_reset_draft | Source mapped. See directly verified journeys above. |
| app/ui/views_intake.py:474 | button | Continue to Financials | wizard_next_1 | Source mapped. See directly verified journeys above. |
| app/ui/views_intake.py:506 | selectbox | Employment Type * | intake_field_employment_type | Source mapped. See directly verified journeys above. |
| app/ui/views_intake.py:513 | number_input | Employment / Business Years * | intake_field_employment_years | Source mapped. See directly verified journeys above. |
| app/ui/views_intake.py:522 | number_input | Monthly Income (INR) * | intake_field_monthly_income | Source mapped. See directly verified journeys above. |
| app/ui/views_intake.py:532 | number_input | Existing Monthly EMI (INR) | intake_field_existing_emi | Source mapped. See directly verified journeys above. |
| app/ui/views_intake.py:541 | number_input | Verifiable Bank Balance (INR) | intake_field_bank_balance | Source mapped. See directly verified journeys above. |
| app/ui/views_intake.py:551 | number_input | Requested Loan Amount (INR) * | intake_field_loan_amount | Source mapped. See directly verified journeys above. |
| app/ui/views_intake.py:559 | number_input | Loan Tenure (Months) * | intake_field_loan_tenure | Source mapped. See directly verified journeys above. |
| app/ui/views_intake.py:568 | number_input | Bureau Credit Score (300–900) * | intake_field_credit_score | Source mapped. See directly verified journeys above. |
| app/ui/views_intake.py:579 | text_input | Declared Monthly Expenses (INR, optional) | intake_field_monthly_expenses | Source mapped. See directly verified journeys above. |
| app/ui/views_intake.py:590 | text_input | Number of Dependents (0–20, optional) | intake_field_number_of_dependents | Source mapped. See directly verified journeys above. |
| app/ui/views_intake.py:646 | button | Previous | wizard_prev_2 | Source mapped. See directly verified journeys above. |
| app/ui/views_intake.py:655 | button | Continue to Documents | wizard_next_2 | Source mapped. See directly verified journeys above. |
| app/ui/views_intake.py:686 | selectbox | Document Category Tag | intake_upload_category_tag | Source mapped. See directly verified journeys above. |
| app/ui/views_intake.py:695 | file_uploader | Upload Supporting PDFs (Max 25 MB per file) | f'intake_pdf_uploader_{upload_counter}' | Source mapped. See directly verified journeys above. |
| app/ui/views_intake.py:770 | selectbox | f"Category for {item['original_filename']}" | f"staged_cat_{idx}_{item['file_id']}" | Source mapped. See directly verified journeys above. |
| app/ui/views_intake.py:781 | button | Remove | f"remove_staged_{idx}_{item['file_id']}" | Source mapped. See directly verified journeys above. |
| app/ui/views_intake.py:794 | button | Validate & Extract Document Preview (OCR) | btn_preview_staged_docs | Source mapped. See directly verified journeys above. |
| app/ui/views_intake.py:800 | button | Clear All Uploads | btn_clear_uploads | Source mapped. See directly verified journeys above. |
| app/ui/views_intake.py:844 | expander | Preview Masked Extracted Fields | — | Source mapped. See directly verified journeys above. |
| app/ui/views_intake.py:865 | button | Previous | wizard_prev_3 | Source mapped. See directly verified journeys above. |
| app/ui/views_intake.py:874 | button | Continue to Review | wizard_next_3 | Source mapped. See directly verified journeys above. |
| app/ui/views_intake.py:906 | button | Edit Details | wizard_edit_1 | Source mapped. See directly verified journeys above. |
| app/ui/views_intake.py:940 | button | Edit Documents | wizard_edit_3 | Source mapped. See directly verified journeys above. |
| app/ui/views_intake.py:971 | checkbox | Allow intentional re-submission of identical applicant & document payload | intake_allow_resubmit | Source mapped. See directly verified journeys above. |
| app/ui/views_intake.py:976 | checkbox | I confirm the applicant details and attached documents are ready for automated underwriting. | intake_confirm_submit | Source mapped. See directly verified journeys above. |
| app/ui/views_intake.py:992 | button | Previous | wizard_prev_4 | Source mapped. See directly verified journeys above. |
| app/ui/views_intake.py:1001 | button | Reset Draft | btn_reset_draft | Source mapped. See directly verified journeys above. |
| app/ui/views_intake.py:1016 | button | submit_label | btn_submit_underwriting | Source mapped. See directly verified journeys above. |
| app/ui/views_intake.py:1326 | button | Generate Fresh Applicant ID | intake_conflict_recover_gen_id | Source mapped. See directly verified journeys above. |
| app/ui/views_portfolio.py:230 | button | New Application | dash_cta_new_application | Source mapped. See directly verified journeys above. |
| app/ui/views_portfolio.py:411 | button | Run Sample Baseline Cohort Evaluations (APP0001–APP0010) | dash_seed_sample | Source mapped. See directly verified journeys above. |
| app/ui/views_portfolio.py:703 | button | task['cta'] | f"dash_task_btn_{idx}_{task['applicant_id']}" | Source mapped. See directly verified journeys above. |
| app/ui/views_portfolio.py:727 | button | All Applications | dash_view_all_apps | Source mapped. See directly verified journeys above. |
| app/ui/views_portfolio.py:834 | selectbox | Open Application Workspace | dash_open_ws_select | Source mapped. See directly verified journeys above. |
| app/ui/views_portfolio.py:843 | button | Open Workspace | dash_btn_open_ws | Source mapped. See directly verified journeys above. |
| app/ui/views_portfolio.py:1087 | selectbox | Application Reference | apps_quick_target | Source mapped. See directly verified journeys above. |
| app/ui/views_portfolio.py:1096 | button | Workspace | apps_go_details | Source mapped. See directly verified journeys above. |
| app/ui/views_portfolio.py:1107 | button | Underwriting | apps_go_results | Source mapped. See directly verified journeys above. |
| app/ui/views_portfolio.py:1116 | button | Human Review | apps_go_review | Source mapped. See directly verified journeys above. |
| app/ui/views_portfolio.py:1125 | button | Documents | apps_go_docs | Source mapped. See directly verified journeys above. |
| app/ui/views_portfolio.py:1165 | selectbox | Select Application Case | details_app_selector | Source mapped. See directly verified journeys above. |
| app/ui/views_portfolio.py:1393 | button | next_label | ws_contextual_next_action | Source mapped. See directly verified journeys above. |
| app/ui/views_portfolio.py:1473 | button | Recover Pending Audit Sync | f'ws_recover_sync_{active_thread_id}' | Source mapped. See directly verified journeys above. |
| app/ui/views_portfolio.py:1488 | tabs | ['Overview', 'Applicant Profile', 'Documents', 'Underwriting', 'Human Review', 'Activity'] | — | Source mapped. See directly verified journeys above. |
| app/ui/views_portfolio.py:1670 | button | Open Document Verification Workspace | ws_open_doc_verification | Source mapped. See directly verified journeys above. |
| app/ui/views_portfolio.py:1721 | expander | f"Key Decision Reasons ({len(latest_run['reasons'])})" | — | Source mapped. See directly verified journeys above. |
| app/ui/views_portfolio.py:1731 | button | Open Detailed Underwriting Results | ws_open_full_results | Source mapped. See directly verified journeys above. |
| app/ui/views_portfolio.py:1744 | button | Re-run Pipeline Evaluation | ws_rerun_pipeline | Source mapped. See directly verified journeys above. |
| app/ui/views_portfolio.py:1791 | button | Run Underwriting Now | details_run_now | Source mapped. See directly verified journeys above. |
| app/ui/views_portfolio.py:1859 | expander | Record Follow-Up Information / Return Case to Pending Review Queue | — | Source mapped. See directly verified journeys above. |
| app/ui/views_portfolio.py:1863 | text_input | Handler Identifier * | f'details_ret_handler_{chosen_id}' | Source mapped. See directly verified journeys above. |
| app/ui/views_portfolio.py:1868 | text_input | Follow-Up Information Recorded * | f'details_ret_notes_{chosen_id}' | Source mapped. See directly verified journeys above. |
| app/ui/views_portfolio.py:1875 | button | Return Case to Pending Review Queue | f'details_btn_return_pending_{chosen_id}' | Source mapped. See directly verified journeys above. |
| app/ui/views_portfolio.py:1924 | button | Upload Updated Documents in Intake Wizard | f'details_btn_upload_new_docs_{chosen_id}' | Source mapped. See directly verified journeys above. |
| app/ui/views_portfolio.py:1934 | button | Open in Human Review Workbench | details_goto_review_queue | Source mapped. See directly verified journeys above. |
| app/ui/views_portfolio.py:2026 | selectbox | Inspect Run Snapshot | details_hist_run_select | Source mapped. See directly verified journeys above. |
| app/ui/views_portfolio.py:2032 | button | Underwriting Results | details_goto_results | Source mapped. See directly verified journeys above. |
| app/ui/views_portfolio.py:2044 | button | Audit Trail | details_goto_audit | Source mapped. See directly verified journeys above. |
| app/ui/views_portfolio.py:2065 | radio | Audit Event Stream | audit_event_stream_mode | Source mapped. See directly verified journeys above. |
| app/ui/views_portfolio.py:2190 | expander | Interactive Grid View (Human Review Events) | — | Source mapped. See directly verified journeys above. |
| app/ui/views_portfolio.py:2222 | selectbox | Inspect Human Review Event | audit_inspect_human_rev_id | Source mapped. See directly verified journeys above. |
| app/ui/views_portfolio.py:2228 | expander | f'Event Details: {sel_rev_id}' | — | Source mapped. See directly verified journeys above. |
| app/ui/views_portfolio.py:2360 | expander | Interactive Grid View (AI Pipeline Runs) | — | Source mapped. See directly verified journeys above. |
| app/ui/views_portfolio.py:2384 | selectbox | Inspect AI Underwriting Run Snapshot | audit_inspect_run_id | Source mapped. See directly verified journeys above. |
| app/ui/views_portfolio.py:2443 | expander | f'Decision Reasons ({len(reasons)})' | — | Source mapped. See directly verified journeys above. |
| app/ui/views_portfolio.py:2455 | expander | f"Manual Review Triggers ({len(run['review_reasons'])})" | — | Source mapped. See directly verified journeys above. |
| app/ui/views_portfolio.py:2505 | expander | Technical Telemetry & Persisted Agent Snapshots (Masked) | — | Source mapped. See directly verified journeys above. |
| app/ui/views_portfolio.py:2529 | tabs | ['Eligibility', 'Risk', 'Fraud', 'Document Summary'] | — | Source mapped. See directly verified journeys above. |
| app/ui/views_portfolio.py:2676 | button | Open Review Queue | portfolio_open_review_queue | Source mapped. See directly verified journeys above. |
| app/ui/views_portfolio.py:2705 | tabs | ['System Health', 'User Access'] | — | Source mapped. See directly verified journeys above. |
| app/ui/views_results.py:272 | button | Refresh Workflow | f'results_refresh_wf_{chosen_id}_{thread_id}' | Source mapped. See directly verified journeys above. |
| app/ui/views_results.py:319 | button | Recover Pending Audit Sync | f'results_recover_sync_{thread_id}' | Source mapped. See directly verified journeys above. |
| app/ui/views_results.py:336 | expander | f'Specialist LLM Advisory Summaries — Non-Authoritative ({len(advisories)})' | — | Source mapped. See directly verified journeys above. |
| app/ui/views_results.py:383 | expander | Execution History & LLM Budget Telemetry (Sanitized) | — | Source mapped. See directly verified journeys above. |
| app/ui/views_results.py:746 | button | Go to New Application | results_goto_intake | Source mapped. See directly verified journeys above. |
| app/ui/views_results.py:759 | selectbox | Selected Application | results_app_selector | Source mapped. See directly verified journeys above. |
| app/ui/views_results.py:776 | button | App Workspace | results_back_workspace | Source mapped. See directly verified journeys above. |
| app/ui/views_results.py:784 | button | Run / Re-evaluate | btn_run_from_results | Source mapped. See directly verified journeys above. |
| app/ui/views_results.py:940 | selectbox | Recorded Underwriting Run | results_run_selector | Source mapped. See directly verified journeys above. |
| app/ui/views_results.py:1017 | button | Reprocess Supplementary Documents | f'results_reprocess_{chosen_id}_{active_tid}' | Source mapped. See directly verified journeys above. |
| app/ui/views_results.py:1125 | button | Open Human Review | f'results_goto_review_queue_{chosen_id}' | Source mapped. See directly verified journeys above. |
| app/ui/views_results.py:1279 | expander | Detailed Analysis — Agent Outputs, Feature Explanations, Consistency & Execution Telemetry | — | Source mapped. See directly verified journeys above. |
| app/ui/views_results.py:1283 | tabs | ['Eligibility Rules', 'Credit Risk & Features', 'Fraud & Anomaly Flags', 'Consistency Checks', | — | Source mapped. See directly verified journeys above. |
| app/ui/views_results.py:1466 | selectbox | Application Document Package | doc_review_app_selector | Source mapped. See directly verified journeys above. |
| app/ui/views_results.py:1481 | button | App Workspace | docs_back_ws | Source mapped. See directly verified journeys above. |
| app/ui/views_results.py:1485 | button | Upload Docs | docs_goto_upload | Source mapped. See directly verified journeys above. |
| app/ui/views_results.py:1653 | button | Reprocess Supplementary Documents | f'doc_review_reprocess_{chosen_id}_{doc_active_tid}' | Source mapped. See directly verified journeys above. |
| app/ui/views_results.py:2021 | expander | Preview source document | — | Source mapped. See directly verified journeys above. |
| app/ui/views_results.py:2035 | download_button | Download source PDF | f'doc_download_{chosen_id}_{safe_filename}' | Source mapped. See directly verified journeys above. |
| app/ui/views_results.py:2084 | expander | Technical OCR & Extraction Diagnostics | — | Source mapped. See directly verified journeys above. |
| app/ui/views_review.py:207 | button | Refresh Latest Case State | f'rq_refresh_conflict_{run_id}' | Source mapped. See directly verified journeys above. |
| app/ui/views_review.py:485 | expander | More Queue Filters (Recommendation, Pipeline, Risk, Date) | — | Source mapped. See directly verified journeys above. |
| app/ui/views_review.py:687 | selectbox | Active Case Under Review | rq_selected_case_id | Source mapped. See directly verified journeys above. |
| app/ui/views_review.py:712 | button | Open Workspace | rq_open_ws | Source mapped. See directly verified journeys above. |
| app/ui/views_review.py:849 | button | Refresh State | f'rq_refresh_state_{active_thread_id}' | Source mapped. See directly verified journeys above. |
| app/ui/views_review.py:902 | button | Reprocess Supplementary Documents | f'rq_reprocess_case_{active_thread_id}' | Source mapped. See directly verified journeys above. |
| app/ui/views_review.py:990 | expander | Reconcile Historical Document Conflict (Underwriter / Supervisor) | — | Source mapped. See directly verified journeys above. |
| app/ui/views_review.py:999 | selectbox | Superseded Historical Document | f'rq_recon_sup_{active_thread_id}' | Source mapped. See directly verified journeys above. |
| app/ui/views_review.py:1006 | selectbox | Corrective Processed Document | f'rq_recon_corr_{active_thread_id}' | Source mapped. See directly verified journeys above. |
| app/ui/views_review.py:1012 | selectbox | Conflicting Field | f'rq_recon_fld_{active_thread_id}' | Source mapped. See directly verified journeys above. |
| app/ui/views_review.py:1017 | text_input | Reconciliation Rationale * | f'rq_recon_reason_{active_thread_id}' | Source mapped. See directly verified journeys above. |
| app/ui/views_review.py:1022 | checkbox | Confirm auditable conflict supersession (original file retained cleanly) | f'rq_recon_confirm_{active_thread_id}' | Source mapped. See directly verified journeys above. |
| app/ui/views_review.py:1026 | button | Resolve Historical Conflict | f'rq_recon_submit_{active_thread_id}' | Source mapped. See directly verified journeys above. |
| app/ui/views_review.py:1065 | button | Recover Pending Workflow Sync | f'rq_recover_case_{active_thread_id}' | Source mapped. See directly verified journeys above. |
| app/ui/views_review.py:1084 | expander | Claim Case Into Active Review (Pending -> In Review) | — | Source mapped. See directly verified journeys above. |
| app/ui/views_review.py:1093 | text_input | Reviewer Identifier * | f'rq_claim_reviewer_{run_id}' | Source mapped. See directly verified journeys above. |
| app/ui/views_review.py:1098 | button | Mark Case In Review | f'rq_btn_claim_{run_id}' | Source mapped. See directly verified journeys above. |
| app/ui/views_review.py:1200 | tabs | ['Applicant Summary', 'AI Findings & Conflicts', 'Supporting Evidence', 'Previous Review Activi | — | Source mapped. See directly verified journeys above. |
| app/ui/views_review.py:1282 | expander | f"Manual Review Triggers ({len(run_row['review_reasons'])})" | — | Source mapped. See directly verified journeys above. |
| app/ui/views_review.py:1297 | expander | Technical Agent Execution Telemetry | — | Source mapped. See directly verified journeys above. |
| app/ui/views_review.py:1522 | button | Record Follow-Up & Return to Pending Queue | f'rq_btn_return_pending_{source_run_id}' | Source mapped. See directly verified journeys above. |
| app/ui/views_review.py:1565 | button | Open New Application / Upload Docs | f'rq_btn_upload_followup_{source_run_id}' | Source mapped. See directly verified journeys above. |
| app/ui/views_review.py:1655 | checkbox | Submit as a linked decision correction (Supervisor only; preserves prior audit event) | f'rq_is_correction_{source_run_id}' | Source mapped. See directly verified journeys above. |
| app/ui/views_review.py:1661 | text_input | Correction Explanation * | f'rq_corr_expl_{source_run_id}' | Source mapped. See directly verified journeys above. |
| app/ui/views_review.py:1693 | selectbox | Human Underwriter Action * | f'rq_action_{source_run_id}' | Source mapped. See directly verified journeys above. |
| app/ui/views_review.py:1700 | text_input | Authenticated Reviewer | f'rq_auth_reviewer_{source_run_id}' | Source mapped. See directly verified journeys above. |
| app/ui/views_review.py:1708 | text_input | Reviewer Identifier (Attribution Only) * | f'rq_reviewer_id_{source_run_id}' | Source mapped. See directly verified journeys above. |
| app/ui/views_review.py:1716 | text_input | Mandatory Decision Reason * | f'rq_reason_{source_run_id}' | Source mapped. See directly verified journeys above. |
| app/ui/views_review.py:1726 | text_area | Required Additional Information Details * | f'rq_add_info_req_{source_run_id}' | Source mapped. See directly verified journeys above. |
| app/ui/views_review.py:1736 | text_area | Investigation Instructions * | f'rq_inv_instr_{source_run_id}' | Source mapped. See directly verified journeys above. |
| app/ui/views_review.py:1752 | multiselect | Explicitly Human-Verified Fields (required to promote CONSISTENT -> HUMAN_VERIFIED) | f'rq_verified_fields_{source_run_id}' | Source mapped. See directly verified journeys above. |
| app/ui/views_review.py:1763 | text_area | Optional Reviewer Comments (Max 2,000 characters; sensitive digits auto-masked) | f'rq_comments_{source_run_id}' | Source mapped. See directly verified journeys above. |
| app/ui/views_review.py:1770 | checkbox | f"I confirm recording '{action_label}' for {application_id} (Run {source_run_id}). This appends | f'rq_confirm_{source_run_id}' | Source mapped. See directly verified journeys above. |
| app/ui/views_review.py:1777 | button | Submit Human Underwriter Decision | f'rq_btn_submit_{source_run_id}' | Source mapped. See directly verified journeys above. |
| frontend/streamlit_app.py:82 | selectbox | Loan Category | — | Source mapped. See directly verified journeys above. |
| frontend/streamlit_app.py:97 | tabs | ['1-3. Intake & Documents', '4-5. Applicant & Eligibility', '6-7. Risk & Anomaly', '8-9. Recomm | — | Source mapped. See directly verified journeys above. |

## Continuation control

`Recover document reconciliation` in the Underwriter Review Queue is available through an authenticated Checker session while the API marks a reconciliation pending. The Scenario B AppTest signs in as Supervisor, opens the queue, clicks the control through the connected TestClient and checks that the durable operation completes and the button disappears. The original 150 call sites plus this button give 151 inventoried call sites. Browser-rendered checks remain postponed.

## Connected review filtering

AppTest authenticated an Underwriter, used name and status controls and verified the selected case. A thread outside the initial server queue result was also available via the thread-list compatibility path. A date window excluding that thread now yields no case selector. The existing inventory has 151 controls and gains behavioral evidence for these controls without a new widget. Browser screenshots and rendered-layout checks remain postponed.

## Integrated failure-path addition

Document Review supplementary reprocessing now exercises a failed submission and retry through connected AppTest. A simulated database claim failure produces the visible error without an internal error detail and leaves the manifest unchanged. A successful retry incorporates the document and removes the action for that evidence. Browser visual acceptance remains postponed. The connected provider and ledger verification covers backend state. Dedicated AppTest checks for provider degradation and budget-exhaustion presentation remain open.

## Connected provider presentation

Underwriting Results was exercised against the real API using mocked Gemini and Groq transports. Connected cases checked mixed-profile success with an exhausted call cap, structured-output rejection, timeout with unknown usage, a disabled provider and a missing credential. Refresh and repeated backend recovery left the application ledger and mock dispatch counts unchanged. The results distinguish advisory outcomes, known usage, pinned attribution and budget estimates. Browser visual acceptance and expanded invalid-session interactions remain open.

## Final offline connected controls

Connected AppTest exercised revocation, explicit logout, cache and draft cleanup, sign-in as a different user, the Portfolio view and Controls & Administration. A populated administrative run verified user-directory and integration status requests and the Portfolio analytics endpoints. Direct connected client tests covered filtered audit reviews and the reviewer actions. Separate AppTest checks verified the maintainable state helpers and the historical `frontend/streamlit_app.py` shell. The latter is the Stage 1 placeholder interface. The supported connected entry point is `app/main.py`. Browser-rendered visual acceptance remains deferred.
