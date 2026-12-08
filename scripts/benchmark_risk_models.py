"""Robust evaluation of the credit-risk model (audit F-18).

The shipped model was trained on 100 synthetic rows and tested on 20, so its
reported 95% accuracy has a very wide uncertainty band. This script adds the
evidence an examiner expects, without changing the shipped model or the v1
dataset:

1. Repeated stratified cross-validation (5 folds x 10 repeats) on the v1
   dataset and on a larger evaluation cohort (default 3,000 rows) drawn from
   the same generator with a separate seed, held only in memory.
2. Baselines next to the Random Forest: majority class, a credit-score-only
   depth-3 tree and logistic regression.
3. 95% confidence intervals: a percentile bootstrap of the mean fold score.
4. Per-class recall for HIGH, the class that matters most for a lender.
5. External check: the shipped ``models/risk_model.joblib`` scored on the
   fresh cohort, with a row-level bootstrap CI.
6. A monotonicity probe: how often raising only the credit score raises the
   shipped model's risk score.

Caveat, kept in every output: labels are the generator's profile categories,
not observed defaults (audit F-04), so this measures how well each model
recovers the generator's labelling rule.

Usage:
    python scripts/benchmark_risk_models.py [--cohort-size 3000] [--seed 2026]
        [--json-out docs/reports/model_evaluation/benchmark.json]
        [--md-out docs/reports/model_evaluation/BENCHMARK.md]
"""

from __future__ import annotations

import argparse
import json
import os
import random
import sys
from datetime import datetime, timezone
from typing import Any, Dict, List, Tuple

import numpy as np
import pandas as pd
from sklearn.base import BaseEstimator, TransformerMixin, clone
from sklearn.dummy import DummyClassifier
from sklearn.impute import SimpleImputer
from sklearn.linear_model import LogisticRegression
from sklearn.metrics import (
    accuracy_score,
    balanced_accuracy_score,
    f1_score,
    recall_score,
)
from sklearn.model_selection import RepeatedStratifiedKFold
from sklearn.pipeline import Pipeline
from sklearn.preprocessing import StandardScaler
from sklearn.tree import DecisionTreeClassifier

PROJECT_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if PROJECT_ROOT not in sys.path:
    sys.path.insert(0, PROJECT_ROOT)
SCRIPTS_DIR = os.path.join(PROJECT_ROOT, "scripts")
if SCRIPTS_DIR not in sys.path:
    sys.path.insert(0, SCRIPTS_DIR)

from generate_synthetic_dataset import generate_applicant_profile  # noqa: E402
from train_risk_model import (  # noqa: E402
    build_training_pipeline,
    load_and_validate_training_dataset,
)

from app.risk.feature_contract import RISK_FEATURE_CONTRACT  # noqa: E402
from app.risk.risk_model import TARGET_MAP, MLRiskModel  # noqa: E402

OUT_DIR = os.path.join(PROJECT_ROOT, "docs", "reports", "model_evaluation")
CATEGORY_MIX = (
    ("LOW_RISK", 0.30),
    ("MEDIUM_RISK", 0.30),
    ("HIGH_RISK", 0.20),
    ("BORDERLINE", 0.20),
)
METRICS = ("accuracy", "balanced_accuracy", "f1_macro", "recall_HIGH")
CAVEAT = (
    "Synthetic data. Labels are the generator's profile categories, not observed "
    "defaults (audit F-04): scores measure recovery of the generator's labelling "
    "rule, not real-world credit performance."
)


def make_cohort(size: int, seed: int) -> Tuple[pd.DataFrame, pd.Series]:
    """Fresh applicants from the v1 generator with a separate seed (in memory)."""
    rng = random.Random(seed)
    cats: List[str] = []
    for cat, share in CATEGORY_MIX:
        cats += [cat] * int(round(size * share))
    cats = cats[:size]
    rng.shuffle(cats)
    rows = [
        generate_applicant_profile(f"EVAL{i:05d}", f"Eval Applicant {i}", cat, rng)
        for i, cat in enumerate(cats)
    ]
    X = RISK_FEATURE_CONTRACT.to_dataframe(
        [RISK_FEATURE_CONTRACT.extract(r) for r in rows]
    )
    y = pd.Series([TARGET_MAP[r["profile_category"]] for r in rows])
    return X, y


