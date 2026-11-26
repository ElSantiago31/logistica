"""Router legal — documentos versionados y evidencia de consentimientos.

Endpoints:
- GET  /api/legal/documents            (público) versiones activas con hash
- GET  /api/legal/consents/status      (auth) pendientes + aceptaciones del usuario
- POST /api/legal/consents             (auth) re-aceptación (login usuarios existentes)
- GET  /api/legal/consents/export      (superadmin/admin) CSV probatorio con hash por fila
- GET  /api/legal/consents/by-user/{id} (superadmin/admin) historial de un usuario
"""
import csv
import io
import json
import uuid

from fastapi import APIRouter, Depends, HTTPException, Request, status
from fastapi.responses import StreamingResponse
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.database import get_db
from app.dependencies.auth import get_current_active_user, require_superadmin_or_admin
from app.models.legal import ConsentRecord
from app.models.users import User
from app.schemas.legal import (
    ConsentRecordOut,
    ConsentStatusOut,
    ConsentSubmitRequest,
    LegalDocumentOut,
)
from app.services.consents import (
    PUBLIC_URLS,
    client_ip,
    get_active_documents,
    pending_consent_types,
    record_consent,
    user_agent,
)

router = APIRouter(prefix="/api/legal", tags=["Legal"])


@router.get("/documents", response_model=list[LegalDocumentOut])
async def list_active_documents(db: AsyncSession = Depends(get_db)):
    docs = await get_active_documents(db)
    return [LegalDocumentOut(
        doc_type=d.doc_type, version=d.version, title=d.title, hash_sha256=d.hash_sha256,
        public_url=PUBLIC_URLS.get(d.doc_type) or d.public_url, published_at=d.published_at,
    ) for d in docs.values()]


@router.get("/consents/status", response_model=ConsentStatusOut)
async def my_consent_status(
    current_user: User = Depends(get_current_active_user),
    db: AsyncSession = Depends(get_db),
):
    pending = await pending_consent_types(db, current_user.id)
    result = await db.execute(
        select(ConsentRecord)
        .where(ConsentRecord.user_id == current_user.id,
               ConsentRecord.status == "granted")
        .order_by(ConsentRecord.accepted_at.desc())
        .limit(50)
    )
    accepted = [
        {"doc_type": r.doc_type, "doc_version": r.doc_version,
         "accepted_at": r.accepted_at, "accepted_at_local": r.accepted_at_local}
        for r in result.scalars().all()
    ]
    return ConsentStatusOut(pending=pending, accepted=accepted)


@router.post("/consents")
async def submit_consents(
    body: ConsentSubmitRequest,
    request: Request,
    current_user: User = Depends(get_current_active_user),
    db: AsyncSession = Depends(get_db),
):
    """Re-aceptación de documentos vigentes (pantalla post-login, preferencias)."""
    docs = await get_active_documents(db)
    unknown = [t for t in body.accepted if t not in docs]
    if unknown:
        raise HTTPException(400, f"Documentos desconocidos: {', '.join(unknown)}")
    ip, ua = client_ip(request), user_agent(request)
    origin = (body.origin or "re_accept")[:30]
    for doc_type in body.accepted:
        await record_consent(db, user=current_user, doc=docs[doc_type],
                             origin=origin, ip=ip, ua=ua)
    await db.commit()
    pending = await pending_consent_types(db, current_user.id)
    return {"message": "Aceptaciones registradas", "pending": pending}


def _row_csv(r: ConsentRecord) -> list:
    return [
        str(r.id), str(r.user_id or ""), r.user_email or "", r.user_document or "",
        r.doc_type, r.doc_version, r.doc_hash, r.consent_type, r.origin, r.method,
        r.accepted_at.isoformat() if r.accepted_at else "",
        r.accepted_at_local.isoformat() if r.accepted_at_local else "",
        r.ip_address or "", r.user_agent or "", r.status, r.payload or "",
    ]


@router.get("/consents/by-user/{user_id}", response_model=list[ConsentRecordOut])
async def consents_by_user(
    user_id: uuid.UUID,
    current_user: User = Depends(require_superadmin_or_admin),
    db: AsyncSession = Depends(get_db),
):
    result = await db.execute(
        select(ConsentRecord)
        .where(ConsentRecord.user_id == user_id)
        .order_by(ConsentRecord.accepted_at.asc())
    )
    return result.scalars().all()


@router.get("/consents/export")
async def export_consents(
    current_user: User = Depends(require_superadmin_or_admin),
    db: AsyncSession = Depends(get_db),
):
    """CSV probatorio completo: cada fila incluye su hash SHA-256 de verificación."""
    result = await db.execute(
        select(ConsentRecord).order_by(ConsentRecord.accepted_at.asc())
    )
    rows = result.scalars().all()

    buf = io.StringIO()
    w = csv.writer(buf)
    w.writerow(["record_id", "user_id", "user_email", "user_document", "doc_type",
                "doc_version", "doc_hash", "consent_type", "origin", "method",
                "accepted_at_utc", "accepted_at_bogota", "ip_address", "user_agent",
                "status", "payload", "row_sha256"])
    for r in rows:
        cells = _row_csv(r)
        digest = __import__("hashlib").sha256(("|".join(cells)).encode("utf-8")).hexdigest()
        w.writerow(cells + [digest])
    buf.seek(0)
    return StreamingResponse(
        iter([buf.getvalue()]),
        media_type="text/csv",
        headers={"Content-Disposition": 'attachment; filename="consentimientos.csv"'},
    )
