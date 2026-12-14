"""Canonical URL normalization, deduplication, and multi-city consolidation."""

from __future__ import annotations

import re
from urllib.parse import parse_qsl, urlencode, urlsplit, urlunsplit

from job_tracker.models import ConsolidatedPosting, ExistingTrackerRow, JobPosting

# Tracking query parameters to strip during URL canonicalization
_TRACKING_PARAM_PREFIXES = ("utm_", "mc_", "gh_")
_TRACKING_PARAM_NAMES = {
    "fbclid",
    "gclid",
    "dclid",
    "msclkid",
    "ref",
    "refid",
    "referrer",
    "source",
    "src",
    "trk",
    "trkinfo",
    "lipi",
    "trackingid",
    "eBP",
    "ebp",
    "currentjobid",
    "position",
    "pagenum",
    "share",
}

_GENERIC_LISTING_PATHS = {
    "",
    "/",
    "/jobs",
    "/careers",
    "/openings",
    "/positions",
    "/roles",
    "/search",
}

_WHITESPACE_RE = re.compile(r"\s+")
_PUNCT_RE = re.compile(r"[^\w\s+#.-]")


def canonicalize_url(raw_url: str) -> str:
    """Normalize a job posting URL to a stable canonical form.

    - Requires http or https scheme and a non-empty host.
    - Lowercases scheme and host, removes default ports (:80, :443).
    - Strips #fragment (and rejects generic listing pages that rely solely on a #fragment).
    - Strips tracking query parameters and sorts remaining query parameters.
    - Removes trailing slash on non-root paths.
    """
    if not raw_url or not isinstance(raw_url, str):
        raise ValueError("Job posting URL must be a non-empty string.")

    cleaned = raw_url.strip()
    parts = urlsplit(cleaned)
    scheme = parts.scheme.lower()
    if scheme not in {"http", "https"}:
        raise ValueError(f"Unsupported URL scheme: {scheme!r}")
    if not parts.netloc:
        raise ValueError(f"URL missing host: {raw_url!r}")

    hostname = (parts.hostname or "").lower()
    if not hostname:
        raise ValueError(f"URL missing hostname: {raw_url!r}")

    # Normalize port (omit default ports)
    port = parts.port
    if (scheme == "http" and port == 80) or (scheme == "https" and port == 443):
        netloc = hostname
    elif port is not None:
        netloc = f"{hostname}:{port}"
    else:
        netloc = hostname

    path = re.sub(r"/{2,}", "/", parts.path or "/")
    if path != "/" and path.endswith("/"):
        path = path.rstrip("/")

    filtered_query = []
    for key, val in parse_qsl(parts.query, keep_blank_values=False):
        lower_key = key.lower()
        if lower_key in _TRACKING_PARAM_NAMES or any(
            lower_key.startswith(prefix) for prefix in _TRACKING_PARAM_PREFIXES
        ):
            continue
        filtered_query.append((key, val))
    filtered_query.sort(key=lambda kv: (kv[0].lower(), kv[1]))
    query = urlencode(filtered_query, doseq=True)

    # Reject generic listing pages that only identify a role via a #fragment
    if parts.fragment and path.lower() in _GENERIC_LISTING_PATHS and not query:
        raise ValueError(
            f"Generic listing page URL with #fragment is not a direct posting URL: {raw_url!r}"
        )

    # Always strip fragment in canonical URL
    return urlunsplit((scheme, netloc, path, query, ""))


def normalize_company_title(company: str, title: str) -> tuple[str, str]:
    """Build a case-insensitive normalized (company, title) deduplication key."""
    norm_company = _WHITESPACE_RE.sub(
        " ", _PUNCT_RE.sub(" ", (company or "").strip().lower())
    ).strip()
    norm_title = _WHITESPACE_RE.sub(
        " ", _PUNCT_RE.sub(" ", (title or "").strip().lower())
    ).strip()
    return norm_company, norm_title


