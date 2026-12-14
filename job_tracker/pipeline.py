"""End-to-end orchestration for the automated AI/GenAI job tracker pipeline."""

from __future__ import annotations

from datetime import UTC, datetime
from pathlib import Path

from job_tracker.dedup import deduplicate_postings
from job_tracker.digest import render_review_digest, sort_ranked_results
from job_tracker.drive import DriveArchiverBackend
from job_tracker.models import (
    ApprovalRequiredError,
    PipelineRunSummary,
    ScoredResult,
    SearchConfig,
)
from job_tracker.sanitize import sanitize_posting
from job_tracker.scoring import meets_min_fit_band, score_posting
from job_tracker.sheets import TrackerBackend
from job_tracker.sources import discover_postings


def assert_external_action_blocked(action_name: str, explicit_user_approval: bool = False) -> None:
    """Enforce approval gate for any external application submission or recruiter outreach."""
    if not explicit_user_approval:
        raise ApprovalRequiredError(
            f"External action `{action_name}` is strictly blocked until explicit user approval is given."
        )


def run_pipeline(
    config: SearchConfig,
    tracker: TrackerBackend,
    archiver: DriveArchiverBackend,
    *,
    dry_run: bool = False,
    now_utc: datetime | None = None,
    fixture_path: str | Path | None = None,
) -> tuple[PipelineRunSummary, str]:
    """Execute the full job-tracking pipeline and return (summary, markdown_digest).

    Pipeline guarantees:
    1. Tracker schema is validated before discovery/writes; aborts on invalid headers.
    2. All untrusted posting fields are sanitized and checked for prompt injection.
    3. Deduplication runs against both canonical URL and case-insensitive (company, title).
    4. Multi-city postings by the same company are consolidated into one row.
    5. Verbatim job descriptions are archived to Drive and linked in the tracker row.
    6. Zero external applications are submitted and zero outreach messages are sent.
    """
    now = now_utc or datetime.now(UTC)
    run_ts = now.strftime("%Y-%m-%dT%H:%M:%SZ")

    # Step 1: Load and validate existing Google Sheet schema before any discovery or write
    schema, existing_rows = tracker.load_schema_and_rows()

    # Step 2: Discover postings across authorized sources within the recency window
    fresh_postings, sources_queried, closed_or_stale_skipped = discover_postings(
        config=config,
        now_utc=now,
        fixture_path=fixture_path,
    )

    # Step 3: Sanitize untrusted posting fields & flag prompt-injection attempts
    sanitized_postings = [sanitize_posting(p) for p in fresh_postings]
    prompt_injection_flagged = sum(
        1 for p in sanitized_postings if p.prompt_injection_detected
    )

    # Step 4: Canonicalize URLs, consolidate multi-city postings, and deduplicate
    new_consolidated, duplicates_skipped, multi_city_consolidated = deduplicate_postings(
        postings=sanitized_postings,
        existing_rows=existing_rows,
    )

    # Step 5: Score fit against candidate profile
    scored_results: list[ScoredResult] = []
    for item in new_consolidated:
        assessment = score_posting(item, config)
        scored_results.append(ScoredResult(consolidated=item, assessment=assessment))

    ranked_results = sort_ranked_results(scored_results)

    # Step 6 & 7: Archive verbatim JD to Drive and prepare qualified tracker rows
    rows_to_append: list[list[str]] = []
    archives_created = 0

    for result in ranked_results:
        if not meets_min_fit_band(result.assessment.band, config.min_fit_band_to_log):
            continue
        archive_res = archiver.archive_job_description(
            consolidated=result.consolidated,
            resume_ref=config.matched_resume_ref,
        )
        result.archive = archive_res
        archives_created += 1

        sheet_row = schema.build_row(
            consolidated=result.consolidated,
            assessment=result.assessment,
            archive=archive_res,
        )
        rows_to_append.append(sheet_row)
        result.logged_to_sheet = True

    logged_count = 0
    if rows_to_append:
        logged_count = tracker.append_rows(schema, rows_to_append)

    summary = PipelineRunSummary(
        run_timestamp_utc=run_ts,
        recency_hours=config.recency_hours,
        tracker_sheet_name=config.tracker_sheet_name,
        sources_queried=sources_queried,
        raw_postings_found=len(fresh_postings) + closed_or_stale_skipped,
        closed_or_stale_skipped=closed_or_stale_skipped,
        duplicates_skipped=duplicates_skipped,
        multi_city_consolidated=multi_city_consolidated,
        qualified_logged=logged_count,
        drive_archives_created=archives_created,
        prompt_injection_flagged=prompt_injection_flagged,
        dry_run=dry_run,
        external_submissions_sent=0,
        outreach_messages_sent=0,
        results=ranked_results,
    )

    digest_md = render_review_digest(summary)
    return summary, digest_md
