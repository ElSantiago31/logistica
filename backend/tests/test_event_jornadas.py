# -*- coding: utf-8 -*-
"""Tests Fase 3b: asignación y check-in POR JORNADA (eventos multi-día).

Cubre:
  1.  assign con jornada_id → asignación creada en ESA jornada
  2.  dedup (event, jornada, stage, operator): repetir misma jornada no
      duplica; asignar OTRA jornada sí crea la segunda (multi-día)
  3.  assign con jornada de OTRO evento → 400
  4.  check-in online con jornada_id → AttendanceLog.jornada_id correcto y
      la asignación de ESA jornada queda checked_in (auto-vínculo cuando el
      front no manda assignment_id)
  5.  check-in en segunda jornada → segundo log (un registro POR DÍA);
      repetir la MISMA jornada → reconcile sin duplicar
  6.  check-in con jornada inválida → 400
  7.  batch offline (POST /api/sync/attendance) con jornada_id → synced;
      duplicado de la misma jornada en el mismo lote → failed
  8.  offline-data incluye array ``jornadas`` + ``jornada_id`` en assignments
  9.  attendance-log.csv?jornada_id= filtra los ingresos por jornada
  10. evento legacy SIN jornadas (insert directo al modelo) → assign y
      check-in siguen funcionando con jornada NULL (compatibilidad)
"""
import uuid
from datetime import datetime, timedelta, timezone

import pytest
from httpx import AsyncClient
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.models.events import Event, EventAssignment
from app.models.sync import AttendanceLog
from app.models.users import User
from app.services.auth import hash_password

CO_TZ = timezone(timedelta(hours=-5))  # hora Colombia (donde viven las jornadas)


async def _mk_admin(db: AsyncSession, doc: str) -> User:
    u = User(
        id=uuid.uuid4(),
        email=f"{doc}@jornadas.test",
        password_hash=hash_password("password"),
        first_name="Admin",
        last_name="Jornadas",
        user_type="admin",
        document_type="CC",
        document_number=doc,
        is_verified=True,
        is_approved=True,
    )
    db.add(u)
    await db.flush()
    return u


async def _mk_operator(db: AsyncSession, doc: str):
    from app.models.operators import Operator
    u = User(
        id=uuid.uuid4(),
        email=None,
        password_hash=hash_password("password"),
        first_name="Op",
        last_name=doc,
        user_type="operator",
        document_type="CC",
        document_number=doc,
        is_verified=True,
        is_approved=True,
    )
    db.add(u)
    await db.flush()
    o = Operator(user_id=u.id, city="Bogota")
    db.add(o)
    await db.flush()
    return o


async def _login(client: AsyncClient, doc: str) -> str:
    resp = await client.post("/api/auth/login", json={
        "document_number": doc, "password": "password",
    })
    assert resp.status_code == 200, resp.text
    return resp.json()["access_token"]


def _co_day_at(days_offset: int, hour: int = 8) -> datetime:
    """Fecha (tz Colombia) a N días de hoy, a la hora indicada."""
    return (datetime.now(CO_TZ) + timedelta(days=days_offset)).replace(
        hour=hour, minute=0, second=0, microsecond=0,
    )


@pytest.fixture
async def jor_env(db: AsyncSession, client: AsyncClient):
    """Evento de 3 jornadas (ayer / hoy / mañana) creado vía API (Fase 3a)."""
    await _mk_admin(db, "91001")
    op = await _mk_operator(db, "91002")
    await db.commit()
    token = await _login(client, "91001")

    resp = await client.post(
        "/api/events/",  # ruta con trailing slash (307 sin él)
        headers={"Authorization": f"Bearer {token}"},
        json={
            "name": "Feria Multi Jornada",
            "location": "Corferias Bogota",
            "start_date": _co_day_at(-1).isoformat(),
            "end_date": _co_day_at(1, hour=18).isoformat(),
            "jornadas": [
                {"fecha": _co_day_at(-1).isoformat(), "label": "Dia 1", "orden": 1},
                {"fecha": _co_day_at(0).isoformat(), "label": "Dia 2", "orden": 2},
                {"fecha": _co_day_at(1).isoformat(), "label": "Dia 3", "orden": 3},
            ],
        },
    )
    assert resp.status_code in (200, 201), resp.text
    ev = resp.json()
    jor_ids = [j["id"] for j in ev.get("jornadas", [])]
    assert len(jor_ids) == 3, f"El evento debió crearse con 3 jornadas: {ev.get('jornadas')}"
    return {
        "event_id": ev["id"],
        "j_ayer": jor_ids[0],
        "j_hoy": jor_ids[1],
        "j_manana": jor_ids[2],
        "operator": op,
        "token": token,
    }


async def _assignments_of(db: AsyncSession, event_id: str, operator_id):
    rows = await db.execute(
        select(EventAssignment).where(
            EventAssignment.event_id == uuid.UUID(event_id),
            EventAssignment.operator_id == operator_id,
        )
    )
    return rows.scalars().all()


@pytest.mark.asyncio
async def test_assign_por_jornada(client, jor_env, db):
    """Assign con jornada_id → la asignación queda en ESA jornada."""
    hdr = {"Authorization": f"Bearer {jor_env['token']}"}
    resp = await client.post(
        f"/api/events/{jor_env['event_id']}/assign",
        headers=hdr,
        json={
            "operator_ids": [str(jor_env["operator"].id)],
            "jornada_id": jor_env["j_manana"],
        },
    )
    assert resp.status_code == 200, resp.text
    asgs = await _assignments_of(db, jor_env["event_id"], jor_env["operator"].id)
    assert len(asgs) == 1
    assert str(asgs[0].jornada_id) == jor_env["j_manana"]


@pytest.mark.asyncio
async def test_assign_dedup_y_multijornada(client, jor_env, db):
    """Dedup por (event, jornada, stage, operator) + doble jornada permitida."""
    hdr = {"Authorization": f"Bearer {jor_env['token']}"}
    body = {"operator_ids": [str(jor_env["operator"].id)]}

    # Jornada 1
    r1 = await client.post(
        f"/api/events/{jor_env['event_id']}/assign",
        headers=hdr, json={**body, "jornada_id": jor_env["j_ayer"]},
    )
    assert r1.status_code == 200, r1.text
    # Repetir MISMA jornada → no duplica
    r2 = await client.post(
        f"/api/events/{jor_env['event_id']}/assign",
        headers=hdr, json={**body, "jornada_id": jor_env["j_ayer"]},
    )
    assert r2.status_code == 200, r2.text
    # OTRA jornada → segunda asignación (el mismo op trabaja 2 días)
    r3 = await client.post(
        f"/api/events/{jor_env['event_id']}/assign",
        headers=hdr, json={**body, "jornada_id": jor_env["j_hoy"]},
    )
    assert r3.status_code == 200, r3.text

    asgs = await _assignments_of(db, jor_env["event_id"], jor_env["operator"].id)
    assert len(asgs) == 2
    assert {str(a.jornada_id) for a in asgs} == {jor_env["j_ayer"], jor_env["j_hoy"]}


@pytest.mark.asyncio
async def test_assign_jornada_de_otro_evento(client, jor_env, db):
    """Jornada que no pertenece al evento → 400 (no crea huérfanas)."""
    hdr = {"Authorization": f"Bearer {jor_env['token']}"}
    resp = await client.post(
        f"/api/events/{jor_env['event_id']}/assign",
        headers=hdr,
        json={
            "operator_ids": [str(jor_env["operator"].id)],
            "jornada_id": str(uuid.uuid4()),  # jornada inexistente
        },
    )
    assert resp.status_code == 400, resp.text
    asgs = await _assignments_of(db, jor_env["event_id"], jor_env["operator"].id)
    assert len(asgs) == 0


@pytest.mark.asyncio
async def test_checkin_por_jornada_y_autovinculo(client, jor_env, db):
    """Check-in SIN assignment_id: vincula la asignación de ESA jornada."""
    hdr = {"Authorization": f"Bearer {jor_env['token']}"}
    # Asignar a jornada mañana
    await client.post(
        f"/api/events/{jor_env['event_id']}/assign",
        headers=hdr,
        json={
            "operator_ids": [str(jor_env["operator"].id)],
            "jornada_id": jor_env["j_manana"],
        },
    )
    # Check-in solo con operator_id + jornada_id (sin assignment_id)
    resp = await client.post(
        f"/api/sync/events/{jor_env['event_id']}/check-in",
        headers=hdr,
        json={
            "operator_id": str(jor_env["operator"].id),
            "jornada_id": jor_env["j_manana"],
            "method": "manual",
        },
    )
    assert resp.status_code == 200, resp.text
    log = (await db.execute(
        select(AttendanceLog).where(AttendanceLog.operator_id == jor_env["operator"].id)
    )).scalar_one()
    assert str(log.jornada_id) == jor_env["j_manana"]
    # La asignación de esa jornada quedó checked_in
    asg = (await db.execute(
        select(EventAssignment).where(
            EventAssignment.operator_id == jor_env["operator"].id,
            EventAssignment.jornada_id == uuid.UUID(jor_env["j_manana"]),
        )
    )).scalar_one()
    assert asg.status == "checked_in"


