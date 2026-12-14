from abc import abstractmethod
from typing import List
from ..models import AuditLog
from .base import IRepository

class IAuditRepository(IRepository[AuditLog]):
    """Interface for audit log persistence."""

    @abstractmethod
    async def find_by_document_id(
        self,
        document_id: str,
        owner_id: str,
        limit: int = 100,
        skip: int = 0,
    ) -> List[dict]:
        pass
