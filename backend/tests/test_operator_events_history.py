# -*- coding: utf-8 -*-
"""Tests del historial de participación de operadores en eventos.

Cubre GET /api/operators/{user_id}/events:
- [SOLO CHECK-IN] únicamente participaciones con estado 'checked_in';
  confirmed / no_show / invited / standby NO aparecen.
- Campos y orden (fecha del evento desc).
- Paginación skip/limit + total.
- Operador sin eventos → lista vacía.
- Aislamiento entre operadores.
- Permisos: admin/consulta/self 200, otro operador 403, sin token 401.
"""
import uuid
from datetime import datetime, timezone

import pytest
from httpx import AsyncClient
from sqlalchemy.ext.asyncio import AsyncSession

from app.models.events import Event, EventAssignment
from app.models.operators import Operator
from app.models.roles import Role
from app.models.users import User
from app.services.auth import create_access_token, hash_password


async def _mk_user(db, doc, user_type="operator"):
    u = User(
        id=uuid.uuid4(),
        email=f"{doc}@hist.test",
        password_hash=hash_password("password"),
        first_name="Op", last_name=doc,
        user_type=user_type, document_type="CC", document_number=doc,
        is_verified=True, is_approved=True,
    )
    db.add(u)
    await db.flush()
    return u


async def _mk_operator(db, user):
    o = Operator(user_id=user.id, city="Bogota")
    db.add(o)
    await db.flush()
    return o


async def _mk_event(db, name, day):
    e = Event(
        id=uuid.uuid4(), name=name,
        start_date=datetime(2026, 10, day, 8, 0, 0, tzinfo=timezone.utc),
        end_date=datetime(2026, 10, day, 18, 0, 0, tzinfo=timezone.utc),
        location="Plaza", city="Medellín", status="completed",
    )
    db.add(e)
    await db.flush()
    return e


async def _mk_assignment(db, event, operator, role, status, stage="evento"):
    a = EventAssignment(
        event_id=event.id, operator_id=operator.id, role_id=role.id if role else None,
        status=status, stage=stage, rate_applied=120000, admitted_by="Coord Prueba",
    )
    db.add(a)
    await db.flush()
    return a


def _hdr(user):
    token = create_access_token(
        user_id=user.id, email=user.email, user_type=user.user_type,
    )["token"]
    return {"Authorization": f"Bearer {token}"}


@pytest.fixture
async def hist_env(db, client):
    role = Role(name="Operador Logístico", slug="operador_logistico_test", hierarchy_level=3)
    db.add(role)
    await db.flush()

    op_user = await _mk_user(db, "97001")
    op = await _mk_operator(db, op_user)

    e1 = await _mk_event(db, "Evento Antiguo", 1)
    e2 = await _mk_event(db, "Evento Reciente", 20)

    # Participaciones: 2 con check-in (las que DEBEN aparecer) + ruido que
    # NO debe aparecer (confirmed, no_show, invited).
    await _mk_assignment(db, e1, op, role, "checked_in")
    await _mk_assignment(db, e1, op, role, "confirmed")            # ruido
    await _mk_assignment(db, e2, op, role, "checked_in", stage="previa")
    await _mk_assignment(db, e2, op, role, "no_show", stage="desmontaje")  # ruido
    await _mk_assignment(db, e2, op, role, "invited", stage="evento")      # ruido

    # Otro operador con su propio evento (aislamiento)
    other_user = await _mk_user(db, "97002")
    other_op = await _mk_operator(db, other_user)
    e3 = await _mk_event(db, "Evento Ajeno", 10)
    await _mk_assignment(db, e3, other_op, role, "checked_in")

    # Operador sin participaciones
    empty_user = await _mk_user(db, "97003")
    await _mk_operator(db, empty_user)

    admin = await _mk_user(db, "97010", "admin")
    consulta = await _mk_user(db, "97011", "consulta")
    await db.commit()
    return op_user, other_user, empty_user, admin, consulta