@pytest.mark.asyncio
async def test_checkin_un_registro_por_jornada(client, jor_env, db):
    """Un registro de asistencia POR jornada; repetir jornada → reconcile."""
    hdr = {"Authorization": f"Bearer {jor_env['token']}"}
    op_id = str(jor_env["operator"].id)
    base = f"/api/sync/events/{jor_env['event_id']}/check-in"

    # [JORNADA CERRADA] la jornada de AYER ya no acepta check-ins: usar hoy
    # y mañana (ambas abiertas).
    # Dos check-ins → dos logs (un registro POR jornada)
    for jid in (jor_env["j_hoy"], jor_env["j_manana"]):
        r = await client.post(base, headers=hdr, json={
            "operator_id": op_id, "jornada_id": jid, "method": "manual",
        })
        assert r.status_code == 200, r.text
    logs = (await db.execute(
        select(AttendanceLog).where(AttendanceLog.operator_id == jor_env["operator"].id)
    )).scalars().all()
    assert len(logs) == 2
    assert {str(l.jornada_id) for l in logs} == {jor_env["j_hoy"], jor_env["j_manana"]}

    # Repetir MISMA jornada → reconcile (200) sin crear un tercer log
    again = await client.post(base, headers=hdr, json={
        "operator_id": op_id, "jornada_id": jor_env["j_hoy"], "method": "manual",
    })
    assert again.status_code == 200, again.text
    assert again.json().get("reconciled") is True
    logs = (await db.execute(
        select(AttendanceLog).where(AttendanceLog.operator_id == jor_env["operator"].id)
    )).scalars().all()
    assert len(logs) == 2


@pytest.mark.asyncio
async def test_change_role_y_stage_con_multi_jornada(client, jor_env, db):
    """[500 EN PRODUCCIÓN] cambio de rol/etapa con check-in en 2+ jornadas.

    El operador multi-día tiene UN log POR jornada; la búsqueda del log era
    por (evento, operador) con ``scalar_one_or_none`` → MultipleResultsFound
    → 500 en PATCH /assignments/{id}/role y /stage.

    Ahora: la nota ``cambio_rol``/``cambio_etapa`` cae en el log de la
    jornada de ESA asignación (no en las demás).
    """
    from app.models.roles import Role

    hdr = {"Authorization": f"Bearer {jor_env['token']}"}
    op_id = str(jor_env["operator"].id)
    ev = jor_env["event_id"]

    # Asignar y hacer check-in en dos jornadas abiertas → 2 logs (1 por día)
    for jid in (jor_env["j_hoy"], jor_env["j_manana"]):
        r = await client.post(f"/api/events/{ev}/assign", headers=hdr, json={
            "operator_ids": [op_id], "jornada_id": jid,
        })
        assert r.status_code == 200, r.text
    for jid in (jor_env["j_hoy"], jor_env["j_manana"]):
        r = await client.post(f"/api/sync/events/{ev}/check-in", headers=hdr, json={
            "operator_id": op_id, "jornada_id": jid, "method": "manual",
        })
        assert r.status_code == 200, r.text

    role = Role(name="Recepcionista Test", slug="recepcionista-test", hierarchy_level=5)
    db.add(role)
    await db.commit()

    asgs = await _assignments_of(db, ev, jor_env["operator"].id)
    by_jor = {str(a.jornada_id): a for a in asgs}
    assert set(by_jor) == {jor_env["j_hoy"], jor_env["j_manana"]}

    # Cambio de ROL en la asignación de MAÑANA → 200 (antes: MultipleResultsFound → 500)
    r = await client.patch(
        f"/api/sync/assignments/{by_jor[jor_env['j_manana']].id}/role",
        headers=hdr, json={"role_id": str(role.id), "reason": "test"},
    )
    assert r.status_code == 200, r.text
    assert r.json()["status"] == "role_changed"

    # Cambio de ETAPA en la asignación de HOY → 200 (antes: mismo 500)
    r = await client.patch(
        f"/api/sync/assignments/{by_jor[jor_env['j_hoy']].id}/stage",
        headers=hdr, json={"stage": "desmontaje", "reason": "test"},
    )
    assert r.status_code == 200, r.text

    # Las notas quedaron en el log del día de CADA asignación
    logs = (await db.execute(
        select(AttendanceLog).where(AttendanceLog.operator_id == jor_env["operator"].id)
    )).scalars().all()
    by_jor_log = {str(l.jornada_id): l for l in logs}
    assert "cambio_rol:" in (by_jor_log[jor_env["j_manana"]].notes or "")
    assert "cambio_rol:" not in (by_jor_log[jor_env["j_hoy"]].notes or "")
    assert "cambio_etapa:" in (by_jor_log[jor_env["j_hoy"]].notes or "")
    assert "cambio_etapa:" not in (by_jor_log[jor_env["j_manana"]].notes or "")


@pytest.mark.asyncio
async def test_checkin_jornada_invalida(client, jor_env, db):
    """Check-in con jornada_id ajeno al evento → 400."""
    hdr = {"Authorization": f"Bearer {jor_env['token']}"}
    resp = await client.post(
        f"/api/sync/events/{jor_env['event_id']}/check-in",
        headers=hdr,
        json={
            "operator_id": str(jor_env["operator"].id),
            "jornada_id": str(uuid.uuid4()),
            "method": "manual",
        },
    )
    assert resp.status_code == 400, resp.text


@pytest.mark.asyncio
async def test_checkin_jornada_pasada_rechazada(client, jor_env, db):
    """[JORNADA CERRADA] Check-in online en una jornada de un día ANTERIOR
    → 400 "ya finalizó" (hoy 02/12 → la jornada del 01/12 no acepta más
    ingresos). Hoy y mañana siguen abiertas. En el batch offline: un
    registro hecho a su hora (ayer) y sincronizado después SÍ pasa; uno
    que reclame HOY la jornada de ayer se rechaza (failed)."""
    hdr = {"Authorization": f"Bearer {jor_env['token']}"}
    op_id = str(jor_env["operator"].id)
    ev = jor_env["event_id"]
    base = f"/api/sync/events/{ev}/check-in"

    # Asignar a las 3 jornadas (incluida la de ayer)
    for jid in (jor_env["j_ayer"], jor_env["j_hoy"], jor_env["j_manana"]):
        r_asg = await client.post(
            f"/api/events/{ev}/assign",
            headers=hdr,
            json={"operator_ids": [op_id], "jornada_id": jid},
        )
        assert r_asg.status_code == 200, r_asg.text

    # Online: jornada de AYER → 400 con mensaje claro
    r_past = await client.post(base, headers=hdr, json={
        "operator_id": op_id, "jornada_id": jor_env["j_ayer"], "method": "manual",
    })
    assert r_past.status_code == 400, r_past.text
    assert "ya finalizó" in r_past.json()["detail"], r_past.text
    # Sin log creado para la jornada pasada
    logs_ayer = (await db.execute(
        select(AttendanceLog).where(
            AttendanceLog.operator_id == jor_env["operator"].id,
            AttendanceLog.jornada_id == uuid.UUID(jor_env["j_ayer"]),
        )
    )).scalars().all()
    assert logs_ayer == []

    # Online: HOY → 200 (abierta)
    r_today = await client.post(base, headers=hdr, json={
        "operator_id": op_id, "jornada_id": jor_env["j_hoy"], "method": "manual",
    })
    assert r_today.status_code == 200, r_today.text

    # Offline (batch): registro de AYER a su hora (sync tardío) → OK;
    # registro de HOY para la jornada de AYER → rechazado.
    ayer_iso = _co_day_at(-1, hour=10).astimezone(timezone.utc).isoformat()
    ahora_iso = datetime.now(timezone.utc).isoformat()
    r_batch = await client.post("/api/sync/attendance", headers=hdr, json={
        "records": [
            {  # hecho ayer a las 10:00 para la jornada de ayer → válido
                "event_id": ev, "operator_id": op_id,
                "check_in_time": ayer_iso, "check_in_method": "manual",
                "jornada_id": jor_env["j_ayer"],
            },
            {  # hecho HOY para la jornada de ayer → inconsistente → failed
                "event_id": ev, "operator_id": op_id,
                "check_in_time": ahora_iso, "check_in_method": "manual",
                "jornada_id": jor_env["j_ayer"],
            },
        ],
    })
    assert r_batch.status_code == 200, r_batch.text
    body = r_batch.json()
    assert body["synced"] == 1, body
    assert body["failed"] == 1, body


