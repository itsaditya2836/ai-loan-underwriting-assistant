# Phase 3D-C3 — Supervised live Gemini discrepancy validation

**Recorded 7 December 2026, Asia/Kolkata**

**PASS on supervised synthetic revalidation.** The user manually ran the revised discrepancy harness with the primary Gemini credential, using `gemini-3.1-flash-lite` as both the requested and returned model. The synthetic applicant declared INR 85,000 in monthly income and the extracted payslip showed INR 45,000. The run used a disposable workflow database, checkpoint store and synthetic dossier. It reached mandatory human review without authorizing loan execution. [Harness readiness](phase3d_c3_discrepancy_readiness_report.md)

## First discrepancy run — FAIL

The original execution made six physical requests and received six HTTP 200 responses. Four responses validated and settled. Verification and Credit Risk returned `MAX_TOKENS`, were rejected as truncated, and retained failed reservations. Estimated cost was USD 0.003589, with zero open reservations. Pytest reported **1 failed in 10.31 seconds**. That outcome remains part of the record. Subsequent offline remediation made the two prompts more concise and increased their caps from 450 to 650 and from 400 to 600 respectively. [Failure and remediation report](phase3d_c3_output_budget_remediation_report.md)

## Revised discrepancy run — PASS

All six physical requests returned HTTP 200 and `STOP`. All six responses passed structured JSON and Pydantic validation and all six reservations settled. There were no degraded specialists, fallback calls or truncated outputs. The run confirmed the parallel specialist checkpoint and mandatory human-review interrupt. All 44 explicit evidence citations resolved, with zero outside-prompt citations. Pytest reported **1 passed in 12.35 seconds**.

| Specialist | Input tokens | Output tokens | Total tokens | Latency (ms) | Estimated USD |
| --- | ---: | ---: | ---: | ---: | ---: |
| Extraction Evaluation | 335 | 136 | 471 | 1794.03 | 0.00028775 |
| Verification | 390 | 430 | 820 | 1998.94 | 0.0007425 |
| Fraud Investigation | 333 | 322 | 655 | 3837.23 | 0.00056625 |
| Financial Analysis | 333 | 213 | 546 | 2039.96 | 0.00040275 |
| Credit Risk | 526 | 356 | 882 | 2016.37 | 0.0006655 |
| Underwriting Decision | 466 | 381 | 847 | 2100.62 | 0.000688 |
| **Total** | **2383** | **1838** | **4221** | — | **0.00335275** |

Verification completed its first valid live structured response under the revised 650-token cap. Credit Risk completed under the revised 600-token cap. The aggregate is the ledger's estimated settled cost from provider-reported usage. Actual provider billing remains unverified.

## Scope of evidence

The earlier Phase 3D-C2 complete-case validation and the revised Phase 3D-C3 discrepancy validation are separate successes. The initial complete-case Extraction Evaluation response failed local validation for an undetermined reason. The successful isolated diagnostic and later workflow runs do not establish that earlier cause. [Complete-case history](phase3d_c2_live_workflow_validation_report.md) · [Credential and workflow safeguards](phase3d_c1_workflow_readiness_report.md)

These supervised synthetic runs establish results for the tested fixtures and configuration. Production readiness and reliability across future responses remain unverified. Durable recovery from the upload publication and database commit interruption window remains Phase 3E work. [Upload integrity report](phase3d_a1_upload_integrity_report.md)
