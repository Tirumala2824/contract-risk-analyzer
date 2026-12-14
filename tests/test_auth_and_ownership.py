"""Tests for JWT bearer authentication, ownership isolation, CORS, and fail-closed config."""

import datetime
import secrets
from typing import Any, Dict, List, Optional, Tuple

import jwt
import pytest
from bson import ObjectId
from fastapi.testclient import TestClient

from backend.core.config import Settings, get_settings
from backend.interfaces.analysis import IAnalysisRepository
from backend.interfaces.audit import IAuditRepository
from backend.interfaces.documents import IDocumentRepository
from backend.interfaces.services import IIngestionService
from backend.main import app
from backend.models import AnalysisStatus, DocumentStatus, RiskLevel
from backend.routes import analysis as analysis_routes
from backend.routes import audit as audit_routes
from backend.routes import upload as upload_routes
from backend.services.document_service import DocumentService
from backend.services.orchestrator import OrchestrationService


class InMemoryRepo:
    """In-memory repository matching BaseMongoRepository owner_id filtering semantics."""

    def __init__(self) -> None:
        self.items: Dict[str, Dict[str, Any]] = {}

    async def get(self, id: str, owner_id: Optional[str] = None) -> Optional[Dict[str, Any]]:
        item = self.items.get(id)
        if item is None:
            return None
        if owner_id is not None and item.get("owner_id") != owner_id:
            return None
        return dict(item)

    async def list(
        self,
        limit: int = 100,
        skip: int = 0,
        owner_id: Optional[str] = None,
    ) -> List[Dict[str, Any]]:
        matched = []
        for item_id, item in self.items.items():
            if owner_id is not None and item.get("owner_id") != owner_id:
                continue
            copy = dict(item)
            copy["id"] = item_id
            matched.append(copy)
        return matched[skip : skip + limit]

    async def add(self, entity: Dict[str, Any]) -> str:
        item_id = str(ObjectId())
        record = dict(entity)
        record["_id"] = item_id
        self.items[item_id] = record
        return item_id

    async def update(self, id: str, entity: Dict[str, Any]) -> bool:
        if id not in self.items:
            return False
        self.items[id].update(entity)
        return True

    async def delete(self, id: str) -> bool:
        return self.items.pop(id, None) is not None


class InMemoryDocumentRepository(InMemoryRepo, IDocumentRepository):
    async def update_status(
        self,
        id: str,
        status: DocumentStatus,
        error_message: Optional[str] = None,
    ) -> bool:
        if id not in self.items:
            return False
        self.items[id]["status"] = status.value
        if error_message:
            self.items[id]["error_message"] = error_message
        return True

    async def update_content(
        self,
        id: str,
        text: str,
        chunks: List[dict],
        metadata: Optional[dict],
    ) -> bool:
        if id not in self.items:
            return False
        self.items[id].update(
            {
                "extracted_text": text,
                "chunks": chunks,
                "status": DocumentStatus.COMPLETED.value,
            }
        )
        if metadata:
            self.items[id]["metadata"] = metadata
        return True


class InMemoryAnalysisRepository(InMemoryRepo, IAnalysisRepository):
    async def update_status(
        self,
        id: str,
        status: AnalysisStatus,
        error_message: Optional[str] = None,
    ) -> bool:
        if id not in self.items:
            return False
        self.items[id]["status"] = status.value
        if error_message:
            self.items[id]["error_message"] = error_message
        return True

    async def update_results(self, id: str, results: dict) -> bool:
        if id not in self.items:
            return False
        self.items[id].update(results)
        return True


class InMemoryAuditRepository(InMemoryRepo, IAuditRepository):
    async def find_by_document_id(
        self,
        document_id: str,
        owner_id: str,
        limit: int = 100,
        skip: int = 0,
    ) -> List[dict]:
        matched = []
        for item_id, item in self.items.items():
            if item.get("document_id") == document_id and item.get("owner_id") == owner_id:
                copy = dict(item)
                copy["id"] = item_id
                copy.pop("_id", None)
                matched.append(copy)
        matched.sort(key=lambda entry: entry.get("timestamp", datetime.datetime.min), reverse=True)
        return matched[skip : skip + limit]