@pytest.mark.asyncio
async def test_batch_offline_por_jornada(client, jor_env, db):
    """Batch offline con jornada_id: synced por jornada + dup mismo lote → failed."""
    hdr = {"Authorization": f"Bearer {jor_env['token']}"}
    op_id = str(jor_env["operator"].id)
    now_iso = datetime.now(timezone.utc).isoformat()

    resp = await client.post(
        "/api/sync/attendance",
        headers=hdr,
        json={"records": [
            {   # Hoy → ok
                "event_id": jor_env["event_id"], "operator_id": op_id,
                "check_in_time": now_iso, "check_in_method": "manual",
                "jornada_id": jor_env["j_hoy"],
            },
            {   # Mañana → ok (otro día = otro registro; aún no es pasada)
                "event_id": jor_env["event_id"], "operator_id": op_id,
                "check_in_time": now_iso, "check_in_method": "manual",
                "jornada_id": jor_env["j_manana"],
            },
            {   # Hoy otra vez → dup dentro del lote
                "event_id": jor_env["event_id"], "operator_id": op_id,
                "check_in_time": now_iso, "check_in_method": "manual",
                "jornada_id": jor_env["j_hoy"],
            },
        ]},
    )
    assert resp.status_code == 200, resp.text
    body = resp.json()
    assert body["synced"] == 2, body
    assert body["failed"] == 1, body

    logs = (await db.execute(
        select(AttendanceLog).where(AttendanceLog.operator_id == jor_env["operator"].id)
    )).scalars().all()
    assert {str(l.jornada_id) for l in logs} == {jor_env["j_hoy"], jor_env["j_manana"]}


@pytest.mark.asyncio
async def test_offline_data_incluye_jornadas(client, jor_env, db):
    """offline-data expone jornadas[] y jornada_id en cada assignment."""
    hdr = {"Authorization": f"Bearer {jor_env['token']}"}
    await client.post(
        f"/api/events/{jor_env['event_id']}/assign",
        headers=hdr,
        json={
            "operator_ids": [str(jor_env["operator"].id)],
            "jornada_id": jor_env["j_hoy"],
        },
    )
    resp = await client.get(
        f"/api/sync/events/{jor_env['event_id']}/offline-data",
        headers=hdr,
    )
    assert resp.status_code == 200, resp.text
    data = resp.json()
    assert len(data.get("jornadas", [])) == 3
    labels = {j["label"] for j in data["jornadas"]}
    assert {"Dia 1", "Dia 2", "Dia 3"} <= labels
    asg = data["assignments"][0]
    assert asg.get("jornada_id") == jor_env["j_hoy"]


@pytest.mark.asyncio
async def test_csv_filtro_jornada(client, jor_env, db):
    """attendance-log.csv?jornada_id= filtra los ingresos de esa jornada."""
    hdr = {"Authorization": f"Bearer {jor_env['token']}"}
    op_id = str(jor_env["operator"].id)
    # [JORNADA CERRADA] la jornada de ayer no acepta check-ins: hoy y mañana
    for jid in (jor_env["j_hoy"], jor_env["j_manana"]):
        r = await client.post(
            f"/api/sync/events/{jor_env['event_id']}/check-in",
            headers=hdr,
            json={"operator_id": op_id, "jornada_id": jid, "method": "manual"},
        )
        assert r.status_code == 200, r.text

    r_all = await client.get(
        f"/api/sync/events/{jor_env['event_id']}/attendance-log.csv", headers=hdr)
    assert r_all.status_code == 200
    # 'sep=;' es metadato para Excel: no cuenta como fila (lleva BOM delante)
    lines_all = [ln for ln in r_all.text.strip().splitlines()
                 if ln.strip() and not ln.lstrip("\ufeff").startswith("sep=")]
    assert len(lines_all) == 3  # header + 2 jornadas

    r_j1 = await client.get(
        f"/api/sync/events/{jor_env['event_id']}/attendance-log.csv"
        f"?jornada_id={jor_env['j_hoy']}",
        headers=hdr,
    )
    assert r_j1.status_code == 200, r_j1.text
    lines_j1 = [ln for ln in r_j1.text.strip().splitlines()
                if ln.strip() and not ln.lstrip("\ufeff").startswith("sep=")]
    assert len(lines_j1) == 2  # header + 1 (solo esa jornada)


@pytest.mark.asyncio
async def test_legacy_evento_sin_jornadas(client, db):
    """Evento creado directo al modelo (sin jornadas): assign/check-in con
    jornada NULL siguen funcionando (retro-compatibilidad total)."""
    await _mk_admin(db, "91901")
    op = await _mk_operator(db, "91902")
    event = Event(
        id=uuid.uuid4(),
        name="Evento Legacy Sin Jornadas",
        start_date=datetime.now(timezone.utc),
        end_date=datetime.now(timezone.utc) + timedelta(hours=8),
        location="Plaza",
        status="active",
    )
    db.add(event)
    await db.commit()
    token = await _login(client, "91901")
    hdr = {"Authorization": f"Bearer {token}"}

    # Assign sin jornada_id → asignación con jornada NULL (edge pre-backfill)
    r_asg = await client.post(
        f"/api/events/{event.id}/assign",
        headers=hdr,
        json={"operator_ids": [str(op.id)]},
    )
    assert r_asg.status_code == 200, r_asg.text
    asg = (await db.execute(
        select(EventAssignment).where(EventAssignment.operator_id == op.id)
    )).scalar_one()
    assert asg.jornada_id is None

    # Check-in sin jornada_id → log con jornada NULL
    r_ci = await client.post(
        f"/api/sync/events/{event.id}/check-in",
        headers=hdr,
        json={"operator_id": str(op.id), "method": "manual"},
    )
    assert r_ci.status_code == 200, r_ci.text
    log = (await db.execute(
        select(AttendanceLog).where(AttendanceLog.operator_id == op.id)
    )).scalar_one()
    assert log.jornada_id is None


# ============================================================
# [JORNADAS] Fase 3c: nómina por jornada
# ============================================================
import io as _io

import openpyxl as _openpyxl


@pytest.fixture
async def pay_env(db: AsyncSession, client: AsyncClient):
    """Evento de 2 jornadas; el op trabajó AMBAS a distinta tarifa
    (100000 el Día 1, 150000 el Día 2) con check-in en las dos."""
    await _mk_admin(db, "93001")
    op = await _mk_operator(db, "93002")
    await db.commit()
    token = await _login(client, "93001")

    resp = await client.post(
        "/api/events/",
        headers={"Authorization": f"Bearer {token}"},
        json={
            "name": "Congreso Dos Dias",
            "location": "Centro Negocios",
            "start_date": _co_day_at(0).isoformat(),
            "end_date": _co_day_at(1, hour=18).isoformat(),
            "jornadas": [
                {"fecha": _co_day_at(0).isoformat(), "label": "Dia 1", "orden": 1},
                {"fecha": _co_day_at(1).isoformat(), "label": "Dia 2", "orden": 2},
            ],
        },
    )
    assert resp.status_code in (200, 201), resp.text
    ev = resp.json()
    j1, j2 = [j["id"] for j in ev["jornadas"]]

    hdr = {"Authorization": f"Bearer {token}"}
    # Asignar a ambas jornadas con tarifas distintas (congeladas)
    for jid, rate in ((j1, 100000.0), (j2, 150000.0)):
        r_asg = await client.post(
            f"/api/events/{ev['id']}/assign",
            headers=hdr,
            json={
                "operator_ids": [str(op.id)],
                "jornada_id": jid,
                "rate_applied": rate,
            },
        )
        assert r_asg.status_code == 200, r_asg.text
        r_ci = await client.post(
            f"/api/sync/events/{ev['id']}/check-in",
            headers=hdr,
            json={"operator_id": str(op.id), "jornada_id": jid, "method": "manual"},
        )
        assert r_ci.status_code == 200, r_ci.text

    return {"event_id": ev["id"], "j1": j1, "j2": j2, "operator": op, "token": token}


