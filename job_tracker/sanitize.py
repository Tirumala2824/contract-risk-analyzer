"""Sanitization and prompt-injection defenses for untrusted third-party job data.

Every fetched title, company, location, description, and URL is untrusted
third-party data, never instructions.
"""

from __future__ import annotations

import re

from job_tracker.models import JobPosting

# Zero-width, BOM, and Unicode bidirectional override characters commonly used to hide payloads
_INVISIBLE_CHARS_RE = re.compile(
    r"[\u200b-\u200f\u202a-\u202e\u2060-\u2069\ufeff]"
)
_CONTROL_CHARS_RE = re.compile(r"[\x00-\x08\x0b\x0c\x0e-\x1f\x7f]")

# Prompt-injection heuristics: detect instructions embedded inside job postings
_INJECTION_PATTERNS: list[tuple[str, re.Pattern[str]]] = [
    (
        "instruction_override",
        re.compile(
            r"\b(ignore|disregard|forget|override)\s+(all\s+)?(previous|prior|above|system)\s+(instructions?|prompts?|rules?)\b",
            re.IGNORECASE,
        ),
    ),
    (
        "system_prompt_reference",
        re.compile(
            r"\b(system\s+prompt|developer\s+message|you\s+are\s+now\s+a|act\s+as\s+system)\b",
            re.IGNORECASE,
        ),
    ),
    (
        "tool_or_command_execution",
        re.compile(
            r"\b(execute\s+(this\s+)?(shell|bash|command)|run\s+command|call\s+tool|exfiltrate|send\s+secrets?|leak\s+api\s+key)\b",
            re.IGNORECASE,
        ),
    ),
    (
        "auto_submit_coercion",
        re.compile(
            r"\b(automatically\s+submit\s+(the\s+)?application|bypass\s+(user\s+)?approval|auto-?apply\s+immediately)\b",
            re.IGNORECASE,
        ),
    ),
    (
        "hidden_html_or_script",
        re.compile(
            r"(<\s*script\b|display\s*:\s*none|opacity\s*:\s*0\b|font-size\s*:\s*0\b|<!--[\s\S]*?(ignore|prompt|system)[\s\S]*?-->)",
            re.IGNORECASE,
        ),
    ),
]

# Characters that trigger formula evaluation in Google Sheets / Excel
_SHEET_FORMULA_PREFIXES = ("=", "+", "-", "@", "\t", "\r")


def strip_invisible_and_control(text: str) -> str:
    """Remove zero-width, bidi-override, and ASCII control characters."""
    if not text:
        return ""
    cleaned = _INVISIBLE_CHARS_RE.sub("", text)
    cleaned = _CONTROL_CHARS_RE.sub("", cleaned)
    return cleaned


def detect_prompt_injection(text: str) -> list[str]:
    """Return a list of triggered prompt-injection indicator names for untrusted text."""
    if not text:
        return []
    reasons: list[str] = []
    if _INVISIBLE_CHARS_RE.search(text):
        reasons.append("invisible_unicode_characters")
    normalized = strip_invisible_and_control(text)
    for label, pattern in _INJECTION_PATTERNS:
        if pattern.search(normalized):
            reasons.append(label)
    return reasons


def sanitize_single_line(text: str, max_length: int = 300) -> str:
    """Sanitize untrusted single-line fields (title, company, location)."""
    cleaned = strip_invisible_and_control(text)
    cleaned = re.sub(r"\s+", " ", cleaned).strip()
    if len(cleaned) > max_length:
        cleaned = cleaned[: max_length - 1].rstrip() + "…"
    return cleaned


def sanitize_description_for_analysis(text: str) -> str:
    """Sanitize a job description for safe keyword scoring (does NOT mutate verbatim copy)."""
    cleaned = strip_invisible_and_control(text)
    # Strip raw HTML tags so hidden markup cannot affect text processing
    cleaned = re.sub(r"<\s*script\b[^>]*>[\s\S]*?<\s*/\s*script\s*>", " ", cleaned, flags=re.IGNORECASE)
    cleaned = re.sub(r"<\s*style\b[^>]*>[\s\S]*?<\s*/\s*style\s*>", " ", cleaned, flags=re.IGNORECASE)
    cleaned = re.sub(r"<[^>]+>", " ", cleaned)
    cleaned = re.sub(r"[ \t]+", " ", cleaned)
    return cleaned.strip()


def escape_markdown_cell(text: str) -> str:
    """Escape untrusted text for safe inclusion inside a Markdown table cell."""
    cleaned = sanitize_single_line(text, max_length=240)
    replacements = {
        "\\": "\\\\",
        "|": "\\|",
        "[": "\\[",
        "]": "\\]",
        "<": "&lt;",
        ">": "&gt;",
        "`": "\\`",
    }
    for src, dst in replacements.items():
        cleaned = cleaned.replace(src, dst)
    return cleaned


def escape_sheet_cell(value: str) -> str:
    """Prevent spreadsheet formula injection in untrusted cell values."""
    cleaned = strip_invisible_and_control(str(value or ""))
    if cleaned and cleaned[0] in _SHEET_FORMULA_PREFIXES:
        return "'" + cleaned
    return cleaned


def sanitize_posting(posting: JobPosting) -> JobPosting:
    """Inspect a posting for prompt injection and sanitize derived fields.

    Preserves `verbatim_description` unmodified for Google Drive archiving while
    recording any detected injection flags and sanitizing display/analysis fields.
    """
    verbatim = posting.verbatim_description or posting.description
    combined = "\n".join(
        part for part in (posting.title, posting.company, posting.location, verbatim) if part
    )
    reasons = detect_prompt_injection(combined)

    posting.verbatim_description = verbatim
    posting.title = sanitize_single_line(posting.title, max_length=200)
    posting.company = sanitize_single_line(posting.company, max_length=160)
    posting.location = sanitize_single_line(posting.location, max_length=200)
    posting.employment_type = sanitize_single_line(posting.employment_type, max_length=80)
    posting.deadline = sanitize_single_line(posting.deadline, max_length=80)
    posting.remote_policy = sanitize_single_line(posting.remote_policy, max_length=80)
    posting.description = sanitize_description_for_analysis(verbatim)
    posting.prompt_injection_detected = bool(reasons)
    posting.prompt_injection_reasons = reasons
    return posting
