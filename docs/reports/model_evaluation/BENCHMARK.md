# Risk model benchmark (audit F-18)

Generated 2026-12-08 by `scripts/benchmark_risk_models.py`. Do not edit by hand; rerun the script.

> Synthetic data. Labels are the generator's profile categories, not observed defaults (audit F-04): scores measure recovery of the generator's labelling rule, not real-world credit performance.

Cells show the mean over folds with a 95% percentile-bootstrap interval of that mean.

## v1 dataset (100 rows, 5-fold x 10 repeats)

| Model | Accuracy | Balanced accuracy | Macro F1 | Recall (HIGH) |
|---|---|---|---|---|
| majority_class | 0.300 [0.300, 0.300] | 0.250 [0.250, 0.250] | 0.115 [0.115, 0.115] | 0.000 [0.000, 0.000] |
| credit_score_tree_depth3 | 0.963 [0.953, 0.973] | 0.961 [0.950, 0.972] | 0.960 [0.949, 0.971] | 0.950 [0.920, 0.975] |
| logistic_regression | 0.856 [0.835, 0.875] | 0.853 [0.832, 0.873] | 0.850 [0.827, 0.870] | 0.890 [0.845, 0.930] |
| random_forest_shipped_config | 0.969 [0.960, 0.978] | 0.965 [0.954, 0.975] | 0.964 [0.953, 0.974] | 0.905 [0.865, 0.940] |

## Evaluation cohort (3000 rows, seed 2026, 5-fold x 10 repeats)

| Model | Accuracy | Balanced accuracy | Macro F1 | Recall (HIGH) |
|---|---|---|---|---|
| majority_class | 0.300 [0.300, 0.300] | 0.250 [0.250, 0.250] | 0.115 [0.115, 0.115] | 0.000 [0.000, 0.000] |
| credit_score_tree_depth3 | 0.982 [0.981, 0.983] | 0.978 [0.976, 0.979] | 0.977 [0.976, 0.979] | 0.910 [0.905, 0.916] |
| logistic_regression | 0.975 [0.974, 0.976] | 0.974 [0.973, 0.976] | 0.974 [0.972, 0.975] | 0.960 [0.956, 0.964] |
| random_forest_shipped_config | 0.992 [0.991, 0.993] | 0.991 [0.989, 0.992] | 0.991 [0.989, 0.992] | 0.963 [0.957, 0.967] |

## Shipped model on the fresh cohort

`risk_model_rf_v2` (trained on the 100-row v1 set), scored on 3000 unseen rows, 95% row-bootstrap intervals:

| Metric | Value | 95% CI |
|---|---|---|
| accuracy | 0.930 | [0.922, 0.938] |
| balanced_accuracy | 0.916 | [0.907, 0.925] |
| f1_macro | 0.915 | [0.905, 0.925] |
| recall_HIGH | 0.715 | [0.679, 0.752] |

## Monotonicity probe

Raising only the credit score by 25 points raised the shipped model's risk score for 0 of 300 applicants (0.0%). A monotone model would show 0; any positive share is a known limitation.

## Reading the results

- If the credit-score-only tree matches the Random Forest, the forest is mostly recovering the generator's credit-score bands (audit F-04).
- The Random Forest stays the production model; this report is evidence, not a model swap.