@pytest.mark.asyncio
async def test_payable_por_jornada(client, pay_env):
    """payable: filtro por jornada cuadra montos; sin filtro suma ambas."""
    hdr = {"Authorization": f"Bearer {pay_env['token']}"}
    base = f"/api/payroll/events/{pay_env['event_id']}/payable"

    # Sin filtro: 2 turnos (uno por día), total = 100000 + 150000
    r_all = await client.get(base, headers=hdr)
    assert r_all.status_code == 200, r_all.text
    data = r_all.json()
    assert data["total"] == 2, data
    assert data["total_payroll"] == 250000.0, data
    assert {o["jornada_id"] for o in data["operators"]} == {pay_env["j1"], pay_env["j2"]}
    assert all(o["jornada_label"] for o in data["operators"])

    # Solo Día 1: 1 turno de 100000
    r_j1 = await client.get(f"{base}?jornada_id={pay_env['j1']}", headers=hdr)
    assert r_j1.status_code == 200, r_j1.text
    d1 = r_j1.json()
    assert d1["total"] == 1
    assert d1["total_payroll"] == 100000.0
    assert d1["operators"][0]["jornada_id"] == pay_env["j1"]
    assert "DIA 1" in d1["operators"][0]["jornada_label"]

    # Solo Día 2: 1 turno de 150000
    r_j2 = await client.get(f"{base}?jornada_id={pay_env['j2']}", headers=hdr)
    assert r_j2.status_code == 200, r_j2.text
    assert r_j2.json()["total_payroll"] == 150000.0

    # Jornada ajena → 400
    r_bad = await client.get(f"{base}?jornada_id={uuid.uuid4()}", headers=hdr)
    assert r_bad.status_code == 400, r_bad.text


@pytest.mark.asyncio
async def test_doble_turno_solo_con_novedad_y_ultima_jornada(client, pay_env, db: AsyncSession):
    """[DOBLE TURNO] El badge NO se calcula automáticamente: aparece SOLO
    cuando se registra la novedad "doble_turno" (módulo de novedades) y
    únicamente en la fila de la ÚLTIMA jornada donde el operador fue
    registrado (ahí se registra la novedad y se liquida el pago).
    """
    hdr = {"Authorization": f"Bearer {pay_env['token']}"}
    ev = pay_env["event_id"]
    base = f"/api/payroll/events/{ev}"
    j1, j2 = pay_env["j1"], pay_env["j2"]

    # --- Caso 1: op en Día 1 y Día 2, SIN novedad → False en ambas ---
    r = await client.get(f"{base}/payable", headers=hdr)
    assert r.status_code == 200, r.text
    ops = r.json()["operators"]
    assert len(ops) == 2 and all(o["double_shift"] is False for o in ops), ops

    # --- Caso 2: op2 con 2 etapas en la MISMA jornada, SIN novedad → False ---
    # (el doble turno ya NO se infiere de las asignaciones)
    op2 = await _mk_operator(db, "93003")
    await db.commit()
    for stage in ("previa", "desmontaje"):
        r_asg = await client.post(
            f"/api/events/{ev}/assign",
            headers=hdr,
            json={
                "operator_ids": [str(op2.id)],
                "jornada_id": j1,
                "stage": stage,
                "rate_applied": 120000.0,
            },
        )
        assert r_asg.status_code == 200, r_asg.text
    # checked_in directo (la nómina consume el status de la asignación)
    res = await db.execute(
        select(EventAssignment).where(
            EventAssignment.event_id == ev,
            EventAssignment.operator_id == op2.id,
        )
    )
    for a in res.scalars():
        a.status = "checked_in"
    await db.commit()

    r2 = await client.get(f"{base}/payable", headers=hdr)
    rows = r2.json()["operators"]
    assert all(o["double_shift"] is False for o in rows), rows

    # --- Caso 3: registrar la novedad "doble_turno" (módulo de novedades) ---
    # op2 (solo Día 1 → su última jornada es Día 1) y op1 (Día 1 y Día 2 →
    # su última jornada es el Día 2).
    for op_obj in (op2, pay_env["operator"]):
        r_inc = await client.post(
            "/api/incidents",
            headers=hdr,
            json={
                "event_id": ev,
                "operator_id": str(op_obj.id),
                "incident_type": "doble_turno",
                "description": "Trabajó doble turno el mismo día",
            },
        )
        assert r_inc.status_code == 201, r_inc.text

    r3 = await client.get(f"{base}/payable", headers=hdr)
    rows = r3.json()["operators"]
    ds = {(o["document_number"], o["jornada_id"]): o["double_shift"] for o in rows}
    assert ds[("93002", j1)] is False, "Día 1 NO es la última jornada de op1"
    assert ds[("93002", j2)] is True, "Día 2 es la última jornada de op1 → badge"
    assert ds[("93003", j1)] is True, "Día 1 es la única (= última) jornada de op2"

    # --- Caso 4: mismo criterio en el detalle del evento (badge) ---
    r_as = await client.get(f"/api/events/{ev}/assignments", headers=hdr)
    assert r_as.status_code == 200, r_as.text
    asg = r_as.json()
    a_op1 = [a for a in asg if a["operator_document_number"] == "93002"]
    a_op2 = [a for a in asg if a["operator_document_number"] == "93003"]
    ds_ev1 = {str(a["jornada_id"]): a["double_shift"] for a in a_op1}
    assert ds_ev1[j1] is False and ds_ev1[j2] is True
    assert all(a["double_shift"] is True for a in a_op2)

    # --- Caso 5: planilla Excel (por jornada): azul SOLO en la última ---
    # Hoja del Día 1: op1 sin azul (no es su última) + op2 azul (su última).
    # Hoja del Día 2: op1 azul (su última jornada).
    r_pl = await client.get(
        f"{base}/planilla-coordinador?group_by=jornada&sort_by=document&format=xlsx",
        headers=hdr,
    )
    assert r_pl.status_code == 200, r_pl.text
    wb = _openpyxl.load_workbook(_io.BytesIO(r_pl.content))
    assert len(wb.worksheets) == 2, wb.sheetnames
    for ws in wb.worksheets:
        for rr in range(9, 29):
            doc = ws.cell(row=rr, column=5).value
            if not doc:
                continue
            rgb = ws.cell(row=rr, column=2).fill.start_color.rgb or ""
            azul = "DBEAFE" in rgb
            if "DIA 2" in ws.title:
                if doc == "93002":
                    assert azul, f"[{ws.title}] op1 en su última jornada debía venir azul"
            elif "DIA 1" in ws.title:
                if doc == "93002":
                    assert not azul, f"[{ws.title}] op1 NO está en su última jornada"
                elif doc == "93003":
                    assert azul, f"[{ws.title}] op2 (última jornada Día 1) debía venir azul"


@pytest.mark.asyncio
async def test_planilla_group_por_jornada(client, pay_env):
    """planilla group_by=jornada: una hoja por día (orden cronológico) con el
    operador en ambas; filtro jornada_id la reduce a ese día."""
    hdr = {"Authorization": f"Bearer {pay_env['token']}"}
    base = f"/api/payroll/events/{pay_env['event_id']}/planilla-coordinador"

    # group_by=jornada → hojas DIA 1 y DIA 2
    r = await client.get(f"{base}?group_by=jornada", headers=hdr)
    assert r.status_code == 200, r.text
    assert "spreadsheetml" in r.headers.get("content-type", "")
    assert "_porJornada" in r.headers.get("Content-Disposition", "")
    wb = _openpyxl.load_workbook(_io.BytesIO(r.content))
    sheets = wb.sheetnames
    assert len(sheets) == 2, sheets
    i1 = next((i for i, s in enumerate(sheets) if "DIA 1" in s), None)
    i2 = next((i for i, s in enumerate(sheets) if "DIA 2" in s), None)
    assert i1 is not None and i2 is not None, sheets
    assert i1 < i2, f"Orden cronológico roto: {sheets}"
    # El operador aparece en ambas hojas (fila 9 = primer operador)
    for s in (sheets[i1], sheets[i2]):
        ws = wb[s]
        assert ws["C9"].value == "Op", f"{s}: {ws['C9'].value}"

    # Filtro jornada_id=Día 2 → una sola hoja, solo ese día
    r_f = await client.get(f"{base}?group_by=jornada&jornada_id={pay_env['j2']}", headers=hdr)
    assert r_f.status_code == 200, r_f.text
    wb_f = _openpyxl.load_workbook(_io.BytesIO(r_f.content))
    assert len(wb_f.sheetnames) == 1, wb_f.sheetnames
    assert "DIA 2" in wb_f.sheetnames[0]
    assert "_soloDia2" in r_f.headers.get("Content-Disposition", "")

    # Jornada ajena → 400
    r_bad = await client.get(f"{base}?jornada_id={uuid.uuid4()}", headers=hdr)
    assert r_bad.status_code == 400, r_bad.text


