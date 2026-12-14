import ast
import asyncio
import json
import pathlib
import sys
import threading
import time
import types
from datetime import datetime
from typing import Dict, List, Optional
from unittest.mock import patch

import httpx
import pytest
from llama_index.core import Settings as LlamaSettings
from pydantic import ValidationError

# backend/services/ingestion.py imports `pypdf` while requirements.txt lists `PyPDF2`.
# Provide a lightweight shim if `pypdf` is not installed so `backend.main` can be imported.
if "pypdf" not in sys.modules:
    try:
        import pypdf  # noqa: F401
    except ModuleNotFoundError:
        sys.modules["pypdf"] = types.ModuleType("pypdf")

from backend.agents.base import BaseRiskAgent
from backend.agents.comparator import ReferenceComparatorAgent
from backend.agents.factory import AgentFactory
from backend.agents.legal import LegalRiskAgent
from backend.core.config import Settings
from backend.main import app
from backend.models import AnalysisStatus, RiskDomain, RiskLevel
from backend.routes import analysis as analysis_routes
from backend.services.orchestrator import OrchestrationService


class _FakeNode:
    def __init__(self, text: str):
        self._text = text

    def get_content(self) -> str:
        return self._text


class _InFlightTracker:
    """Thread-safe tracker for verifying bounded concurrency and peak parallelism."""

    def __init__(self):
        self._lock = threading.Lock()
        self.current = 0
        self.peak = 0
        self.total_calls = 0

    def enter(self):
        with self._lock:
            self.current += 1
            self.total_calls += 1
            if self.current > self.peak:
                self.peak = self.current

    def exit(self):
        with self._lock:
            self.current -= 1


class _InMemoryAnalysisRepo:
    def __init__(self, initial: Dict[str, dict]):
        self._store = dict(initial)

    async def get(self, item_id: str) -> Optional[dict]:
        return self._store.get(item_id)

    async def add(self, data: dict) -> str:
        new_id = f"analysis-{len(self._store) + 1}"
        self._store[new_id] = {"id": new_id, **data}
        return new_id

    async def update_status(self, analysis_id: str, status: AnalysisStatus, error: Optional[str] = None):
        self._store[analysis_id]["status"] = status.value
        if error:
            self._store[analysis_id]["error"] = error

    async def update_results(self, analysis_id: str, update_data: dict):
        data = dict(update_data)
        if isinstance(data.get("status"), AnalysisStatus):
            data["status"] = data["status"].value
        self._store[analysis_id].update(data)

    async def list(self, limit: int = 50, skip: int = 0) -> list:
        return list(self._store.values())[skip : skip + limit]


class _InMemoryDocumentRepo:
    def __init__(self, initial: Dict[str, dict]):
        self._store = dict(initial)

    async def get(self, item_id: str) -> Optional[dict]:
        return self._store.get(item_id)


class _InMemoryAuditRepo:
    def __init__(self):
        self.logs: List[dict] = []

    async def add(self, data: dict) -> str:
        self.logs.append(data)
        return f"audit-{len(self.logs)}"


def test_settings_max_concurrent_llm_calls_default_and_validation():
    cfg = Settings()
    assert cfg.max_concurrent_llm_calls == 8

    custom = Settings(max_concurrent_llm_calls=4)
    assert custom.max_concurrent_llm_calls == 4

    with pytest.raises(ValidationError):
        Settings(max_concurrent_llm_calls=0)


def test_no_blocking_llamaindex_calls_on_event_loop_in_agents():
    """Static AST check verifying sync query/retrieve/complete/from_documents are not called directly."""
    repo_root = pathlib.Path(__file__).resolve().parent.parent
    targets = [
        repo_root / "backend" / "agents" / "base.py",
        repo_root / "backend" / "agents" / "comparator.py",
    ]
    forbidden_attrs = {"query", "retrieve", "complete"}

    for path in targets:
        tree = ast.parse(path.read_text(encoding="utf-8"))
        for node in ast.walk(tree):
            if isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute):
                assert node.func.attr not in forbidden_attrs, (
                    f"Synchronous .{node.func.attr}() call found in {path.name}:{node.lineno}"
                )
                assert node.func.attr != "from_documents", (
                    f"Direct .from_documents() call found in {path.name}:{node.lineno}; "
                    "must be offloaded via asyncio.to_thread"
                )


