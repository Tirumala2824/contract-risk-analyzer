"""Search criteria loading and batched pre-discovery validation."""

from __future__ import annotations

import json
import os
from pathlib import Path
from typing import Any

from job_tracker.models import ConfigurationValidationError, SearchConfig, SourceSpec

DEFAULT_SHEET_NAME = "AI_GenAI_Job_Tracker_2026_Updated"
VALID_FIT_BANDS = {"High", "Medium", "Low"}
ALLOWED_SOURCE_KINDS = {
    "firecrawl",
    "greenhouse",
    "lever",
    "ashby",
    "rss",
    "career_page",
    "linkedin_jobs",
    "social_feed",
    "fixture",
}


def _parse_csv_env(var_name: str) -> list[str] | None:
    raw = os.environ.get(var_name)
    if raw is None:
        return None
    return [item.strip() for item in raw.split(",") if item.strip()]


def _parse_optional_year(value: Any) -> int | None:
    if value is None or value == "":
        return None
    if isinstance(value, bool):
        return None
    if isinstance(value, int):
        return value
    if isinstance(value, str):
        stripped = value.strip()
        if stripped.isdigit():
            return int(stripped)
    return None


def load_raw_config(config_path: str | Path | None = None) -> dict[str, Any]:
    """Load raw JSON config file and apply safe environment/variable overrides."""
    raw: dict[str, Any] = {}
    if config_path:
        path = Path(config_path)
        if path.exists():
            raw = json.loads(path.read_text(encoding="utf-8"))

    env_locations = _parse_csv_env("JOB_TRACKER_TARGET_LOCATIONS")
    if env_locations is not None:
        raw["target_locations"] = env_locations

    env_seniority = _parse_csv_env("JOB_TRACKER_SENIORITY_LEVELS")
    if env_seniority is not None:
        raw["seniority_levels"] = env_seniority

    env_roles = _parse_csv_env("JOB_TRACKER_TARGET_ROLES")
    if env_roles is not None:
        raw["target_roles"] = env_roles

    env_year = os.environ.get("JOB_TRACKER_FEB10_LWD_YEAR")
    if env_year is not None and env_year.strip() != "":
        raw["last_working_day_feb10_year"] = env_year.strip()

    env_recency = os.environ.get("JOB_TRACKER_RECENCY_HOURS")
    if env_recency is not None and env_recency.strip() != "":
        raw["recency_hours"] = env_recency.strip()

    env_sheet = os.environ.get("JOB_TRACKER_SHEET_NAME")
    if env_sheet:
        raw["tracker_sheet_name"] = env_sheet.strip()

    env_worksheet = os.environ.get("JOB_TRACKER_WORKSHEET_NAME")
    if env_worksheet:
        raw["tracker_worksheet_name"] = env_worksheet.strip()

    return raw


