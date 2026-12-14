"""Verbatim job description archiving to Google Drive with approval gates."""

from __future__ import annotations

import json
import os
import re
from datetime import UTC, datetime
from pathlib import Path
from typing import Any, Protocol

from job_tracker.models import (
    ApprovalRequiredError,
    ArchiveResult,
    ConsolidatedPosting,
)


def _slugify(text: str, max_len: int = 48) -> str:
    slug = re.sub(r"[^a-zA-Z0-9]+", "_", (text or "").strip()).strip("_")
    return (slug[:max_len] or "untitled").lower()


def build_verbatim_archive_document(
    consolidated: ConsolidatedPosting,
    resume_ref: str,
    archived_at_utc: str,
) -> tuple[str, str]:
    """Build filename and plain-text archive payload preserving the verbatim JD text."""
    posting = consolidated.posting
    date_prefix = archived_at_utc[:10]
    file_name = (
        f"{date_prefix}__{_slugify(posting.company)}__{_slugify(posting.title)}.txt"
    )
    metadata_lines = [
        "=== ARCHIVE METADATA (UNTRUSTED EXTERNAL DATA BELOW) ===",
        f"Archived At (UTC): {archived_at_utc}",
        f"Company: {posting.company}",
        f"Role Title: {posting.title}",
        f"Canonical URL: {posting.canonical_url or posting.url}",
        f"Location: {consolidated.display_location}",
        f"Matched Resume Reference (read-only): {resume_ref}",
        f"City Spread Note: {consolidated.city_spread_note or 'None'}",
        f"Prompt-Injection Flagged: {posting.prompt_injection_detected}",
        f"Prompt-Injection Reasons: {', '.join(posting.prompt_injection_reasons) or 'None'}",
        "=== BEGIN VERBATIM JOB DESCRIPTION ===",
        posting.verbatim_description,
        "=== END VERBATIM JOB DESCRIPTION ===",
        "",
    ]
    return file_name, "\n".join(metadata_lines)


def guard_resume_overwrite(explicit_user_approval: bool = False) -> None:
    """Block overwriting any Drive resume file unless explicit user approval is granted."""
    if not explicit_user_approval:
        raise ApprovalRequiredError(
            "Overwriting Drive resume files is blocked without explicit user approval."
        )


class DriveArchiverBackend(Protocol):
    """Protocol for verbatim job description archiving backends."""

    def archive_job_description(
        self,
        consolidated: ConsolidatedPosting,
        resume_ref: str,
    ) -> ArchiveResult:
        ...


class DryRunDriveArchiver:
    """Writes verbatim job description archives to a local artifact directory."""

    def __init__(self, archive_dir: str | Path) -> None:
        self.archive_dir = Path(archive_dir)
        self.archive_dir.mkdir(parents=True, exist_ok=True)

    def archive_job_description(
        self,
        consolidated: ConsolidatedPosting,
        resume_ref: str,
    ) -> ArchiveResult:
        archived_at = datetime.now(UTC).strftime("%Y-%m-%dT%H:%M:%SZ")
        file_name, content = build_verbatim_archive_document(
            consolidated=consolidated,
            resume_ref=resume_ref,
            archived_at_utc=archived_at,
        )
        target = self.archive_dir / file_name
        target.write_text(content, encoding="utf-8")
        return ArchiveResult(
            file_name=file_name,
            drive_url=f"local-archive://{file_name}",
            resume_ref=resume_ref,
            archived_at=archived_at,
            local_path=str(target),
        )


class GoogleDriveArchiver:
    """Uploads verbatim job descriptions to Google Drive (append-only, never overwrites resumes)."""

    SCOPES: tuple[str, ...] = ("https://www.googleapis.com/auth/drive.file",)

    def __init__(self, folder_id: str) -> None:
        if not folder_id:
            raise ValueError("GOOGLE_DRIVE_ARCHIVE_FOLDER_ID is required for live Drive archiving.")
        self.folder_id = folder_id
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
            creds, _ = google.auth.default(scopes=self.SCOPES)

        self._service = build("drive", "v3", credentials=creds, cache_discovery=False)
        return self._service

    def archive_job_description(
        self,
        consolidated: ConsolidatedPosting,
        resume_ref: str,
    ) -> ArchiveResult:
        from googleapiclient.http import MediaInMemoryUpload

        archived_at = datetime.now(UTC).strftime("%Y-%m-%dT%H:%M:%SZ")
        file_name, content = build_verbatim_archive_document(
            consolidated=consolidated,
            resume_ref=resume_ref,
            archived_at_utc=archived_at,
        )
        service = self._get_service()
        metadata = {
            "name": file_name,
            "parents": [self.folder_id],
            "mimeType": "text/plain",
        }
        media = MediaInMemoryUpload(
            content.encode("utf-8"),
            mimetype="text/plain",
            resumable=False,
        )
        created = (
            service.files()
            .create(body=metadata, media_body=media, fields="id,webViewLink")
            .execute()
        )
        file_id = created.get("id", "")
        web_link = created.get("webViewLink") or f"https://drive.google.com/file/d/{file_id}/view"
        return ArchiveResult(
            file_name=file_name,
            drive_url=web_link,
            resume_ref=resume_ref,
            archived_at=archived_at,
        )
