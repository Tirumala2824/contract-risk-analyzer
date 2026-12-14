import asyncio
import logging
import datetime
from typing import List, Dict, Optional, Tuple

from llama_index.core import Document, VectorStoreIndex
from llama_index.llms.azure_openai import AzureOpenAI
from llama_index.embeddings.azure_openai import AzureOpenAIEmbedding
from llama_index.llms.openai import OpenAI
from llama_index.embeddings.openai import OpenAIEmbedding

from ..models import RiskDomain, RiskLevel, RiskFinding, DomainRiskResult
from ..core.config import get_settings

logger = logging.getLogger(__name__)

class ReferenceComparatorAgent:
    """Agent for comparing a document against a reference template."""
    
    def __init__(self):
        self.settings = get_settings()
        self._setup_llm()
        
    def _setup_llm(self):
        # Initialize explicit LLM and embedding instances without mutating global settings
        if self.settings.azure_openai_api_key and self.settings.azure_openai_endpoint:
            self.llm = AzureOpenAI(
                model=self.settings.azure_openai_model,
                deployment_name=self.settings.azure_openai_model,
                api_key=self.settings.azure_openai_api_key,
                azure_endpoint=self.settings.azure_openai_endpoint,
                api_version=self.settings.azure_openai_api_version,
                temperature=0.1
            )
            self.embed_model = AzureOpenAIEmbedding(
                model=self.settings.azure_embedding_model,
                deployment_name=self.settings.azure_embedding_model,
                api_key=self.settings.azure_openai_api_key,
                azure_endpoint=self.settings.azure_openai_endpoint,
                api_version=self.settings.azure_openai_api_version
            )
        elif self.settings.openai_api_key:
            self.llm = OpenAI(
                model="gpt-4o-mini",
                api_key=self.settings.openai_api_key,
                temperature=0.1
            )
            self.embed_model = OpenAIEmbedding(
                api_key=self.settings.openai_api_key
            )
        else:
            self.llm = None
            self.embed_model = None

    async def compare(
        self, 
        target_text: str, 
        reference_text: str,
        target_chunks: List[Dict],
        ref_chunks: List[Dict],
        semaphore: Optional[asyncio.Semaphore] = None,
    ) -> List[RiskFinding]:
        """Compare target document against reference."""
        logger.info("Starting reference comparison...")
        
        if not reference_text:
            logger.warning("No reference text provided for comparison")
            return []

        if not self.llm:
            return []

        sem = (
            semaphore
            if semaphore is not None
            else asyncio.Semaphore(self.settings.max_concurrent_llm_calls)
        )

        # 1. Prepare Reference and Target Documents
        ref_documents = [Document(text=c["text"]) for c in ref_chunks]
        if not ref_documents:
            ref_documents = [Document(text=reference_text)]

        target_documents = [Document(text=c["text"]) for c in target_chunks]
        if not target_documents:
            target_documents = [Document(text=target_text)]

        async def _build_index(docs: List[Document]):
            async with sem:
                return await asyncio.to_thread(
                    VectorStoreIndex.from_documents,
                    docs,
                    embed_model=self.embed_model,
                    show_progress=False,
                )

        ref_index, target_index = await asyncio.gather(
            _build_index(ref_documents),
            _build_index(target_documents),
        )
        ref_retriever = ref_index.as_retriever(similarity_top_k=5)
        target_retriever = target_index.as_retriever(similarity_top_k=3)

        # 2. Key Clauses to Compare
        key_clauses = [
            "Limitation of Liability",
            "Indemnification",
            "Termination",
            "Governing Law",
            "Payment Terms",
            "Confidentiality",
            "Warranties",
            "Data Protection"
        ]

        async def _compare_clause(clause_name: str) -> Optional[RiskFinding]:
            try:
                # Find in Reference
                async with sem:
                    ref_nodes = await ref_retriever.aretrieve(clause_name)
                ref_context = "\n".join([n.get_content() for n in ref_nodes])
                
                # Find in Target
                async with sem:
                    target_nodes = await target_retriever.aretrieve(clause_name)
                target_context = "\n".join([n.get_content() for n in target_nodes])

                # Compare
                return await self._analyze_deviation(
                    clause_name,
                    ref_context,
                    target_context,
                    semaphore=sem,
                )
            except Exception as e:
                logger.error(f"Error comparing clause {clause_name}: {e}")
                return None

        clause_results = await asyncio.gather(
            *(_compare_clause(clause_name) for clause_name in key_clauses)
        )
        findings = [finding for finding in clause_results if finding]

        return findings

    async def _analyze_deviation(
        self,
        clause_name: str,
        ref_text: str,
        target_text: str,
        semaphore: Optional[asyncio.Semaphore] = None,
    ) -> Optional[RiskFinding]:
        prompt = f"""Compare the '{clause_name}' clause.
REFERENCE:
{ref_text[:1500]}

TARGET:
{target_text[:1500]}

Determine if the Target matches the Reference. If missing, weaker, or significantly different, report it.
Respond with JSON:
{{
    "detected": true/false,
    "deviation_type": "missing"|"weaker"|"different"|"matched",
    "finding": "Description",
    "risk_level": "low"|"medium"|"high"|"critical",
    "score": 0-100,
    "explanation": "Rationale"
}}
"""
        try:
            if semaphore is not None:
                async with semaphore:
                    response = await self.llm.acomplete(prompt)
            else:
                response = await self.llm.acomplete(prompt)
            return self._parse_comparison_response(str(response), clause_name)
        except Exception as e:
            logger.error(f"LLM comparison failed for {clause_name}: {e}")
            return None

    def _parse_comparison_response(self, response: str, clause_name: str) -> Optional[RiskFinding]:
        import json
        import re
        try:
            json_match = re.search(r'\{.*\}', response, re.DOTALL)
            if json_match:
                data = json.loads(json_match.group())
                
                if not data.get("detected") or data.get("deviation_type") == "matched":
                    return None

                return RiskFinding(
                    parameter=f"Deviation: {clause_name}",
                    detected=True,
                    finding=data.get("finding", f"Deviation in {clause_name}"),
                    evidence=None,
                    risk_level=RiskLevel(data.get("risk_level", "medium").lower()),
                    score=min(100, max(0, int(data.get("score", 50)))),
                    explanation=data.get("explanation", ""),
                    recommendation="Revert to reference standard or justify deviation."
                )
        except Exception:
            return None
        return None