def candidate_models(random_state: int) -> Dict[str, Any]:
    credit_idx = RISK_FEATURE_CONTRACT.feature_names.index("credit_score")
    return {
        "majority_class": Pipeline(
            [
                ("imputer", SimpleImputer(strategy="median")),
                ("classifier", DummyClassifier(strategy="most_frequent")),
            ]
        ),
        "credit_score_tree_depth3": Pipeline(
            [
                ("imputer", SimpleImputer(strategy="median")),
                (
                    "select",
                    _ColumnSelector(credit_idx),
                ),
                (
                    "classifier",
                    DecisionTreeClassifier(max_depth=3, random_state=random_state),
                ),
            ]
        ),
        "logistic_regression": Pipeline(
            [
                ("imputer", SimpleImputer(strategy="median")),
                ("scale", StandardScaler()),
                (
                    "classifier",
                    LogisticRegression(max_iter=2000, random_state=random_state),
                ),
            ]
        ),
        "random_forest_shipped_config": build_training_pipeline(random_state),
    }


class _ColumnSelector(BaseEstimator, TransformerMixin):
    """Keep one column (the credit score) for the single-feature baseline."""

    def __init__(self, index: int = 0) -> None:
        self.index = index

    def fit(self, X: Any, y: Any = None) -> "_ColumnSelector":
        return self

    def transform(self, X: Any) -> Any:
        return np.asarray(X)[:, [self.index]]


def score(y_true: Any, y_pred: Any) -> Dict[str, float]:
    return {
        "accuracy": accuracy_score(y_true, y_pred),
        "balanced_accuracy": balanced_accuracy_score(y_true, y_pred),
        "f1_macro": f1_score(y_true, y_pred, average="macro", zero_division=0),
        "recall_HIGH": recall_score(
            y_true, y_pred, labels=["HIGH"], average="macro", zero_division=0
        ),
    }


def bootstrap_ci(
    values: List[float], rng: np.random.Generator, n_boot: int = 2000
) -> Tuple[float, float]:
    arr = np.asarray(values, dtype=float)
    means = rng.choice(arr, size=(n_boot, arr.size), replace=True).mean(axis=1)
    lo, hi = np.percentile(means, [2.5, 97.5])
    return float(lo), float(hi)


def summarize(per_fold: List[Dict[str, float]], rng: np.random.Generator) -> Dict:
    out: Dict[str, Any] = {}
    for m in METRICS:
        vals = [f[m] for f in per_fold]
        lo, hi = bootstrap_ci(vals, rng)
        out[m] = {
            "mean": round(float(np.mean(vals)), 4),
            "std": round(float(np.std(vals, ddof=1)), 4),
            "ci95": [round(lo, 4), round(hi, 4)],
        }
    return out


def repeated_cv(
    X: pd.DataFrame, y: pd.Series, random_state: int, repeats: int
) -> Dict[str, Any]:
    cv = RepeatedStratifiedKFold(
        n_splits=5, n_repeats=repeats, random_state=random_state
    )
    rng = np.random.default_rng(random_state)
    results: Dict[str, Any] = {}
    for name, model in candidate_models(random_state).items():
        folds: List[Dict[str, float]] = []
        for train_idx, test_idx in cv.split(X, y):
            fitted = clone(model).fit(X.iloc[train_idx], y.iloc[train_idx])
            folds.append(score(y.iloc[test_idx], fitted.predict(X.iloc[test_idx])))
        results[name] = summarize(folds, rng)
        results[name]["folds"] = len(folds)
    return results


def external_check(X: pd.DataFrame, y: pd.Series, random_state: int) -> Dict[str, Any]:
    """The shipped artifact (trained on v1) scored on the fresh cohort."""
    model = MLRiskModel()
    pred = model.model.predict(X)
    rng = np.random.default_rng(random_state)
    point = score(y, pred)
    y_arr, p_arr = np.asarray(y), np.asarray(pred)
    boots: Dict[str, List[float]] = {m: [] for m in METRICS}
    for _ in range(1000):
        idx = rng.integers(0, len(y_arr), len(y_arr))
        for m, v in score(y_arr[idx], p_arr[idx]).items():
            boots[m].append(v)
    return {
        "model_version": model.model_version,
        "rows": int(len(y)),
        **{
            m: {
                "value": round(float(point[m]), 4),
                "ci95": [
                    round(float(np.percentile(boots[m], 2.5)), 4),
                    round(float(np.percentile(boots[m], 97.5)), 4),
                ],
            }
            for m in METRICS
        },
    }


def monotonicity_probe(X: pd.DataFrame, sample: int = 300) -> Dict[str, Any]:
    """Share of +25-point credit-score steps that raise the shipped risk score."""
    model = MLRiskModel()
    rows = X.head(sample).copy()
    raised = rows.copy()
    raised["credit_score"] = np.minimum(raised["credit_score"] + 25, 900)
    base = np.asarray(model._score_matrix(rows))
    up = np.asarray(model._score_matrix(raised))
    worse = int((up > base + 1e-9).sum())
    return {
        "rows": int(len(rows)),
        "credit_score_step": 25,
        "risk_rose_when_credit_score_rose": worse,
        "share": round(worse / max(len(rows), 1), 4),
        "note": "A monotone model would show 0; any positive share is a known limitation.",
    }


