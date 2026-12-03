# -*- coding: utf-8 -*-
"""[LEGAL] Evidencia de consentimientos (Ley 1581) — Bloque 5.1 de la auditoría.

Valida H2 (backend rechaza registros sin consentimiento explícito), H3 (evidencia
con versión/hash/IP/UA/fechas servidor+UTC) y Fase 6 (re-aceptación de usuarios
existentes, sin marcar retroactivamente, con historial append-only).
"""
import base64
import hashlib
import io
import uuid

import pytest
from httpx import AsyncClient
from PIL import Image
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.models.legal import ConsentRecord, LegalDocument
from app.models.users import User
from app.services.auth import create_access_token, hash_password

DOCS = {
    "terms": ("v1.0", "Términos y Condiciones"),
    "privacy": ("v1.3", "Política de Tratamiento de Datos"),
}


@pytest.fixture
async def legal_docs(db: AsyncSession):
    """Versiones activas de T&C y política (equivalente del seeder en test)."""
    for doc_type, (version, title) in DOCS.items():
        content = f"contenido verificable {doc_type} {version}"
        db.add(LegalDocument(
            doc_type=doc_type, version=version, title=title,
            hash_sha256=hashlib.sha256(content.encode()).hexdigest(),
            body_html=content, public_url=f"/{doc_type}",
        ))
    await db.commit()


async def _user(db, user_type="operator"):
    u = User(
        id=uuid.uuid4(), email=f"legal{uuid.uuid4().hex[:8]}@test.com",
        password_hash=hash_password("password"), first_name="Legal",
        last_name="Consent", user_type=user_type, is_verified=True,
        is_approved=True, document_type="CC", document_number=uuid.uuid4().hex[:10],
    )
    db.add(u)
    await db.commit()
    return u


def _token_for(user) -> str:
    """Token directo con session_epoch (el login lo incrementa: sin él → 401)."""
    return create_access_token(user_id=user.id, email=user.email,
                               user_type=user.user_type,
                               session_epoch=user.session_epoch or 0)["token"]


async def _refresh(db, user):
    """Re-lee el usuario de BD (tras commits de otros endpoints)."""
    return (await db.scalars(
        select(User).where(User.id == user.id).execution_options(populate_existing=True)
    )).one()


def _img() -> str:
    buf = io.BytesIO()
    Image.new("RGB", (40, 40), color=(90, 90, 200)).save(buf, format="JPEG")
    return "data:image/jpeg;base64," + base64.b64encode(buf.getvalue()).decode()


def _reg_payload(consent=True, email=None, doc=None):
    return {
        "email": email or f"op{uuid.uuid4().hex[:8]}@test.com",
        "password": "secreto123", "first_name": "Nuevo", "last_name": "Operador",
        "phone": "3001234567", "document_type": "CC",
        "document_number": doc or uuid.uuid4().hex[:10],
        "photo_data": _img(),
        "id_document_front_data": _img(),
        "id_document_back_data": _img(),
        "accept_terms": consent,
        "accept_data_treatment": consent,
    }


@pytest.mark.asyncio
async def test_register_without_consent_is_rejected(client: AsyncClient, legal_docs):
    """[H2] Petición HTTP directa sin banderas explícitas → 400, no registra."""
    r = await client.post("/api/auth/register", json=_reg_payload(consent=False))
    assert r.status_code == 400
    assert "registrar" in r.json()["detail"].lower()


