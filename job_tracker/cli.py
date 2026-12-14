"""CLI entrypoint for the scheduled GitHub Actions job tracker workflow."""

from __future__ import annotations

import argparse
import json
import os
import subprocess
import sys
from dataclasses import asdict
from datetime import UTC, datetime
from pathlib import Path

from job_tracker.config import load_raw_config, validate_search_config
from job_tracker.drive import (
    DriveArchiverBackend,
    DryRunDriveArchiver,
    GoogleDriveArchiver,
)
from job_tracker.models import ConfigurationValidationError, SchemaValidationError
from job_tracker.pipeline import run_pipeline
from job_tracker.sheets import GoogleSheetsTracker, InMemoryTracker, TrackerBackend


def check_repo_inactivity(warn_days: int = 45) -> tuple[int | None, str]:
    """Check days since last git commit to warn before GitHub's 60-day cron disablement."""
    try:
        out = subprocess.check_output(
            ["git", "log", "-1", "--format=%ct"],
            stderr=subprocess.DEVNULL,
            text=True,
        ).strip()
        last_ts = int(out)
    except (subprocess.SubprocessError, ValueError, FileNotFoundError):
        return None, "Could not determine last commit timestamp from git history."

    now_ts = int(datetime.now(UTC).timestamp())
    days_inactive = max(0, (now_ts - last_ts) // 86400)
    if days_inactive >= warn_days:
        return (
            days_inactive,
            (
                f"WARNING: Repository has had no commits for {days_inactive} days. "
                "GitHub Actions automatically disables scheduled workflows after 60 days of "
                "repository inactivity. Push a commit or re-enable the workflow to keep the "
                "6-hour job tracker active."
            ),
        )
    return (
        days_inactive,
        (
            f"Repository activity heartbeat OK ({days_inactive} days since last commit; "
            "60-day GitHub Actions schedule auto-disable threshold not approached)."
        ),
    )


def _build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="python -m job_tracker.cli",
        description="Run the automated AI & GenAI job discovery and tracking pipeline.",
    )
    parser.add_argument(
        "--config",
        default=os.environ.get("JOB_TRACKER_CONFIG_PATH", "job_tracker/config.json"),
        help="Path to search criteria JSON config file.",
    )
    parser.add_argument(
        "--dry-run",
        action="store_true",
        help="Run without writing to live Google Sheets or Google Drive.",
    )
    parser.add_argument(
        "--fixtures",
        default="",
        help="Optional path to a local JSON fixture file of postings.",
    )
    parser.add_argument(
        "--recency-hours",
        type=int,
        default=None,
        help="Override recency window in hours (default from config: 24).",
    )
    parser.add_argument(
        "--output-dir",
        default="artifacts/job_tracker",
        help="Directory to write digest Markdown, summary JSON, and dry-run archives.",
    )
    parser.add_argument(
        "--check-inactivity",
        action="store_true",
        help="Check repository commit age against GitHub's 60-day schedule disable threshold.",
    )
    return parser


def main(argv: list[str] | None = None) -> int:
    parser = _build_parser()
    args = parser.parse_args(argv)

    if args.check_inactivity:
        _, message = check_repo_inactivity()
        print(message)
        return 0

    raw_cfg = load_raw_config(args.config)
    if args.recency_hours is not None:
        raw_cfg["recency_hours"] = args.recency_hours

    try:
        config = validate_search_config(raw_cfg)
    except ConfigurationValidationError as exc:
        print(exc.checklist, file=sys.stderr)
        return 2

    output_dir = Path(args.output_dir)
    output_dir.mkdir(parents=True, exist_ok=True)

    dry_run = args.dry_run or os.environ.get("JOB_TRACKER_DRY_RUN", "").lower() == "true"

    tracker: TrackerBackend
    archiver: DriveArchiverBackend
    if dry_run:
        tracker = InMemoryTracker()
        archiver = DryRunDriveArchiver(output_dir / "drive_archives")
    else:
        sheet_id = os.environ.get("GOOGLE_SHEETS_SPREADSHEET_ID", "").strip()
        drive_folder_id = os.environ.get("GOOGLE_DRIVE_ARCHIVE_FOLDER_ID", "").strip()
        if not sheet_id or not drive_folder_id:
            print(
                "Missing required live secrets: set GOOGLE_SHEETS_SPREADSHEET_ID and "
                "GOOGLE_DRIVE_ARCHIVE_FOLDER_ID in GitHub Actions Secrets, or run with --dry-run.",
                file=sys.stderr,
            )
            return 2
        tracker = GoogleSheetsTracker(
            spreadsheet_id=sheet_id,
            worksheet_name=config.tracker_worksheet_name,
        )
        archiver = GoogleDriveArchiver(folder_id=drive_folder_id)

    try:
        summary, digest_md = run_pipeline(
            config=config,
            tracker=tracker,
            archiver=archiver,
            dry_run=dry_run,
            fixture_path=args.fixtures or None,
        )
    except SchemaValidationError as exc:
        print(f"Schema validation aborted pipeline: {exc}", file=sys.stderr)
        return 3

    digest_path = output_dir / "job_tracker_digest.md"
    digest_path.write_text(digest_md, encoding="utf-8")

    summary_path = output_dir / "job_tracker_summary.json"
    summary_dict = asdict(summary)
    summary_path.write_text(
        json.dumps(summary_dict, indent=2, default=str),
        encoding="utf-8",
    )

    step_summary_file = os.environ.get("GITHUB_STEP_SUMMARY", "").strip()
    if step_summary_file:
        with open(step_summary_file, "a", encoding="utf-8") as fh:
            fh.write(digest_md + "\n")

    print(
        f"Job tracker run complete: discovered={summary.raw_postings_found}, "
        f"duplicates_skipped={summary.duplicates_skipped}, "
        f"multi_city_consolidated={summary.multi_city_consolidated}, "
        f"logged={summary.qualified_logged}, "
        f"archives={summary.drive_archives_created}, "
        f"external_submissions={summary.external_submissions_sent}"
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
