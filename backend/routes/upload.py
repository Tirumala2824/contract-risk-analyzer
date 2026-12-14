from fastapi import APIRouter, UploadFile, File, Form, HTTPException, BackgroundTasks, Depends
from typing import Optional

from ..models import UploadResponse, DocumentResponse, AnalysisMode
from ..core.auth import AuthenticatedPrincipal, get_current_principal
from ..core.container import container
from ..interfaces.services import IDocumentService

router = APIRouter(prefix="/api", tags=["upload"])

async def get_document_service() -> IDocumentService:
    return container.document_service

@router.post("/upload", response_model=UploadResponse)
async def upload_document(
    background_tasks: BackgroundTasks,
    file: UploadFile = File(...),
    mode: AnalysisMode = Form(AnalysisMode.PRE_SIGNED),
    reference_file: Optional[UploadFile] = File(None),
    principal: AuthenticatedPrincipal = Depends(get_current_principal),
    service: IDocumentService = Depends(get_document_service)
):
    """Upload a document for risk analysis."""
    return await service.upload_document(
        file,
        mode,
        principal.owner_id,
        reference_file,
        background_tasks,
    )

@router.get("/documents/{document_id}", response_model=DocumentResponse)
async def get_document(
    document_id: str,
    principal: AuthenticatedPrincipal = Depends(get_current_principal),
    service: IDocumentService = Depends(get_document_service)
):
    """Get document details by ID."""
    return await service.get_document(document_id, owner_id=principal.owner_id)

@router.get("/documents")
async def list_documents(
    limit: int = 20, 
    skip: int = 0,
    principal: AuthenticatedPrincipal = Depends(get_current_principal),
    service: IDocumentService = Depends(get_document_service)
):
    """List all uploaded documents for the authenticated principal."""
    return await service.list_documents(owner_id=principal.owner_id, limit=limit, skip=skip)
