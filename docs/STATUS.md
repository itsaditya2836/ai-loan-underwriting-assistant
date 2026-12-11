# Project status

Generated 2026-12-11 at commit `45ded5c` by `scripts/project_status.py`. This page is the single source for the figures below; other documents link here instead of repeating them. Do not edit by hand.

| Item | Value |
|---|---|
| Tests collected | 1099 |
| Offline suite result | 1090 passed, 9 skipped, 0 failed (offline, providers disabled) |
| Tracked Python files | 250 |
| Alembic head | `0008_conflict_reconciliation` |
| Alembic vs runtime schema | match |
| Risk model | `risk_model_rf_v2`, RandomForestClassifier, SHA-256 `97e7fde4d323…` (checked at load) |
| Training data | 100 synthetic rows (80 train / 20 test) |
| Held-out metrics (20 rows) | accuracy 0.95, balanced accuracy 0.9375, macro F1 0.9365 |
| Shipped model on 3000 fresh synthetic rows | accuracy 0.9303 (95% CI 0.9217–0.9383), HIGH recall 0.715 |
| Same RF configuration, repeated CV on that cohort | accuracy 0.9924 (95% CI 0.9914–0.9933) |
| Screenshots | Stale: screenshots last changed 2026-12-08, UI code last changed 2026-12-11. They show an earlier interface and must be recaptured before use. |

Notes:

- All model figures are on synthetic data whose labels are generator categories, not observed defaults. Full tables: [model benchmark](reports/model_evaluation/BENCHMARK.md).
- The credit score is self-declared on both the form and the documents; no bureau value is fetched. Rules and the UI label it that way.
- Historical reports under `docs/reports/` and `docs/quality_assurance/` record the counts of their own date and are not updated.