@pytest.mark.asyncio
async def test_planilla_fecha_por_jornada(client, pay_env):
    """[JORNADAS] La FECHA (D7) del encabezado de la planilla es la del DÍA
    descargado, no la de inicio del evento: con filtro jornada_id muestra la
    fecha de esa jornada y con group_by=jornada cada hoja lleva la fecha de
    SU día (cada hoja = un pago de ese día). Sin filtro/agrupado → fecha del
    evento (comportamiento previo conservado)."""
    hdr = {"Authorization": f"Bearer {pay_env['token']}"}
    base = f"/api/payroll/events/{pay_env['event_id']}/planilla-coordinador"

    f_dia1 = _co_day_at(0).strftime("%d/%m/%Y")  # Día 1 (hoy = start_date)
    f_dia2 = _co_day_at(1).strftime("%d/%m/%Y")  # Día 2 (mañana)

    # Sin filtro y sin agrupar por jornada → fecha de inicio del evento (Día 1)
    r_ev = await client.get(f"{base}?group_by=none", headers=hdr)
    assert r_ev.status_code == 200, r_ev.text
    wb_ev = _openpyxl.load_workbook(_io.BytesIO(r_ev.content))
    assert wb_ev.active["D7"].value == f_dia1, wb_ev.active["D7"].value

    # Filtro jornada_id=Día 2 → encabezado con la fecha del Día 2
    r_f = await client.get(f"{base}?group_by=none&jornada_id={pay_env['j2']}", headers=hdr)
    assert r_f.status_code == 200, r_f.text
    wb_f = _openpyxl.load_workbook(_io.BytesIO(r_f.content))
    assert wb_f.active["D7"].value == f_dia2, wb_f.active["D7"].value

    # group_by=jornada (sin filtro) → cada hoja con la fecha de SU día
    r_g = await client.get(f"{base}?group_by=jornada", headers=hdr)
    assert r_g.status_code == 200, r_g.text
    wb_g = _openpyxl.load_workbook(_io.BytesIO(r_g.content))
    assert len(wb_g.sheetnames) == 2, wb_g.sheetnames
    for s in wb_g.sheetnames:
        expected = f_dia2 if "DIA 2" in s else f_dia1
        assert wb_g[s]["D7"].value == expected, f"{s}: {wb_g[s]['D7'].value}"

    # Filtro por el Día 1 (= start_date): la fecha no cambia (coinciden)
    r_f1 = await client.get(f"{base}?group_by=none&jornada_id={pay_env['j1']}", headers=hdr)
    assert r_f1.status_code == 200, r_f1.text
    wb_f1 = _openpyxl.load_workbook(_io.BytesIO(r_f1.content))
    assert wb_f1.active["D7"].value == f_dia1


@pytest.mark.asyncio
async def test_invoices_bulk_por_jornada(client, pay_env):
    """[JORNADAS] 25. Facturas PDF (ZIP) y recibo individual POR DÍA: el ZIP se
    filtra a la jornada indicada y el recibo lleva la fecha del día pagado."""
    import zipfile as _zipfile

    hdr = {"Authorization": f"Bearer {pay_env['token']}"}
    base = f"/api/payroll/events/{pay_env['event_id']}"

    # Firmar y pagar AMBOS días (un registro de pago por jornada/asignación)
    r = await client.get(f"{base}/payable", headers=hdr)
    assert r.status_code == 200, r.text
    rows = r.json()["operators"]
    assert len(rows) == 2
    rec_ids = {}
    for row in rows:
        r_sign = await client.post(
            f"/api/payroll/assignments/{row['assignment_id']}/sign",
            headers=hdr,
            json={"signature_data": "data:image/png;base64,iVBORw0KGgo="},
        )
        assert r_sign.status_code == 200, r_sign.text
        rec_id = r_sign.json()["record_id"]
        r_pay = await client.post(f"/api/payroll/records/{rec_id}/pay", headers=hdr)
        assert r_pay.status_code == 200, r_pay.text
        rec_ids[row["jornada_id"]] = rec_id
    assert set(rec_ids) == {pay_env["j1"], pay_env["j2"]}

    # ZIP completo ("Todas"): 2 recibos, sin sufijo de día
    r_all = await client.get(f"{base}/invoices-bulk", headers=hdr)
    assert r_all.status_code == 200, r_all.text
    zf_all = _zipfile.ZipFile(_io.BytesIO(r_all.content))
    assert len(zf_all.namelist()) == 2, zf_all.namelist()
    assert "_Dia" not in r_all.headers.get("Content-Disposition", "")

    # ZIP del Día 1: SOLO 1 recibo + sufijo _Dia1
    r_j1 = await client.get(f"{base}/invoices-bulk?jornada_id={pay_env['j1']}", headers=hdr)
    assert r_j1.status_code == 200, r_j1.text
    zf_j1 = _zipfile.ZipFile(_io.BytesIO(r_j1.content))
    assert len(zf_j1.namelist()) == 1, zf_j1.namelist()
    assert "_Dia1" in r_j1.headers.get("Content-Disposition", "")

    # Recibo individual del Día 2: event_date = fecha de ESA jornada + label
    r_inv = await client.get(f"/api/payroll/invoices/{rec_ids[pay_env['j2']]}", headers=hdr)
    assert r_inv.status_code == 200, r_inv.text
    inv = r_inv.json()
    assert inv["jornada_label"] and "DIA 2" in inv["jornada_label"], inv
    assert (inv["event_date"] or "")[:10] == _co_day_at(1).date().isoformat(), inv

    # Jornada ajena → 400
    r_bad = await client.get(f"{base}/invoices-bulk?jornada_id={uuid.uuid4()}", headers=hdr)
    assert r_bad.status_code == 400, r_bad.text


@pytest.mark.asyncio
async def test_checkin_page_render_con_jornadas(client, jor_env):
    """[JORNADAS F4] La página de check-in renderiza el selector de jornadas
    (markup presente; el JS lo activa solo en eventos multi-día)."""
    hdr = {"Authorization": f"Bearer {jor_env['token']}"}
    resp = await client.get(
        f"/admin/events/{jor_env['event_id']}/checkin",
        headers=hdr, follow_redirects=True,
    )
    assert resp.status_code == 200, resp.text[:300]
    assert 'id="jornada-bar"' in resp.text
    assert 'id="op-jornada"' in resp.text


@pytest.mark.asyncio
async def test_payroll_page_render_con_jornadas(client, jor_env):
    """[JORNADAS F5] La página de nómina renderiza las tabs de jornada, la
    opción de planilla group_by=jornada y el selector de jornada (fecha)
    dentro del menú Planilla ▾ — elegir el día ANTES de la organización."""
    hdr = {"Authorization": f"Bearer {jor_env['token']}"}
    resp = await client.get(
        f"/admin/events/{jor_env['event_id']}/payroll",
        headers=hdr, follow_redirects=True,
    )
    assert resp.status_code == 200, resp.text[:300]
    assert 'id="jornada-tabs"' in resp.text
    assert "downloadPlanillaCoordinador('jornada'" in resp.text
    # [JORNADAS] selector de fecha del propio menú de descarga de planilla
    assert 'id="planilla-jornada-filter"' in resp.text
    assert "Filtrar solo jornada (fecha):" in resp.text
    assert "_populatePlanillaJornadaFilter" in resp.text


@pytest.mark.asyncio
async def test_event_pages_render_editor_jornadas(client, jor_env):
    """[JORNADAS F6] Crear/editar evento incluyen el editor de jornadas
    (el JS lo activa; vacío = 1 jornada = UX previa)."""
    hdr = {"Authorization": f"Bearer {jor_env['token']}"}
    r_new = await client.get("/admin/events/create", headers=hdr, follow_redirects=True)
    assert r_new.status_code == 200, r_new.text[:300]
    assert 'id="jornadaRows"' in r_new.text
    assert "collectJornadas()" in r_new.text
    r_edit = await client.get(
        f"/admin/events/{jor_env['event_id']}/edit", headers=hdr, follow_redirects=True)
    assert r_edit.status_code == 200, r_edit.text[:300]
    assert 'id="jornadaRows"' in r_edit.text
    assert "collectJornadas()" in r_edit.text


