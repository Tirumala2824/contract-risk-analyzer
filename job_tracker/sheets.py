"""Schema-preserving Google Sheets tracker for AI_GenAI_Job_Tracker_2026_Updated."""

from __future__ import annotations

import json
import os
import re
from dataclasses import dataclass
from typing import Any, Protocol

from job_tracker.dedup import canonicalize_url
from job_tracker.models import (
    ArchiveResult,
    ConsolidatedPosting,
    ExistingTrackerRow,
    FitAssessment,
    SchemaValidationError,
)
from job_tracker.sanitize import escape_sheet_cell

# Logical field -> accepted normalized header aliases (case/punctuation-insensitive)
_HEADER_ALIASES: dict[str, set[str]] = {
    "company": {"company", "company name", "organization", "employer"},
    "title": {"role", "role title", "job title", "title", "position"},
    "url": {"url", "job url", "posting url", "link", "application link", "apply link"},
    "location": {"location", "city", "locations", "work location"},
    "fit": {"fit", "fit band", "match", "fit score", "priority"},
    "score": {"score", "match score", "fit score numeric"},
    "status": {"status", "application status", "stage"},
    "posted_date": {"posted", "posted date", "date posted", "posting date"},
    "deadline": {"deadline", "application deadline", "closing date"},
    "employment_type": {"employment type", "type", "job type"},
    "source": {"source", "portal", "channel"},
    "drive_archive": {
        "drive archive",
        "jd archive",
        "archive link",
        "jd link",
        "job description archive",
        "resume & jd archive",
    },
    "resume_version": {"resume version", "matched resume", "resume", "cv version"},
    "notes": {"notes", "remarks", "comments", "city spread / notes"},
}

# Required logical fields that MUST be present in the existing sheet header row
_REQUIRED_LOGICAL_FIELDS = ("company", "title", "url")


def _normalize_header(header: str) -> str:
    return re.sub(r"[\s_\-/]+", " ", (header or "").strip().lower()).strip()


@dataclass(frozen=True)
class TrackerSchema:
    """Validated column mapping derived strictly from row 1 of the existing sheet."""

    headers: list[str]
    field_to_index: dict[str, int]

    @classmethod
    def from_headers(cls, headers: list[str]) -> TrackerSchema:
        """Validate existing sheet headers without modifying them.

        Aborts with SchemaValidationError if headers are empty, contain blank
        leading/duplicate required mappings, or miss required identifier columns.
        """
        if not headers or not any(str(h).strip() for h in headers):
            raise SchemaValidationError(
                "Sheet header row (row 1) is empty. Aborting writes to protect sheet schema."
            )

        normalized_headers = [_normalize_header(str(h)) for h in headers]
        field_to_index: dict[str, int] = {}

        for logical_field, aliases in _HEADER_ALIASES.items():
            matched_indices = [
                idx for idx, norm in enumerate(normalized_headers) if norm in aliases
            ]
            if len(matched_indices) > 1 and logical_field in _REQUIRED_LOGICAL_FIELDS:
                raise SchemaValidationError(
                    f"Ambiguous duplicate header columns for required field `{logical_field}` "
                    f"at indices {matched_indices}. Aborting writes."
                )
            if matched_indices:
                field_to_index[logical_field] = matched_indices[0]

        missing_required = [
            f for f in _REQUIRED_LOGICAL_FIELDS if f not in field_to_index
        ]
        if missing_required:
            raise SchemaValidationError(
                "Existing sheet header validation failed; missing required column(s): "
                + ", ".join(missing_required)
                + f". Found headers: {headers!r}. Aborting writes."
            )

        return cls(headers=list(headers), field_to_index=field_to_index)

    def build_row(
        self,
        consolidated: ConsolidatedPosting,
        assessment: FitAssessment,
        archive: ArchiveResult | None = None,
    ) -> list[str]:
        """Build a row aligned strictly to existing header positions without altering schema.

        Unmapped columns (including formula columns) are left empty (`""`) so existing
        column order and formulas remain untouched.
        """
        row = [""] * len(self.headers)
        posting = consolidated.posting

        notes_parts: list[str] = []
        if consolidated.city_spread_note:
            notes_parts.append(consolidated.city_spread_note)
        if posting.prompt_injection_detected:
            notes_parts.append(
                "[FLAG: Prompt-injection indicators detected: "
                + ", ".join(posting.prompt_injection_reasons)
                + "]"
            )
        if archive and "drive_archive" not in self.field_to_index:
            notes_parts.append(f"Drive Archive: {archive.drive_url}")

        values: dict[str, str] = {
            "company": posting.company,
            "title": posting.title,
            "url": posting.canonical_url or posting.url,
            "location": consolidated.display_location,
            "fit": f"{assessment.band} ({assessment.score}/100)"
            if "score" not in self.field_to_index
            else assessment.band,
            "score": str(assessment.score),
            "status": "Discovered - Pending Review",
            "posted_date": posting.posted_at.strftime("%Y-%m-%d")
            if posting.posted_at
            else "",
            "deadline": posting.deadline,
            "employment_type": posting.employment_type,
            "source": posting.source,
            "drive_archive": archive.drive_url if archive else "",
            "resume_version": archive.resume_ref if archive else "",
            "notes": " | ".join(notes_parts),
        }

        for logical_field, col_idx in self.field_to_index.items():
            raw_val = values.get(logical_field, "")
            row[col_idx] = escape_sheet_cell(raw_val)

        return row