@pytest.mark.asyncio
async def test_register_records_evidence(client: AsyncClient, db: AsyncSession, legal_docs):
    """[H3] Registro con consentimiento → 2 evidencias completas + login sin pendientes."""
    payload = _reg_payload()
    r = await client.post("/api/auth/register", json=payload)
    assert r.status_code == 201, r.text

    rows = (await db.scalars(
        select(ConsentRecord).where(ConsentRecord.user_email == payload["email"])
    )).all()
    assert len(rows) == 2
    assert {rec.doc_type for rec in rows} == {"terms", "privacy"}
    for rec in rows:
        assert rec.doc_version in {v for v, _ in DOCS.values()}
        assert len(rec.doc_hash) == 64
        assert rec.origin == "register"
        assert rec.method == "checkbox_web"
        assert rec.status == "granted"
        assert rec.accepted_at is not None
        assert rec.accepted_at_local is not None  # hora Colombia (UTC-5)
        assert rec.ip_address and rec.user_agent
        assert rec.consent_type in ("terms_acceptance", "data_authorization")
        assert rec.user_document == payload["document_number"]

    # El usuario recién registrado NO tiene pendientes al loguearse
    # (login bloquea operadores pendientes de aprobación → aprobar primero)
    u = (await db.scalars(
        select(User).where(User.email == payload["email"])
    )).one()
    u.is_approved = True
    await db.commit()
    r = await client.post("/api/auth/login", json={
        "document_number": payload["document_number"],
        "password": payload["password"],
    })
    assert r.status_code == 200, r.text
    assert r.json()["legal_pending"] == []


@pytest.mark.asyncio
async def test_register_rejects_event_only_role(
    client: AsyncClient, db: AsyncSession, legal_docs
):
    """Roles event-only (p.ej. 'Operador Activaciones') no son válidos para
    registro: la API los rechaza con 400 aunque se envíen por API directa."""
    from app.models.roles import Role

    role_act = Role(
        id=uuid.uuid4(), name="Operador Activaciones",
        slug="operador_activaciones",
        area="Logística", hierarchy_level=3, is_event_only=True,
    )
    db.add(role_act)
    await db.commit()

    payload = _reg_payload()
    payload["experience_roles"] = [str(role_act.id)]
    r = await client.post("/api/auth/register", json=payload)
    assert r.status_code == 400
    assert "no son válidos" in r.json()["detail"]


@pytest.mark.asyncio
async def test_login_pending_and_reacceptance_append_only(
    client: AsyncClient, db: AsyncSession, legal_docs
):
    """[Fase 6] Existente sin evidencia → pendiente; re-acepta; historial anexa."""
    u = await _user(db)

    r = await client.post("/api/auth/login", json={
        "document_number": u.document_number, "password": "password"})
    assert r.status_code == 200
    assert set(r.json()["legal_pending"]) == {"terms", "privacy"}

    # El login incrementó session_epoch: re-leer antes de emitir el token
    u = await _refresh(db, u)
    headers = {"Authorization": f"Bearer {_token_for(u)}"}
    r = await client.get("/api/legal/consents/status", headers=headers)
    assert r.status_code == 200
    assert set(r.json()["pending"]) == {"terms", "privacy"}

    r = await client.post("/api/legal/consents",
                          json={"accepted": ["terms", "privacy"]}, headers=headers)
    assert r.status_code == 200
    assert r.json()["pending"] == []

    r = await client.get("/api/legal/consents/status", headers=headers)
    assert r.json()["pending"] == []

    # Nueva aceptación posterior: se ANEXA (nunca sobrescribe la anterior)
    r = await client.post("/api/legal/consents",
                          json={"accepted": ["privacy"]}, headers=headers)
    assert r.status_code == 200
    rows = (await db.scalars(
        select(ConsentRecord).where(ConsentRecord.user_id == u.id)
    )).all()
    assert len(rows) == 3
    assert all(x.status == "granted" for x in rows)


@pytest.mark.asyncio
async def test_documents_endpoint_and_export_csv(
    client: AsyncClient, db: AsyncSession, legal_docs
):
    """Documentos públicos con hash + export CSV restringido (403 no-admin)."""
    admin = await _user(db, user_type="superadmin")
    op = await _user(db, user_type="operator")

    r = await client.get("/api/legal/documents")
    assert r.status_code == 200
    types = {d["doc_type"] for d in r.json()}
    assert {"terms", "privacy"} <= types
    for d in r.json():
        assert len(d["hash_sha256"]) == 64 and d["version"]

    r = await client.get("/api/legal/consents/export",
                         headers={"Authorization": f"Bearer {_token_for(admin)}"})
    assert r.status_code == 200
    assert "text/csv" in r.headers["content-type"]
    assert "row_sha256" in r.text

    r = await client.get("/api/legal/consents/export",
                         headers={"Authorization": f"Bearer {_token_for(op)}"})
    assert r.status_code == 403

