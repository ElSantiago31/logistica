"""Schemas del módulo legal (documentos versionados y consentimientos)."""
import uuid
from datetime import datetime
from typing import List, Optional

from pydantic import BaseModel, Field


class LegalDocumentOut(BaseModel):
    doc_type: str
    version: str
    title: str
    hash_sha256: str
    public_url: Optional[str] = None
    published_at: Optional[datetime] = None


class ConsentAcceptedOut(BaseModel):
    doc_type: str
    doc_version: str
    accepted_at: datetime
    accepted_at_local: datetime


class ConsentStatusOut(BaseModel):
    """Estado de los consentimientos del usuario autenticado."""
    pending: List[str]
    accepted: List[ConsentAcceptedOut]


class ConsentSubmitRequest(BaseModel):
    """Re-aceptación de documentos (login de usuarios existentes, preferencias)."""
    accepted: List[str] = Field(..., min_length=1,
                                description="Tipos de documento aceptados: terms, privacy")
    origin: str = Field("re_accept", max_length=30)


class ConsentRecordOut(BaseModel):
    id: uuid.UUID
    user_id: Optional[uuid.UUID]
    user_email: Optional[str]
    user_document: Optional[str]
    doc_type: str
    doc_version: str
    doc_hash: str
    consent_type: str
    origin: str
    method: str
    accepted_at: datetime
    accepted_at_local: datetime
    ip_address: Optional[str]
    user_agent: Optional[str]
    status: str