def test_setup_llm_does_not_mutate_global_llama_settings():
    original_llm = LlamaSettings._llm
    original_embed = LlamaSettings._embed_model

    fake_settings = Settings(
        azure_openai_api_key="",
        AZURE_OPENAI_URL="",
        openai_api_key="test-placeholder-key",
    )

    with (
        patch("backend.agents.base.get_settings", return_value=fake_settings),
        patch("backend.agents.base.OpenAI", return_value=object()) as mock_openai,
        patch("backend.agents.base.OpenAIEmbedding", return_value=object()) as mock_embed,
    ):
        agent = LegalRiskAgent()
        assert agent.llm is mock_openai.return_value
        assert agent.embed_model is mock_embed.return_value
        assert LlamaSettings._llm is original_llm
        assert LlamaSettings._embed_model is original_embed


@pytest.mark.asyncio
async def test_base_agent_passes_explicit_models_and_preserves_order_and_scores():
    agent = LegalRiskAgent()
    fake_llm_instance = object()
    fake_embed_instance = object()
    agent.embed_model = fake_embed_instance

    main_thread_id = threading.get_ident()
    index_thread_ids: List[int] = []
    from_documents_kwargs: List[dict] = []
    as_query_engine_kwargs: List[dict] = []

    # Inverted delays: earlier parameters sleep longer than later parameters
    # to confirm asyncio.gather preserves parameter ordering.
    param_scores = {
        "Ambiguous Clauses": (0.04, 80, "high"),
        "Missing Obligations": (0.03, 60, "high"),
        "Liability Exposure": (0.02, 90, "critical"),
        "Termination Risk": (0.015, 40, "medium"),
        "Jurisdiction Mismatch": (0.005, 10, "low"),
    }

    class _FakeQueryEngine:
        async def aquery(self, query_str: str):
            await asyncio.sleep(0.01)
            return f"Context for {query_str}"

    class _FakeIndex:
        def as_query_engine(self, **kwargs):
            as_query_engine_kwargs.append(kwargs)
            return _FakeQueryEngine()

    class _FakeLLM:
        async def acomplete(self, prompt: str):
            for name, (delay, score, level) in param_scores.items():
                if f'"{name}"' in prompt:
                    await asyncio.sleep(delay)
                    return json.dumps(
                        {
                            "detected": score >= 50,
                            "finding": f"Finding for {name}",
                            "evidence": f"Quote for {name}",
                            "risk_level": level,
                            "score": score,
                            "explanation": f"Explanation for {name}",
                            "recommendation": f"Recommendation for {name}",
                        }
                    )
            raise AssertionError(f"Unexpected prompt: {prompt}")

    agent.llm = _FakeLLM()
    fake_llm_instance = agent.llm

    def _fake_from_documents(docs, **kwargs):
        index_thread_ids.append(threading.get_ident())
        from_documents_kwargs.append(kwargs)
        time.sleep(0.02)
        return _FakeIndex()

    with patch("backend.agents.base.VectorStoreIndex.from_documents", side_effect=_fake_from_documents):
        # Also tests backward compatibility: calling analyze() without semaphore argument
        result = await agent.analyze(
            "Sample contract text",
            [{"text": "Chunk 1"}, {"text": "Chunk 2"}],
        )

    assert len(index_thread_ids) == 1
    assert index_thread_ids[0] != main_thread_id, "from_documents must run in a worker thread"
    assert from_documents_kwargs[0]["embed_model"] is fake_embed_instance
    assert as_query_engine_kwargs[0]["llm"] is fake_llm_instance

    expected_order = [p["name"] for p in agent.parameters]
    assert [f.parameter for f in result.findings] == expected_order
    assert [f.score for f in result.findings] == [80, 60, 90, 40, 10]
    assert result.domain == RiskDomain.LEGAL
    assert result.domain_score == round((80 + 60 + 90 + 40 + 10) / 5, 2)
    assert result.domain_level == RiskLevel.HIGH