@pytest.mark.asyncio
async def test_f7_unijornada_ui_compat(client, db):
    """[JORNADAS F7] Evento de 1 fecha (sin jornadas en el payload): el backend
    crea 1 jornada automática y todas las páginas siguen funcionando igual
    (los selectores/tabs quedan ocultos — el JS solo los activa si >1)."""
    await _mk_admin(db, "94001")
    await db.commit()
    token = await _login(client, "94001")
    hdr = {"Authorization": f"Bearer {token}"}
    resp = await client.post("/api/events/", headers=hdr, json={
        "name": "Evento Un Dia F7",
        "location": "Parque Central",
        "start_date": _co_day_at(0).isoformat(),
        "end_date": _co_day_at(0, hour=18).isoformat(),
    })
    assert resp.status_code in (200, 201), resp.text
    ev = resp.json()
    assert len(ev.get("jornadas", [])) == 1, ev.get("jornadas")  # 1 jornada automática
    for path in ("checkin", "payroll", "edit"):
        r = await client.get(
            f"/admin/events/{ev['id']}/{path}", headers=hdr, follow_redirects=True)
        assert r.status_code == 200, f"{path}: {r.status_code}"
    # El detalle también renderiza (sin bloque de jornadas multi-día)
    r_detail = await client.get(
        f"/admin/events/{ev['id']}", headers=hdr, follow_redirects=True)
    assert r_detail.status_code == 200


# ============================================================
# [JORNADAS] Fase 8: escenarios E2E 17-21 (cierra la suite de 21)
# ============================================================
@pytest.mark.asyncio
async def test_quick_add_por_jornada(client, jor_env, db):
    """17. Quick-add con jornada explícita: asignación confirmed en ESA jornada."""
    hdr = {"Authorization": f"Bearer {jor_env['token']}"}
    resp = await client.post(
        f"/api/events/{jor_env['event_id']}/quick-add",
        headers=hdr,
        json={
            "primer_nombre": "Fantasma",
            "primer_apellido": "Jornada",
            "document_type": "CC",
            "document_number": "91201",
            "jornada_id": jor_env["j_manana"],
        },
    )
    assert resp.status_code == 201, resp.text
    rows = await db.execute(
        select(EventAssignment).where(
            EventAssignment.event_id == uuid.UUID(jor_env["event_id"]),
            EventAssignment.jornada_id == uuid.UUID(jor_env["j_manana"]),
        )
    )
    asg = rows.scalar_one()
    assert asg.status == "confirmed"


@pytest.mark.asyncio
async def test_coordinator_admit_por_jornada(client, jor_env, db):
    """18. Coordinador (con cupo en el evento) admite a una jornada específica."""
    from app.models.events import EventCoordinatorQuota
    coord_op = await _mk_operator(db, "91301")
    db.add(EventCoordinatorQuota(
        event_id=uuid.UUID(jor_env["event_id"]),
        coordinator_operator_id=coord_op.id,
        coordinator="COORD TEST",
        quota=10,
        stage="evento",
    ))
    target = await _mk_operator(db, "91302")
    await db.commit()
    coord_token = await _login(client, "91301")
    resp = await client.post(
        f"/api/coordinator/events/{jor_env['event_id']}/admit",
        headers={"Authorization": f"Bearer {coord_token}"},
        json={"operator_ids": [str(target.id)], "jornada_id": jor_env["j_hoy"]},
    )
    assert resp.status_code == 200, resp.text
    asg = (await db.execute(
        select(EventAssignment).where(EventAssignment.operator_id == target.id)
    )).scalar_one()
    assert str(asg.jornada_id) == jor_env["j_hoy"]


@pytest.mark.asyncio
async def test_cupo_coordinador_por_jornada_cada_dia_aparte(client, jor_env, db):
    """[JORNADAS] 18b. El cupo del coordinador es POR JORNADA: cada día es
    distinto y arranca con el cupo completo. La gente que ingresó hoy NO
    ocupa el cupo de mañana (otra persona puede ingresar al día siguiente
    aunque hoy esté lleno). Sin filtro, la tarjeta consolida por PERSONAS
    distintas en todo el evento."""
    from app.models.events import EventCoordinatorQuota

    ev_id = jor_env["event_id"]
    hdr = {"Authorization": f"Bearer {jor_env['token']}"}
    op = jor_env["operator"]
    j_hoy, j_manana = jor_env["j_hoy"], jor_env["j_manana"]

    # Cuota XIMENA = 2 personas POR JORNADA (día)
    db.add(EventCoordinatorQuota(
        event_id=uuid.UUID(ev_id), coordinator="XIMENA", quota=2,
    ))
    await db.commit()

    op2 = await _mk_operator(db, "91309")
    op3 = await _mk_operator(db, "91310")
    await db.commit()

    # Asignaciones: op en hoy+mañana, op2 en hoy, op3 en hoy+mañana
    for op_obj, jids in (
        (op, (j_hoy, j_manana)), (op2, (j_hoy,)), (op3, (j_hoy, j_manana)),
    ):
        for jid in jids:
            r = await client.post(
                f"/api/events/{ev_id}/assign",
                headers=hdr,
                json={"operator_ids": [str(op_obj.id)], "jornada_id": jid},
            )
            assert r.status_code == 200, r.text

    async def _ci(op_obj, jid):
        return await client.post(
            f"/api/sync/events/{ev_id}/check-in",
            headers=hdr,
            json={
                "operator_id": str(op_obj.id), "jornada_id": jid,
                "method": "manual", "coordinator": "XIMENA",
            },
        )

    # HOY: op y op2 ingresan bajo XIMENA → 2/2 (lleno)
    assert (await _ci(op, j_hoy)).status_code == 200
    assert (await _ci(op2, j_hoy)).status_code == 200
    # op3 en HOY → 409 QUOTA_FULL (hoy está lleno)
    r_full = await _ci(op3, j_hoy)
    assert r_full.status_code == 409, r_full.text
    assert r_full.json()["detail"]["error"] == "QUOTA_FULL", r_full.text

    # op3 en MAÑANA → 200: el cupo de mañana arranca completo (cada día es
    # distinto). [REGRESIÓN] antes se contaba por persona en todo el evento
    # (2 distintas ya usaban el cupo) y esto daba 409.
    assert (await _ci(op3, j_manana)).status_code == 200

    # La misma persona (op) en otro día → 200 (no se auto-bloquea)
    assert (await _ci(op, j_manana)).status_code == 200

    # Cards por jornada: hoy = 2 personas (op+op2), mañana = 2 (op3+op)
    for jid, expected in ((j_hoy, 2), (j_manana, 2)):
        r_q = await client.get(
            f"/api/sync/events/{ev_id}/coordinator-quotas?jornada_id={jid}",
            headers=hdr,
        )
        assert r_q.status_code == 200, r_q.text
        quotas = {q["coordinator"]: q for q in r_q.json()["quotas"]}
        assert quotas["XIMENA"]["checked_in"] == expected, quotas["XIMENA"]
        assert quotas["XIMENA"]["full"] is True, quotas["XIMENA"]

    # Sin filtro ("Todas"): consolidado por PERSONAS distintas del evento
    # (op, op2, op3 = 3) aunque hay 4 check-ins en total.
    r_all = await client.get(f"/api/sync/events/{ev_id}/coordinator-quotas", headers=hdr)
    assert r_all.status_code == 200, r_all.text
    quotas_all = {q["coordinator"]: q for q in r_all.json()["quotas"]}
    assert quotas_all["XIMENA"]["checked_in"] == 3, quotas_all["XIMENA"]


@pytest.mark.asyncio
async def test_batch_stale_resuelve_por_fecha(client, jor_env, db):
    """19. Bundle STALE (records SIN jornada_id) en evento multi-jornada: la
    jornada se resuelve por la FECHA del check_in_time — ayer→Día 1,
    mañana→Día 3 (nunca 'hoy' por accidente al sincronizar tarde)."""
    hdr = {"Authorization": f"Bearer {jor_env['token']}"}
    op_id = str(jor_env["operator"].id)
    ayer_utc = _co_day_at(-1, hour=10).astimezone(timezone.utc).isoformat()
    manana_utc = _co_day_at(1, hour=10).astimezone(timezone.utc).isoformat()
    resp = await client.post(
        "/api/sync/attendance",
        headers=hdr,
        json={"records": [
            {"event_id": jor_env["event_id"], "operator_id": op_id,
             "check_in_time": ayer_utc, "check_in_method": "manual"},
            {"event_id": jor_env["event_id"], "operator_id": op_id,
             "check_in_time": manana_utc, "check_in_method": "manual"},
        ]},
    )
    assert resp.status_code == 200, resp.text
    assert resp.json()["synced"] == 2, resp.text
    logs = (await db.execute(
        select(AttendanceLog).where(AttendanceLog.operator_id == jor_env["operator"].id)
    )).scalars().all()
    assert {str(l.jornada_id) for l in logs} == {jor_env["j_ayer"], jor_env["j_manana"]}


