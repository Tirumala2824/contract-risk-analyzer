"""Tests for canonical URL normalization, deduplication, and multi-city consolidation."""

from __future__ import annotations

import pytest

from job_tracker.dedup import (
    canonicalize_url,
    consolidate_multi_city,
    deduplicate_postings,
    normalize_company_title,
)
from job_tracker.models import ExistingTrackerRow, JobPosting


def test_canonicalize_url_strips_tracking_params_fragments_and_default_ports() -> None:
    raw = (
        "HTTPS://Careers.Example.COM:443/jobs/ai-engineer-123/"
        "?utm_source=linkedin&trk=public_jobs&id=123&fbclid=abc#apply-now"
    )
    assert canonicalize_url(raw) == "https://careers.example.com/jobs/ai-engineer-123?id=123"


def test_canonicalize_url_rejects_non_http_and_generic_fragment_listing() -> None:
    with pytest.raises(ValueError):
        canonicalize_url("javascript:alert(1)")

    with pytest.raises(ValueError):
        canonicalize_url("https://careers.example.com/jobs#role-42")


def test_multi_city_consolidation_merges_same_company_and_title() -> None:
    p1 = JobPosting(
        title="Senior AI Engineer",
        company="Acme AI",
        url="https://acme.ai/jobs/101",
        canonical_url="https://acme.ai/jobs/101",
        source="greenhouse",
        location="Bengaluru",
        description="Build RAG and LangGraph agents.",
    )
    p2 = JobPosting(
        title="Senior AI Engineer",
        company="Acme AI",
        url="https://acme.ai/jobs/102",
        canonical_url="https://acme.ai/jobs/102",
        source="greenhouse",
        location="Hyderabad",
        description="Build RAG and LangGraph multi-agent orchestration pipelines in FastAPI.",
    )
    p3 = JobPosting(
        title="Senior AI Engineer",
        company="Acme AI",
        url="https://acme.ai/jobs/103",
        canonical_url="https://acme.ai/jobs/103",
        source="greenhouse",
        location="Pune",
        description="Build RAG and LangGraph agents.",
    )

    consolidated, merged_count = consolidate_multi_city([p1, p2, p3])
    assert len(consolidated) == 1
    assert merged_count == 2
    assert consolidated[0].cities == ["Bengaluru", "Hyderabad", "Pune"]
    assert "3 locations" in consolidated[0].city_spread_note
    assert "Bengaluru, Hyderabad, Pune" in consolidated[0].city_spread_note
    assert len(consolidated[0].alternate_urls) == 2


def test_deduplicate_by_canonical_url_and_case_insensitive_company_title() -> None:
    existing = [
        ExistingTrackerRow(
            row_index=2,
            company="Nova Labs",
            title="GenAI Engineer",
            url="https://novalabs.io/careers/genai-1?utm_medium=social",
            canonical_url="https://novalabs.io/careers/genai-1",
        ),
        ExistingTrackerRow(
            row_index=3,
            company="VectorWorks",
            title="Applied AI Engineer",
            url="https://vectorworks.io/jobs/99",
            canonical_url="https://vectorworks.io/jobs/99",
        ),
    ]

    incoming = [
        # Duplicate by canonical URL (different tracking param + trailing slash)
        JobPosting(
            title="GenAI Platform Engineer",
            company="Nova Labs",
            url="https://novalabs.io/careers/genai-1/?ref=twitter",
            source="firecrawl",
            location="Remote",
        ),
        # Duplicate by case-insensitive company + role title (different URL)
        JobPosting(
            title="  applied ai engineer ",
            company="VECTORWORKS",
            url="https://jobs.lever.co/vectorworks/new-id",
            source="lever",
            location="Bengaluru",
        ),
        # Brand new role
        JobPosting(
            title="Agentic AI Developer",
            company="Synthetix Corp",
            url="https://synthetix.ai/jobs/agentic-42",
            source="career_page",
            location="Bengaluru",
        ),
    ]

    new_items, dup_skipped, multi_city = deduplicate_postings(incoming, existing)
    assert len(new_items) == 1
    assert dup_skipped == 2
    assert multi_city == 0
    assert normalize_company_title(
        new_items[0].posting.company, new_items[0].posting.title
    ) == ("synthetix corp", "agentic ai developer")
