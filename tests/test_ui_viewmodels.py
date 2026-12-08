"""Unit tests for the pure UI display models (app/ui/viewmodels.py)."""

from __future__ import annotations

import pytest

from app.auth.models import Role as UserRole
from app.ui.viewmodels import (
    Permissions,
    ai_outcome,
    build_case_view,
    flag_summary,
    format_amount,
    human_outcome,
    next_action,
    policy_checks,
    review_state,
    stage_path,
    top_reasons,
)

OFFICER = Permissions.for_role(UserRole.LOAN_OFFICER)
UNDERWRITER = Permissions.for_role(UserRole.UNDERWRITER)
SUPERVISOR = Permissions.for_role(UserRole.SUPERVISOR)
ADMIN = Permissions.for_role(UserRole.ADMINISTRATOR)


def _na(perms: Permissions, **overrides):
    args = dict(
        perms=perms,
        evaluated=True,
        pipeline_failed=False,
        docs_missing=0,
        review_status="PENDING",
        human_decided=False,
    )
    args.update(overrides)
    return next_action(**args)


class TestPermissions:
    def test_officer_initiates_but_cannot_review(self):
        assert OFFICER.can_initiate and OFFICER.can_upload
        assert not OFFICER.can_review

    def test_underwriter_reviews_but_cannot_initiate(self):
        assert UNDERWRITER.can_review
        assert not UNDERWRITER.can_initiate

    def test_auth_disabled_allows_everything(self):
        perms = Permissions.for_role(None)
        assert perms.can_initiate and perms.can_review and perms.can_upload


class TestNextAction:
    def test_unevaluated_case_runs_for_officer_only(self):
        assert _na(OFFICER, evaluated=False).kind == "RUN"
        action = _na(UNDERWRITER, evaluated=False)
        assert action.kind == "NONE"
        assert "loan officer" in action.note

    def test_failed_pipeline_offers_rerun_to_initiator(self):
        assert _na(OFFICER, pipeline_failed=True).label == "Re-run evaluation"
        assert _na(UNDERWRITER, pipeline_failed=True).kind == "NONE"

    def test_pending_review_goes_to_workbench_for_reviewer(self):
        assert _na(UNDERWRITER).kind == "OPEN_WORKBENCH"
        assert _na(SUPERVISOR).kind == "OPEN_WORKBENCH"

    def test_officer_never_gets_a_decision_action(self):
        for status in ("PENDING", "IN_REVIEW"):
            assert _na(OFFICER, review_status=status).kind == "NONE"

    def test_officer_resolves_missing_documents(self):
        assert _na(OFFICER, docs_missing=2).kind == "GOTO_DOCS"

    def test_officer_answers_information_request(self):
        action = _na(OFFICER, review_status="ADDITIONAL_INFO_REQUESTED")
        assert action.kind == "GOTO_REVIEW_TAB"

    def test_decided_case_offers_correction_only_with_permission(self):
        assert _na(ADMIN, human_decided=True).label == "Issue correction"
        assert _na(OFFICER, human_decided=True).kind == "NONE"

    def test_provenance_issue_blocks_everything_else(self):
        action = _na(UNDERWRITER, provenance_issue=True)
        assert action.kind == "GOTO_DOCS"


class TestOutcomes:
    def test_ai_and_human_outcomes_stay_separate(self):
        view = build_case_view(
            application_id="APP0001",
            record={"name": "A", "loan_amount": 500000},
            ctx={"recommendation": "APPROVE", "pipeline_status": "SUCCESS"},
            case_summary={"human_review_status": "PENDING"},
            perms=UNDERWRITER,
        )
        assert view.ai_label == "Approve"
        assert view.human_label == "Not yet recorded"

    def test_human_rejection_does_not_change_ai_label(self):
        view = build_case_view(
            application_id="APP0001",
            record={"name": "A"},
            ctx={"recommendation": "APPROVE", "pipeline_status": "SUCCESS"},
            case_summary={
                "human_decision": "REJECTED",
                "human_review_status": "REJECTED",
                "latest_review": {"reviewer_username": "uw1"},
            },
            perms=UNDERWRITER,
        )
        assert view.ai_label == "Approve"
        assert view.human_label == "Rejected"
        assert "uw1" in view.human_note
        assert view.stages[-1] == ("Decision", "done")

    @pytest.mark.parametrize("rec", ["", None, "SOMETHING_NEW"])
    def test_unknown_ai_recommendation_is_not_a_success(self, rec):
        label, tone = ai_outcome(rec, evaluated=True, pipeline_failed=False)
        assert label == "Unknown"
        assert tone == "neutral"

    def test_failed_pipeline_hides_recommendation(self):
        assert (
            ai_outcome("APPROVE", evaluated=True, pipeline_failed=True)[0]
            == "Unavailable"
        )

    def test_unknown_review_status_shown_as_is(self):
        raw, label, tone = review_state("ESCALATED")
        assert raw == "ESCALATED"
        assert label == "Escalated"
        assert tone == "neutral"

    def test_missing_review_status_defaults_to_pending(self):
        assert review_state(None)[0] == "PENDING"

    def test_human_outcome_without_decision(self):
        assert human_outcome({})[0] == "Not yet recorded"


class TestStagePathAndFlags:
    def test_missing_documents_block_documents_stage(self):
        steps = dict(
            stage_path(
                evaluated=True,
                pipeline_failed=False,
                docs_missing=3,
                docs_found=1,
                review_status="PENDING",
                human_decided=False,
            )
        )
        assert steps["Documents"] == "blocked"
        assert steps["Human review"] == "current"

    def test_documents_missing_count_without_list_is_counted(self):
        view = build_case_view(
            application_id="APP0031",
            record={"name": "A"},
            ctx={"recommendation": "MANUAL_REVIEW", "documents_missing_count": 4},
            case_summary={},
            perms=OFFICER,
        )
        assert view.extra["docs_missing"] == 4
        assert dict(view.stages)["Documents"] == "blocked"
        assert view.next_action.kind == "GOTO_DOCS"
        assert "4 required document(s) missing" in view.flag_summary[0]

    def test_anomalies_are_not_called_fraud(self):
        text, tone = flag_summary({"anomaly": {"flags": ["x"]}, "fraud_status": "LOW"})
        assert "not proof of fraud" in text
        assert tone == "bad"

    def test_clean_case_flag_line(self):
        assert flag_summary({"fraud_status": "LOW"})[1] == "ok"

    def test_unevaluated_flag_line_warns(self):
        assert flag_summary(None)[1] == "warn"


class TestFormatting:
    @pytest.mark.parametrize(
        "value,expected",
        [
            (500000, "₹5,00,000"),
            (1350000, "₹13,50,000"),
            (999, "₹999"),
            (None, "—"),
            ("x", "—"),
        ],
    )
    def test_indian_grouping(self, value, expected):
        assert format_amount(value) == expected

    def test_top_reasons_fall_back_to_review_reasons(self):
        assert top_reasons({"review_reasons": ["Check income"]}) == [
            ("REVIEW", "Check income")
        ]

    def test_policy_checks_list_failures_first(self):
        rows = policy_checks(
            {
                "eligibility": {
                    "rule_results": [
                        {"rule_name": "AGE", "status": "PASS"},
                        {
                            "rule_name": "DTI",
                            "status": "FAIL",
                            "actual_value": 0.7,
                            "expected_value": 0.5,
                        },
                    ]
                }
            }
        )
        assert rows[0] == ("fail", "DTI: 0.7 (policy 0.5)")