@pytest.mark.asyncio
async def test_base_agent_fallback_and_error_handling_preserved():
    agent = LegalRiskAgent()
    full_text = ("reasonable efforts and unlimited liability " * 120)
    captured_contexts: Dict[str, str] = {}

    class _FailingQueryEngine:
        async def aquery(self, query_str: str):
            raise RuntimeError("RAG backend unavailable")

    class _FakeIndex:
        def as_query_engine(self, **kwargs):
            return _FailingQueryEngine()

    class _PartiallyFailingLLM:
        async def acomplete(self, prompt: str):
            if '"Ambiguous Clauses"' in prompt:
                # Simulate LLM failure -> triggers _fallback_analysis
                raise RuntimeError("LLM timeout")
            return json.dumps(
                {
                    "detected": False,
                    "finding": "No issue",
                    "risk_level": "low",
                    "score": 15,
                    "explanation": "OK",
                }
            )

    original_get_prompt = agent.get_analysis_prompt

    def _spy_get_prompt(parameter: str, context: str) -> str:
        captured_contexts[parameter] = context
        if parameter == "Termination Risk":
            # Simulate unhandled parameter exception -> default score=50 finding
            raise ValueError("Unexpected prompt error")
        return original_get_prompt(parameter, context)

    agent.llm = _PartiallyFailingLLM()
    agent.get_analysis_prompt = _spy_get_prompt

    with patch("backend.agents.base.VectorStoreIndex.from_documents", return_value=_FakeIndex()):
        result = await agent.analyze(full_text, [{"text": full_text}])

    # 1. Query failure fell back to full_text[:3000]
    for param_name, ctx in captured_contexts.items():
        assert ctx == full_text[:3000], f"{param_name} did not receive full_text[:3000]"

    by_param = {f.parameter: f for f in result.findings}

    # 2. LLM failure invoked _fallback_analysis (keyword match for "reasonable efforts" -> score 60)
    ambiguous = by_param["Ambiguous Clauses"]
    assert ambiguous.detected is True
    assert ambiguous.score == 60
    assert "Keywords detected:" in ambiguous.finding

    # 3. Unhandled parameter exception produced default score=50 RiskFinding
    termination = by_param["Termination Risk"]
    assert termination.detected is False
    assert termination.score == 50
    assert termination.risk_level == RiskLevel.MEDIUM
    assert "Analysis error: Unexpected prompt error" in termination.finding


@pytest.mark.asyncio
async def test_comparator_async_offload_bounded_concurrency_and_clause_order():
    comparator = ReferenceComparatorAgent()
    fake_embed = object()
    comparator.embed_model = fake_embed
    tracker = _InFlightTracker()
    main_thread_id = threading.get_ident()
    index_threads: List[int] = []
    embed_models_passed: List[object] = []

    clause_delays = {
        "Limitation of Liability": 0.04,
        "Indemnification": 0.01,
        "Termination": 0.03,
        "Governing Law": 0.005,
        "Payment Terms": 0.02,
        "Confidentiality": 0.015,
        "Warranties": 0.025,
        "Data Protection": 0.005,
    }

    class _FakeRetriever:
        def __init__(self, prefix: str):
            self._prefix = prefix

        async def aretrieve(self, clause_name: str):
            tracker.enter()
            try:
                await asyncio.sleep(0.01)
                return [_FakeNode(f"{self._prefix}: {clause_name}")]
            finally:
                tracker.exit()

    class _FakeIndex:
        def __init__(self, prefix: str):
            self._prefix = prefix

        def as_retriever(self, **kwargs):
            return _FakeRetriever(self._prefix)

    class _FakeLLM:
        async def acomplete(self, prompt: str):
            tracker.enter()
            try:
                for clause, delay in clause_delays.items():
                    if f"'{clause}'" in prompt:
                        await asyncio.sleep(delay)
                        if clause in ("Governing Law", "Warranties"):
                            return json.dumps({"detected": False, "deviation_type": "matched"})
                        if clause == "Confidentiality":
                            raise RuntimeError("Transient LLM failure")
                        return json.dumps(
                            {
                                "detected": True,
                                "deviation_type": "weaker",
                                "finding": f"Weaker {clause}",
                                "risk_level": "high",
                                "score": 75,
                                "explanation": f"Deviation in {clause}",
                            }
                        )
                raise AssertionError(f"Unexpected clause prompt: {prompt}")
            finally:
                tracker.exit()

    comparator.llm = _FakeLLM()

    def _fake_from_documents(docs, **kwargs):
        tracker.enter()
        try:
            index_threads.append(threading.get_ident())
            embed_models_passed.append(kwargs.get("embed_model"))
            time.sleep(0.02)
            label = "REF" if "reference" in docs[0].text.lower() else "TARGET"
            return _FakeIndex(label)
        finally:
            tracker.exit()

    sem = asyncio.Semaphore(3)
    with patch("backend.agents.comparator.VectorStoreIndex.from_documents", side_effect=_fake_from_documents):
        findings = await comparator.compare(
            target_text="Target contract text",
            reference_text="Reference template text",
            target_chunks=[{"text": "Target chunk"}],
            ref_chunks=[{"text": "Reference chunk"}],
            semaphore=sem,
        )

    assert len(index_threads) == 2
    assert all(tid != main_thread_id for tid in index_threads)
    assert all(em is fake_embed for em in embed_models_passed)
    assert tracker.peak <= 3, f"Expected peak concurrency <= 3, got {tracker.peak}"
    assert tracker.peak >= 2, f"Expected concurrent execution, got peak={tracker.peak}"

    # Matched clauses ("Governing Law", "Warranties") and failed ("Confidentiality") omitted; order preserved.
    assert [f.parameter for f in findings] == [
        "Deviation: Limitation of Liability",
        "Deviation: Indemnification",
        "Deviation: Termination",
        "Deviation: Payment Terms",
        "Deviation: Data Protection",
    ]


