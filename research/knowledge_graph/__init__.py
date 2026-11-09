"""Isolated temporal knowledge-graph research primitives; not wired to production."""
from .contracts import ContractError, SCHEMA_VERSION, document_eligibility, pit_availability, sha256_json, trial_spec_digest, validate_record
from .store import ImmutableConflict, KnowledgeGraphStore, RevisionError, StorageBoundaryError
from .vector_index import FastEmbedLocalProvider, PersistentVectorIndex, VectorIndexError
from .extraction_quality import QUALITY_AUDIT_VERSION, summarize_extraction_quality
from .pdf_extraction import PDF_EXTRACTION_VERSION, locate_pdf_span, parse_pdf_document, verify_pdf_page_span

__all__ = [
    "ContractError", "ImmutableConflict", "KnowledgeGraphStore", "SCHEMA_VERSION",
    "RevisionError", "StorageBoundaryError", "document_eligibility", "pit_availability", "sha256_json", "trial_spec_digest", "validate_record",
    "FastEmbedLocalProvider", "PersistentVectorIndex", "VectorIndexError",
    "QUALITY_AUDIT_VERSION", "summarize_extraction_quality",
    "PDF_EXTRACTION_VERSION", "locate_pdf_span", "parse_pdf_document", "verify_pdf_page_span",
]