def validate_search_config(raw: dict[str, Any]) -> SearchConfig:
    """Validate all required search criteria in one batch before discovery starts.

    If any required field is missing or invalid, raises ConfigurationValidationError
    containing a single batched checklist listing every issue to confirm.
    """
    issues: list[str] = []

    target_locations = [
        str(loc).strip()
        for loc in (raw.get("target_locations") or [])
        if str(loc).strip()
    ]
    if not target_locations:
        issues.append(
            "- `target_locations` (env `JOB_TRACKER_TARGET_LOCATIONS`): "
            "Provide at least one target city, country, or Remote preference."
        )

    seniority_levels = [
        str(level).strip()
        for level in (raw.get("seniority_levels") or [])
        if str(level).strip()
    ]
    if not seniority_levels:
        issues.append(
            "- `seniority_levels` (env `JOB_TRACKER_SENIORITY_LEVELS`): "
            "Provide target seniority levels (e.g., Mid, Senior, Staff)."
        )

    raw_year = raw.get("last_working_day_feb10_year")
    feb10_year = _parse_optional_year(raw_year)
    if feb10_year is None or not (2024 <= feb10_year <= 2035):
        issues.append(
            "- `last_working_day_feb10_year` (env `JOB_TRACKER_FEB10_LWD_YEAR`): "
            "Confirm the explicit 4-digit year for the February 10 last working day "
            "(e.g., 2026 or 2027). Relative dates are never inferred automatically."
        )

    target_roles = [
        str(role).strip()
        for role in (raw.get("target_roles") or [])
        if str(role).strip()
    ]
    if not target_roles:
        issues.append(
            "- `target_roles` (env `JOB_TRACKER_TARGET_ROLES`): "
            "Provide at least one target role title (e.g., AI Engineer, GenAI Engineer)."
        )

    raw_recency = raw.get("recency_hours", 24)
    recency_hours: int | None = None
    try:
        if not isinstance(raw_recency, bool):
            recency_hours = int(raw_recency)
    except (TypeError, ValueError):
        recency_hours = None
    if recency_hours is None or recency_hours < 1 or recency_hours > 336:
        issues.append(
            "- `recency_hours` (env `JOB_TRACKER_RECENCY_HOURS`): "
            "Must be an integer between 1 and 336 hours (default 24 to absorb cron delays)."
        )

    tracker_sheet_name = str(raw.get("tracker_sheet_name") or DEFAULT_SHEET_NAME).strip()
    if not tracker_sheet_name:
        issues.append(
            "- `tracker_sheet_name` (env `JOB_TRACKER_SHEET_NAME`): "
            f"Must specify the target Google Sheet name (e.g., {DEFAULT_SHEET_NAME})."
        )

    min_fit_band = str(raw.get("min_fit_band_to_log") or "Medium").strip()
    if min_fit_band not in VALID_FIT_BANDS:
        issues.append(
            "- `min_fit_band_to_log`: Must be one of High, Medium, or Low."
        )

    raw_sources = raw.get("authorized_sources") or []
    sources: list[SourceSpec] = []
    if not isinstance(raw_sources, list) or not raw_sources:
        issues.append(
            "- `authorized_sources`: Configure at least one authorized job portal, "
            "company career page, LinkedIn jobs query, or public social feed."
        )
    else:
        for idx, item in enumerate(raw_sources):
            if not isinstance(item, dict):
                issues.append(f"- `authorized_sources[{idx}]`: Must be a JSON object.")
                continue
            kind = str(item.get("kind") or "").strip().lower()
            name = str(item.get("name") or f"source-{idx}").strip()
            url = str(item.get("url") or "").strip()
            query = str(item.get("query") or "").strip()
            enabled = bool(item.get("enabled", True))
            if kind not in ALLOWED_SOURCE_KINDS:
                issues.append(
                    f"- `authorized_sources[{idx}]` ({name}): Unsupported kind `{kind}`. "
                    f"Allowed: {', '.join(sorted(ALLOWED_SOURCE_KINDS))}."
                )
                continue
            if "linkedin.com/search/results/people" in url.lower():
                issues.append(
                    f"- `authorized_sources[{idx}]` ({name}): Programmatic scraping of "
                    "LinkedIn people-search pages is strictly prohibited."
                )
                continue
            extra = {
                k: v
                for k, v in item.items()
                if k not in {"name", "kind", "url", "query", "enabled"}
            }
            sources.append(
                SourceSpec(
                    name=name,
                    kind=kind,
                    url=url,
                    query=query,
                    enabled=enabled,
                    extra=extra,
                )
            )
        if not any(s.enabled for s in sources):
            issues.append(
                "- `authorized_sources`: At least one authorized source must be enabled."
            )

    if issues:
        checklist = (
            "Job Tracker halted before discovery. "
            "Please confirm all missing/invalid search criteria in one batch:\n"
            + "\n".join(issues)
            + "\n\nUpdate your config file or GitHub Actions Variables and re-run."
        )
        raise ConfigurationValidationError(missing_items=issues, checklist=checklist)

    allowed_languages = [
        str(lang).strip()
        for lang in (raw.get("allowed_languages") or ["English"])
        if str(lang).strip()
    ]

    return SearchConfig(
        target_locations=target_locations,
        seniority_levels=seniority_levels,
        last_working_day_feb10_year=feb10_year,
        target_roles=target_roles,
        recency_hours=recency_hours or 24,
        tracker_sheet_name=tracker_sheet_name,
        tracker_worksheet_name=str(raw.get("tracker_worksheet_name") or "").strip(),
        authorized_sources=sources,
        allowed_languages=allowed_languages,
        remote_eligible=bool(raw.get("remote_eligible", True)),
        matched_resume_ref=str(
            raw.get("matched_resume_ref") or "Pitani_Durga_Prasad_AI_Engineer_Resume"
        ).strip(),
        min_fit_band_to_log=min_fit_band,
    )
