"""Ranked Markdown review digest and manual-only LinkedIn referral search links."""

from __future__ import annotations

from urllib.parse import quote_plus

from job_tracker.models import PipelineRunSummary, ScoredResult
from job_tracker.sanitize import escape_markdown_cell

_BAND_RANK = {"High": 0, "Medium": 1, "Low": 2}


def build_linkedin_referral_links(company: str, role_keyword: str) -> dict[str, str]:
    """Generate manual-only LinkedIn people-search URLs for the user to open in a browser.

    These URLs are NEVER fetched or scraped programmatically.
    """
    recruiter_q = quote_plus(f"{company.strip()} recruiter")
    peer_q = quote_plus(f"{company.strip()} {role_keyword.strip()}")
    return {
        "recruiters": (
            "https://www.linkedin.com/search/results/people/"
            f"?keywords={recruiter_q}&origin=GLOBAL_SEARCH_HEADER"
        ),
        "peers": (
            "https://www.linkedin.com/search/results/people/"
            f"?keywords={peer_q}&origin=GLOBAL_SEARCH_HEADER"
        ),
    }


def sort_ranked_results(results: list[ScoredResult]) -> list[ScoredResult]:
    """Sort results by Fit band (High -> Medium -> Low) then descending score."""
    return sorted(
        results,
        key=lambda r: (
            _BAND_RANK.get(r.assessment.band, 99),
            -r.assessment.score,
            r.consolidated.posting.company.lower(),
            r.consolidated.posting.title.lower(),
        ),
    )


def render_review_digest(summary: PipelineRunSummary) -> str:
    """Render a ranked Markdown review digest with explicit approval gates."""
    ranked = sort_ranked_results(summary.results)
    lines: list[str] = [
        "# AI & GenAI Job Tracker — Ranked Review Digest",
        "",
        f"- **Run timestamp (UTC):** `{summary.run_timestamp_utc}`",
        f"- **Target tracker sheet:** `{summary.tracker_sheet_name}`",
        f"- **Recency window:** Last `{summary.recency_hours}` hours",
        f"- **Mode:** `{'DRY RUN' if summary.dry_run else 'LIVE'}`",
        (
            f"- **Pipeline counts:** {summary.raw_postings_found} discovered | "
            f"{summary.closed_or_stale_skipped} closed/stale skipped | "
            f"{summary.duplicates_skipped} duplicates skipped | "
            f"{summary.multi_city_consolidated} multi-city consolidated | "
            f"{summary.qualified_logged} logged | "
            f"{summary.drive_archives_created} Drive archives | "
            f"{summary.prompt_injection_flagged} prompt-injection flags"
        ),
        "",
        (
            "> **Approval Gate Active:** Zero external applications were submitted "
            f"(`{summary.external_submissions_sent}`) and zero recruiter messages were sent "
            f"(`{summary.outreach_messages_sent}`). Review the ranked roles below and explicitly "
            "approve any role you want to evaluate in detail, tailor a CV for, or apply to."
        ),
        "",
    ]

    if not ranked:
        lines.extend(
            [
                "No new qualified postings were found in this run.",
                "",
            ]
        )
        return "\n".join(lines)

    lines.extend(
        [
            "## Ranked Matches",
            "",
            "| # | Fit | Score | Title | Company | Location | Posted | Deadline | URL | Drive Archive |",
            "|---|-----|-------|-------|---------|----------|--------|----------|-----|---------------|",
        ]
    )

    for idx, item in enumerate(ranked, start=1):
        p = item.consolidated.posting
        posted_str = p.posted_at.strftime("%Y-%m-%d %H:%M UTC") if p.posted_at else ""
        deadline_str = escape_markdown_cell(p.deadline)
        title_cell = escape_markdown_cell(p.title)
        company_cell = escape_markdown_cell(p.company)
        loc_cell = escape_markdown_cell(item.consolidated.display_location)
        url_cell = f"[Posting]({p.canonical_url})" if p.canonical_url else ""
        archive_cell = (
            f"[Archive]({item.archive.drive_url})"
            if item.archive and item.archive.drive_url
            else ""
        )
        lines.append(
            f"| {idx} | **{item.assessment.band}** | {item.assessment.score}/100 | "
            f"{title_cell} | {company_cell} | {loc_cell} | {posted_str} | "
            f"{deadline_str} | {url_cell} | {archive_cell} |"
        )

    high_matches = [r for r in ranked if r.assessment.band == "High"]
    if high_matches:
        lines.extend(["", "## High-Match Highlights", ""])
        for item in high_matches:
            p = item.consolidated.posting
            lines.append(
                f"### {escape_markdown_cell(p.title)} — {escape_markdown_cell(p.company)} "
                f"({item.assessment.score}/100)"
            )
            for bullet in item.assessment.highlights:
                lines.append(f"- {escape_markdown_cell(bullet)}")
            lines.append("")

    referral_candidates = [r for r in ranked if r.assessment.band in {"High", "Medium"}]
    if referral_candidates:
        lines.extend(
            [
                "## Manual LinkedIn Referral Search Links",
                "",
                "_Open manually in your browser if desired. These links are never fetched programmatically._",
                "",
            ]
        )
        for item in referral_candidates:
            p = item.consolidated.posting
            links = build_linkedin_referral_links(p.company, p.title)
            lines.append(
                f"- **{escape_markdown_cell(p.company)}** ({escape_markdown_cell(p.title)}): "
                f"[Recruiters / TA]({links['recruiters']}) | "
                f"[Role / Team Peers]({links['peers']})"
            )
        lines.append("")

    lines.extend(
        [
            "## Next Steps (Explicit User Approval Required)",
            "",
            (
                "Reply with the row number(s) you want to evaluate in detail or tailor an application for. "
                "No applications will be submitted and no Drive resumes will be overwritten without your explicit approval."
            ),
            "",
        ]
    )

    return "\n".join(lines)
