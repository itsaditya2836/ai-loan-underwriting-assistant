# Scripts and configuration

All invocations used disposable data and offline execution. The localhost demo used separate loopback ports and a subprocess guard that blocks external destinations. Outputs from dataset generation, training and evaluation were confined to the test workspace.

| Entry point | Inputs and side effects | Phase 5 evidence | Disposition |
| --- | --- | --- | --- |
| `scripts/synthetic_demo.py` | `init`, `backend`, `frontend`, `verify` and `cases`. Initializes private synthetic storage and launches local services. | Help passed. Init, backend and frontend health, three cases and verification passed. Live Gemini argument unused. | Offline path verified |
| `scripts/demo_cases.py` | Synthetic workspace marker, local API, synthetic credentials and fixture/output directories. `--prepare` generates PDFs. | Help passed. Launcher exercised preparation and three localhost HTTP cases. | Offline path verified |
| `scripts/seed_demo_users.py` | Synthetic account provisioning into the configured database. Prints account names. | Help passed. Provisioned all four synthetic roles through init. | Offline path verified |
| `scripts/generate_synthetic_dataset.py` | Writes generated CSV, JSON and metadata under `data/synthetic_data`. | Normal invocation exited 0 on an isolated source copy. | Tested |
| `scripts/validate_dataset.py` | Reads synthetic dataset and reports contract validation. | Normal invocation exited 0. | Tested |
| `scripts/generate_documents.py` | Uses synthetic applicant JSON. Replaces per-cohort PDFs and emits a document CSV and ground truth JSON in the supplied or working directories. | Normal invocation exited 0. Evaluators and fixture regression exercised explicit alternate locations. | Tested |
| `scripts/train_risk_model.py` | Loads CSV and fits the contract-bound model. `--model-out` and `--metadata-out` write artifacts. | Trained against 100 synthetic records using explicit disposable model and metadata paths, exit 0. | Tested |
| `scripts/evaluate_risk_model.py` | Reads model and dataset in an isolated working directory and reports split-specific metrics. | Exit 0. Held-out balanced accuracy 0.9375 and CV training-split macro-F1 mean 0.9530. Metrics describe synthetic fixtures. | Tested |
| `scripts/evaluate_eligibility.py` | Loads synthetic fixtures and reports policy outcomes. | Normal invocation exited 0. | Tested |
| `scripts/evaluate_extraction.py` | Reads generated PDFs and synthetic ground truth, applies validation gates. | Normal invocation exited 0. | Tested |
| `scripts/evaluate_anomaly_detection.py` | Reads synthetic document and ground-truth cohorts to evaluate anomalies. | Normal invocation exited 0. | Tested |
| `scripts/evaluate_end_to_end.py` | Builds enrolled synthetic evidence, exercises 30 document-backed and 70 profile-only cases, writes a temporary audit database. | Exit 1 before repair and 0 afterward. All 30 audit writes and deterministic repetitions passed. Four safety probes passed. | Fixed and retested |
| `scripts/evaluate_orchestrator.py` | Builds enrolled evidence and runs legacy orchestration for 30 synthetic cases. | Exit 1 before repair and 0 afterward. | Fixed and retested |
| `scripts/evaluate_decisions.py` | Builds enrolled evidence and runs policy recommendations for 30 synthetic cases. | Exit 1 before repair and 0 afterward. | Fixed and retested |
| `scripts/reconcile_dossier.py` | Explicit DB and document paths, application and expected hashes. Apply requires administrator identity and provenance. | Help and `test_historical_enrollment_needs_explicit_hash_and_admin` passed, including dry-run, role rejection, apply and idempotency. | CLI help and underlying operation verified |
| `scripts/migrate_sqlite_to_postgres.py` | Requires explicit source and target URLs. Copies supported legacy application, review and auth records. | CLI help passed and disposable SQLite-to-SQLite migration tests passed. PostgreSQL runtime and full checkpoint/dossier/provider state transfer remain unverified. | Partially verified |

