"""Legal compliance models — documentos legales versionados y evidencia de consentimientos.

Ley 1581/2012 + Decreto 1377/2013 + Ley 527/1999 (valor probatorio).

Diseño:
- ``LegalDocument``: catálogo de versiones de documentos (T&C, política, aviso).
  Cada versión archiva su contenido (``body_html``) y su hash SHA-256, de modo que
  la copia aceptada quede verificable aunque el documento público cambie después.
- ``ConsentRecord``: evidencia INMUTABLE (solo INSERT). Nunca se actualiza ni
  borra: las revocatorias se registran en filas nuevas. Es autocontenida: además
  del FK al documento copia doc_type/versión/hash para no depender de él.
"""
import uuid
from datetime import datetime

from sqlalchemy import DateTime, ForeignKey, String, Text
from sqlalchemy.orm import Mapped, mapped_column

from app.models.base import BaseModel


class LegalDocument(BaseModel):
    """Versión archivada de un documento legal publicado."""
    __tablename__ = "legal_documents"

    doc_type: Mapped[str] = mapped_column(String(20), nullable=False, index=True)  # terms|privacy|notice
    version: Mapped[str] = mapped_column(String(20), nullable=False)
    title: Mapped[str] = mapped_column(String(200), nullable=False)
    hash_sha256: Mapped[str] = mapped_column(String(64), nullable=False, unique=True, index=True)
    body_html: Mapped[str] = mapped_column(Text, nullable=True)  # copia verificable del contenido
    public_url: Mapped[str] = mapped_column(String(200), nullable=True)  # ej. /terminos
    published_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default="now()"
    )


class ConsentRecord(BaseModel):
    """Evidencia probatoria de una aceptación/autorización (append-only)."""
    __tablename__ = "consent_records"

    user_id: Mapped[uuid.UUID | None] = mapped_column(
        ForeignKey("users.id", ondelete="SET NULL"), nullable=True, index=True
    )
    # Snapshot del usuario (la evidencia lo identifica aunque la cuenta se elimine)
    user_email: Mapped[str | None] = mapped_column(String(255), nullable=True)
    user_document: Mapped[str | None] = mapped_column(String(20), nullable=True)

    document_id: Mapped[uuid.UUID | None] = mapped_column(
        ForeignKey("legal_documents.id", ondelete="SET NULL"), nullable=True
    )
    # Snapshot autocontenido del documento aceptado
    doc_type: Mapped[str] = mapped_column(String(20), nullable=False, index=True)
    doc_version: Mapped[str] = mapped_column(String(20), nullable=False)
    doc_hash: Mapped[str] = mapped_column(String(64), nullable=False)

    consent_type: Mapped[str] = mapped_column(String(30), nullable=False, index=True)
    # register | re_accept | cookie_banner | profile_update
    origin: Mapped[str] = mapped_column(String(30), nullable=False, index=True)
    method: Mapped[str] = mapped_column(String(30), nullable=False, default="checkbox_web")

    accepted_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)  # UTC
    # Hora del servidor con referencia explícita de zona (America/Bogota, UTC-5)
    accepted_at_local: Mapped[datetime] = mapped_column(DateTime(timezone=False), nullable=False)

    ip_address: Mapped[str | None] = mapped_column(String(45), nullable=True)
    user_agent: Mapped[str | None] = mapped_column(String(500), nullable=True)

    status: Mapped[str] = mapped_column(String(10), nullable=False, default="granted", index=True)
    revoked_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    revoked_origin: Mapped[str | None] = mapped_column(String(30), nullable=True)
    # Payload opcional (p. ej. preferencias de cookies) — JSON string
    payload: Mapped[str | None] = mapped_column(Text, nullable=True)
