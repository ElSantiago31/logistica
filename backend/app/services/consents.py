"""Servicio de consentimientos probatorios (Ley 1581 / Ley 527).

Funciones puras reutilizables: el registro público (auth.py), la re-aceptación
por login y futuras preferencias de cookies usan las mismas primitivas.
"""
import hashlib
from datetime import datetime, timezone, timedelta

from fastapi import HTTPException, Request, status
from sqlalchemy import select

from app.models.legal import ConsentRecord, LegalDocument
from app.models.users import User

# Misma convención que novedades_excel (COLOMBIA_TZ): America/Bogota = UTC-5.
BOGOTA_TZ = timezone(timedelta(hours=-5))

# doc_type → (consent_type, requiere aceptación al registrarse)
DOC_CONSENT_TYPES = {
    "terms": "terms_acceptance",
    "privacy": "data_authorization",
    "notice": "privacy_notice_ack",
}
REQUIRED_AT_REGISTER = ("terms", "privacy")

PUBLIC_URLS = {
    "terms": "/terminos",
    "privacy": "/politica-tratamiento-datos",
    "notice": "/aviso-privacidad",
}


def _now_utc() -> datetime:
    return datetime.now(timezone.utc)


def client_ip(request: Request) -> str | None:
    """IP real detrás de nginx/Cloudflare (X-Forwarded-For/X-Real-IP → client)."""
    xff = request.headers.get("x-forwarded-for", "")
    if xff:
        return xff.split(",")[0].strip()[:45]
    xri = request.headers.get("x-real-ip")
    if xri:
        return xri.strip()[:45]
    if request.client and request.client.host:
        return request.client.host[:45]
    return None


def user_agent(request: Request) -> str | None:
    return (request.headers.get("user-agent") or None) and request.headers.get("user-agent")[:500]


async def get_active_documents(db) -> dict[str, LegalDocument]:
    """Mapa {doc_type: documento activo} (el más reciente por tipo)."""
    result = await db.execute(
        select(LegalDocument)
        .where(LegalDocument.is_active == True)  # noqa: E712
        .order_by(LegalDocument.doc_type, LegalDocument.published_at.desc())
    )
    docs: dict[str, LegalDocument] = {}
    for doc in result.scalars().all():
        docs.setdefault(doc.doc_type, doc)  # el primero de cada tipo = más reciente
    return docs


async def require_active_documents(db, types: tuple[str, ...]) -> dict[str, LegalDocument]:
    """Documentos activos requeridos; 503 si falta alguno (fallo visible y seguro)."""
    docs = await get_active_documents(db)
    missing = [t for t in types if t not in docs]
    if missing:
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail=f"Documentos legales no disponibles ({', '.join(missing)}). "
                   "Ejecute scripts/sync_legal_documents.py y contacte al administrador.",
        )
    return {t: docs[t] for t in types}


async def record_consent(
    db,
    *,
    user: User,
    doc: LegalDocument,
    origin: str,
    ip: str | None,
    ua: str | None,
    payload: str | None = None,
    commit: bool = False,
) -> ConsentRecord:
    """INSERT de la evidencia (append-only). Nunca actualiza filas previas."""
    now_utc = _now_utc()
    rec = ConsentRecord(
        user_id=user.id,
        user_email=user.email,
        user_document=user.document_number,
        document_id=doc.id,
        doc_type=doc.doc_type,
        doc_version=doc.version,
        doc_hash=doc.hash_sha256,
        consent_type=DOC_CONSENT_TYPES.get(doc.doc_type, doc.doc_type),
        origin=origin,
        method="checkbox_web",
        accepted_at=now_utc,
        accepted_at_local=now_utc.astimezone(BOGOTA_TZ).replace(tzinfo=None),
        ip_address=ip,
        user_agent=ua,
        status="granted",
        payload=payload,
    )
    db.add(rec)
    if commit:
        await db.commit()
    return rec


async def record_register_consents(db, *, user: User, request: Request) -> None:
    """Evidencia del registro público: T&C + autorización de datos (misma tx)."""
    docs = await require_active_documents(db, REQUIRED_AT_REGISTER)
    ip, ua = client_ip(request), user_agent(request)
    for doc_type in REQUIRED_AT_REGISTER:
        await record_consent(db, user=user, doc=docs[doc_type], origin="register", ip=ip, ua=ua)


async def pending_consent_types(db, user_id) -> list[str]:
    """Tipos requeridos cuya versión ACTIVA no tiene aceptación vigente del usuario.

    Criterio acordado (auditoría §9): se exige nueva aceptación solo cuando la
    versión activa difiere de la aceptada (cambio sustancial) o no existe registro.
    """
    docs = await get_active_documents(db)
    pending = []
    for doc_type in REQUIRED_AT_REGISTER:
        doc = docs.get(doc_type)
        if not doc:
            pending.append(doc_type)  # sin documento activo: exigible apenas exista
            continue
        result = await db.execute(
            select(ConsentRecord.id).where(
                ConsentRecord.user_id == user_id,
                ConsentRecord.doc_type == doc_type,
                ConsentRecord.doc_version == doc.version,
                ConsentRecord.status == "granted",
            ).limit(1)
        )
        if result.scalar_one_or_none() is None:
            pending.append(doc_type)
    return pending


def compute_hash(content: str) -> str:
    return hashlib.sha256(content.encode("utf-8")).hexdigest()
