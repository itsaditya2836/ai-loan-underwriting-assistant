# Model and methodology

## Synthetic data and prediction target

The generator uses seed 42 to create 100 synthetic profiles and metadata for 30 document packages. The class distribution is 30 low risk, 30 medium risk, 20 high risk and 20 borderline. The PDF generator supplies controlled documentary evidence, which supports document and workflow evaluation separately from the structured risk-classification dataset. The target is the generated `profile_category` mapped to `LOW`, `MEDIUM`, `HIGH` and `BORDERLINE`. No real defaults, repayment outcomes or bank populations enter this target. Because profile inputs are generated conditional on a synthetic category, good split performance can reflect those generation rules. [Dataset metadata](../data/synthetic_data/dataset_metadata.json) · [Profile generator](../scripts/generate_synthetic_dataset.py) · [PDF generator](../scripts/generate_documents.py) · [Target mapping](../app/risk/risk_model.py)

## Feature contract

Training and inference use the same ordered, 15-feature `risk_features_v2` contract. Core fields have domain and missing-value rules, with genuinely missing optional numeric values handled by defined zero or fitted median policies. An ID, name, gender and target label are not input features. The accepted applicant credit score uses a bureau-style 300–900 input scale. It is separate from the model estimate on 0–100. Connected Case A–C used an input of 760 and produced a model score of 49.7. [Feature contract](../app/risk/feature_contract.py) · [Model metadata](../models/risk_model_metadata.json) · [Case evidence](TESTING_AND_EVALUATION.md#synthetic-demonstration-outcomes)

| Order | Feature | Meaning or calculation |
| ---: | --- | --- |
| 1 | `age` | Applicant age in years. |
| 2 | `employment_years` | Employment or business duration. |
| 3 | `monthly_income` | Monthly income in the supplied assessment profile. In the declared baseline case, this is the declared value. |
| 4 | `existing_emi` | Ongoing monthly debt payments. |
| 5 | `loan_amount` | Requested principal. |
| 6 | `loan_tenure` | Months requested for repayment. |
| 7 | `credit_score` | Supplied bureau-style score. |
| 8 | `bank_balance` | Bank balance from the input profile. |
| 9 | `monthly_expenses` | Monthly expenses. |
| 10 | `number_of_dependents` | Financial dependents. |
| 11 | `estimated_new_emi` | Amortized monthly payment at the prototype default annual rate of 10.5%. |
| 12 | `dti_ratio` | 100 × (existing EMI + new EMI) ÷ monthly income. |
| 13 | `loan_to_income_ratio` | Requested principal ÷ annualized income. |
| 14 | `net_disposable_income` | Monthly income less both EMI amounts and monthly expenses, when available. |
| 15 | `is_salaried` | Employment category encoded as 1 for salaried and 0 for a known other category. |

For principal (P), monthly rate (r), and (n) months, EMI is (P r (1+r)^n / ((1+r)^n - 1)). At zero rate it is (P/n). Financial Analysis retains declared DTI as the authoritative baseline and records stressed DTI separately when usable documentary salary diverges. A conflicting payslip can change the stressed scenario without replacing declared input or automatically changing the Random Forest score. [EMI and transformations](../app/risk/feature_contract.py) · [Financial Analysis](../app/agents/financial_agent.py)

## Training, evaluation and inference

The recorded run uses a stratified 80/20 split with random state 42 and disjoint applicant IDs. Five-fold stratified cross-validation fits an imputer and forest inside the training folds. Final fitting uses the 80 training profiles only, then evaluates the 20 held-out records. The pipeline is `SimpleImputer(strategy="median")` and `RandomForestClassifier` with 50 trees, maximum depth 5 and minimum split size 2. The artifact is loaded from trusted local Joblib storage. The model wrapper checks feature count and names and validates compatible contract version and feature ordering in the paired metadata. As Joblib deserialization assumes a trusted source, only the reviewed artifact and matching metadata should be loaded. [Training source](../scripts/train_risk_model.py) · [Inference wrapper](../app/risk/risk_model.py) · [Recorded artifact metadata](../models/risk_model_metadata.json)

| Metric | Recorded synthetic result |
| --- | --- |
| Training-only five-fold CV accuracy | 96.25% mean, 3.06 percentage points standard deviation. |
| Held-out accuracy | 95% (19 of 20). |
| Held-out balanced accuracy / macro-F1 | 93.75% / 0.9365. |
| Held-out support | 4 Borderline, 4 High, 6 Low and 6 Medium. One High case was classified Borderline. |
| Performance on real loans, empirical default calibration and real-population fairness | Unavailable. |

The synthetic class comes from the estimator’s predicted class. The reported score is the probability-weighted severity using weights 15 for Low, 45 for Medium, 65 for Borderline and 90 for High. It is rounded and bounded to the 0–100 range. Class and score are distinct outputs. The legacy helper named `predict_default_probability` scales that score to 0–1 and is not a calibrated estimate of default. Global forest feature importance summarizes model-wide splitting behavior. It provides neither the contribution of a feature to one prediction nor causal evidence about the applicant. No retraining or artifact replacement occurred during documentation.

**Per-applicant explanations (audit F-19).** Each assessment now also reports local attributions: for every feature, the score change when that one feature is set to its training median with the others held fixed. These differ between applicants, unlike global importance, and the UI labels the two separately. Derived features (DTI, disposable income) are scored one at a time, so they can share credit; read them as local sensitivities, not an additive SHAP split. Counterfactuals move one declared input (credit score, income or existing EMI) in fixed steps and report the nearest value that changes the tier, for example "LOW would become MEDIUM if credit_score were 750".

**Documentary basis (audit F-20).** The same model also scores a copy of the profile with document values substituted (lowest documentary income, higher of declared and documented EMI, lowest documentary closing balance). The declared score stays authoritative. The documentary score, the substituted fields and the delta are shown to the reviewer, and a worse documentary tier sends the risk stage to review.

**Evaluation (audit F-18).** `scripts/benchmark_risk_models.py` reports repeated stratified cross-validation with 95% bootstrap intervals for the Random Forest and three baselines (majority class, a credit-score-only tree, logistic regression), on the v1 data and on a 3,000-row fresh synthetic cohort, plus the shipped model scored on that cohort. See [the benchmark](reports/model_evaluation/BENCHMARK.md). The Random Forest remains the production model. [Score implementation](../app/risk/risk_model.py) · [Independent read-only reevaluation](reports/phase-3e/phase3e_a_comprehensive_technical_audit_report.md#5-deterministic-underwriting-and-machine-learning) · [Historical model report](stages/STAGE_5_RISK_ASSESSMENT.md)
