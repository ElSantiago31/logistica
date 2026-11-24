# -*- coding: utf-8 -*-
"""Tests de permisos y flujo de aprobacion/rechazo de operadores.

Cubre el cambio de `require_superadmin` -> `require_superadmin_or_admin`
en GET /api/operators/pending, POST /{id}/approve y POST /{id}/reject.
"""
import uuid
from datetime import date, datetime, timezone

import pytest
from httpx import AsyncClient
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.database import get_test_engine
from app.models.operators import Operator
from app.models.referrals import Referral
from app.models.users import User
from app.services.auth import create_access_token, hash_password


async def _create_user(db, email, doc, user_type="admin", is_approved=True):
    u = User(
        id=uuid.uuid4(),
        email=email,
        password_hash=hash_password("password"),
        first_name="Test",
        last_name=email.split("@")[0],
        user_type=user_type,
        document_type="CC",
        document_number=doc,
        is_verified=True,
        is_approved=is_approved,
    )
    db.add(u)
    await db.flush()
    return u


async def _create_operator(db, user_id):
    o = Operator(user_id=user_id, city="Bogota")
    db.add(o)
    await db.flush()
    return o


def _token_for(user) -> str:
    """Token JWT directo (evita rate limit de /api/auth/login: 20/min)."""
    return create_access_token(
        user_id=user.id, email=user.email, user_type=user.user_type,
    )["token"]


def _fresh_session() -> AsyncSession:
    """Sesion nueva sobre el engine de test (ver estado commiteado)."""
    factory = async_sessionmaker(
        get_test_engine(), class_=AsyncSession, expire_on_commit=False,
    )
    return factory()


@pytest.fixture
async def approvals_env(db: AsyncSession, client: AsyncClient):
    """Escenario: superadmin, admin, checkin, operador aprobado y 2 pendientes."""
    superadmin = await _create_user(db, "super.ap@test.com", "91001", "superadmin")
    admin = await _create_user(db, "admin.ap@test.com", "91002", "admin")
    checkin = await _create_user(db, "checkin.ap@test.com", "91003", "checkin")
    operator_ok = await _create_user(db, "opok.ap@test.com", "91004", "operator", is_approved=True)

    pend1 = await _create_user(db, "pend1.ap@test.com", "91005", "operator", is_approved=False)
    pend2 = await _create_user(db, "pend2.ap@test.com", "91006", "operator", is_approved=False)
    await _create_operator(db, pend1.id)
    await _create_operator(db, pend2.id)
    await db.commit()

    return {
        "superadmin": superadmin,
        "admin": admin,
        "checkin": checkin,
        "operator_ok": operator_ok,
        "pending1": pend1,
        "pending2": pend2,
        # Tokens JWT directos: 4 logins x 6 tests excedian el rate limit
        "tokens": {
            "superadmin": _token_for(superadmin),
            "admin": _token_for(admin),
            "checkin": _token_for(checkin),
            "operator": _token_for(operator_ok),
        },
    }


@pytest.mark.asyncio
async def test_admin_can_list_pending(client, approvals_env):
    """El rol admin puede listar pendientes (antes 403)."""
    resp = await client.get(
        "/api/operators/pending",
        headers={"Authorization": f"Bearer {approvals_env['tokens']['admin']}"},
    )
    assert resp.status_code == 200, resp.text
    data = resp.json()
    docs = {i["document_number"] for i in data["items"]}
    assert "91005" in docs and "91006" in docs
    assert data["total"] == 2


@pytest.mark.asyncio
async def test_admin_can_approve_operator(client, approvals_env):
    """El rol admin aprueba: is_approved=True y sale del listado."""
    token = approvals_env["tokens"]["admin"]
    uid = str(approvals_env["pending1"].id)
    resp = await client.post(
        f"/api/operators/{uid}/approve",
        headers={"Authorization": f"Bearer {token}"},
    )
    assert resp.status_code == 200, resp.text
    assert resp.json()["message"] == "Operador aprobado exitosamente"

    # Verificar estado persistido con una sesion fresca (evita identity map)
    fresh = _fresh_session()
    try:
        result = await fresh.execute(
            select(User).where(User.id == approvals_env["pending1"].id)
        )
        user = result.scalar_one()
        assert user.is_approved is True
    finally:
        await fresh.close()

    # Ya no aparece en pendientes
    resp2 = await client.get(
        "/api/operators/pending",
        headers={"Authorization": f"Bearer {token}"},
    )
    docs = {i["document_number"] for i in resp2.json()["items"]}
    assert "91005" not in docs


