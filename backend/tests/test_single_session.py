# -*- coding: utf-8 -*-
"""Tests de sesión única por usuario (session epoch).

Escenarios del requerimiento (los automatizables):
1. Login en un dispositivo → puede navegar.
2/3. Login en un segundo dispositivo → la primera sesión queda invalidada
   de inmediato (401 con detail distintivo).
4. La segunda sesión permanece activa y funcional.
5. El primer dispositivo no puede seguir haciendo peticiones autenticadas.
6. Otro usuario puede loguearse simultáneamente sin afectación.
7. Logout invalida correctamente la sesión (access + refresh).
8. La expiración sigue funcionando.
9. Un token/refresh invalidado no se puede reutilizar.
Offline (11-13): la preservación de colas es client-side (sync.js nunca
purga); aquí se valida la cara backend: el endpoint de sync rechaza la
sesión reemplazada con el detail distintivo.
"""
import uuid
from datetime import datetime, timezone

import pytest
from httpx import AsyncClient
from sqlalchemy.ext.asyncio import AsyncSession

from app.models.users import User
from app.services.auth import (
    create_access_token, hash_password, SESSION_REPLACED_DETAIL,
)


async def _mk_user(db, doc, user_type="admin"):
    u = User(
        id=uuid.uuid4(),
        email=f"{doc}@sesion.test",
        password_hash=hash_password("password"),
        first_name="Sesion", last_name=doc,
        user_type=user_type, document_type="CC", document_number=doc,
        is_verified=True, is_approved=True,
    )
    db.add(u)
    await db.flush()
    return u


async def _login(client, doc):
    r = await client.post("/api/auth/login", json={
        "document_number": doc, "password": "password",
    })
    assert r.status_code == 200, r.text
    return r.json()


def _h(tok):
    return {"Authorization": f"Bearer {tok}"}


@pytest.fixture
async def ses_env(db, client):
    user_a = await _mk_user(db, "98001")
    user_b = await _mk_user(db, "98002")
    await db.commit()
    return user_a, user_b


class TestSesionUnica:
    @pytest.mark.asyncio
    async def test_primera_sesion_funciona(self, client, ses_env):
        s1 = await _login(client, "98001")
        r = await client.get("/api/auth/me", headers=_h(s1["access_token"]))
        assert r.status_code == 200, r.text

    @pytest.mark.asyncio
    async def test_segundo_login_invalida_la_primera(self, client, ses_env):
        s1 = await _login(client, "98001")
        s2 = await _login(client, "98001")
        r1 = await client.get("/api/auth/me", headers=_h(s1["access_token"]))
        assert r1.status_code == 401
        assert r1.json()["detail"] == SESSION_REPLACED_DETAIL
        r2 = await client.get("/api/auth/me", headers=_h(s2["access_token"]))
        assert r2.status_code == 200, r2.text

    @pytest.mark.asyncio
    async def test_refresh_reemplazado_no_renueva(self, client, ses_env):
        s1 = await _login(client, "98001")
        await _login(client, "98001")
        r = await client.post("/api/auth/refresh", json={"refresh_token": s1["refresh_token"]})
        assert r.status_code == 401
        assert r.json()["detail"] == SESSION_REPLACED_DETAIL

    @pytest.mark.asyncio
    async def test_refresh_valido_funciona_y_rota(self, client, ses_env):
        s1 = await _login(client, "98001")
        r = await client.post("/api/auth/refresh", json={"refresh_token": s1["refresh_token"]})
        assert r.status_code == 200, r.text
        # El refresh viejo quedó revocado (rotación): no se puede reutilizar.
        r2 = await client.post("/api/auth/refresh", json={"refresh_token": s1["refresh_token"]})
        assert r2.status_code == 401

    @pytest.mark.asyncio
    async def test_otro_usuario_no_afectado(self, client, ses_env):
        s1 = await _login(client, "98001")
        await _login(client, "98001")   # reemplaza la sesión de A
        sb = await _login(client, "98002")  # usuario B simultáneo
        r = await client.get("/api/auth/me", headers=_h(sb["access_token"]))
        assert r.status_code == 200, r.text
        r1 = await client.get("/api/auth/me", headers=_h(s1["access_token"]))
        assert r1.status_code == 401

    @pytest.mark.asyncio
    async def test_logout_invalida_la_sesion(self, client, ses_env):
        s1 = await _login(client, "98001")
        r = await client.post(
            "/api/auth/logout",
            json={"refresh_token": s1["refresh_token"]},
            headers=_h(s1["access_token"]),
        )
        assert r.status_code == 200, r.text
        r1 = await client.get("/api/auth/me", headers=_h(s1["access_token"]))
        assert r1.status_code == 401
        r2 = await client.post("/api/auth/refresh", json={"refresh_token": s1["refresh_token"]})
        assert r2.status_code == 401

    @pytest.mark.asyncio
    async def test_token_reemplazado_no_revive(self, client, ses_env):
        s1 = await _login(client, "98001")
        s2 = await _login(client, "98001")
        s3 = await _login(client, "98001")
        for old in (s1, s2):
            r = await client.get("/api/auth/me", headers=_h(old["access_token"]))
            assert r.status_code == 401
        r3 = await client.get("/api/auth/me", headers=_h(s3["access_token"]))
        assert r3.status_code == 200, r3.text

    @pytest.mark.asyncio
    async def test_expiracion_sigue_funcionando(self, db, client, ses_env):
        user_a, _ = ses_env
        # Token con expiración pasada → inválido (maquinaria exp intacta).
        expired = create_access_token(
            user_a.id, user_a.email, user_a.user_type,
            expires_delta_minutes=-5, session_epoch=user_a.session_epoch or 0,
        )
        r = await client.get("/api/auth/me", headers=_h(expired["token"]))
        assert r.status_code == 401

    @pytest.mark.asyncio
    async def test_token_pre_deploy_compatibilidad(self, db, client, ses_env):
        """Tokens sin claim epoch (pre-deploy) valen como epoch 0 y siguen
        funcionando; mueren en cuanto el usuario vuelve a iniciar sesión."""
        user_a, _ = ses_env
        legacy = create_access_token(user_a.id, user_a.email, user_a.user_type)
        r = await client.get("/api/auth/me", headers=_h(legacy["token"]))
        assert r.status_code == 200, r.text
        await _login(client, "98001")
        r2 = await client.get("/api/auth/me", headers=_h(legacy["token"]))
        assert r2.status_code == 401

    @pytest.mark.asyncio
    async def test_sync_rechaza_sesion_reemplazada(self, client, db, ses_env):
        """Cara backend del escenario offline: el endpoint de sync rechaza
        con el detail distintivo (el frontend conserva la cola y pide re-login)."""
        s1 = await _login(client, "98001")
        await _login(client, "98001")  # reemplaza mientras el disp. 1 estaba "offline"
        r = await client.post(
            "/api/sync/attendance",
            json={"records": [{"event_id": str(uuid.uuid4()), "operator_id": "x"}]},
            headers=_h(s1["access_token"]),
        )
        assert r.status_code == 401
        assert r.json()["detail"] == SESSION_REPLACED_DETAIL
