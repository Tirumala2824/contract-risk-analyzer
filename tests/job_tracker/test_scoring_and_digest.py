"""Tests for candidate profile fit scoring and ranked Markdown review digest."""

from __future__ import annotations

from datetime import UTC, datetime

from job_tracker.digest import build_linkedin_referral_links, render_review_digest
from job_tracker.models import (
    ArchiveResult,
    ConsolidatedPosting,
    JobPosting,
    PipelineRunSummary,
    ScoredResult,
    SearchConfig,
    SourceSpec,
)
from job_tracker.scoring import score_posting


def _sample_config() -> SearchConfig:
    return SearchConfig(
        target_locations=["Bengaluru", "Hyderabad", "Remote"],
        seniority_levels=["Mid", "Senior"],
        last_working_day_feb10_year=2026,
        target_roles=["AI Engineer", "GenAI Engineer"],
        authorized_sources=[SourceSpec(name="test", kind="fixture")],
        allowed_languages=["English"],
        remote_eligible=True,
    )


def test_high_medium_low_scoring_and_hard_gates() -> None:
    cfg = _sample_config()

    high_posting = ConsolidatedPosting(
        posting=JobPosting(
            title="Senior GenAI & Agentic AI Engineer",
            company="ProductCo",
            url="https://productco.ai/jobs/1",
            canonical_url="https://productco.ai/jobs/1",
            source="greenhouse",
            location="Bengaluru",
            description=(
                "Design production enterprise AI systems, multi-agent orchestration with "
                "LangGraph and LangChain, RAG pipelines with vector database evaluation, "
                "and scalable Python FastAPI microservices on Docker and Azure OpenAI."
            ),
        ),
        cities=["Bengaluru"],
    )
    high_eval = score_posting(high_posting, cfg)
    assert high_eval.band == "High"
    assert high_eval.score >= 70
    assert high_eval.gate_failed is None

    # Fails hard language gate even with strong technical keywords
    gated_posting = ConsolidatedPosting(
        posting=JobPosting(
            title="Senior GenAI Engineer",
            company="BerlinAI",
            url="https://berlin.ai/jobs/2",
            canonical_url="https://berlin.ai/jobs/2",
            source="career_page",
            location="Remote",
            required_languages=["German"],
            description="Enterprise AI, LangGraph multi-agent orchestration, RAG pipelines, Python FastAPI.",
        ),
        cities=["Remote"],
    )
    gated_eval = score_posting(gated_posting, cfg)
    assert gated_eval.band == "Low"
    assert gated_eval.gate_failed is not None
    assert "German" in gated_eval.gate_failed


def test_digest_renders_ranked_table_referral_links_and_approval_banner() -> None:
    cfg = _sample_config()
    high_item = ConsolidatedPosting(
        posting=JobPosting(
            title="AI Engineer",
            company="Alpha Systems",
            url="https://alpha.ai/jobs/1",
            canonical_url="https://alpha.ai/jobs/1",
            source="greenhouse",
            location="Bengaluru",
            posted_at=datetime(2026, 12, 14, 8, 0, tzinfo=UTC),
            description="Production enterprise AI, LangGraph multi-agent orchestration, RAG pipelines, Python FastAPI Docker.",
        ),
        cities=["Bengaluru"],
    )
    low_item = ConsolidatedPosting(
        posting=JobPosting(
            title="Frontend Developer",
            company="Beta Web",
            url="https://beta.web/jobs/2",
            canonical_url="https://beta.web/jobs/2",
            source="rss",
            location="Bengaluru",
            description="CSS and graphic design.",
        ),
        cities=["Bengaluru"],
    )

    summary = PipelineRunSummary(
        run_timestamp_utc="2026-12-14T12:00:00Z",
        recency_hours=24,
        tracker_sheet_name="AI_GenAI_Job_Tracker_2026_Updated",
        sources_queried=2,
        raw_postings_found=2,
        closed_or_stale_skipped=0,
        duplicates_skipped=0,
        multi_city_consolidated=0,
        qualified_logged=1,
        drive_archives_created=1,
        prompt_injection_flagged=0,
        dry_run=True,
        results=[
            ScoredResult(consolidated=low_item, assessment=score_posting(low_item, cfg)),
            ScoredResult(
                consolidated=high_item,
                assessment=score_posting(high_item, cfg),
                archive=ArchiveResult(
                    file_name="jd.txt",
                    drive_url="https://drive.google.com/file/d/abc/view",
                    resume_ref="Resume_v1",
                    archived_at="2026-12-14T12:00:00Z",
                ),
                logged_to_sheet=True,
            ),
        ],
    )

    digest = render_review_digest(summary)
    # High-match role appears before Low-match role
    assert digest.index("Alpha Systems") < digest.index("Beta Web")
    assert "Approval Gate Active" in digest
    assert "Zero external applications were submitted" in digest
    links = build_linkedin_referral_links("Alpha Systems", "AI Engineer")
    assert links["recruiters"] in digest
    assert links["peers"] in digest
    assert "https://drive.google.com/file/d/abc/view" in digest
