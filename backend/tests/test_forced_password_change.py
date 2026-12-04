# -*- coding: utf-8 -*-
"""Tests del cambio obligatorio de contraseña (credenciales autogeneradas).

Reglas (ver ``routers/auth.login`` / ``routers/auth.change_password``):
- El import crea operadores con contraseña NumDocumento+TipoDocumento
  (ej: 1027522598CC). El login responde ``must_change_password=true``
  mientras el hash siga siendo el autogenerado (detección stateless,
  retroactiva para todos los operadores ya importados).
- ``GET /api/auth/password-status`` reporta lo mismo (guard del perfil).
- ``POST /api/auth/change-password``:
  * nueva == actual → 400
  * nueva == autogenerada → 400 (evita "cambiar" por el mismo valor)
  * tras un cambio válido el login ya NO exige el cambio.
- Solo aplica a operadores: staff nunca recibe la bandera.
- La página ``/enrolamiento/cambiar-password`` existe (redirección del login).
"""
import uuid

import pytest
from httpx import AsyncClient
from sqlalchemy.ext.asyncio import AsyncSession

from app.models.users import User
from app.services.auth import default_operator_password, hash_password


async def _mk_user(db: AsyncSession, doc: str, password: str,
                   user_type: str = "operator", document_type: str = "CC") -> User:
    u = User(
        id=uuid.uuid4(),
        email=f"{doc}@pw.test",
        password_hash=hash_password(password),
        first_name="Pw",
        last_name="Test",
        user_type=user_type,
        document_type=document_type,
        document_number=doc,
        is_verified=True,
        is_approved=True,
    )
    db.add(u)
    await db.flush()
    # Commit: el login del test va por otra sesión (client/get_test_db) y en
    # Postgres un flush SIN commit no es visible para otra conexión.
    await db.commit()
    return u


async def _login(client: AsyncClient, doc: str, password: str) -> dict:
    resp = await client.post("/api/auth/login", json={
        "document_number": doc, "password": password,
    })
    assert resp.status_code == 200, resp.text
    return resp.json()


@pytest.mark.asyncio
async def test_default_operator_password_pattern():
    """Patrón única fuente de verdad: doc + TIPO sin acentos, tipo en mayúsculas."""
    assert default_operator_password("1027522598", "CC") == "1027522598CC"
    assert default_operator_password("1027522598", "cc") == "1027522598CC"
    assert default_operator_password(" 555001 ", "CE") == "555001CE"
    # Debe coincidir EXACTAMENTE con lo que genera el import (delegación)
    from app.services.operator_import import _build_password
    assert _build_password("1027522598", "CC") == default_operator_password("1027522598", "CC")


@pytest.mark.asyncio
async def test_login_flags_default_credentials(db, client):
    """Operador importado (contraseña autogenerada doc+tipo) → must_change_password=true."""
    doc = "555100"
    await _mk_user(db, doc, default_operator_password(doc, "CC"))
    data = await _login(client, doc, "555100CC")
    assert data["must_change_password"] is True


@pytest.mark.asyncio
async def test_password_status_endpoint(db, client):
    """/api/auth/password-status: true con autogenerada, false tras cambiarla."""
    doc = "555101"
    await _mk_user(db, doc, default_operator_password(doc, "CC"))
    token = (await _login(client, doc, "555101CC"))["access_token"]
    headers = {"Authorization": f"Bearer {token}"}

    resp = await client.get("/api/auth/password-status", headers=headers)
    assert resp.status_code == 200, resp.text
    assert resp.json()["must_change_password"] is True

    resp = await client.post("/api/auth/change-password", headers=headers, json={
        "current_password": "555101CC",
        "new_password": "MiNuevaClave9",
        "confirm_new_password": "MiNuevaClave9",
    })
    assert resp.status_code == 200, resp.text

    resp = await client.get("/api/auth/password-status", headers=headers)
    assert resp.json()["must_change_password"] is False


@pytest.mark.asyncio
async def test_after_change_login_no_flag(db, client):
    """Tras cambiar la contraseña, el login ya no exige el cambio."""
    doc = "555102"
    await _mk_user(db, doc, default_operator_password(doc, "CC"))
    token = (await _login(client, doc, "555102CC"))["access_token"]

    resp = await client.post("/api/auth/change-password",
                             headers={"Authorization": f"Bearer {token}"}, json={
        "current_password": "555102CC",
        "new_password": "ClavePersonal7",
        "confirm_new_password": "ClavePersonal7",
    })
    assert resp.status_code == 200, resp.text

    data = await _login(client, doc, "ClavePersonal7")
    assert data["must_change_password"] is False


@pytest.mark.asyncio
async def test_login_no_flag_custom_password(db, client):
    """Operador con contraseña propia (registro público) → sin bandera."""
    doc = "555103"
    await _mk_user(db, doc, "ClavePropia123")
    data = await _login(client, doc, "ClavePropia123")
    assert data["must_change_password"] is False


@pytest.mark.asyncio
async def test_staff_never_flagged(db, client):
    """Staff (admin) nunca recibe la bandera aunque su contraseña coincida con el patrón."""
    doc = "555104"
    await _mk_user(db, doc, "555104CC", user_type="admin")
    data = await _login(client, doc, "555104CC")
    assert data["must_change_password"] is False


@pytest.mark.asyncio
async def test_change_password_validations(db, client):
    """Validaciones del cambio: nueva==actual, nueva==autogenerada y mismatch → 400."""
    doc = "555105"
    await _mk_user(db, doc, default_operator_password(doc, "CC"))
    token = (await _login(client, doc, "555105CC"))["access_token"]
    headers = {"Authorization": f"Bearer {token}"}

    # Cambio válido → 200
    resp = await client.post("/api/auth/change-password", headers=headers, json={
        "current_password": "555105CC",
        "new_password": "PrimeraClave8",
        "confirm_new_password": "PrimeraClave8",
    })
    assert resp.status_code == 200, resp.text

    # nueva == autogenerada (doc + tipo, aunque ya no sea la actual) → 400:
    # sin esta regla el operador podría "volver" a la autogenerada y el login
    # volvería a exigir el cambio.
    resp = await client.post("/api/auth/change-password", headers=headers, json={
        "current_password": "PrimeraClave8",
        "new_password": "555105CC",
        "confirm_new_password": "555105CC",
    })
    assert resp.status_code == 400, resp.text
    assert "autogenerada" in resp.json()["detail"]

    # nueva == actual → 400
    resp = await client.post("/api/auth/change-password", headers=headers, json={
        "current_password": "PrimeraClave8",
        "new_password": "PrimeraClave8",
        "confirm_new_password": "PrimeraClave8",
    })
    assert resp.status_code == 400, resp.text
    assert "diferente" in resp.json()["detail"]

    # confirmación no coincide → 400 (regla preexistente)
    resp = await client.post("/api/auth/change-password", headers=headers, json={
        "current_password": "PrimeraClave8",
        "new_password": "SegundaClave8",
        "confirm_new_password": "OtraCosa9",
    })
    assert resp.status_code == 400, resp.text

    # El intento fallido no debe haber cambiado la contraseña
    data = await _login(client, doc, "PrimeraClave8")
    assert data["must_change_password"] is False


@pytest.mark.asyncio
async def test_change_password_page_route(client):
    """La página /enrolamiento/cambiar-password existe y renderiza el formulario."""
    resp = await client.get("/enrolamiento/cambiar-password")
    assert resp.status_code == 200
    assert "Cambia tu contraseña" in resp.text
    assert "contraseña generada automáticamente" in resp.text