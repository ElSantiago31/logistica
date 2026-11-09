# -*- coding: utf-8 -*-
"""Tests del rol Consulta (solo lectura: nómina y operadores).

Reglas:
- Nómina: VER payable/status y DESCARGAR planilla. Nada de firmar,
  pagar, facturas, uniformes ni sync.
- Operadores: listar y ver detalle. Nada de editar/borrar/aprobar.
- Eventos: solo listar (para navegar a la nómina). Nada de crear/editar.
- Regresión owner: hereda nómina completa (fix de jerarquía).
"""
import uuid
from datetime import datetime, timezone

import pytest
from httpx import AsyncClient
from sqlalchemy.ext.asyncio import AsyncSession

from app.models.events import Event, EventAssignment
from app.models.operators import Operator
from app.models.users import User
from app.services.auth import create_access_token, hash_password


async def _mk_user(db, doc, user_type):
    u = User(
        id=uuid.uuid4(),
        email=f"{doc}@consulta.test",
        password_hash=hash_password("password"),
        first_name="Rol",
        last_name=doc,
        user_type=user_type,
        document_type="CC",
        document_number=doc,
        is_verified=True,
        is_approved=True,
    )
    db.add(u)
    await db.flush()
    return u


def _hdr(user):
    token = create_access_token(
        user_id=user.id, email=user.email, user_type=user.user_type,
    )["token"]
    return {"Authorization": f"Bearer {token}"}


@pytest.fixture
async def consulta_env(db, client):
    event = Event(
        id=uuid.uuid4(),
        name="Evento Consulta",
        start_date=datetime(2026, 9, 1, 8, 0, 0, tzinfo=timezone.utc),
        end_date=datetime(2026, 9, 1, 18, 0, 0, tzinfo=timezone.utc),
        location="Plaza",
        status="active",
    )
    db.add(event)
    await db.flush()

    op_user = User(
        id=uuid.uuid4(), email=None,
        password_hash=hash_password("password"),
        first_name="Op", last_name="Consulta",
        user_type="operator", document_type="CC", document_number="95000",
        is_verified=True, is_approved=True,
    )
    db.add(op_user)
    await db.flush()
    op = Operator(user_id=op_user.id, city="Bogota")
    db.add(op)
    await db.flush()
    assignment = EventAssignment(
        event_id=event.id, operator_id=op.id, status="checked_in",
    )
    db.add(assignment)

    consulta = await _mk_user(db, "96000", "consulta")
    owner = await _mk_user(db, "96001", "owner")
    await db.commit()
    return event, assignment, op_user, consulta, owner


# --- Nómina: ver + imprimir ---
class TestConsultaNomina:
    @pytest.mark.asyncio
    async def test_payable(self, client, consulta_env):
        event, _, _, consulta, _ = consulta_env
        r = await client.get(f"/api/payroll/events/{event.id}/payable", headers=_hdr(consulta))
        assert r.status_code == 200, r.text

    @pytest.mark.asyncio
    async def test_status(self, client, consulta_env):
        event, _, _, consulta, _ = consulta_env
        r = await client.get(f"/api/payroll/events/{event.id}/status", headers=_hdr(consulta))
        assert r.status_code == 200, r.text

    @pytest.mark.asyncio
    async def test_planilla(self, client, consulta_env):
        event, _, _, consulta, _ = consulta_env
        r = await client.get(f"/api/payroll/events/{event.id}/planilla-coordinador", headers=_hdr(consulta))
        assert r.status_code == 200, r.text

    @pytest.mark.asyncio
    async def test_cannot_sign(self, client, consulta_env):
        _, assignment, _, consulta, _ = consulta_env
        r = await client.post(
            f"/api/payroll/assignments/{assignment.id}/sign",
            json={"signature_data": "data:image/png;base64,AAAA"},
            headers=_hdr(consulta),
        )
        assert r.status_code == 403, r.text

    @pytest.mark.asyncio
    async def test_cannot_pay(self, client, consulta_env):
        _, _, _, consulta, _ = consulta_env
        r = await client.post(f"/api/payroll/records/{uuid.uuid4()}/pay", headers=_hdr(consulta))
        assert r.status_code == 403, r.text

    @pytest.mark.asyncio
    async def test_cannot_invoice(self, client, consulta_env):
        _, _, _, consulta, _ = consulta_env
        r = await client.get(f"/api/payroll/invoices/{uuid.uuid4()}", headers=_hdr(consulta))
        assert r.status_code == 403, r.text

    @pytest.mark.asyncio
    async def test_cannot_sync(self, client, consulta_env):
        _, _, _, consulta, _ = consulta_env
        r = await client.post("/api/payroll/sync", json={"records": []}, headers=_hdr(consulta))
        assert r.status_code == 403, r.text


# --- Operadores: solo lectura ---
class TestConsultaOperadores:
    @pytest.mark.asyncio
    async def test_list_operators(self, client, consulta_env):
        _, _, _, consulta, _ = consulta_env
        r = await client.get("/api/operators/", headers=_hdr(consulta))
        assert r.status_code == 200, r.text

    @pytest.mark.asyncio
    async def test_operator_detail(self, client, consulta_env):
        _, _, op_user, consulta, _ = consulta_env
        r = await client.get(f"/api/operators/{op_user.id}", headers=_hdr(consulta))
        assert r.status_code == 200, r.text

    @pytest.mark.asyncio
    async def test_cannot_update_operator(self, client, consulta_env):
        _, _, op_user, consulta, _ = consulta_env
        r = await client.put(
            f"/api/operators/{op_user.id}", json={"first_name": "Hack"},
            headers=_hdr(consulta),
        )
        assert r.status_code == 403, r.text

    @pytest.mark.asyncio
    async def test_cannot_delete_operator(self, client, consulta_env):
        _, _, op_user, consulta, _ = consulta_env
        r = await client.delete(f"/api/operators/{op_user.id}", headers=_hdr(consulta))
        assert r.status_code == 403, r.text

    @pytest.mark.asyncio
    async def test_cannot_approve(self, client, consulta_env):
        _, _, op_user, consulta, _ = consulta_env
        r = await client.post(f"/api/operators/{op_user.id}/approve", headers=_hdr(consulta))
        assert r.status_code == 403, r.text


# --- Eventos: solo listar para navegar ---
class TestConsultaEventos:
    @pytest.mark.asyncio
    async def test_list_events(self, client, consulta_env):
        _, _, _, consulta, _ = consulta_env
        r = await client.get("/api/events/", headers=_hdr(consulta))
        assert r.status_code == 200, r.text

    @pytest.mark.asyncio
    async def test_cannot_create_event(self, client, consulta_env):
        _, _, _, consulta, _ = consulta_env
        r = await client.post("/api/events/", json={"name": "X"}, headers=_hdr(consulta))
        assert r.status_code in (403, 422), r.text


# --- Regresión: owner hereda nómina ---
class TestOwnerNominaRegression:
    @pytest.mark.asyncio
    async def test_owner_payable(self, client, consulta_env):
        event, _, _, _, owner = consulta_env
        r = await client.get(f"/api/payroll/events/{event.id}/payable", headers=_hdr(owner))
        assert r.status_code == 200, r.text

    @pytest.mark.asyncio
    async def test_owner_list_events(self, client, consulta_env):
        _, _, _, _, owner = consulta_env
        r = await client.get("/api/events/", headers=_hdr(owner))
        assert r.status_code == 200, r.text
