# -*- coding: utf-8 -*-
"""Tests del flujo bloquear -> habilitar (reactivar) operadores.

Regresion de la reactivacion tras bloqueo:
- unblock_operator restaura is_active, email y (desde el fix) el
  document_number liberado por block_operator: sin documento el operador
  NO puede iniciar sesion (login por document_number).
- GET /api/operators/{id} expone operator_id (PK de Operator) para que el
  detalle pueda quitar el veto (/api/incidents/bans/reactivate).
"""
import uuid

import pytest
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.database import get_test_engine
from app.models.blocked_document import BlockedDocument
from app.models.operators import Operator
from app.models.users import User
from app.services.auth import create_access_token, hash_password


def _fresh():
    factory = async_sessionmaker(get_test_engine(), class_=AsyncSession, expire_on_commit=False)
    return factory()


async def _mk(db, email, doc, user_type="admin", approved=True):
    u = User(
        id=uuid.uuid4(), email=email, password_hash=hash_password("secreto123"),
        first_name="T", last_name=doc, user_type=user_type,
        document_type="CC", document_number=doc,
        is_verified=True, is_approved=approved,
    )
    db.add(u)
    await db.flush()
    return u


@pytest.fixture
async def blk_env(db, client):
    admin = await _mk(db, "admin.blk@test.com", "92001")
    opu = await _mk(db, "op.blk@test.com", "92002", "operator")
    op_profile = Operator(user_id=opu.id, city="Bogota")
    db.add(op_profile)
    await db.commit()
    tok = create_access_token(user_id=admin.id, email=admin.email, user_type="admin")["token"]
    return {"admin_tok": tok, "admin": admin, "op_user": opu, "op_profile": op_profile}


@pytest.mark.asyncio
async def test_block_then_unblock_restores_everything(client, blk_env):
    tok = blk_env["admin_tok"]
    uid = blk_env["op_user"].id
    H = {"Authorization": f"Bearer {tok}"}

    # 1) Bloquear
    r = await client.post(f"/api/operators/{uid}/block", headers=H, json={"reason": "prueba"})
    assert r.status_code == 200, r.text

    s = _fresh()
    try:
        user = (await s.execute(select(User).where(User.id == uid))).scalar_one()
        assert user.is_active is False
        assert user.document_number is None, "el bloqueo libera el documento"
        assert "_blocked_" in user.email
        bd = (await s.execute(
            select(BlockedDocument).where(BlockedDocument.operator_user_id == uid)
        )).scalars().first()
        assert bd is not None and bd.is_active is True

        # 2) Detalle visible para admin + expone la PK de Operator (botón Quitar Veto)
        r2 = await client.get(f"/api/operators/{uid}", headers=H)
        assert r2.status_code == 200, r2.text
        body = r2.json()
        assert body["is_active"] is False
        assert body["operator_id"] == str(blk_env["op_profile"].id)

        # 3) Mientras está bloqueado no puede iniciar sesión (doc liberado)
        r_login_blocked = await client.post("/api/auth/login", json={
            "document_number": "92002", "password": "secreto123",
        })
        assert r_login_blocked.status_code == 401, r_login_blocked.text

        # 4) Habilitar (unblock)
        r3 = await client.post(f"/api/operators/{uid}/unblock", headers=H)
        assert r3.status_code == 200, r3.text
    finally:
        await s.close()

    s2 = _fresh()
    try:
        user2 = (await s2.execute(select(User).where(User.id == uid))).scalar_one()
        assert user2.is_active is True, "REACTIVACION FALLO: is_active sigue False"
        assert user2.email == "op.blk@test.com", f"email no restaurado: {user2.email}"
        # [FIX] El documento debe restaurarse desde el último bloqueo
        assert user2.document_number == "92002", (
            f"document_number no restaurado: {user2.document_number!r} "
            "(sin él el operador no puede iniciar sesión)"
        )
        bd2 = (await s2.execute(
            select(BlockedDocument).where(
                BlockedDocument.operator_user_id == uid, BlockedDocument.is_active == True
            )
        )).scalars().first()
        assert bd2 is None, "BlockedDocument sigue activo"

        # 5) Tras habilitar, el operador vuelve a poder iniciar sesión
        r_login = await client.post("/api/auth/login", json={
            "document_number": "92002", "password": "secreto123",
        })
        assert r_login.status_code == 200, r_login.text
    finally:
        await s2.close()


@pytest.mark.asyncio
async def test_ban_then_unveto_from_detail_chain(client, blk_env):
    """Cadena completa del botón 'Quitar Veto' del detalle.

    POST /api/incidents/bans (vetar) -> GET /api/operators/{id} (obtiene
    operator_id) -> POST /api/incidents/bans/reactivate?operator_id=PK
    (lo que llama unvetoOp) -> is_banned queda False.
    """
    tok = blk_env["admin_tok"]
    uid = blk_env["op_user"].id
    opk = blk_env["op_profile"].id
    H = {"Authorization": f"Bearer {tok}"}

    r = await client.post("/api/incidents/bans", headers=H, json={
        "operator_id": str(opk), "reason": "prueba de veto",
    })
    assert r.status_code == 201, r.text

    # El detalle refleja el veto y expone la PK que usa el botón
    r2 = await client.get(f"/api/operators/{uid}", headers=H)
    assert r2.status_code == 200, r2.text
    assert r2.json()["is_banned"] is True
    assert r2.json()["operator_id"] == str(opk)

    # unvetoOp() llama exactamente a esto:
    r3 = await client.post(
        f"/api/incidents/bans/reactivate?operator_id={opk}",
        headers=H, json={"unban_reason": "Veto retirado desde el detalle del operador"},
    )
    assert r3.status_code == 200, r3.text
    # [HISTORIAL] la respuesta incluye quién quitó el veto y el motivo
    body3 = r3.json()
    assert body3["is_active"] is False
    assert body3["unbanned_by"] == str(blk_env["admin"].id)
    assert body3["unbanner_name"], "falta unbanner_name (quién quitó el veto)"
    assert body3["unban_reason"] == "Veto retirado desde el detalle del operador"

    # El listado histórico (is_active=false) muestra quién/cuándo/por qué
    r4 = await client.get("/api/incidents/bans?is_active=false", headers=H)
    assert r4.status_code == 200, r4.text
    hist = [b for b in r4.json() if b["id"] == body3["id"]]
    assert hist, "el veto reactivado no aparece en el historial (is_active=false)"
    assert hist[0]["unbanner_name"], "el historial no trae unbanner_name"
    assert hist[0]["unban_reason"] == "Veto retirado desde el detalle del operador"

    s = _fresh()
    try:
        op = (await s.execute(select(Operator).where(Operator.id == opk))).scalar_one()
        assert op.is_banned is False, "el veto sigue activo tras reactivar"
    finally:
        await s.close()