def render_markdown(report: Dict[str, Any]) -> str:
    def table(results: Dict[str, Any]) -> List[str]:
        lines = [
            "| Model | Accuracy | Balanced accuracy | Macro F1 | Recall (HIGH) |",
            "|---|---|---|---|---|",
        ]
        for name, res in results.items():
            cells = [
                f"{res[m]['mean']:.3f} [{res[m]['ci95'][0]:.3f}, {res[m]['ci95'][1]:.3f}]"
                for m in METRICS
            ]
            lines.append(f"| {name} | " + " | ".join(cells) + " |")
        return lines

    ext = report["external_check"]
    mono = report["monotonicity_probe"]
    out = [
        "# Risk model benchmark (audit F-18)",
        "",
        f"Generated {report['generated_at']} by `scripts/benchmark_risk_models.py`. "
        "Do not edit by hand; rerun the script.",
        "",
        f"> {CAVEAT}",
        "",
        "Cells show the mean over folds with a 95% percentile-bootstrap interval of that mean.",
        "",
        f"## v1 dataset ({report['v1']['rows']} rows, 5-fold x {report['repeats']} repeats)",
        "",
        *table(report["v1"]["results"]),
        "",
        f"## Evaluation cohort ({report['cohort']['rows']} rows, seed {report['cohort']['seed']}, "
        f"5-fold x {report['repeats']} repeats)",
        "",
        *table(report["cohort"]["results"]),
        "",
        "## Shipped model on the fresh cohort",
        "",
        f"`{ext['model_version']}` (trained on the 100-row v1 set), scored on {ext['rows']} unseen rows, "
        "95% row-bootstrap intervals:",
        "",
        "| Metric | Value | 95% CI |",
        "|---|---|---|",
        *[
            f"| {m} | {ext[m]['value']:.3f} | [{ext[m]['ci95'][0]:.3f}, {ext[m]['ci95'][1]:.3f}] |"
            for m in METRICS
        ],
        "",
        "## Monotonicity probe",
        "",
        f"Raising only the credit score by {mono['credit_score_step']} points raised the shipped "
        f"model's risk score for {mono['risk_rose_when_credit_score_rose']} of {mono['rows']} "
        f"applicants ({mono['share']:.1%}). {mono['note']}",
        "",
        "## Reading the results",
        "",
        "- If the credit-score-only tree matches the Random Forest, the forest is mostly "
        "recovering the generator's credit-score bands (audit F-04).",
        "- The Random Forest stays the production model; this report is evidence, not a model swap.",
        "",
    ]
    return "\n".join(out)


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--cohort-size", type=int, default=3000)
    parser.add_argument("--seed", type=int, default=2026)
    parser.add_argument("--repeats", type=int, default=10)
    parser.add_argument("--random-state", type=int, default=42)
    parser.add_argument("--json-out", default=os.path.join(OUT_DIR, "benchmark.json"))
    parser.add_argument("--md-out", default=os.path.join(OUT_DIR, "BENCHMARK.md"))
    args = parser.parse_args()

    _, X_v1, y_v1, _ = load_and_validate_training_dataset()
    X_c, y_c = make_cohort(args.cohort_size, args.seed)

    report = {
        "generated_at": datetime.now(timezone.utc).strftime("%Y-%m-%d"),
        "caveat": CAVEAT,
        "repeats": args.repeats,
        "v1": {
            "rows": int(len(y_v1)),
            "results": repeated_cv(X_v1, y_v1, args.random_state, args.repeats),
        },
        "cohort": {
            "rows": int(len(y_c)),
            "seed": args.seed,
            "class_counts": {k: int(v) for k, v in y_c.value_counts().items()},
            "results": repeated_cv(X_c, y_c, args.random_state, args.repeats),
        },
        "external_check": external_check(X_c, y_c, args.random_state),
        "monotonicity_probe": monotonicity_probe(X_c),
    }

    os.makedirs(os.path.dirname(args.json_out), exist_ok=True)
    with open(args.json_out, "w", encoding="utf-8") as fh:
        json.dump(report, fh, indent=2)
        fh.write("\n")
    with open(args.md_out, "w", encoding="utf-8") as fh:
        fh.write(render_markdown(report))
    print(render_markdown(report))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
