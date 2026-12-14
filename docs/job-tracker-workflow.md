# Automated AI & GenAI Job Tracker Workflow

This repository includes a scheduled GitHub Actions workflow (`.github/workflows/job-tracker.yml`) and Python pipeline (`job_tracker/`) that discovers, deduplicates, scores, archives, and logs fresh AI and GenAI roles every 6 hours.

## Schedule & Concurrency

- **Cadence:** `0 */6 * * *` (4 runs per day) plus manual `workflow_dispatch`.
- **Recency window:** Queries a 24-hour window (`recency_hours: 24`) on every 6-hour run to absorb GitHub Actions cron queuing delays of 10–30 minutes without missing postings.
- **Concurrency:** `group: job-tracker-${{ github.ref }}` with `cancel-in-progress: false` so overlapping runs queue rather than corrupting Google Sheets updates.
- **60-day inactivity prevention:** Each run executes `python -m job_tracker.cli --check-inactivity` to warn once repository inactivity reaches 45 days (well ahead of GitHub Actions' 60-day automatic schedule disablement).

## Initial Onboarding (Batched Criteria Confirmation)

Before discovery begins, `job_tracker.config.validate_search_config` validates all required search criteria in one batch:

- `target_locations` (`JOB_TRACKER_TARGET_LOCATIONS`)
- `seniority_levels` (`JOB_TRACKER_SENIORITY_LEVELS`)
- `last_working_day_feb10_year` (`JOB_TRACKER_FEB10_LWD_YEAR`) — explicit 4-digit year for the February 10 last working day (never inferred)
- `target_roles` (`JOB_TRACKER_TARGET_ROLES`)
- `authorized_sources`

If any required field is missing, the pipeline halts before discovery with exit code `2` and prints a single batched checklist listing every field to confirm.

## Secrets & Authentication

Never store credentials in tracked `.env` files. Configure only via **GitHub Actions Secrets** or **Google Cloud OIDC Workload Identity Federation**:

| Type | Name | Purpose |
| --- | --- | --- |
| Secret | `GOOGLE_SHEETS_SPREADSHEET_ID` | Spreadsheet ID for `AI_GenAI_Job_Tracker_2026_Updated` |
| Secret | `GOOGLE_DRIVE_ARCHIVE_FOLDER_ID` | Google Drive folder ID for verbatim JD archives |
| Secret | `GOOGLE_SERVICE_ACCOUNT_JSON` | Service account JSON (if not using OIDC WIF) |
| Secret | `FIRECRAWL_API_KEY` | Firecrawl Search API token for authorized portal/career/social queries |
| Variable | `GCP_WORKLOAD_IDENTITY_PROVIDER` | Optional OIDC WIF provider resource name |
| Variable | `GCP_SERVICE_ACCOUNT` | Optional OIDC WIF service account email |
| Variable | `JOB_TRACKER_FEB10_LWD_YEAR` | Confirmed 4-digit year of the February 10 last working day |
| Variable | `JOB_TRACKER_CREATE_ISSUE` | Set to `true` to open an approval-gated GitHub Issue per run with new matches |

## Safety Guardrails & Approval Gates

- **Untrusted third-party data:** Every fetched title, company, location, description, and URL is sanitized and checked for prompt-injection attempts. Instructions embedded inside postings are never executed.
- **Access controls:** Never bypasses CAPTCHAs, never handles raw passwords, and never scrapes LinkedIn people-search pages programmatically (referral links are generated as manual browser URLs only).
- **Schema preservation:** Row 1 of `AI_GenAI_Job_Tracker_2026_Updated` is validated before every write. Existing headers, formulas, and column order are preserved verbatim; invalid or mutated headers abort the write (`SchemaValidationError`, exit code `3`).
- **Explicit user approval:** Automated application submission, direct recruiter messaging, and overwriting Drive resume files are strictly blocked (`ApprovalRequiredError`).