Sixteen executable scripts accounted for. Fifteen have evidence for at least one normal operation or its underlying implementation. The temporary evidence helper `scripts/synthetic_evaluation.py` is a library without a CLI. No project screenshot command was found. Existing screenshots were inventoried as historical artifacts.

| Configuration surface | Evidence | Open checks |
| --- | --- | --- |
| `pyproject.toml`, `requirements.txt` | Parsed TOML, Ruff, Black, dependency consistency and offline pytest. | Independent clean dependency installation was outside the offline run. |
| `.env.example`, `.env.production.example` | Inspected examples, defaults and production validation tests in `test_stage8_hardening.py`. Real environment file verified by digest only. | Deployment secret injection and externally hosted production environments. |
| `config/settings.py` and provider profiles | Legacy, Gemini-only, Groq-only and mixed config exercised in `test_phase3dd4_routing.py`. Invalid combinations, disabled routes, pinned checkpoint routes and mocked dispatch verified. | Live Groq and mixed-provider acceptance remain open. |
| `.streamlit/config.toml` | TOML parsed, generated isolated theme config used for localhost startup. | Visual and accessibility checks in a working browser. |
| `alembic.ini` | Fresh sequential upgrades, repeated head upgrade, supported empty recovery-schema downgrade and prohibited populated recovery-schema downgrade verified. | Original databases and sidecars were checked by digest. Actual PostgreSQL evaluation remains open. |

## Continuation checks

The demo launcher now verifies revision `0008_conflict_reconciliation`. The guarded localhost run completed initialization, both service health checks, all three cases and application/checkpoint SQLite verification. The operator reconciliation CLI gates writes while a case has pending workflow reconciliation. Run it against a current migrated database. A populated 0007 copy upgraded and retained its legacy ledger and thread, an empty 0008 journal downgraded and re-upgraded, and a populated 0008 journal blocked downgrade.

Five additional negative CLI checks passed in an empty disposable workspace. The demo rejected a non-demo directory, dossier apply required operator and provenance, the migration CLI required an explicit target, and training and PDF generation rejected missing inputs. The probes produced neither a database nor a trained model.

The latest continuation reran the guarded synthetic launcher on separate localhost ports at revision `0008_conflict_reconciliation`. Both services responded and all three case rehearsals passed. The launcher reported application and checkpoint SQLite integrity checks and zero foreign-key violations. The current migration suite also covers a populated 0007 upgrade and refusal to downgrade a populated reconciliation journal. PostgreSQL execution remains outside the verified SQLite scope.

A synthetic database URL passed through a mocked account store verified that the seed CLI prints only its engine type. A guarded SQLite CLI run created four accounts and skipped all four on replay. Production-mode provisioning was rejected before database creation. No actual PostgreSQL server was used.

## Integrated failure-path addition

The synthetic demo verifier exercised an invalid command, an invalid workspace location, missing initialization files, an absent checkpoint, a malformed checkpoint and two successful repeated verifications. The missing and malformed storage cases return a nonzero status without displaying the simulated credentials. The three guarded localhost synthetic cases separately exercised the real launcher and both SQLite stores.

## Callable continuation

The dossier CLI rejected a missing store and an apply request without an actor, without creating a database or publishing a file. The dataset contract checker accepted matching synthetic digest and split metadata, then rejected an overlapping split and a changed dataset. Model bytes were read from a disposable copy. Protected model and metadata bytes were verified against the original checksums.

## Final offline acceptance evidence

All supported entry points remain accounted for in the table. The fresh dataset validator confirmed 100 synthetic applicant records, 30 case ground truths and model metadata compatibility. It retained the known employment-duration plausibility warning for three synthetic records. A separate format and relationship check verified 115 retained PDFs and five intentionally absent PDFs. Both dotenv examples and the primary TOML files parsed. The maintained `app/processing` modules expose the same objects as the canonical document-processing package. The final guarded demo exercised initialization and verification at revision 0008.

The model training evidence remains the earlier fit on disposable outputs. SQLite migrations and the isolated legacy copy behavior establish the observed persistence scope. PostgreSQL runtime validation remains deferred.
