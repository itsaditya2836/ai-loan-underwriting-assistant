"""Machine-Learning Risk Assessment Model Wrapper.

Loads a trained scikit-learn Pipeline artifact, enforces the authoritative
RiskFeatureContract at inference time, validates artifact/metadata compatibility,
and produces deterministic risk scores, RiskLevel tiers, and class probabilities.
"""

import hashlib
import json
import os
from typing import Any, Dict, List, Mapping, Optional, Tuple, Union

import joblib

from app.risk.feature_contract import (
    RISK_FEATURE_CONTRACT,
    FeatureValidationError,
    RiskFeatureContract,
)
from app.schemas.applicant import Applicant, DocumentPackageResult, RiskLevel
from app.utils.helpers import get_logger

logger = get_logger(__name__)

DEFAULT_MODEL_PATH = "models/risk_model.joblib"
DEFAULT_METADATA_PATH = "models/risk_model_metadata.json"
DATASET_PATH = "data/synthetic_data/applicants.csv"

# Target risk level mapping
TARGET_MAP = {
    "LOW_RISK": RiskLevel.LOW.value,
    "MEDIUM_RISK": RiskLevel.MEDIUM.value,
    "HIGH_RISK": RiskLevel.HIGH.value,
    "BORDERLINE": RiskLevel.BORDERLINE.value,
}

# Continuous severity score assigned to each tier for weighted expectation
TIER_SEVERITY_WEIGHTS = {
    RiskLevel.LOW.value: 15.0,
    RiskLevel.MEDIUM.value: 45.0,
    RiskLevel.BORDERLINE.value: 65.0,
    RiskLevel.HIGH.value: 90.0,
}


class RiskModelError(RuntimeError):
    """Base exception for ML risk model loading and inference errors."""


class RiskModelLoadError(FileNotFoundError, RiskModelError):
    """Raised when the ML risk model artifact is missing or cannot be loaded."""


class RiskModelContractError(ValueError, RiskModelError):
    """Raised when a loaded model or metadata does not match the feature contract."""


class RiskModelIntegrityError(RiskModelLoadError):
    """Raised when the model artifact's SHA-256 does not match its metadata."""


