"""Tests for batched search criteria validation and onboarding halt behavior."""

from __future__ import annotations

from pathlib import Path

import pytest

from job_tracker.config import load_raw_config, validate_search_config
from job_tracker.models import ConfigurationValidationError


def test_missing_criteria_halts_with_single_batched_checklist() -> None:
    raw = {
        "target_locations": [],
        "seniority_levels": [],
        "last_working_day_feb10_year": None,
        "target_roles": [],
        "authorized_sources": [],
    }
    with pytest.raises(ConfigurationValidationError) as exc_info:
        validate_search_config(raw)

    err = exc_info.value
    assert len(err.missing_items) == 5
    checklist = err.checklist
    assert "last_working_day_feb10_year" in checklist
    assert "target_locations" in checklist
    assert "seniority_levels" in checklist
    assert "target_roles" in checklist
    assert "authorized_sources" in checklist
    assert "one batch" in checklist.lower()


def test_example_config_requires_feb10_year_confirmation() -> None:
    example_path = Path("job_tracker/config.example.json")
    raw = load_raw_config(example_path)
    with pytest.raises(ConfigurationValidationError) as exc_info:
        validate_search_config(raw)

    assert len(exc_info.value.missing_items) == 1
    assert "last_working_day_feb10_year" in exc_info.value.checklist


def test_valid_config_with_env_override_passes(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("JOB_TRACKER_FEB10_LWD_YEAR", "2026")
    raw = load_raw_config("job_tracker/config.example.json")
    cfg = validate_search_config(raw)

    assert cfg.last_working_day_feb10_year == 2026
    assert cfg.recency_hours == 24
    assert cfg.tracker_sheet_name == "AI_GenAI_Job_Tracker_2026_Updated"
    assert len(cfg.authorized_sources) >= 1


def test_rejects_linkedin_people_search_source() -> None:
    raw = {
        "target_locations": ["Remote"],
        "seniority_levels": ["Senior"],
        "last_working_day_feb10_year": 2026,
        "target_roles": ["AI Engineer"],
        "authorized_sources": [
            {
                "name": "bad-linkedin-people",
                "kind": "linkedin_jobs",
                "url": "https://www.linkedin.com/search/results/people/?keywords=recruiter",
            }
        ],
    }
    with pytest.raises(ConfigurationValidationError) as exc_info:
        validate_search_config(raw)

    assert "people-search" in exc_info.value.checklist.lower()