@pytest.mark.asyncio
async def test_superadmin_can_still_approve(client, approvals_env):
    """Regresion: superadmin mantiene acceso a pending/approve."""
    token = approvals_env["tokens"]["superadmin"]
    resp = await client.get(
        "/api/operators/pending",
        headers={"Authorization": f"Bearer {token}"},
    )
    assert resp.status_code == 200, resp.text

    resp2 = await client.post(
        f"/api/operators/{approvals_env['pending2'].id}/approve",
        headers={"Authorization": f"Bearer {token}"},
    )
    assert resp2.status_code == 200, resp2.text


@pytest.mark.asyncio
async def test_operator_cannot_approve(client, approvals_env):
    """Un operador NO puede listar pendientes ni aprobar (403)."""
    token = approvals_env["tokens"]["operator"]
    resp = await client.get(
        "/api/operators/pending",
        headers={"Authorization": f"Bearer {token}"},
    )
    assert resp.status_code == 403, resp.text

    resp2 = await client.post(
        f"/api/operators/{approvals_env['pending1'].id}/approve",
        headers={"Authorization": f"Bearer {token}"},
    )
    assert resp2.status_code == 403, resp2.text


@pytest.mark.asyncio
async def test_checkin_cannot_approve(client, approvals_env):
    """El rol checkin NO puede listar pendientes ni aprobar (403)."""
    token = approvals_env["tokens"]["checkin"]
    resp = await client.get(
        "/api/operators/pending",
        headers={"Authorization": f"Bearer {token}"},
    )
    assert resp.status_code == 403, resp.text

    resp2 = await client.post(
        f"/api/operators/{approvals_env['pending1'].id}/approve",
        headers={"Authorization": f"Bearer {token}"},
    )
    assert resp2.status_code == 403, resp2.text


@pytest.mark.asyncio
async def test_reject_by_admin_deactivates_user(client, approvals_env):
    """Rechazo por admin: is_active=False, sale de pendientes y audita."""
    token = approvals_env["tokens"]["admin"]
    uid = str(approvals_env["pending2"].id)
    resp = await client.post(
        f"/api/operators/{uid}/reject",
        headers={"Authorization": f"Bearer {token}", "Content-Type": "application/json"},
        json={"reason": "Documentos incompletos"},
    )
    assert resp.status_code == 200, resp.text
    assert resp.json()["message"] == "Operador rechazado exitosamente"

    # Verificar estado persistido con una sesion fresca
    fresh = _fresh_session()
    try:
        result = await fresh.execute(
            select(User).where(User.id == approvals_env["pending2"].id)
        )
        user = result.scalar_one()
        assert user.is_active is False
        assert user.is_approved is False
    finally:
        await fresh.close()

    # Ya no aparece en pendientes (solo exige is_active=True)
    resp2 = await client.get(
        "/api/operators/pending",
        headers={"Authorization": f"Bearer {token}"},
    )
    docs = {i["document_number"] for i in resp2.json()["items"]}
    assert "91006" not in docs