class StubIngestionService(IIngestionService):
    def validate_file(self, filename: str, file_size: int) -> Tuple[bool, str]:
        if filename.endswith((".pdf", ".docx", ".xlsx")) and file_size > 0:
            return True, "Valid"
        return False, "Invalid file"

    async def save_file(self, filename: str, content: bytes) -> Tuple[str, str]:
        return f"stored_{filename}", f"/tmp/stored_{filename}"

    async def extract_text(self, document_id: str) -> bool:
        return True


def _mint_jwt(
    signing_key: str,
    subject: str = "user-a",
    issuer: str = "https://auth.example.com",
    audience: str = "contract-risk-analyzer",
    expires_delta: datetime.timedelta = datetime.timedelta(minutes=15),
    tenant_id: Optional[str] = None,
    extra_claims: Optional[Dict[str, Any]] = None,
) -> str:
    now = datetime.datetime.now(datetime.timezone.utc)
    payload: Dict[str, Any] = {
        "sub": subject,
        "iss": issuer,
        "aud": audience,
        "iat": now,
        "exp": now + expires_delta,
    }
    if tenant_id is not None:
        payload["tenant_id"] = tenant_id
    if extra_claims:
        payload.update(extra_claims)
    return jwt.encode(payload, signing_key, algorithm="HS256")


@pytest.fixture()
def auth_env(monkeypatch: pytest.MonkeyPatch) -> Dict[str, str]:
    signing_key = secrets.token_hex(32)
    issuer = "https://auth.example.com"
    audience = "contract-risk-analyzer"

    monkeypatch.setenv("APP_ENV", "local")
    monkeypatch.setenv("JWT_VERIFICATION_KEY", signing_key)
    monkeypatch.setenv("JWT_ALGORITHMS", "HS256")
    monkeypatch.setenv("JWT_ISSUER", issuer)
    monkeypatch.setenv("JWT_AUDIENCE", audience)
    monkeypatch.setenv("CORS_ALLOWED_ORIGINS", "http://localhost:8000,http://127.0.0.1:8000")
    get_settings.cache_clear()

    yield {"key": signing_key, "issuer": issuer, "audience": audience}
    get_settings.cache_clear()


@pytest.fixture()
def test_context(auth_env: Dict[str, str]):
    doc_repo = InMemoryDocumentRepository()
    analysis_repo = InMemoryAnalysisRepository()
    audit_repo = InMemoryAuditRepository()
    ingestion_service = StubIngestionService()

    orchestrator = OrchestrationService(analysis_repo, doc_repo, audit_repo)
    document_service = DocumentService(ingestion_service, orchestrator, doc_repo, audit_repo)

    async def noop_process(*args, **kwargs):
        return None

    document_service._process_and_analyze = noop_process

    app.dependency_overrides[upload_routes.get_document_service] = lambda: document_service
    app.dependency_overrides[analysis_routes.get_orchestrator] = lambda: orchestrator
    app.dependency_overrides[audit_routes.get_audit_repo] = lambda: audit_repo
    app.dependency_overrides[audit_routes.get_document_repo] = lambda: doc_repo

    try:
        client = TestClient(app)
        yield {
            "client": client,
            "doc_repo": doc_repo,
            "analysis_repo": analysis_repo,
            "audit_repo": audit_repo,
            "auth": auth_env,
        }
    finally:
        app.dependency_overrides.clear()


ALL_GET_ENDPOINTS = [
    "/api/documents",
    "/api/documents/doc-001",
    "/api/analysis",
    "/api/analysis/ana-001/status",
    "/api/analysis/ana-001/results",
    "/api/analysis/ana-001/summary",
    "/api/audit/document/doc-001",
]


