"""Authorized job discovery source adapters with recency and access-control guards."""

from __future__ import annotations

import json
import os
import urllib.request
import xml.etree.ElementTree as ET
from datetime import UTC, datetime, timedelta
from email.utils import parsedate_to_datetime
from pathlib import Path
from typing import Any

from job_tracker.models import JobPosting, SearchConfig, SourceSpec

_DEFAULT_TIMEOUT_SECONDS = 20
_USER_AGENT = "AI-GenAI-Job-Tracker/1.0 (+authorized-feed-client)"


def parse_timestamp(value: Any) -> datetime | None:
    """Parse ISO-8601, RFC-2822, or Unix epoch timestamps into timezone-aware UTC datetimes."""
    if value is None or value == "":
        return None
    if isinstance(value, datetime):
        return value if value.tzinfo else value.replace(tzinfo=UTC)
    if isinstance(value, (int, float)):
        ts = float(value)
        if ts > 1e12:  # milliseconds
            ts /= 1000.0
        return datetime.fromtimestamp(ts, tz=UTC)
    if isinstance(value, str):
        text = value.strip()
        if not text:
            return None
        try:
            iso = text.replace("Z", "+00:00")
            dt = datetime.fromisoformat(iso)
            return dt if dt.tzinfo else dt.replace(tzinfo=UTC)
        except ValueError:
            pass
        try:
            dt = parsedate_to_datetime(text)
            return dt if dt.tzinfo else dt.replace(tzinfo=UTC)
        except (TypeError, ValueError):
            return None
    return None


def is_within_recency_window(
    posted_at: datetime | None,
    now_utc: datetime,
    recency_hours: int,
) -> bool:
    """Return True if posted_at is within the requested recency window (or undated)."""
    if posted_at is None:
        return True
    cutoff = now_utc - timedelta(hours=recency_hours)
    return posted_at >= cutoff


def _assert_access_controls(url: str) -> None:
    lower = (url or "").lower()
    if "linkedin.com/search/results/people" in lower:
        raise PermissionError(
            "Scraping LinkedIn people-search pages programmatically is strictly prohibited."
        )


def _http_get_json(url: str, headers: dict[str, str] | None = None) -> Any:
    _assert_access_controls(url)
    req_headers = {"User-Agent": _USER_AGENT, "Accept": "application/json"}
    if headers:
        req_headers.update(headers)
    req = urllib.request.Request(url, headers=req_headers, method="GET")
    with urllib.request.urlopen(req, timeout=_DEFAULT_TIMEOUT_SECONDS) as resp:
        return json.loads(resp.read().decode("utf-8"))


def _http_get_text(url: str, headers: dict[str, str] | None = None) -> str:
    _assert_access_controls(url)
    req_headers = {"User-Agent": _USER_AGENT}
    if headers:
        req_headers.update(headers)
    req = urllib.request.Request(url, headers=req_headers, method="GET")
    with urllib.request.urlopen(req, timeout=_DEFAULT_TIMEOUT_SECONDS) as resp:
        return resp.read().decode("utf-8", errors="replace")


def _posting_from_dict(item: dict[str, Any], source_name: str) -> JobPosting:
    description = str(item.get("description") or item.get("verbatim_description") or "")
    return JobPosting(
        title=str(item.get("title") or ""),
        company=str(item.get("company") or ""),
        url=str(item.get("url") or ""),
        source=str(item.get("source") or source_name),
        location=str(item.get("location") or ""),
        description=description,
        verbatim_description=str(item.get("verbatim_description") or description),
        posted_at=parse_timestamp(item.get("posted_at")),
        employment_type=str(item.get("employment_type") or ""),
        deadline=str(item.get("deadline") or ""),
        remote_policy=str(item.get("remote_policy") or ""),
        required_languages=list(item.get("required_languages") or []),
        is_closed=bool(item.get("is_closed", False)),
    )


def fetch_from_fixture(path: str | Path, source_name: str = "fixture") -> list[JobPosting]:
    """Load job postings from a local JSON fixture file for deterministic testing/dry-run."""
    data = json.loads(Path(path).read_text(encoding="utf-8"))
    items = data if isinstance(data, list) else data.get("postings", [])
    return [_posting_from_dict(item, source_name) for item in items]


def fetch_from_greenhouse(spec: SourceSpec) -> list[JobPosting]:
    """Fetch public job postings from an authorized Greenhouse board JSON endpoint."""
    payload = _http_get_json(spec.url)
    jobs = payload.get("jobs", []) if isinstance(payload, dict) else []
    company = str(spec.extra.get("company") or spec.name)
    results: list[JobPosting] = []
    for job in jobs:
        loc_obj = job.get("location") or {}
        location = loc_obj.get("name", "") if isinstance(loc_obj, dict) else str(loc_obj)
        results.append(
            JobPosting(
                title=str(job.get("title") or ""),
                company=company,
                url=str(job.get("absolute_url") or ""),
                source=spec.name,
                location=location,
                description=str(job.get("content") or ""),
                posted_at=parse_timestamp(job.get("updated_at") or job.get("first_published")),
            )
        )
    return results