@pytest.mark.asyncio
async def test_only_checked_in_included(client, hist_env):
    """[SOLO CHECK-IN] El historial excluye todo estado que no sea checked_in."""
    op_user, _, _, admin, _ = hist_env
    r = await client.get(f"/api/operators/{op_user.id}/events", headers=_hdr(admin))
    assert r.status_code == 200, r.text
    data = r.json()
    assert data["total"] == 2
    statuses = {e["status"] for e in data["events"]}
    assert statuses == {"checked_in"}, f"estados inesperados: {statuses}"
    names = [e["event_name"] for e in data["events"]]
    assert names.count("Evento Antiguo") == 1
    assert names.count("Evento Reciente") == 1

@pytest.mark.asyncio
async def test_history_fields_and_order(client, hist_env):
    op_user, _, _, admin, _ = hist_env
    r = await client.get(f"/api/operators/{op_user.id}/events", headers=_hdr(admin))
    assert r.status_code == 200, r.text
    data = r.json()
    assert data["total"] == 2
    evts = data["events"]
    # Orden por fecha desc: Reciente (día 20) primero
    assert evts[0]["event_name"] == "Evento Reciente"
    assert evts[0]["status"] == "checked_in"
    assert evts[0]["role_name"] == "Operador Logístico"
    assert evts[0]["stage_label"] == "Previa"
    assert evts[0]["rate_applied"] == 120000
    assert evts[0]["admitted_by"] == "Coord Prueba"
    assert evts[-1]["event_name"] == "Evento Antiguo"

@pytest.mark.asyncio
async def test_pagination(client, hist_env):
    op_user, _, _, admin, _ = hist_env
    r = await client.get(
        f"/api/operators/{op_user.id}/events?limit=1&skip=1", headers=_hdr(admin)
    )
    assert r.status_code == 200, r.text
    data = r.json()
    assert data["total"] == 2
    assert len(data["events"]) == 1
    # Página 2 (skip=1): el evento más antiguo
    assert data["events"][0]["event_name"] == "Evento Antiguo"
    assert data["skip"] == 1 and data["limit"] == 1

@pytest.mark.asyncio
async def test_operator_without_events(client, hist_env):
    _, _, empty_user, admin, _ = hist_env
    r = await client.get(f"/api/operators/{empty_user.id}/events", headers=_hdr(admin))
    assert r.status_code == 200, r.text
    data = r.json()
    assert data["events"] == [] and data["total"] == 0

@pytest.mark.asyncio
async def test_isolation_between_operators(client, hist_env):
    op_user, other_user, _, admin, _ = hist_env
    r = await client.get(f"/api/operators/{other_user.id}/events", headers=_hdr(admin))
    assert r.status_code == 200, r.text
    data = r.json()
    assert data["total"] == 1
    assert data["events"][0]["event_name"] == "Evento Ajeno"
    # El operador principal NO ve el evento ajeno en su historial
    r2 = await client.get(f"/api/operators/{op_user.id}/events", headers=_hdr(admin))
    names = [e["event_name"] for e in r2.json()["events"]]
    assert "Evento Ajeno" not in names

@pytest.mark.asyncio
async def test_permissions(client, hist_env):
    op_user, other_user, _, admin, consulta = hist_env
    # Admin
    r = await client.get(f"/api/operators/{op_user.id}/events", headers=_hdr(admin))
    assert r.status_code == 200
    # Consulta (solo lectura, igual que el detalle)
    r = await client.get(f"/api/operators/{op_user.id}/events", headers=_hdr(consulta))
    assert r.status_code == 200
    # El propio operador
    r = await client.get(f"/api/operators/{op_user.id}/events", headers=_hdr(op_user))
    assert r.status_code == 200
    # Otro operador → 403
    r = await client.get(f"/api/operators/{op_user.id}/events", headers=_hdr(other_user))
    assert r.status_code == 403
    # Sin token → bloqueado (la app responde 403 en autenticación ausente)
    r = await client.get(f"/api/operators/{op_user.id}/events")
    assert r.status_code in (401, 403)
