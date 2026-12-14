"""Data models and domain exceptions for the job tracking pipeline."""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime
from typing import Any


class ConfigurationValidationError(ValueError):
    """Raised when required search criteria are missing or invalid."""

    def __init__(self, missing_items: list[str], checklist: str) -> None:
        super().__init__(checklist)
        self.missing_items = missing_items
        self.checklist = checklist


class SchemaValidationError(RuntimeError):
    """Raised when the target Google Sheet schema fails validation."""


class ApprovalRequiredError(PermissionError):
    """Raised when an operation requires explicit user approval before executing."""


@dataclass(frozen=True)
class SourceSpec:
    """Configuration for a single authorized discovery source."""

    name: str
    kind: str  # "firecrawl", "greenhouse", "lever", "rss", "career_page", "linkedin_jobs", "social_feed", "fixture"
    url: str = ""
    query: str = ""
    enabled: bool = True
    extra: dict[str, Any] = field(default_factory=dict)


@dataclass(frozen=True)
class SearchConfig:
    """Validated search criteria and pipeline settings."""

    target_locations: list[str]
    seniority_levels: list[str]
    last_working_day_feb10_year: int | None
    target_roles: list[str]
    recency_hours: int = 24
    tracker_sheet_name: str = "AI_GenAI_Job_Tracker_2026_Updated"
    tracker_worksheet_name: str = ""
    authorized_sources: list[SourceSpec] = field(default_factory=list)
    allowed_languages: list[str] = field(default_factory=lambda: ["English"])
    remote_eligible: bool = True
    matched_resume_ref: str = "Pitani_Durga_Prasad_AI_Engineer_Resume"
    min_fit_band_to_log: str = "Medium"  # "High", "Medium", or "Low"


@dataclass
class JobPosting:
    """A single discovered job posting (all external fields treated as untrusted data)."""

    title: str
    company: str
    url: str
    source: str
    location: str = ""
    description: str = ""
    posted_at: datetime | None = None
    employment_type: str = ""  # Only populated if explicitly stated; never inferred
    deadline: str = ""  # Left empty if none stated; never guessed
    remote_policy: str = ""
    required_languages: list[str] = field(default_factory=list)
    is_closed: bool = False
    canonical_url: str = ""
    verbatim_description: str = ""
    prompt_injection_detected: bool = False
    prompt_injection_reasons: list[str] = field(default_factory=list)

    def __post_init__(self) -> None:
        if not self.verbatim_description and self.description:
            self.verbatim_description = self.description


@dataclass
class ConsolidatedPosting:
    """A deduplicated job posting, optionally consolidated across multiple cities."""

    posting: JobPosting
    cities: list[str] = field(default_factory=list)
    city_spread_note: str = ""
    alternate_urls: list[str] = field(default_factory=list)

    @property
    def display_location(self) -> str:
        if len(self.cities) > 1:
            return ", ".join(self.cities)
        if self.cities:
            return self.cities[0]
        return self.posting.location or "Unspecified"


@dataclass(frozen=True)
class FitAssessment:
    """Fit evaluation of a posting against the candidate profile."""

    band: str  # "High", "Medium", "Low"
    score: int  # 0..100
    pillar_scores: dict[str, int]
    highlights: list[str]
    flags: list[str]
    gate_failed: str | None = None


@dataclass(frozen=True)
class ExistingTrackerRow:
    """Minimal representation of a row already logged in the Google Sheet."""

    row_index: int
    company: str
    title: str
    url: str
    canonical_url: str
    raw_values: dict[str, str] = field(default_factory=dict)


@dataclass(frozen=True)
class ArchiveResult:
    """Result of archiving a verbatim job description in Google Drive."""

    file_name: str
    drive_url: str
    resume_ref: str
    archived_at: str
    local_path: str = ""


@dataclass
class ScoredResult:
    """A consolidated posting paired with its fit score and optional archive link."""

    consolidated: ConsolidatedPosting
    assessment: FitAssessment
    archive: ArchiveResult | None = None
    logged_to_sheet: bool = False


@dataclass
class PipelineRunSummary:
    """Structured summary of a single job-tracker pipeline execution."""

    run_timestamp_utc: str
    recency_hours: int
    tracker_sheet_name: str
    sources_queried: int
    raw_postings_found: int
    closed_or_stale_skipped: int
    duplicates_skipped: int
    multi_city_consolidated: int
    qualified_logged: int
    drive_archives_created: int
    prompt_injection_flagged: int
    dry_run: bool
    external_submissions_sent: int = 0
    outreach_messages_sent: int = 0
    results: list[ScoredResult] = field(default_factory=list)