def test_all_eight_endpoints_reject_unauthenticated_requests(test_context):
    client: TestClient = test_context["client"]

    for path in ALL_GET_ENDPOINTS:
        response = client.get(path)
        assert response.status_code == 401, f"{path} returned {response.status_code}"
        assert response.headers.get("www-authenticate") == "Bearer"

    upload_response = client.post(
        "/api/upload",
        files={"file": ("contract.pdf", b"%PDF-1.4 sample", "application/pdf")},
    )
    assert upload_response.status_code == 401
    assert upload_response.headers.get("www-authenticate") == "Bearer"


def test_invalid_tokens_return_401_without_leaking_secrets(test_context):
    client: TestClient = test_context["client"]
    auth = test_context["auth"]

    expired = _mint_jwt(auth["key"], expires_delta=datetime.timedelta(minutes=-5))
    wrong_sig = _mint_jwt(secrets.token_hex(32))
    wrong_iss = _mint_jwt(auth["key"], issuer="https://wrong-issuer.example")
    wrong_aud = _mint_jwt(auth["key"], audience="wrong-audience")
    missing_sub = _mint_jwt(auth["key"], subject="   ")
    malformed = "not-a-jwt-token"

    for bad_token in [expired, wrong_sig, wrong_iss, wrong_aud, missing_sub, malformed]:
        resp = client.get("/api/documents", headers={"Authorization": f"Bearer {bad_token}"})
        assert resp.status_code == 401
        assert auth["key"] not in resp.text
        assert bad_token not in resp.text


def test_unconfigured_auth_fails_closed(monkeypatch: pytest.MonkeyPatch, test_context):
    client: TestClient = test_context["client"]
    auth = test_context["auth"]
    valid_token = _mint_jwt(auth["key"])

    monkeypatch.setenv("JWT_VERIFICATION_KEY", "")
    get_settings.cache_clear()

    resp = client.get("/api/documents", headers={"Authorization": f"Bearer {valid_token}"})
    assert resp.status_code == 401


def test_authenticated_owner_flow_and_cross_user_isolation(test_context):
    client: TestClient = test_context["client"]
    auth = test_context["auth"]
    doc_repo: InMemoryDocumentRepository = test_context["doc_repo"]
    analysis_repo: InMemoryAnalysisRepository = test_context["analysis_repo"]
    audit_repo: InMemoryAuditRepository = test_context["audit_repo"]

    token_a = _mint_jwt(auth["key"], subject="user-a")
    token_b = _mint_jwt(auth["key"], subject="user-b")
    headers_a = {"Authorization": f"Bearer {token_a}"}
    headers_b = {"Authorization": f"Bearer {token_b}"}

    # User A uploads a contract
    upload_resp = client.post(
        "/api/upload",
        headers=headers_a,
        files={"file": ("nda.pdf", b"%PDF-1.4 confidential", "application/pdf")},
    )
    assert upload_resp.status_code == 200
    body = upload_resp.json()
    doc_id = body["document_id"]
    analysis_id = body["analysis_id"]

    # Verify owner_id persisted across document, analysis, and audit logs
    assert doc_repo.items[doc_id]["owner_id"] == "user-a"
    assert analysis_repo.items[analysis_id]["owner_id"] == "user-a"
    assert any(
        entry.get("document_id") == doc_id and entry.get("owner_id") == "user-a"
        for entry in audit_repo.items.values()
    )

    # Mark analysis completed so results/summary return full payload
    analysis_repo.items[analysis_id].update(
        {
            "status": AnalysisStatus.COMPLETED.value,
            "overall_score": 42.0,
            "overall_level": RiskLevel.HIGH.value,
            "executive_summary": "Confidential summary",
            "risk_scores": {},
        }
    )

    # User A can access all own resources
    assert client.get(f"/api/documents/{doc_id}", headers=headers_a).status_code == 200
    docs_a = client.get("/api/documents", headers=headers_a).json()
    assert [d["id"] for d in docs_a["documents"]] == [doc_id]

    analyses_a = client.get("/api/analysis", headers=headers_a).json()
    assert [a["id"] for a in analyses_a["analyses"]] == [analysis_id]

    assert client.get(f"/api/analysis/{analysis_id}/status", headers=headers_a).status_code == 200
    assert client.get(f"/api/analysis/{analysis_id}/results", headers=headers_a).status_code == 200
    assert client.get(f"/api/analysis/{analysis_id}/summary", headers=headers_a).status_code == 200

    audit_a = client.get(f"/api/audit/document/{doc_id}", headers=headers_a)
    assert audit_a.status_code == 200
    assert len(audit_a.json()) >= 2

    # User B cannot access User A's resources (all return 404, lists are empty)
    assert client.get(f"/api/documents/{doc_id}", headers=headers_b).status_code == 404
    assert client.get(f"/api/analysis/{analysis_id}/status", headers=headers_b).status_code == 404
    assert client.get(f"/api/analysis/{analysis_id}/results", headers=headers_b).status_code == 404
    assert client.get(f"/api/analysis/{analysis_id}/summary", headers=headers_b).status_code == 404
    assert client.get(f"/api/audit/document/{doc_id}", headers=headers_b).status_code == 404

    assert client.get("/api/documents", headers=headers_b).json()["documents"] == []
    assert client.get("/api/analysis", headers=headers_b).json()["analyses"] == []


