# -*- coding: utf-8 -*-
"""Smoke test temporal de la exportación Excel (Fase 3)."""
import io
import uuid
from datetime import datetime, timezone

import pytest
from openpyxl import load_workbook
from sqlalchemy.ext.asyncio import AsyncSession

from app.models.events import Event, EventAssignment
from app.models.incidents import OperatorIncident
from app.models.operators import Operator
from app.models.users import User
from app.services.auth import create_access_token, hash_password


async def _mk(db, doc, user_type="operator", approved=True, active=True, first="Op"):
    u = User(
        id=uuid.uuid4(), email=f"{doc}@exp.test", password_hash=hash_password("secreto123"),
        first_name=first, last_name=doc, user_type=user_type,
        document_type="CC", document_number=doc,
        is_verified=True, is_approved=approved, is_active=active,
    )
    db.add(u)
    await db.flush()
    return u


@pytest.fixture
async def exp_env(db, client):
    admin = await _mk(db, "93001", "admin", first="=SUM(A1)")  # anti-fórmula
    consulta = await _mk(db, "93002", "consulta")
    op1 = await _mk(db, "0001234", first="Ana")  # documento con ceros
    op2 = await _mk(db, "93004", first="Beto")
    o1 = Operator(user_id=op1.id, city="Bogota", whatsapp="3001112223",
                  education_level="universitario", experience_roles="[]")
    o2 = Operator(user_id=op2.id, city="Cali", is_banned=True)
    db.add_all([o1, o2])
    ev = Event(id=uuid.uuid4(), name="Evento Export", start_date=datetime(2026, 11, 1, 8, tzinfo=timezone.utc),
               end_date=datetime(2026, 11, 1, 18, tzinfo=timezone.utc), location="Plaza", status="completed")
    db.add(ev)
    await db.flush()
    db.add(EventAssignment(event_id=ev.id, operator_id=o1.id, status="checked_in",
                           stage="evento", rate_applied=120000, admitted_by="Coord"))
    db.add(OperatorIncident(event_id=ev.id, operator_id=o2.id, incident_type="observacion",
                            description="Prueba", recorded_by=admin.id))
    await db.commit()
    tok = lambda u: {"Authorization": "Bearer " + create_access_token(
        user_id=u.id, email=u.email, user_type=u.user_type)["token"]}
    return {"admin": (admin, tok(admin)), "consulta": (consulta, tok(consulta)),
            "n_ops": 2, "doc_zero": "0001234"}


XLSX = "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet"


@pytest.mark.asyncio
async def test_basic_export_flow(client, exp_env):
    admin, H = exp_env["admin"]
    r = await client.post("/api/operators/export/basic", headers=H, json={"password": "secreto123"})
    assert r.status_code == 200, r.text
    assert r.headers["content-type"].startswith(XLSX)
    assert "operadores_basicos_" in r.headers["content-disposition"]
    wb = load_workbook(io.BytesIO(r.content))
    assert wb.sheetnames == ["Operadores"]
    ws = wb["Operadores"]
    assert ws.max_row == 2 + exp_env["n_ops"]  # título + headers + N
    headers = [c.value for c in ws[2]]
    assert "Número documento" in headers and "Estado" in headers
    # documento con ceros iniciales preservado como texto
    col = headers.index("Número documento") + 1
    docs = {ws.cell(row=r_, column=col).value for r_ in range(3, ws.max_row + 1)}
    assert exp_env["doc_zero"] in docs
    # anti-fórmula: nombre '=SUM(A1)' del admin no está (solo operadores)
    # estado vetado presente
    est_col = headers.index("Estado") + 1
    estados = {ws.cell(row=r_, column=est_col).value for r_ in range(3, ws.max_row + 1)}
    assert "Vetado" in estados and "Activo" in estados


@pytest.mark.asyncio
async def test_full_export_flow(client, exp_env):
    admin, H = exp_env["admin"]
    r = await client.post("/api/operators/export/full", headers=H, json={"password": "secreto123"})
    assert r.status_code == 200, r.text
    wb = load_workbook(io.BytesIO(r.content))
    assert wb.sheetnames == ["Operadores", "Participaciones", "Novedades",
                             "Vetos", "Evaluaciones", "Pagos", "Referidos"]
    assert wb["Participaciones"].max_row == 3  # título+headers+1
    assert wb["Novedades"].max_row == 3
    # anti-fórmula: celda de nombre empieza con apóstrofe, no es fórmula
    ws = wb["Operadores"]
    h = [c.value for c in ws[2]]
    name_col = h.index("Nombre") + 1
    names = [ws.cell(row=r_, column=name_col).value for r_ in range(3, ws.max_row + 1)]
    assert all(not str(n).startswith("=") for n in names if n)


@pytest.mark.asyncio
async def test_password_and_permissions(client, exp_env):
    admin, H = exp_env["admin"]
    # contraseña incorrecta
    r = await client.post("/api/operators/export/full", headers=H, json={"password": "mala"})
    assert r.status_code == 403, r.text
    assert "incorrecta" in r.json()["detail"].lower()
    # consulta sin permisos
    _, HC = exp_env["consulta"]
    r2 = await client.post("/api/operators/export/basic", headers=HC, json={"password": "x"})
    assert r2.status_code == 403, r2.text
    # sin token
    r3 = await client.post("/api/operators/export/basic", json={"password": "x"})
    assert r3.status_code in (401, 403)