@pytest.mark.asyncio
async def test_orchestrator_event_loop_responsiveness_and_bounded_concurrency():
    """
    Regression test: runs OrchestrationService.run_analysis across all 6 domain agents
    (17 parameters) with delayed async LlamaIndex calls alongside a 10 ms heartbeat probe
    and concurrent GET /health and GET /api/analysis/{id}/status requests.
    """
    analysis_id = "analysis-async-1"
    document_id = "doc-async-1"
    analysis_repo = _InMemoryAnalysisRepo(
        {
            analysis_id: {
                "id": analysis_id,
                "document_id": document_id,
                "status": AnalysisStatus.PENDING.value,
                "created_at": datetime.utcnow(),
                "reference_document_id": None,
            }
        }
    )
    document_repo = _InMemoryDocumentRepo(
        {
            document_id: {
                "id": document_id,
                "original_name": "sample_msa.pdf",
                "extracted_text": "Sample enterprise MSA contract text with SLA and liability clauses.",
                "chunks": [{"text": "Chunk A"}, {"text": "Chunk B"}],
            }
        }
    )
    audit_repo = _InMemoryAuditRepo()

    max_concurrency = 8
    orchestrator = OrchestrationService(
        analysis_repository=analysis_repo,
        document_repository=document_repo,
        audit_repository=audit_repo,
        max_concurrent_llm_calls=max_concurrency,
    )

    tracker = _InFlightTracker()
    per_call_delay_s = 0.05  # 50 ms per operation -> 40 calls * 50 ms = 2000 ms sequential baseline

    class _DelayedQueryEngine:
        async def aquery(self, query_str: str):
            tracker.enter()
            try:
                await asyncio.sleep(per_call_delay_s)
                return f"Retrieved context for {query_str}"
            finally:
                tracker.exit()

    class _DelayedIndex:
        def as_query_engine(self, **kwargs):
            return _DelayedQueryEngine()

    class _DelayedLLM:
        async def acomplete(self, prompt: str):
            tracker.enter()
            try:
                await asyncio.sleep(per_call_delay_s)
                return json.dumps(
                    {
                        "detected": True,
                        "finding": "Simulated finding",
                        "evidence": "Sample clause",
                        "risk_level": "medium",
                        "score": 45,
                        "explanation": "Simulated rationale",
                        "recommendation": "Review clause",
                    }
                )
            finally:
                tracker.exit()

    def _delayed_from_documents(docs, **kwargs):
        tracker.enter()
        try:
            time.sleep(per_call_delay_s)
            return _DelayedIndex()
        finally:
            tracker.exit()

    agents = AgentFactory.get_all_agents()
    total_params = sum(len(a.parameters) for a in agents)
    assert len(agents) == 6
    assert total_params == 17
    for agent in agents:
        agent.llm = _DelayedLLM()

    # Heartbeat probe running every 10 ms to measure event-loop jitter
    stop_heartbeat = asyncio.Event()
    jitter_samples_ms: List[float] = []

    async def _heartbeat_probe():
        interval = 0.010
        expected = time.perf_counter() + interval
        while not stop_heartbeat.is_set():
            await asyncio.sleep(interval)
            now = time.perf_counter()
            jitter_ms = max(0.0, (now - expected) * 1000.0)
            jitter_samples_ms.append(jitter_ms)
            expected = now + interval

    # Concurrent HTTP probes to /health and /api/analysis/{id}/status
    app.dependency_overrides[analysis_routes.get_orchestrator] = lambda: orchestrator
    health_latencies_ms: List[float] = []
    status_latencies_ms: List[float] = []

    async def _http_probe():
        transport = httpx.ASGITransport(app=app)
        async with httpx.AsyncClient(transport=transport, base_url="http://testserver") as client:
            while not stop_heartbeat.is_set():
                t0 = time.perf_counter()
                r_health = await client.get("/health")
                health_latencies_ms.append((time.perf_counter() - t0) * 1000.0)
                assert r_health.status_code == 200

                t1 = time.perf_counter()
                r_status = await client.get(f"/api/analysis/{analysis_id}/status")
                status_latencies_ms.append((time.perf_counter() - t1) * 1000.0)
                assert r_status.status_code == 200
                await asyncio.sleep(0.025)

    try:
        with (
            patch.object(AgentFactory, "get_all_agents", return_value=agents),
            patch("backend.agents.base.VectorStoreIndex.from_documents", side_effect=_delayed_from_documents),
        ):
            heartbeat_task = asyncio.create_task(_heartbeat_probe())
            http_task = asyncio.create_task(_http_probe())

            t_start = time.perf_counter()
            ok = await orchestrator.run_analysis(analysis_id)
            wall_clock_s = time.perf_counter() - t_start

            stop_heartbeat.set()
            await asyncio.gather(heartbeat_task, http_task)
    finally:
        app.dependency_overrides.pop(analysis_routes.get_orchestrator, None)

    assert ok is True
    stored = await analysis_repo.get(analysis_id)
    assert stored["status"] == AnalysisStatus.COMPLETED.value
    assert len(stored["risk_scores"]) == 6

    # 6 index builds + 17 aquery + 17 acomplete = 40 calls
    assert tracker.total_calls == 40
    assert tracker.peak <= max_concurrency, f"Peak concurrency {tracker.peak} exceeded limit {max_concurrency}"
    assert tracker.peak > 1, "Agents and parameters executed sequentially instead of concurrently"

    # Sequential baseline is 40 * 50 ms = 2.0 s; bounded async should achieve >= 3.0x speedup (< 0.67 s)
    sequential_baseline_s = tracker.total_calls * per_call_delay_s
    speedup = sequential_baseline_s / wall_clock_s
    assert speedup >= 3.0, (
        f"Expected >= 3.0x speedup over {sequential_baseline_s:.2f}s sequential baseline, "
        f"got {speedup:.2f}x (wall_clock={wall_clock_s:.3f}s)"
    )

    assert len(jitter_samples_ms) >= 10
    max_jitter_ms = max(jitter_samples_ms)
    assert max_jitter_ms < 50.0, f"Event-loop max heartbeat jitter {max_jitter_ms:.2f} ms exceeded 50 ms"

    assert len(health_latencies_ms) >= 3
    assert max(health_latencies_ms) < 100.0, f"/health latency {max(health_latencies_ms):.2f} ms exceeded 100 ms"
    assert len(status_latencies_ms) >= 3
    assert max(status_latencies_ms) < 100.0, f"/status latency {max(status_latencies_ms):.2f} ms exceeded 100 ms"