def test_tenant_isolation(test_context):
    client: TestClient = test_context["client"]
    auth = test_context["auth"]

    tenant1_user1 = {"Authorization": f"Bearer {_mint_jwt(auth['key'], subject='u1', tenant_id='tenant-1')}"}
    tenant1_user2 = {"Authorization": f"Bearer {_mint_jwt(auth['key'], subject='u2', tenant_id='tenant-1')}"}
    tenant2_user = {"Authorization": f"Bearer {_mint_jwt(auth['key'], subject='u3', tenant_id='tenant-2')}"}

    upload_resp = client.post(
        "/api/upload",
        headers=tenant1_user1,
        files={"file": ("msa.pdf", b"%PDF-1.4 tenant-1", "application/pdf")},
    )
    assert upload_resp.status_code == 200
    doc_id = upload_resp.json()["document_id"]

    assert client.get(f"/api/documents/{doc_id}", headers=tenant1_user2).status_code == 200
    assert client.get(f"/api/documents/{doc_id}", headers=tenant2_user).status_code == 404


def test_health_endpoint_is_public(test_context):
    client: TestClient = test_context["client"]
    resp = client.get("/health")
    assert resp.status_code == 200
    payload = resp.json()
    assert payload["status"] == "healthy"
    assert "jwt_verification_key" not in payload


def test_cors_restricts_origins(test_context):
    client: TestClient = test_context["client"]

    allowed = client.options(
        "/api/documents",
        headers={
            "Origin": "http://localhost:8000",
            "Access-Control-Request-Method": "GET",
            "Access-Control-Request-Headers": "Authorization",
        },
    )
    assert allowed.headers.get("access-control-allow-origin") == "http://localhost:8000"
    assert allowed.headers.get("access-control-allow-credentials") == "true"

    disallowed = client.options(
        "/api/documents",
        headers={
            "Origin": "https://untrusted.example.com",
            "Access-Control-Request-Method": "GET",
            "Access-Control-Request-Headers": "Authorization",
        },
    )
    assert disallowed.headers.get("access-control-allow-origin") is None


def test_fail_closed_config_in_non_local_environment():
    with pytest.raises(RuntimeError, match="Missing required JWT authentication configuration"):
        Settings(
            app_env="production",
            jwt_verification_key="",
            jwt_issuer="",
            jwt_audience="",
        )

    with pytest.raises(ValueError, match="wildcard"):
        Settings(
            app_env="local",
            cors_allowed_origins="*",
        )

    with pytest.raises(ValueError, match="none"):
        Settings(
            app_env="local",
            jwt_algorithms="none",
        )