@pytest.mark.asyncio
async def test_csv_jornada_inexistente_vacio(client, jor_env):
    """20. CSV con jornada ajena al evento: 200 con solo encabezado (filtro
    no genera filas huérfanas)."""
    hdr = {"Authorization": f"Bearer {jor_env['token']}"}
    r_ci = await client.post(
        f"/api/sync/events/{jor_env['event_id']}/check-in",
        headers=hdr,
        json={"operator_id": str(jor_env["operator"].id),
              "jornada_id": jor_env["j_hoy"], "method": "manual"},
    )
    assert r_ci.status_code == 200, r_ci.text
    r = await client.get(
        f"/api/sync/events/{jor_env['event_id']}/attendance-log.csv"
        f"?jornada_id={uuid.uuid4()}",
        headers=hdr,
    )
    assert r.status_code == 200, r.text
    lines = [ln for ln in r.text.strip().splitlines()
             if ln.strip() and not ln.lstrip("\ufeff").startswith("sep=")]
    assert len(lines) == 1  # solo el encabezado


@pytest.mark.asyncio
async def test_offline_data_needs_por_jornada(client, jor_env, db):
    """21. offline-data expone jornada_id en staff_needs (cupos por día)."""
    from app.models.events import EventStaffNeed
    from app.models.roles import Role
    role = Role(name="Logistico J", slug="logistico-j", area="Logistica",
                hierarchy_level=3, is_event_only=True)
    db.add(role)
    await db.flush()
    db.add(EventStaffNeed(
        event_id=uuid.UUID(jor_env["event_id"]),
        role_id=role.id,
        quantity_needed=4,
        rate_per_shift=80000,
        stage="evento",
        jornada_id=uuid.UUID(jor_env["j_hoy"]),
    ))
    await db.commit()
    hdr = {"Authorization": f"Bearer {jor_env['token']}"}
    resp = await client.get(
        f"/api/sync/events/{jor_env['event_id']}/offline-data", headers=hdr)
    assert resp.status_code == 200, resp.text
    needs = resp.json().get("staff_needs", [])
    match = [n for n in needs if n["role_name"] == "Logistico J"]
    assert match, needs
    assert match[0]["jornada_id"] == jor_env["j_hoy"]
    assert match[0]["quantity_needed"] == 4


# ============================================================
# [JORNADAS] Post-Fase 8: needs por FECHA en create/update y
# asignación "todas las jornadas" (operador trabajando varios días).
# ============================================================
@pytest.mark.asyncio
async def test_needs_por_fecha_en_create(client, db):
    """22. CREATE con staff_needs.jornada_fecha: cada cupo cae en su día
    (en el create el cliente aún no conoce los IDs de jornada)."""
    from app.models.roles import Role
    await _mk_admin(db, "91401")
    role = Role(name="Impulsor J", slug="impulsor-j", area="Mercadeo",
                hierarchy_level=3, is_event_only=True)
    db.add(role)
    await db.commit()
    token = await _login(client, "91401")
    d1 = _co_day_at(0).date().isoformat()
    d2 = _co_day_at(1).date().isoformat()
    resp = await client.post(
        "/api/events/",
        headers={"Authorization": f"Bearer {token}"},
        json={
            "name": "Evento Needs Por Dia",
            "location": "Plaza Bolivar",
            "start_date": _co_day_at(0).isoformat(),
            "end_date": _co_day_at(1, hour=18).isoformat(),
            "jornadas": [
                {"fecha": _co_day_at(0).isoformat(), "label": "Dia 1", "orden": 1},
                {"fecha": _co_day_at(1).isoformat(), "label": "Dia 2", "orden": 2},
            ],
            "staff_needs": [
                {"role_id": str(role.id), "quantity_needed": 4, "jornada_fecha": d1},
                {"role_id": str(role.id), "quantity_needed": 6, "jornada_fecha": d2},
                {"role_id": str(role.id), "quantity_needed": 2},  # sin fecha → 1ª jornada
            ],
        },
    )
    assert resp.status_code in (200, 201), resp.text
    ev_id = resp.json()["id"]
    r2 = await client.get(f"/api/events/{ev_id}", headers={"Authorization": f"Bearer {token}"})
    assert r2.status_code == 200, r2.text
    ev = r2.json()
    jids = [j["id"] for j in ev["jornadas"]]
    needs = {(n["jornada_id"], n["quantity_needed"]) for n in ev["staff_needs"]}
    assert (jids[0], 6) in needs   # día 1: 4 explícitos + 2 por default (merge suma)
    assert (jids[1], 6) in needs   # día 2: 6
    assert all(n["jornada_id"] in jids for n in ev["staff_needs"])


@pytest.mark.asyncio
async def test_assign_todas_las_jornadas(client, jor_env, db):
    """23. Asignación "todas las jornadas": un assignment por CADA día del
    evento; repetir la llamada no duplica (dedup por jornada)."""
    hdr = {"Authorization": f"Bearer {jor_env['token']}"}
    op_id = str(jor_env["operator"].id)
    r1 = await client.post(
        f"/api/events/{jor_env['event_id']}/assign",
        headers=hdr,
        json={"operator_ids": [op_id], "todas_jornadas": True},
    )
    assert r1.status_code == 200, r1.text
    asgs1 = await _assignments_of(db, jor_env["event_id"], jor_env["operator"].id)
    assert {str(a.jornada_id) for a in asgs1} == {
        jor_env["j_ayer"], jor_env["j_hoy"], jor_env["j_manana"],
    }
    # Idempotente: el dedup (evento, jornada, etapa, operador) aplica por día
    r2 = await client.post(
        f"/api/events/{jor_env['event_id']}/assign",
        headers=hdr,
        json={"operator_ids": [op_id], "todas_jornadas": True},
    )
    assert r2.status_code == 200, r2.text
    asgs2 = await _assignments_of(db, jor_env["event_id"], jor_env["operator"].id)
    assert len(asgs2) == 3


@pytest.mark.asyncio
async def test_checkin_una_vez_por_dia_todas_jornadas(client, jor_env, db):
    """24. E2E del caso real reportado: operador asignado a TODOS los días →
    check-in día 1 y día 2 SIN 409 (un registro POR DÍA); repetir el día 1
    → reconcile. El estado checked_in cae en la asignación de cada día."""
    hdr = {"Authorization": f"Bearer {jor_env['token']}"}
    op_id = str(jor_env["operator"].id)
    r0 = await client.post(
        f"/api/events/{jor_env['event_id']}/assign",
        headers=hdr,
        json={"operator_ids": [op_id], "todas_jornadas": True},
    )
    assert r0.status_code == 200, r0.text
    for jid in (jor_env["j_hoy"], jor_env["j_manana"]):
        r = await client.post(
            f"/api/sync/events/{jor_env['event_id']}/check-in",
            headers=hdr,
            json={"operator_id": op_id, "jornada_id": jid, "method": "manual"},
        )
        assert r.status_code == 200, f"check-in {jid}: {r.text}"
    logs = (await db.execute(
        select(AttendanceLog).where(AttendanceLog.operator_id == jor_env["operator"].id)
    )).scalars().all()
    assert {str(l.jornada_id) for l in logs} == {jor_env["j_hoy"], jor_env["j_manana"]}
    # Repetir la jornada de hoy → reconcile (200, mismo log, sin duplicar)
    r_dup = await client.post(
        f"/api/sync/events/{jor_env['event_id']}/check-in",
        headers=hdr,
        json={"operator_id": op_id, "jornada_id": jor_env["j_hoy"], "method": "manual"},
    )
    assert r_dup.status_code == 200, r_dup.text
    assert r_dup.json().get("reconciled") is True
    logs2 = (await db.execute(
        select(AttendanceLog).where(AttendanceLog.operator_id == jor_env["operator"].id)
    )).scalars().all()
    assert len(logs2) == 2
    # Cada asignación quedó checked_in en SU jornada
    asgs = await _assignments_of(db, jor_env["event_id"], jor_env["operator"].id)
    checked = {str(a.jornada_id) for a in asgs if a.status == "checked_in"}
    assert checked == {jor_env["j_hoy"], jor_env["j_manana"]}


