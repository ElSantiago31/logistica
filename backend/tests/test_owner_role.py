# -*- coding: utf-8 -*-
"""Tests del rol Owner (jerarquía superior sobre SuperAdmins).

Reglas (ver permissions.py y routers/auth.py):
- Solo el Owner crea/promueve/degrada/desactiva/elimina SuperAdmins.
- Los superadmins YA NO pueden crear/promover SuperAdmins (403 explícito).
- Nadie edita una cuenta Owner ajena; los Owners nunca se eliminan
  permanentemente; no se puede dejar el sistema sin Owners activos.
- El rol Owner no se asigna por API (solo scripts.promote_owner).
"""
import uuid

import pytest
from httpx import AsyncClient
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.database import get_test_engine
from app.models.users import User
from app.services.auth import create_access_token, hash_password


async def _mk_user(db, doc, user_type, is_active=True):
    u = User(
        id=uuid.uuid4(),
        email=f"{doc}@owner.test",
        password_hash=hash_password("secreto123"),
        first_name="Rol",
        last_name=doc,
        user_type=user_type,
        document_type="CC",
        document_number=doc,
        is_verified=True,
        is_approved=True,
        is_active=is_active,
    )
    db.add(u)
    await db.flush()
    return u


def _hdr(user):
    token = create_access_token(
        user_id=user.id, email=user.email, user_type=user.user_type,
    )["token"]
    return {"Authorization": f"Bearer {token}"}


def _fresh_session() -> AsyncSession:
    factory = async_sessionmaker(
        get_test_engine(), class_=AsyncSession, expire_on_commit=False,
    )
    return factory()


@pytest.fixture
async def roles_env(db, client):
    owner = await _mk_user(db, "90001", "owner")
    super1 = await _mk_user(db, "90002", "superadmin")
    super2 = await _mk_user(db, "90003", "superadmin")
    await db.commit()
    return owner, super1, super2


def _payload(doc, user_type):
    return {
        "first_name": "Nuevo",
        "last_name": "Staff",
        "document_number": doc,
        "password": "clave123",
        "user_type": user_type,
    }


# --- Creación ---
class TestCreateHierarchy:
    @pytest.mark.asyncio
    async def test_owner_creates_superadmin(self, client, roles_env):
        owner, _, _ = roles_env
        r = await client.post("/api/auth/admins", json=_payload("91001", "superadmin"), headers=_hdr(owner))
        assert r.status_code == 201, r.text

    @pytest.mark.asyncio
    async def test_superadmin_cannot_create_superadmin(self, client, roles_env):
        _, super1, _ = roles_env
        r = await client.post("/api/auth/admins", json=_payload("91002", "superadmin"), headers=_hdr(super1))
        assert r.status_code == 403, r.text
        assert "Owner" in r.json()["detail"]

    @pytest.mark.asyncio
    async def test_owner_role_not_assignable_by_api(self, client, roles_env):
        owner, _, _ = roles_env
        r = await client.post("/api/auth/admins", json=_payload("91003", "owner"), headers=_hdr(owner))
        assert r.status_code == 403, r.text

    @pytest.mark.asyncio
    async def test_superadmin_still_creates_admin(self, client, roles_env):
        _, super1, _ = roles_env
        r = await client.post("/api/auth/admins", json=_payload("91004", "admin"), headers=_hdr(super1))
        assert r.status_code == 201, r.text


# --- Edición / degradación ---
class TestEditHierarchy:
    @pytest.mark.asyncio
    async def test_owner_demotes_superadmin(self, client, roles_env, db):
        owner, super1, _ = roles_env
        r = await client.put(
            f"/api/auth/admins/{super1.id}",
            json={"user_type": "admin"},
            headers=_hdr(owner),
        )
        assert r.status_code == 200, r.text

# --- Edición / degradación (continúa) ---
class TestEditHierarchyMore:
    @pytest.mark.asyncio
    async def test_superadmin_cannot_touch_another_superadmin(self, client, roles_env):
        _, super1, super2 = roles_env
        r = await client.put(
            f"/api/auth/admins/{super2.id}",
            json={"is_active": False},
            headers=_hdr(super1),
        )
        assert r.status_code == 403, r.text

    @pytest.mark.asyncio
    async def test_superadmin_cannot_edit_owner(self, client, roles_env):
        owner, super1, _ = roles_env
        r = await client.put(
            f"/api/auth/admins/{owner.id}",
            json={"first_name": "Hack"},
            headers=_hdr(super1),
        )
        assert r.status_code == 403, r.text


# --- Desactivación y eliminación ---
class TestDeleteHierarchy:
    @pytest.mark.asyncio
    async def test_owner_deactivates_superadmin(self, client, roles_env, db):
        owner, _, super2 = roles_env
        r = await client.delete(f"/api/auth/admins/{super2.id}", headers=_hdr(owner))
        assert r.status_code == 204, r.text

    @pytest.mark.asyncio
    async def test_superadmin_cannot_deactivate_superadmin(self, client, roles_env):
        _, super1, super2 = roles_env
        r = await client.delete(f"/api/auth/admins/{super2.id}", headers=_hdr(super1))
        assert r.status_code == 403, r.text

    @pytest.mark.asyncio
    async def test_owner_permanently_deletes_superadmin(self, client, roles_env, db):
        owner, _, super2 = roles_env
        r = await client.delete(f"/api/auth/admins/{super2.id}/permanent", headers=_hdr(owner))
        assert r.status_code in (200, 204), r.text
        async with _fresh_session() as s:
            gone = await s.get(User, super2.id)
            assert gone is None

    @pytest.mark.asyncio
    async def test_superadmin_cannot_permanently_delete(self, client, roles_env):
        _, super1, super2 = roles_env
        r = await client.delete(f"/api/auth/admins/{super2.id}/permanent", headers=_hdr(super1))
        assert r.status_code == 403, r.text

    @pytest.mark.asyncio
    async def test_owner_never_permanently_deleted(self, client, roles_env):
        owner, _, _ = roles_env
        r = await client.delete(f"/api/auth/admins/{owner.id}/permanent", headers=_hdr(owner))
        assert r.status_code == 403, r.text

    @pytest.mark.asyncio
    async def test_last_active_owner_cannot_deactivate_self(self, client, roles_env, db):
        owner, _, _ = roles_env
        r = await client.delete(f"/api/auth/admins/{owner.id}", headers=_hdr(owner))
        assert r.status_code == 403, r.text
        assert "Owners activos" in r.json()["detail"]


class TestOwnerInheritsEverything:
    """El Owner hereda TODOS los permisos de superadmin (regresión del fix)."""

    @pytest.mark.asyncio
    async def test_owner_creates_event(self, client, roles_env):
        owner, _, _ = roles_env
        r = await client.post(
            "/api/events/",
            json={
                "name": "Evento Owner",
                "start_date": "2026-12-01T08:00:00Z",
                "end_date": "2026-12-01T18:00:00Z",
                "location": "Plaza",
            },
            headers=_hdr(owner),
        )
        assert r.status_code in (200, 201), r.text

    @pytest.mark.asyncio
    async def test_owner_whatsapp_config_status(self, client, roles_env):
        owner, _, _ = roles_env
        r = await client.get("/api/whatsapp/config-status", headers=_hdr(owner))
        assert r.status_code == 200, r.text
