"""Candidate-profile fit scoring for AI and GenAI roles."""

from __future__ import annotations

import re

from job_tracker.models import ConsolidatedPosting, FitAssessment, SearchConfig

# Candidate core value proposition pillars & keyword weights (total = 100)
_PILLARS: dict[str, tuple[int, list[str]]] = {
    "enterprise_ai": (
        25,
        [
            "generative ai",
            "genai",
            "enterprise ai",
            "llm",
            "large language model",
            "azure openai",
            "openai",
            "production ai",
            "ai engineer",
            "ai platform",
        ],
    ),
    "multi_agent": (
        25,
        [
            "multi-agent",
            "multi agent",
            "agentic",
            "langgraph",
            "langchain",
            "orchestration",
            "tool calling",
            "function calling",
            "autonomous agent",
            "mcp",
        ],
    ),
    "rag_pipelines": (
        25,
        [
            "rag",
            "retrieval-augmented",
            "retrieval augmented",
            "vector database",
            "embeddings",
            "llamaindex",
            "hybrid search",
            "evaluation",
            "evals",
            "grounding",
        ],
    ),
    "scalable_backend": (
        25,
        [
            "python",
            "fastapi",
            "backend",
            "microservices",
            "docker",
            "kubernetes",
            "sql",
            "postgresql",
            "mongodb",
            "cloud",
            "azure",
            "aws",
            "gcp",
            "api",
        ],
    ),
}

_FIT_ORDER = {"High": 3, "Medium": 2, "Low": 1}


def meets_min_fit_band(band: str, min_band: str) -> bool:
    """Return True if `band` is at least `min_band`."""
    return _FIT_ORDER.get(band, 0) >= _FIT_ORDER.get(min_band, 2)


def _check_location_gate(consolidated: ConsolidatedPosting, config: SearchConfig) -> str | None:
    if not config.target_locations:
        return None
    combined_loc = (
        f"{consolidated.display_location} "
        f"{consolidated.posting.location} "
        f"{consolidated.posting.remote_policy}"
    ).lower()

    if not combined_loc.strip():
        return None

    target_lower = [loc.lower() for loc in config.target_locations]
    if any(loc in combined_loc for loc in target_lower):
        return None
    if config.remote_eligible and "remote" in combined_loc:
        return None
    return (
        f"Location `{consolidated.display_location}` does not match target locations "
        f"({', '.join(config.target_locations)})"
    )


def _check_language_gate(consolidated: ConsolidatedPosting, config: SearchConfig) -> str | None:
    required = [lang.strip() for lang in consolidated.posting.required_languages if lang.strip()]
    if not required:
        return None
    allowed = {lang.lower() for lang in config.allowed_languages}
    missing = [lang for lang in required if lang.lower() not in allowed]
    if missing:
        return f"Requires undeclared language(s): {', '.join(missing)}"
    return None


def score_posting(
    consolidated: ConsolidatedPosting,
    config: SearchConfig,
) -> FitAssessment:
    """Score a consolidated job posting against the candidate profile."""
    posting = consolidated.posting
    corpus = f"{posting.title}\n{posting.description}".lower()

    pillar_scores: dict[str, int] = {}
    matched_terms_by_pillar: dict[str, list[str]] = {}

    for pillar, (max_points, keywords) in _PILLARS.items():
        hits: list[str] = []
        for kw in keywords:
            if re.search(rf"(?<!\w){re.escape(kw)}(?!\w)", corpus):
                hits.append(kw)
        matched_terms_by_pillar[pillar] = hits
        # 3+ distinct hits in a pillar earns full pillar score; 2 hits = 80%; 1 hit = 50%
        if len(hits) >= 3:
            pillar_scores[pillar] = max_points
        elif len(hits) == 2:
            pillar_scores[pillar] = round(max_points * 0.8)
        elif len(hits) == 1:
            pillar_scores[pillar] = round(max_points * 0.5)
        else:
            pillar_scores[pillar] = 0

    total_score = min(100, sum(pillar_scores.values()))

    flags: list[str] = []
    if consolidated.city_spread_note:
        flags.append(consolidated.city_spread_note)
    if posting.prompt_injection_detected:
        flags.append(
            "Prompt-injection indicators detected in posting text: "
            + ", ".join(posting.prompt_injection_reasons)
        )

    # Check hard gates first
    lang_gate = _check_language_gate(consolidated, config)
    loc_gate = _check_location_gate(consolidated, config)
    gate_failed = lang_gate or loc_gate
    if lang_gate:
        flags.append(lang_gate)
    if loc_gate:
        flags.append(loc_gate)

    if gate_failed:
        band = "Low"
    elif total_score >= 70:
        band = "High"
    elif total_score >= 40:
        band = "Medium"
    else:
        band = "Low"

    # Build 2-3 concise highlight bullets
    highlights: list[str] = []
    strong_pillars = [
        (name, matched_terms_by_pillar[name])
        for name, sc in pillar_scores.items()
        if sc >= 15 and matched_terms_by_pillar[name]
    ]
    if strong_pillars:
        pillar_labels = {
            "enterprise_ai": "Enterprise AI/GenAI",
            "multi_agent": "Multi-agent orchestration",
            "rag_pipelines": "RAG pipelines",
            "scalable_backend": "Scalable backend engineering",
        }
        summary_parts = [
            f"{pillar_labels[name]} ({', '.join(terms[:3])})"
            for name, terms in strong_pillars[:3]
        ]
        highlights.append("Core alignment: " + "; ".join(summary_parts) + ".")
    else:
        highlights.append("Limited overlap with core Enterprise AI / RAG / Multi-agent stack.")

    weak_pillars = [name for name, sc in pillar_scores.items() if sc == 0]
    if weak_pillars:
        highlights.append(
            "Verify requirements for areas not explicit in snippet: "
            + ", ".join(weak_pillars[:2]).replace("_", " ")
            + "."
        )
    if flags:
        highlights.append("Flags: " + " | ".join(flags) + ".")

    return FitAssessment(
        band=band,
        score=total_score,
        pillar_scores=pillar_scores,
        highlights=highlights[:3],
        flags=flags,
        gate_failed=gate_failed,
    )