def _extract_cities(location: str) -> list[str]:
    if not location:
        return []
    # Split on common multi-location separators (semicolon, pipe, slash) while keeping "City, Country" intact
    parts = [p.strip() for p in re.split(r"[;|/]+", location) if p.strip()]
    return parts or [location.strip()]


def consolidate_multi_city(postings: list[JobPosting]) -> tuple[list[ConsolidatedPosting], int]:
    """Consolidate identical roles posted across multiple cities by the same company.

    Returns (consolidated_list, consolidated_extra_count).
    """
    grouped: dict[tuple[str, str], ConsolidatedPosting] = {}
    order: list[tuple[str, str]] = []
    merged_count = 0

    for posting in postings:
        key = normalize_company_title(posting.company, posting.title)
        cities = _extract_cities(posting.location)
        if key not in grouped:
            grouped[key] = ConsolidatedPosting(
                posting=posting,
                cities=list(dict.fromkeys(cities)),
            )
            order.append(key)
        else:
            existing = grouped[key]
            merged_count += 1
            for city in cities:
                if city and city.lower() not in {c.lower() for c in existing.cities}:
                    existing.cities.append(city)
            if (
                posting.canonical_url
                and posting.canonical_url != existing.posting.canonical_url
                and posting.canonical_url not in existing.alternate_urls
            ):
                existing.alternate_urls.append(posting.canonical_url)
            # Keep the richer verbatim description if the first posting had a shorter snippet
            if len(posting.verbatim_description) > len(existing.posting.verbatim_description):
                existing.posting.verbatim_description = posting.verbatim_description
                existing.posting.description = posting.description
            # Propagate any prompt-injection flags
            if posting.prompt_injection_detected:
                existing.posting.prompt_injection_detected = True
                for reason in posting.prompt_injection_reasons:
                    if reason not in existing.posting.prompt_injection_reasons:
                        existing.posting.prompt_injection_reasons.append(reason)

    consolidated: list[ConsolidatedPosting] = []
    for key in order:
        item = grouped[key]
        if len(item.cities) > 1:
            item.city_spread_note = (
                f"Multi-city posting ({len(item.cities)} locations): "
                + ", ".join(item.cities)
            )
        consolidated.append(item)

    return consolidated, merged_count


def deduplicate_postings(
    postings: list[JobPosting],
    existing_rows: list[ExistingTrackerRow],
) -> tuple[list[ConsolidatedPosting], int, int]:
    """Canonicalize URLs, consolidate multi-city postings, and deduplicate against tracker.

    Returns (new_consolidated_postings, duplicates_skipped, multi_city_consolidated).
    """
    existing_urls: set[str] = set()
    existing_company_titles: set[tuple[str, str]] = set()

    for row in existing_rows:
        if row.canonical_url:
            existing_urls.add(row.canonical_url)
        elif row.url:
            try:
                existing_urls.add(canonicalize_url(row.url))
            except ValueError:
                pass
        key = normalize_company_title(row.company, row.title)
        if key != ("", ""):
            existing_company_titles.add(key)

    valid_unique_url_postings: list[JobPosting] = []
    seen_batch_urls: set[str] = set()
    duplicates_skipped = 0

    for posting in postings:
        try:
            canon = canonicalize_url(posting.url)
        except ValueError:
            # Skip invalid or fragment-only generic listing URLs
            duplicates_skipped += 1
            continue
        posting.canonical_url = canon
        posting.url = canon

        if canon in existing_urls or canon in seen_batch_urls:
            duplicates_skipped += 1
            continue

        seen_batch_urls.add(canon)
        valid_unique_url_postings.append(posting)

    # Consolidate same company + title posted across multiple cities within this run
    consolidated, multi_city_merged = consolidate_multi_city(valid_unique_url_postings)

    # Now filter out any consolidated role already tracked by case-insensitive company + title
    new_postings: list[ConsolidatedPosting] = []
    for item in consolidated:
        key = normalize_company_title(item.posting.company, item.posting.title)
        if key in existing_company_titles:
            duplicates_skipped += 1
            continue
        existing_company_titles.add(key)
        new_postings.append(item)

    return new_postings, duplicates_skipped, multi_city_merged