def fetch_from_lever(spec: SourceSpec) -> list[JobPosting]:
    """Fetch public job postings from an authorized Lever board JSON endpoint."""
    payload = _http_get_json(spec.url)
    jobs = payload if isinstance(payload, list) else []
    company = str(spec.extra.get("company") or spec.name)
    results: list[JobPosting] = []
    for job in jobs:
        categories = job.get("categories") or {}
        results.append(
            JobPosting(
                title=str(job.get("text") or ""),
                company=company,
                url=str(job.get("hostedUrl") or ""),
                source=spec.name,
                location=str(categories.get("location") or ""),
                description=str(job.get("descriptionPlain") or job.get("description") or ""),
                posted_at=parse_timestamp(job.get("createdAt")),
                employment_type=str(categories.get("commitment") or ""),
                remote_policy=str(job.get("workplaceType") or ""),
            )
        )
    return results


def fetch_from_rss(spec: SourceSpec) -> list[JobPosting]:
    """Fetch public postings from an authorized RSS/Atom job or social feed."""
    xml_text = _http_get_text(spec.url)
    root = ET.fromstring(xml_text)
    results: list[JobPosting] = []
    for item in root.findall(".//item"):
        title = (item.findtext("title") or "").strip()
        link = (item.findtext("link") or "").strip()
        desc = (item.findtext("description") or "").strip()
        pub_date = item.findtext("pubDate") or ""
        company = str(spec.extra.get("company") or spec.name)
        results.append(
            JobPosting(
                title=title,
                company=company,
                url=link,
                source=spec.name,
                description=desc,
                posted_at=parse_timestamp(pub_date),
            )
        )
    return results


def fetch_from_firecrawl(spec: SourceSpec, recency_hours: int) -> list[JobPosting]:
    """Query Firecrawl Search API using FIRECRAWL_API_KEY from environment/GitHub Secrets."""
    api_key = os.environ.get("FIRECRAWL_API_KEY", "").strip()
    if not api_key:
        return []
    query = spec.query or "AI Engineer OR GenAI Engineer"
    _assert_access_controls(spec.url)

    endpoint = os.environ.get("FIRECRAWL_API_URL", "https://api.firecrawl.dev/v1/search")
    tbs = "qdr:d" if recency_hours <= 24 else "qdr:w"
    body = json.dumps(
        {
            "query": query,
            "limit": int(spec.extra.get("limit", 10)),
            "tbs": tbs,
            "scrapeOptions": {"formats": ["markdown"]},
        }
    ).encode("utf-8")
    req = urllib.request.Request(
        endpoint,
        data=body,
        headers={
            "Authorization": f"Bearer {api_key}",
            "Content-Type": "application/json",
            "User-Agent": _USER_AGENT,
        },
        method="POST",
    )
    with urllib.request.urlopen(req, timeout=_DEFAULT_TIMEOUT_SECONDS) as resp:
        payload = json.loads(resp.read().decode("utf-8"))

    results: list[JobPosting] = []
    for entry in payload.get("data", []):
        url = str(entry.get("url") or "")
        if "linkedin.com/search/results/people" in url.lower():
            continue
        title = str(entry.get("title") or "")
        markdown = str(entry.get("markdown") or entry.get("description") or "")
        company = str(entry.get("company") or spec.extra.get("company") or spec.name)
        results.append(
            JobPosting(
                title=title,
                company=company,
                url=url,
                source=spec.name,
                location=str(entry.get("location") or ""),
                description=markdown,
                posted_at=parse_timestamp(entry.get("publishedDate")),
            )
        )
    return results


def discover_postings(
    config: SearchConfig,
    now_utc: datetime | None = None,
    fixture_path: str | Path | None = None,
) -> tuple[list[JobPosting], int, int]:
    """Discover postings across enabled authorized sources within the recency window.

    Returns (fresh_open_postings, sources_queried, closed_or_stale_skipped).
    """
    now = now_utc or datetime.now(UTC)
    raw_postings: list[JobPosting] = []
    sources_queried = 0

    if fixture_path:
        sources_queried = 1
        raw_postings.extend(fetch_from_fixture(fixture_path))
    else:
        for spec in config.authorized_sources:
            if not spec.enabled:
                continue
            sources_queried += 1
            if spec.kind == "fixture" and spec.url:
                raw_postings.extend(fetch_from_fixture(spec.url, source_name=spec.name))
            elif spec.kind == "greenhouse" and spec.url:
                raw_postings.extend(fetch_from_greenhouse(spec))
            elif spec.kind == "lever" and spec.url:
                raw_postings.extend(fetch_from_lever(spec))
            elif spec.kind in {"rss", "social_feed"} and spec.url:
                raw_postings.extend(fetch_from_rss(spec))
            elif spec.kind in {"firecrawl", "career_page", "linkedin_jobs"}:
                raw_postings.extend(fetch_from_firecrawl(spec, config.recency_hours))

    fresh_open: list[JobPosting] = []
    closed_or_stale = 0
    for posting in raw_postings:
        if posting.is_closed:
            closed_or_stale += 1
            continue
        if not is_within_recency_window(posting.posted_at, now, config.recency_hours):
            closed_or_stale += 1
            continue
        fresh_open.append(posting)

    return fresh_open, sources_queried, closed_or_stale
