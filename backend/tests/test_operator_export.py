# -*- coding: utf-8 -*-
"""Smoke test temporal de la exportación Excel (Fase 3)."""
import io
import uuid
from datetime import datetime, timezone

import pytest
from openpyxl import load_workbook
from sqlalchemy.ext.asyncio import AsyncSession

from app.models.events import Event, EventAssignment
from app.models.incidents import OperatorBan, OperatorIncident
from app.models.operators import Operator
from app.models.referrals import Referral, ReferralCode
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
    # [REGRESIÓN hoja Vetos/Referidos] datos en esas tablas (el bug del Row
    # de una sola entidad solo aparece cuando HAY filas que iterar).
    db.add(OperatorBan(operator_id=o2.id, reason="Veto de prueba", banned_by=admin.id))
    db.add(ReferralCode(operator_id=o2.id, code="AC-TEST-1", created_by=admin.id))
    db.add(Referral(referrer_operator_id=o2.id, referred_operator_id=o1.id,
                    code_used="AC-TEST-1",
                    registered_at=datetime(2026, 11, 1, 12, 0, tzinfo=timezone.utc)))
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
    # [REGRESIÓN] hojas Vetos y Referidos con datos reales (bug del Row)
    assert wb["Vetos"].max_row == 3, "el veto de prueba no se exportó"
    vh = [c.value for c in wb["Vetos"][2]]
    motivo = wb["Vetos"].cell(row=3, column=vh.index("Motivo") + 1).value
    assert motivo == "Veto de prueba"
    assert wb["Referidos"].max_row == 4, "esperados 2 registros de referidos"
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


@pytest.mark.asyncio
async def test_superadmin_can_export(client, db, exp_env):
    """Rol superior al admin (superadmin) también puede exportar."""
    sa = await _mk(db, "93009", "superadmin")
    await db.commit()
    H = {"Authorization": "Bearer " + create_access_token(
        user_id=sa.id, email=sa.email, user_type=sa.user_type)["token"]}
    r = await client.post("/api/operators/export/basic", headers=H, json={"password": "secreto123"})
    assert r.status_code == 200, r.text


@pytest.mark.asyncio
async def test_exports_all_operators_regardless_of_batches(client, db, monkeypatch):
    """[SIN PAGINACIÓN] Exporta TODOS los operadores aunque haya varios lotes."""
    from app.services import operator_export as svc
    monkeypatch.setattr(svc, "BATCH_SIZE", 7)  # forzar paginación interna
    admin = await _mk(db, "93999", "admin")
    docs = []
    for i in range(23):
        u = await _mk(db, f"94{i:03d}", first=f"Op{i}")
        db.add(Operator(user_id=u.id, city="Bogota"))
        docs.append(f"94{i:03d}")
    await db.commit()
    H = {"Authorization": "Bearer " + create_access_token(
        user_id=admin.id, email=admin.email, user_type=admin.user_type)["token"]}
    r = await client.post("/api/operators/export/basic", headers=H, json={"password": "secreto123"})
    assert r.status_code == 200, r.text
    wb = load_workbook(io.BytesIO(r.content))
    ws = wb["Operadores"]
    h = [c.value for c in ws[2]]
    col = h.index("Número documento") + 1
    exported = [ws.cell(row=i, column=col).value for i in range(3, ws.max_row + 1)]
    assert len(exported) == 23, f"esperados 23, exportados {len(exported)}"
    assert set(exported) == set(docs), "faltan/sobran operadores entre lotes"


@pytest.mark.asyncio
async def test_document_cells_are_text(client, exp_env):
    """[FORMATOS] Documento/teléfono como texto: conserva ceros y data_type 's'."""
    admin, H = exp_env["admin"]
    r = await client.post("/api/operators/export/basic", headers=H, json={"password": "secreto123"})
    ws = load_workbook(io.BytesIO(r.content))["Operadores"]
    h = [c.value for c in ws[2]]
    doc_col = h.index("Número documento") + 1
    cell = ws.cell(row=3, column=doc_col)
    assert cell.data_type == "s", "el documento no se guardó como texto"
    assert cell.number_format == "@"
    assert str(cell.value) == exp_env["doc_zero"]  # '0001234' con ceros


@pytest.mark.asyncio
async def test_audit_log_registered_without_password(client, db, exp_env):
    """[AUDITORÍA] Queda registrado quién/cuándo/qué modalidad, sin la contraseña."""
    from sqlalchemy import select
    from app.models.audit import AuditLog
    admin, H = exp_env["admin"]
    r = await client.post("/api/operators/export/full", headers=H, json={"password": "secreto123"})
    assert r.status_code == 200, r.text
    res = await db.execute(
        select(AuditLog).where(
            AuditLog.action == "export_operators_full",
            AuditLog.user_id == admin.id,
        ).order_by(AuditLog.created_at.desc())
    )
    log = res.scalars().first()
    assert log is not None, "no se registró la exportación en auditoría"
    assert "completada" in (log.details or "")
    assert "secreto123" not in (log.details or ""), "la contraseña NO debe quedar en logs"


@pytest.mark.asyncio
async def test_cancel_check_aborts_generation(db):
    """[CANCELACIÓN REAL] ExportCancelled entre lotes aborta y no devuelve archivo."""
    from app.services.operator_export import generate_basic_export, generate_full_export, ExportCancelled

    async def always_cancel():
        raise ExportCancelled()

    with pytest.raises(ExportCancelled):
        await generate_basic_export(db, always_cancel)
    with pytest.raises(ExportCancelled):
        await generate_full_export(db, always_cancel)


@pytest.mark.asyncio
async def test_operators_page_has_export_buttons(client):
    """[UI] La página incluye los botones y la lógica que los oculta a consulta."""
    r = await client.get("/admin/operators")
    assert r.status_code == 200, r.text
    assert "exportButtons" in r.text
    assert "openExportModal('basic')" in r.text and "openExportModal('full')" in r.text
    assert "cancelExport()" in r.text
    # ocultación para consulta (IS_CONSULTA_ROLE → display none)
    assert "eb.style.display = 'none'" in r.text


@pytest.mark.asyncio
async def test_no_secrets_in_export(client, exp_env):
    """[SEGURIDAD] El Excel no expone hashes, tokens ni rutas internas."""
    admin, H = exp_env["admin"]
    r = await client.post("/api/operators/export/full", headers=H, json={"password": "secreto123"})
    wb = load_workbook(io.BytesIO(r.content))
    for ws in wb.worksheets:
        for row in ws.iter_rows(values_only=True):
            for v in row:
                if v is None:
                    continue
                s = str(v)
                assert "$2b$" not in s, "hash de contraseña expuesto"
                assert "/static/" not in s, "ruta interna de archivo expuesta"
                assert "secreto123" not in s
