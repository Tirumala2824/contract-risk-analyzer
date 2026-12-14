from fastapi import APIRouter, HTTPException, Depends
from typing import List

from ..core.auth import AuthenticatedPrincipal, get_current_principal
from ..core.container import container
from ..interfaces.audit import IAuditRepository
from ..interfaces.documents import IDocumentRepository

router = APIRouter(prefix="/api/audit", tags=["audit"])

async def get_audit_repo() -> IAuditRepository:
    return container.audit_repository

async def get_document_repo() -> IDocumentRepository:
    return container.document_repository

@router.get("/document/{document_id}", response_model=List[dict])
async def get_document_audit_logs(
    document_id: str,
    limit: int = 100,
    skip: int = 0,
    principal: AuthenticatedPrincipal = Depends(get_current_principal),
    doc_repo: IDocumentRepository = Depends(get_document_repo),
    repo: IAuditRepository = Depends(get_audit_repo),
):
    """Get audit logs for a document owned by the authenticated principal."""
    doc = await doc_repo.get(document_id, owner_id=principal.owner_id)
    if not doc:
        raise HTTPException(status_code=404, detail="Document not found")

    return await repo.find_by_document_id(
        document_id=document_id,
        owner_id=principal.owner_id,
        limit=limit,
        skip=skip,
    )
