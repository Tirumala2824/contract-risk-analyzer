"""Tests for Google Sheets schema preservation, Drive archival, and approval gates."""

from __future__ import annotations

from datetime import UTC, datetime
from pathlib import Path

import pytest

from job_tracker.drive import DryRunDriveArchiver, guard_resume_overwrite
from job_tracker.models import (
    ApprovalRequiredError,
    ConsolidatedPosting,
    FitAssessment,
    JobPosting,
    SchemaValidationError,
)
from job_tracker.pipeline import assert_external_action_blocked
from job_tracker.sheets import InMemoryTracker, TrackerSchema


def test_schema_validation_aborts_on_invalid_or_missing_headers() -> None:
    with pytest.raises(SchemaValidationError):
        TrackerSchema.from_headers([])

    with pytest.raises(SchemaValidationError):
        TrackerSchema.from_headers(["Company", "Location", "Notes"])  # Missing Title & URL

    with pytest.raises(SchemaValidationError):
        TrackerSchema.from_headers(["Company", "Employer", "Role Title", "URL"])  # Duplicate Company


def test_schema_preserves_custom_column_order_and_unmapped_formula_columns() -> None:
    custom_headers = [
        "Custom Formula Col",
        "Posting URL",
        "Employer",
        "Job Title",
        "JD Archive",
        "Custom Tracking Col",
        "Notes",
    ]
    tracker = InMemoryTracker(headers=custom_headers)
    schema, _ = tracker.load_schema_and_rows()

    posting = JobPosting(
        title="GenAI Engineer",
        company="=Acme",  # Formula-like company name must be escaped
        url="https://acme.ai/jobs/42",
        canonical_url="https://acme.ai/jobs/42",
        source="greenhouse",
        location="Bengaluru",
        posted_at=datetime(2026, 12, 14, 10, 0, tzinfo=UTC),
    )
    consolidated = ConsolidatedPosting(
        posting=posting,
        cities=["Bengaluru", "Hyderabad"],
        city_spread_note="Multi-city posting (2 locations): Bengaluru, Hyderabad",
    )
    assessment = FitAssessment(
        band="High",
        score=90,
        pillar_scores={"enterprise_ai": 25, "multi_agent": 25, "rag_pipelines": 20, "scalable_backend": 20},
        highlights=["Strong match"],
        flags=[],
    )

    row = schema.build_row(consolidated, assessment, archive=None)
    assert len(row) == len(custom_headers)
    # Unmapped / formula columns remain empty strings so existing formulas/layout stay untouched
    assert row[0] == ""
    assert row[1] == "https://acme.ai/jobs/42"
    assert row[2] == "'=Acme"
    assert row[3] == "GenAI Engineer"
    assert row[5] == ""
    assert "Multi-city posting" in row[6]

    tracker.append_rows(schema, [row])
    assert tracker.headers == custom_headers
    assert len(tracker.rows) == 1


def test_drive_archiver_preserves_verbatim_jd_and_resume_ref(tmp_path: Path) -> None:
    archiver = DryRunDriveArchiver(tmp_path)
    verbatim_text = "Exact Verbatim JD:\n- Build multi-agent LangGraph workflows.\n- Own FastAPI RAG services."
    posting = JobPosting(
        title="Senior AI Engineer",
        company="Orbit AI",
        url="https://orbit.ai/jobs/7",
        canonical_url="https://orbit.ai/jobs/7",
        source="career_page",
        location="Remote",
        description=verbatim_text,
    )
    result = archiver.archive_job_description(
        ConsolidatedPosting(posting=posting, cities=["Remote"]),
        resume_ref="Pitani_Durga_Prasad_AI_Engineer_Resume_v3",
    )

    archived_content = Path(result.local_path).read_text(encoding="utf-8")
    assert verbatim_text in archived_content
    assert "Pitani_Durga_Prasad_AI_Engineer_Resume_v3" in archived_content
    assert result.drive_url.startswith("local-archive://")


def test_approval_gates_block_unauthorized_mutations_and_submissions() -> None:
    with pytest.raises(ApprovalRequiredError):
        guard_resume_overwrite(explicit_user_approval=False)

    with pytest.raises(ApprovalRequiredError):
        assert_external_action_blocked("submit_application", explicit_user_approval=False)

    with pytest.raises(ApprovalRequiredError):
        assert_external_action_blocked("send_recruiter_outreach", explicit_user_approval=False)