def compute_artifact_sha256(path: str) -> str:
    """Return the hex SHA-256 digest of a file, read in chunks."""
    digest = hashlib.sha256()
    with open(path, "rb") as handle:
        for chunk in iter(lambda: handle.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


class MLRiskModel:
    """Predictive machine-learning model wrapper for synthetic risk profile classification."""

    def __init__(
        self,
        model_path: str = DEFAULT_MODEL_PATH,
        metadata_path: str = DEFAULT_METADATA_PATH,
        feature_contract: Optional[RiskFeatureContract] = None,
        random_state: int = 42,
    ) -> None:
        """Initialize the ML risk model by loading and validating saved artifacts."""
        self.model_path = model_path
        self.metadata_path = metadata_path
        self.feature_contract = feature_contract or RISK_FEATURE_CONTRACT
        self.random_state = random_state
        self.model: Any = None
        self.feature_names: List[str] = list(self.feature_contract.feature_names)
        self.feature_importances: Dict[str, float] = {}
        self.model_version: str = "risk_model_rf_v2"
        self.metadata: Dict[str, Any] = {}

        self._load_and_validate_model()

    def _load_and_validate_model(self) -> None:
        """Load trained model and metadata from disk, enforcing feature contract."""
        if not os.path.exists(self.model_path):
            raise RiskModelLoadError(
                f"ML risk model artifact not found at '{self.model_path}'. "
                "Run 'python scripts/train_risk_model.py' to generate it."
            )

        # Verify artifact integrity before unpickling: joblib.load executes
        # pickle code, so only a byte-identical, versioned artifact is loaded.
        self._verify_artifact_integrity()

        try:
            loaded = joblib.load(self.model_path)
        except Exception as exc:
            raise RiskModelLoadError(
                f"Failed to load ML risk model artifact from '{self.model_path}': {exc}"
            ) from exc

        if not (
            hasattr(loaded, "predict")
            and hasattr(loaded, "predict_proba")
            and hasattr(loaded, "classes_")
        ):
            raise RiskModelContractError(
                f"Loaded artifact at '{self.model_path}' does not implement predict/predict_proba/classes_."
            )

        # Verify model's expected feature names & exact order against contract
        model_features = list(getattr(loaded, "feature_names_in_", []))
        if model_features != self.feature_contract.feature_names:
            raise RiskModelContractError(
                f"Model feature contract mismatch for '{self.model_path}': "
                f"model expects {model_features}, contract defines {self.feature_contract.feature_names}."
            )

        # Load and validate metadata if present
        if self.metadata_path and os.path.exists(self.metadata_path):
            try:
                with open(self.metadata_path, "r", encoding="utf-8") as f:
                    meta = json.load(f)
            except Exception as exc:
                raise RiskModelLoadError(
                    f"Failed to read model metadata at '{self.metadata_path}': {exc}"
                ) from exc

            meta_features = meta.get("feature_names")
            if (
                meta_features is not None
                and list(meta_features) != self.feature_contract.feature_names
            ):
                raise RiskModelContractError(
                    f"Metadata feature mismatch in '{self.metadata_path}': "
                    f"{meta_features} != {self.feature_contract.feature_names}."
                )

            meta_contract_ver = meta.get("feature_contract_version")
            if (
                meta_contract_ver is not None
                and meta_contract_ver != self.feature_contract.version
            ):
                raise RiskModelContractError(
                    f"Metadata feature contract version mismatch in '{self.metadata_path}': "
                    f"'{meta_contract_ver}' != '{self.feature_contract.version}'."
                )

            self.metadata = meta
            self.model_version = str(meta.get("model_version", self.model_version))
            self.feature_importances = dict(meta.get("feature_importances", {}))

        self.model = loaded

        # Extract feature importances directly from Pipeline estimator if not cached in metadata
        estimator = (
            loaded.named_steps["classifier"]
            if hasattr(loaded, "named_steps") and "classifier" in loaded.named_steps
            else loaded
        )
        if not self.feature_importances and hasattr(estimator, "feature_importances_"):
            self.feature_importances = {
                feat: round(float(imp), 4)
                for feat, imp in zip(self.feature_names, estimator.feature_importances_)
            }

        logger.info(
            "Loaded ML risk model '%s' (%s) matching contract '%s'.",
            self.model_version,
            self.model_path,
            self.feature_contract.version,
        )

    def _verify_artifact_integrity(self) -> None:
        """Check the artifact's SHA-256 against ``artifact_sha256`` in metadata.

        Metadata written by ``scripts/train_risk_model.py`` records the digest.
        Older metadata without the field is accepted with a warning.
        """
        if not (self.metadata_path and os.path.exists(self.metadata_path)):
            return
        try:
            with open(self.metadata_path, "r", encoding="utf-8") as f:
                expected = json.load(f).get("artifact_sha256")
        except Exception as exc:
            raise RiskModelLoadError(
                f"Failed to read model metadata at '{self.metadata_path}': {exc}"
            ) from exc
        if not expected:
            logger.warning(
                "Model metadata '%s' has no artifact_sha256; integrity not verified.",
                self.metadata_path,
            )
            return
        actual = compute_artifact_sha256(self.model_path)
        if actual != str(expected).lower():
            raise RiskModelIntegrityError(
                f"ML risk model artifact '{self.model_path}' failed SHA-256 "
                f"verification (expected {expected}, got {actual}). Retrain with "
                "'python scripts/train_risk_model.py' or restore the versioned file."
            )

    def predict_risk(
        self, target: Union[Applicant, DocumentPackageResult, Mapping[str, Any]]
    ) -> Tuple[float, RiskLevel, Dict[str, float]]:
        """Predict risk score, RiskLevel, and class probabilities for an applicant."""
        if self.model is None:
            raise RiskModelLoadError("ML risk model is not loaded.")

        features = self.feature_contract.extract(target)
        X_vec = self.feature_contract.to_dataframe([features])

        try:
            probs = self.model.predict_proba(X_vec)[0]
            classes = list(self.model.classes_)
            predicted_class = str(self.model.predict(X_vec)[0])
        except Exception as exc:
            raise RiskModelError(f"ML risk model inference failed: {exc}") from exc

        prob_dict = {str(cls_name): float(p) for cls_name, p in zip(classes, probs)}

        exp_score = sum(
            prob_dict.get(tier, 0.0) * TIER_SEVERITY_WEIGHTS.get(tier, 50.0)
            for tier in TIER_SEVERITY_WEIGHTS
        )
        risk_score = round(min(max(exp_score, 0.0), 100.0), 2)
        category = RiskLevel(predicted_class)

        return risk_score, category, prob_dict

    def predict_default_probability(
        self, applicant: Union[Applicant, Mapping[str, Any]]
    ) -> float:
        """Legacy helper: Predict estimated high-risk likelihood (0.0 to 1.0).

        Note: Represents synthetic modeled risk level, not empirical default rate.
        """
        score, _, _ = self.predict_risk(applicant)
        return round(score / 100.0, 4)

    def _score_matrix(self, X_vec: Any) -> List[float]:
        """Probability-weighted severity score for each row of ``X_vec``."""
        probs = self.model.predict_proba(X_vec)
        classes = [str(c) for c in self.model.classes_]
        weights = [TIER_SEVERITY_WEIGHTS.get(c, 50.0) for c in classes]
        return [
            round(
                min(max(sum(p * w for p, w in zip(row, weights)), 0.0), 100.0),
                2,
            )
            for row in probs
        ]

    def reference_values(self) -> Dict[str, float]:
        """Training medians used as the neutral reference for local attributions."""
        imputer = (
            self.model.named_steps.get("imputer")
            if hasattr(self.model, "named_steps")
            else None
        )
        stats = getattr(imputer, "statistics_", None)
        if stats is not None and len(stats) == len(self.feature_names):
            return {f: float(v) for f, v in zip(self.feature_names, stats)}
        medians = self.metadata.get("imputer_medians") or {}
        return {f: float(medians[f]) for f in self.feature_names if f in medians}

    def local_attributions(
        self, target: Union[Applicant, DocumentPackageResult, Mapping[str, Any]]
    ) -> Dict[str, float]:
        """Per-applicant occlusion attribution (audit F-19).

        For each feature, the score change when that one feature is replaced by
        its training median, holding the others fixed: ``score(x) -
        score(x with feature at median)``. Positive values push this
        applicant's risk up. Unlike ``feature_importances`` (global, identical
        for everyone), these differ per applicant. Features are scored one at a
        time, so correlated derived features (DTI, disposable income) can share
        credit; read them as local sensitivities, not an additive SHAP split.
        """
        if self.model is None:
            raise RiskModelLoadError("ML risk model is not loaded.")
        features = self.feature_contract.extract(target)
        reference = self.reference_values()
        rows = [dict(features)]
        names: List[str] = []
        for name in self.feature_names:
            if name not in reference or features.get(name) is None:
                continue
            perturbed = dict(features)
            perturbed[name] = reference[name]
            rows.append(perturbed)
            names.append(name)
        scores = self._score_matrix(self.feature_contract.to_dataframe(rows))
        base = scores[0]
        attributions = {n: round(base - s, 2) for n, s in zip(names, scores[1:])}
        return dict(
            sorted(attributions.items(), key=lambda kv: abs(kv[1]), reverse=True)
        )

    # Applicant inputs searched for counterfactuals: (field, step, lower, upper).
    _COUNTERFACTUAL_INPUTS: Tuple[Tuple[str, float, float, float], ...] = (
        ("credit_score", 5.0, 300.0, 900.0),
        ("monthly_income", 5000.0, 5000.0, 2_000_000.0),
        ("existing_emi", 1000.0, 0.0, 500_000.0),
    )

    def counterfactuals(self, applicant: Applicant, max_steps: int = 40) -> List[str]:
        """Smallest single-input changes that move the predicted tier (F-19).

        Each listed input is moved in fixed steps in both directions, with the
        rest of the declared profile unchanged, and the first step that changes
        the tier is reported, for example "MEDIUM would become LOW if
        credit_score were 760". Derived features (DTI, EMI) are recomputed from
        the changed input by the feature contract.
        """
        if self.model is None:
            raise RiskModelLoadError("ML risk model is not loaded.")
        _, base_tier, _ = self.predict_risk(applicant)
        candidates: List[Tuple[str, float]] = []
        rows: List[Dict[str, Any]] = []
        for field, step, lower, upper in self._COUNTERFACTUAL_INPUTS:
            current = getattr(applicant, field, None)
            if current is None:
                continue
            for direction in (1, -1):
                for k in range(1, max_steps + 1):
                    value = float(current) + direction * k * step
                    if value < lower or value > upper:
                        break
                    candidate = applicant.model_copy(update={field: value})
                    rows.append(self.feature_contract.extract(candidate))
                    candidates.append((field, value))
        if not rows:
            return []
        X_vec = self.feature_contract.to_dataframe(rows)
        tiers = [str(t) for t in self.model.predict(X_vec)]
        found: Dict[Tuple[str, int], Tuple[float, str]] = {}
        for (field, value), tier in zip(candidates, tiers):
            if tier == base_tier.value:
                continue
            current = float(getattr(applicant, field))
            key = (field, 1 if value > current else -1)
            prev = found.get(key)
            if prev is None or abs(value - current) < abs(prev[0] - current):
                found[key] = (value, tier)
        out: List[str] = []
        for (field, _), (value, tier) in sorted(found.items()):
            shown = f"{value:,.0f}" if field != "credit_score" else f"{value:.0f}"
            out.append(
                f"{base_tier.value} would become {tier} if {field} were {shown} "
                f"(declared {float(getattr(applicant, field)):,.0f}), other inputs unchanged."
            )
        return out

    def explain_prediction(
        self, applicant: Union[Applicant, Mapping[str, Any]]
    ) -> Dict[str, Any]:
        """Provide feature values, feature importances, and class probabilities."""
        features = self.feature_contract.extract(applicant)
        score, category, probs = self.predict_risk(applicant)

        sorted_importances = sorted(
            self.feature_importances.items(), key=lambda item: item[1], reverse=True
        )

        return {
            "risk_score": score,
            "risk_category": category.value,
            "class_probabilities": probs,
            "features_used": features,
            "feature_importances": dict(sorted_importances),
            "top_features": [f[0] for f in sorted_importances[:5]],
            "local_attributions": self.local_attributions(applicant),
            "model_version": self.model_version,
            "feature_contract_version": self.feature_contract.version,
        }


__all__ = [
    "DATASET_PATH",
    "DEFAULT_METADATA_PATH",
    "DEFAULT_MODEL_PATH",
    "RiskModelIntegrityError",
    "compute_artifact_sha256",
    "FeatureValidationError",
    "MLRiskModel",
    "RiskModelContractError",
    "RiskModelError",
    "RiskModelLoadError",
    "TARGET_MAP",
    "TIER_SEVERITY_WEIGHTS",
]
