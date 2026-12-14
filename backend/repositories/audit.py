from typing import List
from .base import BaseMongoRepository
from ..interfaces.audit import IAuditRepository

class MongoAuditRepository(BaseMongoRepository, IAuditRepository):
    """MongoDB implementation of audit repository."""

    async def find_by_document_id(
        self,
        document_id: str,
        owner_id: str,
        limit: int = 100,
        skip: int = 0,
    ) -> List[dict]:
        cursor = (
            self.collection.find({"document_id": document_id, "owner_id": owner_id})
            .sort("timestamp", -1)
            .skip(skip)
            .limit(limit)
        )
        results: List[dict] = []
        async for doc in cursor:
            doc["id"] = str(doc.pop("_id"))
            results.append(doc)
        return results