@pytest.mark.asyncio
async def test_pending_returns_full_registration_profile(db, client, approvals_env):
    """/pending devuelve TODO el perfil de registro del pendiente + referido.

    Regresion de la ITERACION 6: antes solo llegaban nombre/documentos; el
    admin debe poder revisar nacimiento, ubicacion, contacto/emergencia,
    seguridad social, educacion/experiencia/tallas y referido antes de
    aprobar.
    """
    pend1 = approvals_env["pending1"]

    # Perfil completo de registro sobre el Operator del pendiente
    result = await db.execute(select(Operator).where(Operator.user_id == pend1.id))
    op = result.scalar_one()
    op.birth_date = date(1995, 7, 14)
    op.gender = "Femenino"
    op.blood_type = "O+"
    op.address = "Calle 123 #45-67"
    op.locality = "Chapinero"
    op.whatsapp = "+573001112233"
    op.education_level = "universitario"
    op.shirt_size = "M"
    op.jacket_size = "L"
    op.has_protocol_experience = True
    op.event_size_experience = "1000"
    op.emergency_contact_name = "Maria Contacto"
    op.emergency_contact_phone = "+573004445566"
    op.experience_roles = "[]"  # sin roles conocidos -> lista vacia

    # Referido: el operador aprobado refirio al pendiente con su codigo
    referrer_op = Operator(user_id=approvals_env["operator_ok"].id, city="Bogota")
    db.add(referrer_op)
    await db.flush()
    db.add(
        Referral(
            referrer_operator_id=referrer_op.id,
            referred_operator_id=op.id,
            code_used="AC-TEST-8F3K",
            registered_at=datetime.now(timezone.utc),
        )
    )
    await db.commit()

    resp = await client.get(
        "/api/operators/pending",
        headers={"Authorization": f"Bearer {approvals_env['tokens']['admin']}"},
    )
    assert resp.status_code == 200, resp.text
    item = next(
        i for i in resp.json()["items"] if i["document_number"] == "91005"
    )

    # Datos personales / ubicacion
    assert item["birth_date"] == "1995-07-14"
    assert item["gender"] == "Femenino"
    assert item["blood_type"] == "O+"
    assert item["address"] == "Calle 123 #45-67"
    assert item["city"] == "Bogota"
    assert item["locality"] == "Chapinero"
    # Contacto y emergencia
    assert item["whatsapp"] == "+573001112233"
    assert item["phone"] == pend1.phone
    assert item["emergency_contact_name"] == "Maria Contacto"
    assert item["emergency_contact_phone"] == "+573004445566"
    # Perfil profesional y tallas
    assert item["education_level"] == "universitario"
    assert item["shirt_size"] == "M"
    assert item["jacket_size"] == "L"
    assert item["has_protocol_experience"] is True
    assert item["event_size_experience"] == "1000"
    assert item["experience_role_names"] == []
    # Seguridad social y documentos (llaves siempre presentes, valores nullables)
    assert "eps_name" in item and "pension_fund_name" in item
    assert "photo_path" in item and "photo_thumbnail_path" in item
    assert "rut_path" in item and "rut_days_remaining" in item
    assert "id_document_front_path" in item and "id_document_back_path" in item
    # Referido via Referral
    assert item["referral_code"] == "AC-TEST-8F3K"
    assert item["referrer_name"] == "Test opok.ap"
    # Metadatos de la solicitud
    assert item["created_at"] is not None


@pytest.mark.asyncio
async def test_pending_count_endpoint_matches_full_listing(client: AsyncClient, db: AsyncSession):
    """[BADGE] /pending/count: contador liviano (solo COUNT), mismos permisos."""
    hx = uuid.uuid4().hex[:6]
    admin = await _create_user(db, f"cntadmin{hx}@test.com", f"91{hx}", user_type="admin")
    pend = await _create_user(db, f"cntpend{hx}@test.com", f"92{hx}",
                              user_type="operator", is_approved=False)
    await _create_operator(db, pend.id)
    await db.commit()

    headers = {"Authorization": f"Bearer {_token_for(admin)}"}
    r = await client.get("/api/operators/pending/count", headers=headers)
    assert r.status_code == 200
    # Consistencia con el listado completo (la BD de test puede traer restos
    # de otros tests: lo que importa es que ambos calculen lo mismo)
    rfull = await client.get("/api/operators/pending", headers=headers)
    assert rfull.status_code == 200
    assert r.json()["total"] == rfull.json()["total"]
    assert r.json()["total"] >= 1

    # Mismo permiso que /pending: un operador no puede ver el contador
    r403 = await client.get("/api/operators/pending/count",
                            headers={"Authorization": f"Bearer {_token_for(pend)}"})
    assert r403.status_code == 403