class TrackerBackend(Protocol):
    """Protocol for Google Sheets tracker backends."""

    def load_schema_and_rows(self) -> tuple[TrackerSchema, list[ExistingTrackerRow]]:
        ...

    def append_rows(self, schema: TrackerSchema, rows: list[list[str]]) -> int:
        ...


class InMemoryTracker:
    """In-memory tracker implementing exact schema validation and append semantics."""

    DEFAULT_HEADERS: tuple[str, ...] = (
        "Company",
        "Role Title",
        "Location",
        "Fit",
        "Status",
        "Posted Date",
        "Deadline",
        "Employment Type",
        "URL",
        "Drive Archive",
        "Resume Version",
        "Notes",
    )

    def __init__(
        self,
        headers: list[str] | None = None,
        initial_rows: list[list[str]] | None = None,
    ) -> None:
        self.headers = list(headers) if headers is not None else list(self.DEFAULT_HEADERS)
        self.rows: list[list[str]] = [list(r) for r in (initial_rows or [])]

    def load_schema_and_rows(self) -> tuple[TrackerSchema, list[ExistingTrackerRow]]:
        schema = TrackerSchema.from_headers(self.headers)
        existing: list[ExistingTrackerRow] = []
        for idx, raw_row in enumerate(self.rows, start=2):
            padded = list(raw_row) + [""] * max(0, len(self.headers) - len(raw_row))
            company = padded[schema.field_to_index["company"]]
            title = padded[schema.field_to_index["title"]]
            url = padded[schema.field_to_index["url"]]
            canon = ""
            if url:
                try:
                    canon = canonicalize_url(url)
                except ValueError:
                    canon = url.strip()
            existing.append(
                ExistingTrackerRow(
                    row_index=idx,
                    company=company,
                    title=title,
                    url=url,
                    canonical_url=canon,
                    raw_values={
                        self.headers[i]: padded[i] for i in range(len(self.headers))
                    },
                )
            )
        return schema, existing

    def append_rows(self, schema: TrackerSchema, rows: list[list[str]]) -> int:
        # Re-validate headers match before writing
        current_schema = TrackerSchema.from_headers(self.headers)
        if current_schema.headers != schema.headers:
            raise SchemaValidationError("Sheet headers changed during run; aborting write.")
        for row in rows:
            if len(row) != len(self.headers):
                raise SchemaValidationError(
                    f"Row width ({len(row)}) does not match header width ({len(self.headers)})."
                )
            self.rows.append(list(row))
        return len(rows)