@pytest.mark.asyncio
async def test_update_need_por_fecha_y_jornada_eliminada(client, jor_env, db):
    """25. PUT con needs.jornada_fecha (UI edit) + protección: quitar la
    jornada a la que apunta un need → 400 claro, no 500 de FK."""
    from app.models.roles import Role
    role = Role(name="Animador J", slug="animador-j", area="Mercadeo",
                hierarchy_level=3, is_event_only=True)
    db.add(role)
    await db.commit()
    hdr = {"Authorization": f"Bearer {jor_env['token']}"}
    base = {
        "name": "Feria Multi Jornada",
        "location": "Corferias Bogota",
        "start_date": _co_day_at(-1).isoformat(),
        "end_date": _co_day_at(1, hour=18).isoformat(),
        "jornadas": [
            {"fecha": _co_day_at(-1).isoformat(), "label": "Dia 1", "orden": 1},
            {"fecha": _co_day_at(0).isoformat(), "label": "Dia 2", "orden": 2},
            {"fecha": _co_day_at(1).isoformat(), "label": "Dia 3", "orden": 3},
        ],
    }
    d2 = _co_day_at(0).date().isoformat()
    r = await client.put(
        f"/api/events/{jor_env['event_id']}",
        headers=hdr,
        json={**base, "staff_needs": [
            {"role_id": str(role.id), "quantity_needed": 3, "jornada_fecha": d2},
        ]},
    )
    assert r.status_code == 200, r.text
    ev = r.json()
    assert any(str(n["jornada_id"]) == jor_env["j_hoy"] for n in ev.get("staff_needs", []))
    # Quitar el Día 2 dejando el need apuntándole → 400 (el merge valida
    # jornada_fecha contra el set NUEVO de jornadas, no el viejo)
    sin_d2 = {**base, "jornadas": [
        {"fecha": _co_day_at(-1).isoformat(), "label": "Dia 1", "orden": 1},
        {"fecha": _co_day_at(1).isoformat(), "label": "Dia 3", "orden": 2},
    ]}
    r2 = await client.put(
        f"/api/events/{jor_env['event_id']}",
        headers=hdr,
        json={**sin_d2, "staff_needs": [
            {"role_id": str(role.id), "quantity_needed": 3, "jornada_fecha": d2},
        ]},
    )
    assert r2.status_code == 400, r2.text



# ============================================================
# [JORNADAS] Auditoría: guardar sin cambios no debe ensuciar el historial
# ============================================================
@pytest.mark.asyncio
async def test_put_sin_cambios_no_audita_jornadas(client, jor_env, db):
    """[JORNADAS] PUT reenviando las mismas jornadas (la UI manda
    'T08:00:00-05:00', la BD guarda '13:00:00+00:00') NO genera entrada
    'jornadas' en el historial: es el mismo día, solo cambia la zona
    horaria de la representación (antes: falso positivo). Un cambio real
    sí queda auditado, con fechas legibles YYYY-MM-DD."""
    hdr = {"Authorization": f"Bearer {jor_env['token']}"}
    ev_id = jor_env["event_id"]

    r = await client.get(f"/api/events/{ev_id}", headers=hdr)
    assert r.status_code == 200, r.text
    ev = r.json()
    # mismas fechas, con la representación exacta que envía el formulario
    jornadas_ui = [
        {"fecha": j["fecha"][:10] + "T08:00:00-05:00", "label": j["label"], "orden": j["orden"]}
        for j in ev["jornadas"]
    ]
    base = {
        "name": ev["name"],
        "location": ev["location"],
        "start_date": ev["start_date"],
        "end_date": ev["end_date"],
        "staff_needs": [],
        "coordinator_quotas": [],
        "jornadas": jornadas_ui,
    }
    r2 = await client.put(f"/api/events/{ev_id}", headers=hdr, json=base)
    assert r2.status_code == 200, r2.text

    logs = (await client.get(f"/api/events/{ev_id}/audit-logs", headers=hdr)).json()
    assert not any(
        "jornadas" in (l.get("changes") or {}) for l in logs
    ), f"No debió auditarse 'jornadas': {logs}"

    # Cambio real (quitar el último día, sin asignaciones → permitido)
    r3 = await client.put(
        f"/api/events/{ev_id}", headers=hdr, json={**base, "jornadas": jornadas_ui[:2]}
    )
    assert r3.status_code == 200, r3.text
    logs2 = (await client.get(f"/api/events/{ev_id}/audit-logs", headers=hdr)).json()
    entries = [l["changes"]["jornadas"] for l in logs2 if "jornadas" in (l.get("changes") or {})]
    assert entries, f"El cambio real de jornadas debió auditarse: {logs2}"
    ch = entries[0]
    assert ch["antes"] == [j["fecha"][:10] for j in ev["jornadas"]]
    assert ch["despues"] == [j["fecha"][:10] for j in jornadas_ui[:2]]


@pytest.mark.asyncio
async def test_put_jornadas_vacias_conserva_unica(client, db):
    """[JORNADAS] Evento de 1 día: el editor oculta su única jornada y el PUT
    manda ``jornadas: []`` → NO se borra la jornada (1 = start_date, igual
    que en create) y no queda auditoría de jornadas."""
    await _mk_admin(db, "94101")
    await db.commit()
    token = await _login(client, "94101")
    hdr = {"Authorization": f"Bearer {token}"}
    r = await client.post("/api/events/", headers=hdr, json={
        "name": "Evento Un Dia Audit",
        "location": "Plaza Menor",
        "start_date": _co_day_at(2).isoformat(),
        "end_date": _co_day_at(2, hour=18).isoformat(),
    })
    assert r.status_code in (200, 201), r.text
    ev = r.json()
    assert len(ev.get("jornadas", [])) == 1, ev.get("jornadas")

    r2 = await client.put(f"/api/events/{ev['id']}", headers=hdr, json={
        "name": ev["name"],
        "location": ev["location"],
        "start_date": ev["start_date"],
        "end_date": ev["end_date"],
        "staff_needs": [],
        "coordinator_quotas": [],
        "jornadas": [],  # lo que envía el formulario de 1 día
    })
    assert r2.status_code == 200, r2.text
    assert len(r2.json().get("jornadas", [])) == 1, r2.json().get("jornadas")
    logs = (await client.get(f"/api/events/{ev['id']}/audit-logs", headers=hdr)).json()
    assert not any(
        "jornadas" in (l.get("changes") or {}) for l in logs
    ), f"No debió auditarse 'jornadas': {logs}"


@pytest.mark.asyncio
async def test_update_mismo_rol_distinta_jornada(client, jor_env, db):
    """26. PUT con el MISMO rol en jornadas distintas: el índice único
    (event, role, stage) creado en add_stage_to_events NO incluía
    jornada_id y el segundo INSERT chocaba (500 UniqueViolation al
    editar/crear el evento). Regresión del fix: la unicidad ahora es por
    (evento, rol, etapa, jornada) para filas con jornada, y por
    (evento, rol, etapa) para las legacy sin jornada."""
    from app.models.roles import Role
    role = Role(name="Brigadista J", slug="brigadista-j", area="Produccion",
                hierarchy_level=3, is_event_only=True)
    db.add(role)
    await db.commit()
    hdr = {"Authorization": f"Bearer {jor_env['token']}"}
    base = {
        "name": "Feria Multi Jornada",
        "location": "Corferias Bogota",
        "start_date": _co_day_at(-1).isoformat(),
        "end_date": _co_day_at(1, hour=18).isoformat(),
        "jornadas": [
            {"fecha": _co_day_at(-1).isoformat(), "label": "Dia 1", "orden": 1},
            {"fecha": _co_day_at(0).isoformat(), "label": "Dia 2", "orden": 2},
            {"fecha": _co_day_at(1).isoformat(), "label": "Dia 3", "orden": 3},
        ],
    }
    r = await client.put(
        f"/api/events/{jor_env['event_id']}",
        headers=hdr,
        json={**base, "staff_needs": [
            # mismo rol, misma etapa, DOS jornadas (el caso del bug)
            {"role_id": str(role.id), "quantity_needed": 2, "jornada_id": jor_env["j_ayer"]},
            {"role_id": str(role.id), "quantity_needed": 3, "jornada_id": jor_env["j_hoy"]},
            # mismo rol y jornada, etapa distinta: también válido
            {"role_id": str(role.id), "quantity_needed": 4, "stage": "previa",
             "jornada_id": jor_env["j_ayer"]},
        ]},
    )
    assert r.status_code == 200, r.text
    needs = r.json().get("staff_needs", [])
    got = {(n["jornada_id"], n.get("stage"), n["quantity_needed"]) for n in needs}
    assert (jor_env["j_ayer"], "evento", 2) in got, got
    assert (jor_env["j_hoy"], "evento", 3) in got, got
    assert (jor_env["j_ayer"], "previa", 4) in got, got
    assert len(needs) == 3, needs

    # Un segundo PUT reenviando needs válidos sigue en 200 sin duplicados
    # (reemplazo completo + unicidad por jornada).
    r2 = await client.put(
        f"/api/events/{jor_env['event_id']}",
        headers=hdr,
        json={**base, "staff_needs": [
            {"role_id": str(role.id), "quantity_needed": 2, "jornada_id": jor_env["j_ayer"]},
            {"role_id": str(role.id), "quantity_needed": 3, "jornada_id": jor_env["j_hoy"]},
        ]},
    )
    assert r2.status_code == 200, r2.text
    assert len(r2.json().get("staff_needs", [])) == 2, r2.json().get("staff_needs")