class GoogleSheetsTracker:
    """Live Google Sheets API tracker using Service Account Secret or OIDC WIF credentials."""

    SCOPES: tuple[str, ...] = ("https://www.googleapis.com/auth/spreadsheets",)

    def __init__(
        self,
        spreadsheet_id: str,
        worksheet_name: str = "",
    ) -> None:
        if not spreadsheet_id:
            raise ValueError("GOOGLE_SHEETS_SPREADSHEET_ID is required for live mode.")
        self.spreadsheet_id = spreadsheet_id
        self.worksheet_name = worksheet_name
        self._service: Any = None

    def _get_service(self) -> Any:
        if self._service is not None:
            return self._service

        import google.auth
        from google.oauth2 import service_account
        from googleapiclient.discovery import build

        sa_json = os.environ.get("GOOGLE_SERVICE_ACCOUNT_JSON", "").strip()
        if sa_json:
            info = json.loads(sa_json)
            creds = service_account.Credentials.from_service_account_info(
                info, scopes=self.SCOPES
            )
        else:
            # Uses OIDC Workload Identity Federation / GOOGLE_APPLICATION_CREDENTIALS
            creds, _ = google.auth.default(scopes=self.SCOPES)

        self._service = build("sheets", "v4", credentials=creds, cache_discovery=False)
        return self._service

    def _resolve_worksheet_name(self, service: Any) -> str:
        if self.worksheet_name:
            return self.worksheet_name
        meta = (
            service.spreadsheets()
            .get(spreadsheetId=self.spreadsheet_id, fields="sheets.properties.title")
            .execute()
        )
        sheets = meta.get("sheets") or []
        if not sheets:
            raise SchemaValidationError("Target spreadsheet contains no worksheets.")
        self.worksheet_name = sheets[0]["properties"]["title"]
        return self.worksheet_name

    def load_schema_and_rows(self) -> tuple[TrackerSchema, list[ExistingTrackerRow]]:
        service = self._get_service()
        tab = self._resolve_worksheet_name(service)
        result = (
            service.spreadsheets()
            .values()
            .get(spreadsheetId=self.spreadsheet_id, range=f"'{tab}'!A1:ZZ")
            .execute()
        )
        values = result.get("values") or []
        if not values:
            raise SchemaValidationError(
                f"Worksheet `{tab}` is empty; header validation failed."
            )
        headers = [str(h) for h in values[0]]
        schema = TrackerSchema.from_headers(headers)

        existing: list[ExistingTrackerRow] = []
        for idx, raw_row in enumerate(values[1:], start=2):
            padded = [str(c) for c in raw_row] + [""] * max(0, len(headers) - len(raw_row))
            company = padded[schema.field_to_index["company"]]
            title = padded[schema.field_to_index["title"]]
            url = padded[schema.field_to_index["url"]]
            canon = ""
            if url:
                try:
                    canon = canonicalize_url(url)
                except ValueError:
                    canon = url.strip()
            existing.append(
                ExistingTrackerRow(
                    row_index=idx,
                    company=company,
                    title=title,
                    url=url,
                    canonical_url=canon,
                )
            )
        return schema, existing

    def append_rows(self, schema: TrackerSchema, rows: list[list[str]]) -> int:
        if not rows:
            return 0
        service = self._get_service()
        tab = self._resolve_worksheet_name(service)
        # Re-verify row-1 headers immediately before appending to prevent schema drift
        header_resp = (
            service.spreadsheets()
            .values()
            .get(spreadsheetId=self.spreadsheet_id, range=f"'{tab}'!1:1")
            .execute()
        )
        current_headers = [str(h) for h in (header_resp.get("values") or [[]])[0]]
        if current_headers != schema.headers:
            raise SchemaValidationError(
                "Sheet header row changed before append; aborting write to preserve schema."
            )

        body = {"values": rows}
        (
            service.spreadsheets()
            .values()
            .append(
                spreadsheetId=self.spreadsheet_id,
                range=f"'{tab}'!A1",
                valueInputOption="RAW",
                insertDataOption="INSERT_ROWS",
                body=body,
            )
            .execute()
        )
        return len(rows)
