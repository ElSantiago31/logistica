"""Sync router — offline data download + attendance batch upload."""
import csv
import io
import logging
import time
import uuid
from datetime import datetime, timedelta, timezone
from typing import Optional

from fastapi import APIRouter, Depends, HTTPException, Query
from fastapi.responses import StreamingResponse
from sqlalchemy import select, func
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.errors import safe_http_error
from app.database import get_db
from app.dependencies.auth import get_current_user
from app.models.events import (
    DEFAULT_STAGE,
    EVENT_STAGES,
    Event,
    EventAssignment,
    EventJornada,
    EventStaffNeed,
    EventCoordinatorQuota,
)
from app.models.operators import Operator
from app.models.sync import SyncSession, AttendanceLog
from app.models.users import User
from app.websockets.manager import manager as ws_manager

logger = logging.getLogger(__name__)
router = APIRouter(prefix="/api/sync", tags=["Sync"])

# [TZ] Colombia (UTC-5, sin horario de verano). Los check-ins se guardan en
# UTC (datetimes AWARE) y al usuario se le presentan en hora colombiana.
# Antes: ``datetime.utcnow()`` (naive) escrito en una columna timestamptz →
# asyncpg lo interpretaba como hora LOCAL del host: en un servidor Bogotá
# quedaba 5 horas ADELANTE y en el CSV de log se mezclaba con los check-in
# offline (que sí llegan en UTC) → filas fuera de orden.
CO_TZ = timezone(timedelta(hours=-5))

# --- Presence tracking (Fase 3) ---
# {event_id_str: {device_id: last_seen_epoch}}
# In-memory, single-process. Para producción multi-worker usar Redis/pub-sub.
_checkin_presence: dict = {}
PRESENCE_TTL_SECONDS = 15


def _to_uuid(val):
    """Convert string to UUID, return None if invalid/empty."""
    if val is None or val == "":
        return None
    if isinstance(val, uuid.UUID):
        return val
    try:
        return uuid.UUID(str(val))
    except (ValueError, AttributeError):
        return None


async def _resolve_checkin_jornada(db, event_id, jornada_raw, at=None):
    """[JORNADAS] Resuelve la jornada de un check-in / registro de asistencia.

    Prioridad: jornada_id del payload (validada contra el evento) > única
    jornada del evento > jornada cuya fecha (hora Colombia) coincide con
    ``at`` (default: ahora; el batch offline pasa el check_in_time real).

    [JORNADA CERRADA] La jornada resuelta no puede ser de un día ANTERIOR
    al del check-in: online ``at`` = ahora → las jornadas pasadas quedan
    cerradas y ya no aceptan ingresos (ej. hoy 02/12, jornada del 01/12 →
    400). El offline pasa el tiempo real del registro, así que un check-in
    hecho a su hora y sincronizado después SÍ pasa; uno cuya fecha sea
    posterior a la jornada se rechaza como inconsistente.

    Devuelve (jornada, error): error != None → el llamador responde 400.
    Evento sin jornadas (edge pre-backfill) → (None, None) → jornada NULL
    (comportamiento pre-jornadas, retrocompatible).
    """
    from datetime import timezone as tz, timedelta

    co_tz = tz(timedelta(hours=-5))
    jor_r = await db.execute(
        select(EventJornada)
        .where(EventJornada.event_id == event_id)
        .order_by(EventJornada.orden)
    )
    jornadas = jor_r.scalars().all()

    def _jor_date(j):
        f = j.fecha
        return f.astimezone(co_tz).date() if f.tzinfo else f.date()

    ref = at or datetime.now(co_tz)
    ref_date = ref.astimezone(co_tz).date() if ref.tzinfo else ref.date()

    def _closed_err(j) -> str:
        label = (j.label or "Jornada").strip()
        return (
            f"La jornada {label} ({_jor_date(j).strftime('%d/%m/%Y')}) ya finalizó: "
            "no se pueden registrar check-ins de días anteriores"
        )

    jid = _to_uuid(jornada_raw)
    if jid:
        for j in jornadas:
            if j.id == jid:
                # [JORNADA CERRADA] jornada explícita de un día anterior al
                # del check-in → rechazar (online: días pasados; offline:
                # fecha del registro posterior a la jornada).
                if _jor_date(j) < ref_date:
                    return None, _closed_err(j)
                return j, None
        return None, "La jornada indicada no pertenece a este evento"
    if len(jornadas) == 1:
        j = jornadas[0]
        if _jor_date(j) < ref_date:
            return None, _closed_err(j)
        return j, None
    if not jornadas:
        return None, None
    for j in jornadas:
        if _jor_date(j) == ref_date:
            return j, None
    return None, "Evento multi-jornada: ninguna jornada coincide con la fecha; especifica jornada_id"


def _parse_log_notes(notes):
    """Parsea las notas del AttendanceLog.

    Formato: 'sobrecupo:COORD | cambio_rol:OLD->NEW | cambio_etapa:OLD->NEW'
    (partes unidas por '|').
    Retorna (overquota_coord, role_change, stage_change) - None si no aplica.
    """
    overquota_coord = None
    role_change = None
    stage_change = None
    for part in (notes or "").split("|"):
        part = part.strip()
        if part.startswith("sobrecupo:"):
            overquota_coord = part.split(":", 1)[1].strip() or None
        elif part.startswith("cambio_rol:"):
            role_change = part.split(":", 1)[1].strip() or None
        elif part.startswith("cambio_etapa:"):
            stage_change = part.split(":", 1)[1].strip() or None
    return overquota_coord, role_change, stage_change


async def _apply_role_change(db: AsyncSession, assignment: EventAssignment, role_id):
    """Aplica un cambio de rol al assignment (check-in).

    Retorna la nota para el log ('cambio_rol:OLD->NEW') o None si no hubo cambio.
    """
    if not role_id or str(role_id) == str(assignment.role_id or ""):
        return None
    from app.models.roles import Role
    new_role = await db.get(Role, role_id)
    if not new_role:
        raise HTTPException(404, "Rol no encontrado")
    old_role = await db.get(Role, assignment.role_id) if assignment.role_id else None
    old_name = old_role.name if old_role else "Sin rol"
    assignment.role_id = new_role.id
    return f"cambio_rol:{old_name}->{new_role.name}"


async def _apply_stage_change(
    db: AsyncSession, assignment: EventAssignment, new_stage: Optional[str]
) -> Optional[str]:
    """Aplica un cambio de etapa al assignment (check-in).

    La etapa se define ahora en el check-in: si el payload trae una etapa
    distinta a la actual de la asignación, se mueve. Retorna la nota para
    el log ('cambio_etapa:OLD->NEW') o None si no hubo cambio.
    """
    if not new_stage:
        return None
    old_stage = getattr(assignment, "stage", None) or "evento"
    if new_stage == old_stage:
        return None
    assignment.stage = new_stage
    return f"cambio_etapa:{old_stage}->{new_stage}"


async def _resolve_staff_access(
    db: AsyncSession,
    user: User,
    event_id,
    allow_checkin: bool = True,
):
    """Valida permisos de staff para un evento.

    Roles base (admin/superadmin/coordinator y, segun flag, checkin)
    siempre tienen acceso. Los operadores deben tener un EventStaffAssignment
    activo en el evento con el staff_role correspondiente.

    Returns:
        staff_role (str|None): el staff_role del operador, o None si es rol base.
    Raises:
        HTTPException(403) si no tiene permisos.
    """
    base_roles = {"admin", "superadmin", "owner"}
    if allow_checkin:
        base_roles.add("checkin")

    if user.user_type in base_roles:
        return None

    if user.user_type == "operator" and event_id:
        from app.models.events import EventStaffAssignment
        allowed = set()
        if allow_checkin:
            allowed.add("checkin")
        result = await db.execute(
            select(EventStaffAssignment.staff_role).where(
                EventStaffAssignment.event_id == event_id,
                EventStaffAssignment.user_id == user.id,
                EventStaffAssignment.staff_role.in_(allowed),
                EventStaffAssignment.is_active == True,
            )
        )
        role = result.scalar_one_or_none()
        if role:
            return role

    raise HTTPException(403, "Sin permisos")


def _can_manage_uniform(user: User, staff_role: Optional[str] = None) -> bool:
    """Determina si el usuario puede setear indumentaria.

    Pueden: admin, superadmin, coordinator, checkin (rol base), u operador
    cuyo staff_role en el evento sea 'checkin'.
    """
    if user.user_type in ("admin", "superadmin", "owner", "checkin"):
        return True
    if user.user_type == "operator" and staff_role == "checkin":
        return True
    return False


@router.get("/events/{event_id}/offline-data")
async def get_offline_data(
    event_id: uuid.UUID,
    db: AsyncSession = Depends(get_db),
    user=Depends(get_current_user),
):
    """Download event data for offline PWA use."""
    staff_role = await _resolve_staff_access(db, user, event_id)
    can_manage_uniform = _can_manage_uniform(user, staff_role)

    event = await db.get(Event, event_id)
    if not event:
        raise HTTPException(404, "Evento no encontrado")

    from app.models.roles import Role

    # Get assignments with operator info + role
    result = await db.execute(
        select(EventAssignment, Operator, User, Role)
        .join(Operator, Operator.id == EventAssignment.operator_id)
        .join(User, User.id == Operator.user_id)
        .outerjoin(Role, Role.id == EventAssignment.role_id)
        .where(EventAssignment.event_id == event_id)
    )
    rows = result.all()

    # --- Mapa de coordinadores (Opción A: por área del rol) ---
    area_to_coord, general_coord = await _build_coordinator_map(db, event_id)

    assignments = []
    for assignment, operator, op_user, role in rows:
        # Determinar coordinador del operador según su área
        coord_name, coord_role = general_coord if general_coord else ("Sin asignar", "")
        if role and role.area and role.area in area_to_coord:
            coord_name, coord_role = area_to_coord[role.area]

        # Si el operador tiene programmed_by (del formulario de registro),
        # ese coordinador tiene PRIORIDAD sobre el inferido por área.
        programmed_by = getattr(assignment, "programmed_by", None)
        if programmed_by:
            coord_name = programmed_by
            coord_role = "Programado por"

        assignments.append({
            "id": str(assignment.id),
            "operator_id": str(operator.id),
            "full_name": f"{op_user.first_name} {op_user.last_name}",
            "document_number": op_user.document_number or "",
            "role_id": str(assignment.role_id) if assignment.role_id else None,
            "role_name": role.name if role else "Operador",
            "stage": getattr(assignment, "stage", None) or "evento",
            "jornada_id": str(assignment.jornada_id) if getattr(assignment, "jornada_id", None) else None,
            "status": assignment.status,
            "photo_url": operator.photo_thumbnail_path,
            "shirt_number": assignment.shirt_number,
            "jacket_number": assignment.jacket_number,
            "cap_number": assignment.cap_number,
            "coordinator_name": coord_name,
            "coordinator_role_name": coord_role,
            "admitted_by": assignment.admitted_by,
            "programmed_by": assignment.programmed_by,
        })

    # --- [JORNADAS] jornadas del evento (selector del PWA offline) ---
    jor_r = await db.execute(
        select(EventJornada).where(EventJornada.event_id == event_id).order_by(EventJornada.orden)
    )
    jornadas = [
        {
            "id": str(j.id),
            "fecha": j.fecha.isoformat() if j.fecha else None,
            "label": j.label,
            "orden": j.orden,
        }
        for j in jor_r.scalars().all()
    ]

    # Log sync session (non-critical)
    try:
        sync_session = SyncSession(
            event_id=event_id,
            synced_by=user.id,
            session_type="download",
            status="completed",
            records_total=len(assignments),
            records_synced=len(assignments),
            started_at=datetime.utcnow(),
            completed_at=datetime.utcnow(),
        )
        db.add(sync_session)
        await db.commit()
    except Exception:
        await db.rollback()

    # --- Cupos por coordinador (para tarjetas) ---
    quotas = await _get_coordinator_quotas(db, event_id)

    # --- Roles requeridos del evento (para tarjetas de check-in por rol) ---
    staff_needs = await _get_event_staff_needs(db, event_id)

    return {
        "id": str(event.id),
        "name": event.name,
        "status": event.status,
        "start_date": str(event.start_date) if event.start_date else None,
        "end_date": str(event.end_date) if event.end_date else None,
        "location": event.location,
        "description": event.description,
        "assignments": assignments,
        "jornadas": jornadas,
        "coordinator_quotas": quotas,
        "staff_needs": staff_needs,
        "staff_role": staff_role,
        "can_manage_uniform": can_manage_uniform,
    }


async def _get_event_staff_needs(db: AsyncSession, event_id: uuid.UUID, stage: str | None = None):
    """Retorna los roles requeridos del evento con conteo de check-in en vivo.

    Estructura por rol:
      role_id: UUID del rol
      role_name: nombre del rol
      quantity_needed: cantidad requerida (del plan de personal)
      checked_in: cuántos operadores con ese rol ya hicieron check-in
    """
    from app.models.roles import Role

    needs_q = (
        select(EventStaffNeed, Role)
        .join(Role, Role.id == EventStaffNeed.role_id)
        .where(EventStaffNeed.event_id == event_id)
        .order_by(Role.name)
    )
    if stage:
        needs_q = needs_q.where(EventStaffNeed.stage == stage)
    result = await db.execute(needs_q)
    needs = result.all()

    if not needs:
        return []

    # Conteo en vivo: checked_in agrupado por role_id
    counts_q = (
        select(
            EventAssignment.role_id,
            func.count(EventAssignment.id).label("cnt"),
        )
        .where(
            EventAssignment.event_id == event_id,
            EventAssignment.status == "checked_in",
            EventAssignment.role_id.isnot(None),
        )
        .group_by(EventAssignment.role_id)
    )
    if stage:
        counts_q = counts_q.where(EventAssignment.stage == stage)
    counts_result = await db.execute(counts_q)
    checked_in_counts = {row.role_id: row.cnt for row in counts_result.all()}

    out = []
    for need, role in needs:
        ci = checked_in_counts.get(need.role_id, 0)
        out.append({
            "role_id": str(need.role_id),
            "role_name": role.name,
            "quantity_needed": need.quantity_needed,
            "checked_in": ci,
            # [ETAPAS] etapa del cupo: previa | avanzada | evento | desmontaje
            "stage": need.stage or "evento",
            # [JORNADAS] jornada (día) del cupo (None = todas/primera)
            "jornada_id": str(need.jornada_id) if getattr(need, "jornada_id", None) else None,
        })
    return out


async def _get_coordinator_quotas(
    db: AsyncSession, event_id: uuid.UUID, stage: str | None = None,
    jornada_id: uuid.UUID | None = None,
):
    """Retorna cupos por coordinador con conteo en vivo.

    [JORNADAS] Cada jornada es DISTINTA: con ``jornada_id`` los conteos
    (checked_in / programmed / cedidos) responden a ESA jornada (día) — el
    cupo de un coordinador se consume APARTE por día: la gente que ingresó
    el Día 1 NO ocupa el cupo del Día 2. Sin ``jornada_id`` (vista "Todas"
    o evento de un día) se consolida por PERSONAS (operadores distintos)
    en todo el evento: la misma persona en varias jornadas cuenta UNA vez.

    Estructura por coordinador:
      coordinator: nombre en MAYÚSCULAS
      quota: cupo máximo
      checked_in: cuántos operadores distintos hicieron check-in (admitted_by)
      programmed: cuántos operadores distintos programó (programmed_by)
      available: quota - checked_in
      full: bool (available <= 0)
    """
    # Cupos configurados
    quotas_q = (
        select(EventCoordinatorQuota)
        .where(EventCoordinatorQuota.event_id == event_id)
        .order_by(EventCoordinatorQuota.coordinator)
    )
    if stage:
        quotas_q = quotas_q.where(EventCoordinatorQuota.stage == stage)
    result = await db.execute(quotas_q)
    quotas = result.scalars().all()

    # Conteo en vivo (checked_in por admitted_by) — [JORNADAS] POR JORNADA
    # con jornada_id (cada día cuenta aparte); sin filtro, por PERSONAS
    # distintas en todo el evento.
    counts_q = (
        select(
            EventAssignment.admitted_by,
            func.count(func.distinct(EventAssignment.operator_id)).label("cnt"),
        )
        .where(
            EventAssignment.event_id == event_id,
            EventAssignment.status == "checked_in",
            EventAssignment.admitted_by.isnot(None),
        )
        .group_by(EventAssignment.admitted_by)
    )
    if stage:
        counts_q = counts_q.where(EventAssignment.stage == stage)
    if jornada_id is not None:
        counts_q = counts_q.where(EventAssignment.jornada_id == jornada_id)
    counts_result = await db.execute(counts_q)
    checked_in_counts = {row.admitted_by: row.cnt for row in counts_result.all()}

    # Conteo programmed (todos los que programó, sin importar check-in) —
    # mismo criterio de jornada.
    prog_q = (
        select(
            EventAssignment.programmed_by,
            func.count(func.distinct(EventAssignment.operator_id)).label("cnt"),
        )
        .where(
            EventAssignment.event_id == event_id,
            EventAssignment.programmed_by.isnot(None),
        )
        .group_by(EventAssignment.programmed_by)
    )
    if stage:
        prog_q = prog_q.where(EventAssignment.stage == stage)
    if jornada_id is not None:
        prog_q = prog_q.where(EventAssignment.jornada_id == jornada_id)
    prog_result = await db.execute(prog_q)
    programmed_counts = {row.programmed_by: row.cnt for row in prog_result.all()}

    # --- Conteo de cesiones: operadores checked_in cuyo admitted_by !=
    # programmed_by (fueron cedidos por otro coordinador). ---
    # Estructura: {admitted_by: {programmed_by_original: count}}
    ceded_q = (
        select(
            EventAssignment.admitted_by,
            EventAssignment.programmed_by,
            func.count(func.distinct(EventAssignment.operator_id)).label("cnt"),
        )
        .where(
            EventAssignment.event_id == event_id,
            EventAssignment.status == "checked_in",
            EventAssignment.admitted_by.isnot(None),
            EventAssignment.programmed_by.isnot(None),
            func.upper(EventAssignment.admitted_by) != func.upper(EventAssignment.programmed_by),
        )
        .group_by(EventAssignment.admitted_by, EventAssignment.programmed_by)
    )
    if jornada_id is not None:
        ceded_q = ceded_q.where(EventAssignment.jornada_id == jornada_id)
    ceded_result = await db.execute(ceded_q)
    ceded_map: dict[str, dict[str, int]] = {}
    for row in ceded_result.all():
        admitted = (row.admitted_by or "").strip().upper()
        programmed = (row.programmed_by or "").strip().upper()
        if not admitted or not programmed:
            continue
        ceded_map.setdefault(admitted, {})
        ceded_map[admitted][programmed] = ceded_map[admitted].get(programmed, 0) + int(row.cnt)

    out = []
    for q in quotas:
        ci = checked_in_counts.get(q.coordinator, 0)
        pg = programmed_counts.get(q.coordinator, 0)
        coord_key = (q.coordinator or "").strip().upper()
        ceded_by = ceded_map.get(coord_key, {})
        ceded_total = sum(ceded_by.values())
        out.append({
            "coordinator": q.coordinator,
            "quota": q.quota,
            "checked_in": ci,
            "programmed": pg,
            "available": q.quota - ci,
            "full": ci >= q.quota,
            "ceded_by": ceded_by,        # {coordinador_origen: n}
            "ceded_total": ceded_total,  # total cedidos recibidos
        })
    return out


async def _check_coordinator_quota(
    db: AsyncSession, event_id: uuid.UUID, coordinator: str,
    exclude_operator_id: uuid.UUID | None = None,
    jornada_id: uuid.UUID | None = None,
):
    """Verifica si un coordinador tiene cupo disponible.

    [JORNADAS] Cada jornada es DISTINTA: el cupo cuenta PERSONAS (operadores
    distintos) ingresadas bajo este coordinador EN ESA jornada — cada día
    arranca con el cupo completo (la gente del Día 1 no ocupa el cupo del
    Día 2). Sin ``jornada_id`` (evento legacy de un día) cuenta todo el
    evento. ``exclude_operator_id`` saca al propio operador del conteo: su
    re-check-in en otra jornada (o su transferencia a este coordinador) no
    consume un cupo nuevo de persona.

    Returns:
        (ok: bool, message: str, quota_info: dict|None)
    """
    if not coordinator:
        return True, "", None
    # Normalizar a MAYÚSCULAS para comparación
    coord = coordinator.strip().upper()
    result = await db.execute(
        select(EventCoordinatorQuota)
        .where(
            EventCoordinatorQuota.event_id == event_id,
            func.upper(EventCoordinatorQuota.coordinator) == coord,
        )
    )
    quota_row = result.scalar_one_or_none()
    if not quota_row:
        # No hay cupo configurado: no aplicar restricción
        return True, "", None

    # [JORNADAS] operadores DISTINTOS ya ingresados bajo este coordinador
    # en ESTA jornada (cada día es distinto)
    count_q = (
        select(func.count(func.distinct(EventAssignment.operator_id)))
        .where(
            EventAssignment.event_id == event_id,
            EventAssignment.status == "checked_in",
            func.upper(EventAssignment.admitted_by) == coord,
        )
    )
    if jornada_id is not None:
        count_q = count_q.where(EventAssignment.jornada_id == jornada_id)
    if exclude_operator_id is not None:
        count_q = count_q.where(EventAssignment.operator_id != exclude_operator_id)
    count_result = await db.execute(count_q)
    checked_in = count_result.scalar() or 0
    available = quota_row.quota - checked_in
    if available <= 0:
        return False, f"Cupo lleno para {quota_row.coordinator} ({checked_in}/{quota_row.quota})", {
            "coordinator": quota_row.coordinator,
            "quota": quota_row.quota,
            "checked_in": checked_in,
            "available": available,
        }
    return True, "", {
        "coordinator": quota_row.coordinator,
        "quota": quota_row.quota,
        "checked_in": checked_in,
        "available": available,
    }


async def _check_uniform_conflicts(
    db: AsyncSession,
    event_id: uuid.UUID,
    exclude_assignment_id,
    shirt,
    jacket,
    cap,
):
    """Verifica si shirt/jacket/cap ya están asignados a otro operador en el evento.
    Retorna mensaje de conflicto (str) o None si todo OK."""
    if not any([shirt, jacket, cap]):
        return None

    result = await db.execute(
        select(EventAssignment, Operator, User)
        .join(Operator, Operator.id == EventAssignment.operator_id)
        .join(User, User.id == Operator.user_id)
        .where(EventAssignment.event_id == event_id)
    )
    rows = result.all()
    for assignment, operator, user in rows:
        if exclude_assignment_id and str(assignment.id) == str(exclude_assignment_id):
            continue
        name = f"{user.first_name} {user.last_name}"
        if shirt and assignment.shirt_number and str(assignment.shirt_number).strip() == str(shirt).strip():
            return f"La camisa #{shirt} ya está asignada a {name}"
        if jacket and assignment.jacket_number and str(assignment.jacket_number).strip() == str(jacket).strip():
            return f"La chaqueta #{jacket} ya está asignada a {name}"
        if cap and assignment.cap_number and str(assignment.cap_number).strip() == str(cap).strip():
            return f"La gorra #{cap} ya está asignada a {name}"
    return None


def _parse_datetime(val):
    """Convert ISO string or timestamp to datetime for DB.

    [TZ] Siempre devuelve un datetime AWARE en UTC:
    - La columna ``check_in_time`` es timestamptz; un datetime naive es
      interpretado por asyncpg como hora LOCAL del host → en un servidor
      Bogotá queda 5h adelantado y se mezcla con los check-in online
      (ver CO_TZ arriba).
    - Un naive sin offset se asume UTC (mismo criterio que el check-in
      online, que guarda ``now(timezone.utc)``).
    """
    if val is None or val == "":
        return datetime.now(timezone.utc)
    if isinstance(val, datetime):
        return val if val.tzinfo else val.replace(tzinfo=timezone.utc)
    try:
        # Handle ISO 8601 (e.g. "2026-06-13T20:00:00.000Z")
        dt = datetime.fromisoformat(str(val).replace("Z", "+00:00"))
        return dt if dt.tzinfo else dt.replace(tzinfo=timezone.utc)
    except (ValueError, TypeError):
        try:
            dt = datetime.fromisoformat(str(val))
            return dt if dt.tzinfo else dt.replace(tzinfo=timezone.utc)
        except (ValueError, TypeError):
            return datetime.now(timezone.utc)


@router.post("/attendance")
async def sync_attendance(
    payload: dict,
    db: AsyncSession = Depends(get_db),
    user=Depends(get_current_user),
):
    """Batch upload attendance records from offline PWA."""
    records = payload.get("records", [])
    if not records:
        return {"synced": 0, "failed": 0, "total": 0}

    session_event_id = _to_uuid(records[0].get("event_id"))
    if not session_event_id:
        raise HTTPException(400, "event_id inválido o vacío en records[0]")

    staff_role = await _resolve_staff_access(db, user, session_event_id)
    # Rol checkin u operador-checkin no puede setear indumentaria en sync batch
    can_set_uniform_batch = _can_manage_uniform(user, staff_role)

    synced = 0
    failed = 0
    sync_session = None

    # Crear SyncSession en su propia transacción (savepoint)
    try:
        async with db.begin_nested():
            sync_session = SyncSession(
                event_id=session_event_id,
                synced_by=user.id,
                session_type="upload",
                status="in_progress",
                records_total=len(records),
                records_synced=0,
                started_at=datetime.utcnow(),
            )
            db.add(sync_session)
            await db.flush()
    except Exception as exc:
        await db.rollback()
        safe_http_error(
            status_code=500,
            client_message="Error interno del servidor",
            log_detail="Error creando sync_session",
            exc=exc,
        )

    # Procesar cada record en su propio savepoint
    for idx, rec in enumerate(records):
        try:
            operator_id = _to_uuid(rec.get("operator_id"))
            event_id = _to_uuid(rec.get("event_id"))
            assignment_id = _to_uuid(rec.get("assignment_id"))

            if not operator_id or not event_id:
                logger.warning("Record #%d sin IDs válidos (operator_id/event_id faltantes)", idx)
                failed += 1
                continue

            check_in_time = _parse_datetime(rec.get("check_in_time"))
            # [JORNADAS] resolver jornada del record: payload > única > fecha
            # del check-in (offline puede sincronizarse días después).
            jornada, jor_err = await _resolve_checkin_jornada(
                db, event_id, rec.get("jornada_id"), at=check_in_time
            )
            if jor_err:
                logger.warning("Record #%d rechazado: %s", idx, jor_err)
                failed += 1
                continue
            rec_jornada_id = jornada.id if jornada else None

            async with db.begin_nested():
                # Check for duplicate ([JORNADAS]: un registro por jornada)
                dup_jornada_filter = (
                    AttendanceLog.jornada_id == rec_jornada_id
                    if rec_jornada_id
                    else AttendanceLog.jornada_id.is_(None)
                )
                existing = await db.execute(
                    select(AttendanceLog).where(
                        AttendanceLog.event_id == event_id,
                        AttendanceLog.operator_id == operator_id,
                        dup_jornada_filter,
                    )
                )
                if existing.scalar_one_or_none():
                    failed += 1
                    continue

                log = AttendanceLog(
                    event_id=event_id,
                    operator_id=operator_id,
                    assignment_id=assignment_id,
                    jornada_id=rec_jornada_id,
                    check_in_time=check_in_time,
                    check_in_method=str(rec.get("check_in_method", "manual"))[:20],
                    verified_by=user.id,
                    sync_session_id=sync_session.id,
                    is_offline=True,
                    device_id=str(rec.get("device_id") or "")[:100] or None,
                )
                db.add(log)

                # Update assignment status to checked_in + uniform
                if assignment_id:
                    assignment = await db.get(EventAssignment, assignment_id)
                    if assignment:
                        assignment.status = "checked_in"
                        # Resolver coordinador desde record offline
                        rec_coord = (rec.get("coordinator") or "").strip().upper() or None
                        if rec_coord:
                            assignment.admitted_by = rec_coord
                            if not assignment.programmed_by:
                                assignment.programmed_by = rec_coord
                        elif not assignment.admitted_by:
                            assignment.admitted_by = assignment.programmed_by
                        rec_role_id = _to_uuid(rec.get("role_id"))
                        if rec_role_id and str(rec_role_id) != str(assignment.role_id or ""):
                            assignment.role_id = rec_role_id
                        # [ETAPAS] etapa del check-in offline
                        rec_stage = str(rec.get("stage") or "").strip().lower()
                        if rec_stage and rec_stage in EVENT_STAGES:
                            assignment.stage = rec_stage
                        if can_set_uniform_batch:
                            shirt = rec.get("shirt_number")
                            jacket = rec.get("jacket_number")
                            cap = rec.get("cap_number")
                            if shirt:
                                assignment.shirt_number = str(shirt)
                            if jacket:
                                assignment.jacket_number = str(jacket)
                            if cap:
                                assignment.cap_number = str(cap)

                synced += 1
        except IntegrityError as exc:
            # Race condition en batch: el constraint unico rechazo el insert
            logger.warning("Record #%d duplicado (race condition): %s", idx, exc.orig)
            failed += 1
        except Exception as exc:
            # Log sin exponer el payload completo (puede contener PII o internals)
            logger.error(
                "Error procesando record #%d (event_id=%s, operator_id=%s): %s",
                idx, event_id, operator_id, exc,
            )
            failed += 1

    # Actualizar sync_session
    try:
        sync_session.records_synced = synced
        sync_session.status = "completed" if failed == 0 else "partial"
        sync_session.completed_at = datetime.utcnow()
        await db.commit()
    except Exception as exc:
        await db.rollback()
        logger.error("Error al finalizar sync_session: %s", exc)
        # Los datos ya están commiteados vía savepoints, solo falló la metadata
        logger.warning("Attendance synced=%d failed=%d (metadata no guardada)", synced, failed)

    # --- Notificar por WebSocket (batch upload offline) ---
    await _notify_batch_checkin(session_event_id, synced, failed, len(records), user)

    return {
        "synced": synced,
        "failed": failed,
        "total": len(records),
        "sync_session_id": str(sync_session.id) if sync_session else None,
    }


async def _notify_batch_checkin(event_id, synced, failed, total, user):
    """Helper: notifica batch check-in por WebSocket (mejor reusabilidad)."""
    if synced <= 0:
        return
    try:
        await ws_manager.publish_broadcast(
            str(event_id), "checkin",
            {"batch": True, "synced": synced, "failed": failed, "total": total,
             "by": f"{user.first_name} {user.last_name}"},
        )
    except Exception as exc:
        logger.warning("[ws] no se pudo emitir batch checkin: %s", exc)


@router.get("/status")
async def sync_status(
    event_id: uuid.UUID = None,
    db: AsyncSession = Depends(get_db),
    user=Depends(get_current_user),
):
    """Get sync status for dashboard."""
    # Solo roles administrativos ven el historial de sincronización
    if user.user_type not in ("admin", "superadmin", "owner", "checkin", "operator"):
        raise HTTPException(403, "Sin permisos")

    query = select(SyncSession)
    if event_id:
        query = query.where(SyncSession.event_id == event_id)

    result = await db.execute(
        query.order_by(SyncSession.created_at.desc()).limit(20)
    )
    sessions = result.scalars().all()

    return {
        "sessions": [
            {
                "id": str(s.id),
                "event_id": str(s.event_id),
                "type": s.session_type,
                "status": s.status,
                "records_total": s.records_total,
                "records_synced": s.records_synced,
                "started_at": str(s.started_at) if s.started_at else None,
                "completed_at": str(s.completed_at) if s.completed_at else None,
                "error_message": s.error_message,
            }
            for s in sessions
        ]
    }


@router.get("/events/{event_id}/attendance")
async def get_attendance(
    event_id: uuid.UUID,
    db: AsyncSession = Depends(get_db),
    user=Depends(get_current_user),
):
    """Get attendance records for an event."""
    await _resolve_staff_access(db, user, event_id)

    result = await db.execute(
        select(AttendanceLog, Operator, User)
        .join(Operator, Operator.id == AttendanceLog.operator_id)
        .join(User, User.id == Operator.user_id)
        .where(AttendanceLog.event_id == event_id)
        .order_by(
            AttendanceLog.check_in_time.desc().nullslast(),
            AttendanceLog.created_at.desc(),
        )
    )
    rows = result.all()

    records = []
    for log, op, u in rows:
        overquota_coord, role_change, _stage_change = _parse_log_notes(log.notes)
        records.append({
            "id": str(log.id),
            "operator_name": f"{u.first_name} {u.last_name}",
            "check_in_time": str(log.check_in_time) if log.check_in_time else None,
            "check_out_time": str(log.check_out_time) if log.check_out_time else None,
            "method": log.check_in_method,
            "is_offline": log.is_offline,
            "overquota": overquota_coord is not None,
            "coordinator": overquota_coord,
            "role_change": role_change,
        })

    return {
        "event_id": str(event_id),
        "records": records,
        "total": len(rows),
    }


@router.post("/events/{event_id}/check-in")
async def check_in(
    event_id: uuid.UUID,
    payload: dict,
    db: AsyncSession = Depends(get_db),
    user=Depends(get_current_user),
):
    """Single check-in (online) manual."""
    staff_role = await _resolve_staff_access(db, user, event_id)

    operator_id = _to_uuid(payload.get("operator_id"))
    assignment_id = _to_uuid(payload.get("assignment_id"))
    method = payload.get("method", "manual")
    # Coordinator que admite al operador (opcional, desde selector UI)
    coordinator = (payload.get("coordinator") or "").strip().upper() or None
    # Sobrecupo: si el cupo del coordinador está lleno y el front ya pidió
    # confirmación al usuario, se permite el registro de todos modos.
    force_overquota = bool(payload.get("force_overquota", False))
    overquota = False
    overquota_coord = None  # coordinador cuyo cupo se extendió (para el log)
    role_id = _to_uuid(payload.get("role_id"))
    role_change_note = None  # "cambio_rol:OLD->NEW" si se cambió el rol
    # Etapa del check-in (etapas definidas en check-in): si viene, define o
    # mueve la etapa de la asignación. Debe ser una de EVENT_STAGES;
    # ausente/null → no se toca la etapa (compatibilidad con clientes viejos).
    stage = payload.get("stage")
    if stage is not None:
        stage = str(stage).strip().lower()
        if stage not in EVENT_STAGES:
            raise HTTPException(400, f"Etapa inválida: {stage}")
    stage_change_note = None  # "cambio_etapa:OLD->NEW" si se movió de etapa
    # Optional uniform fields — solo checkin/admin/coordinator pueden setearlos
    can_set_uniform = _can_manage_uniform(user, staff_role)
    shirt_number = payload.get("shirt_number") if can_set_uniform else None
    jacket_number = payload.get("jacket_number") if can_set_uniform else None
    cap_number = payload.get("cap_number") if can_set_uniform else None

    if not operator_id:
        raise HTTPException(400, "operator_id requerido")

    # [JORNADAS] Un registro de asistencia POR jornada (día).
    jornada, jor_err = await _resolve_checkin_jornada(db, event_id, payload.get("jornada_id"))
    if jor_err:
        raise HTTPException(400, jor_err)
    jornada_id_res = jornada.id if jornada else None
    if not assignment_id and jornada:
        # Front sin assignment_id: vincular la asignación de ESA jornada para
        # que el estado checked_in caiga en la asignación del día correcto.
        own_r = await db.execute(
            select(EventAssignment.id).where(
                EventAssignment.event_id == event_id,
                EventAssignment.operator_id == operator_id,
                EventAssignment.jornada_id == jornada.id,
            ).order_by(
                EventAssignment.confirmed_at.desc().nullslast(),
                EventAssignment.invited_at.desc().nullslast(),
            )
        )
        assignment_id = own_r.scalar()

    # Check duplicate ([JORNADAS]: un registro por jornada)
    dup_jornada_filter = (
        AttendanceLog.jornada_id == jornada_id_res
        if jornada_id_res
        else AttendanceLog.jornada_id.is_(None)
    )
    existing = await db.execute(
        select(AttendanceLog).where(
            AttendanceLog.event_id == event_id,
            AttendanceLog.operator_id == operator_id,
            dup_jornada_filter,
        )
    )
    existing_log = existing.scalar_one_or_none()
    if existing_log:
        # El operador ya tiene un log de asistencia. Pero si el assignment
        # NO está en checked_in, hay un estado inconsistente (deadlock):
        # el frontend recarga desde el servidor y ve status='confirmed',
        # así que el botón "Registrar Ingreso" vuelve a aparecer, pero al
        # clickear devuelve 409 de nuevo. Reconciliamos forzando checked_in.
        if assignment_id:
            assignment = await db.get(EventAssignment, assignment_id)
            if assignment:
                needs_commit = False
                # Etapa del check-in: mover la asignación si el payload trae
                # una etapa distinta (aplica también en reconcile).
                stage_change_note = await _apply_stage_change(db, assignment, stage)
                if stage_change_note:
                    parts = [p for p in (existing_log.notes or "").split("|") if p]
                    parts.append(stage_change_note)
                    existing_log.notes = "|".join(parts)
                    needs_commit = True
                if assignment.status != "checked_in":
                    assignment.status = "checked_in"
                    needs_commit = True
                    # Resolver coordinador (misma lógica del flujo normal)
                    if coordinator:
                        assignment.admitted_by = coordinator
                        if not assignment.programmed_by:
                            assignment.programmed_by = coordinator
                    elif not assignment.admitted_by:
                        assignment.admitted_by = assignment.programmed_by
                    reconcile_note = await _apply_role_change(db, assignment, role_id)
                    if reconcile_note:
                        parts = [p for p in (existing_log.notes or "").split("|") if p]
                        parts.append(reconcile_note)
                        existing_log.notes = "|".join(parts)
                # Guardar también la indumentaria diligenciada que viene en el
                # payload del check-in (mismo criterio del flujo normal): aplica
                # tanto al reconcile (status != checked_in) como cuando ya estaba
                # registrado y el formulario se llenó de nuevo. Campos null no
                # sobrescriben valores existentes.
                if shirt_number is not None or jacket_number is not None or cap_number is not None:
                    uniform_conflict = await _check_uniform_conflicts(
                        db, event_id, assignment_id,
                        shirt_number, jacket_number, cap_number,
                    )
                    if uniform_conflict:
                        await db.rollback()
                        raise HTTPException(409, uniform_conflict)
                    if shirt_number is not None and assignment.shirt_number != (shirt_number or None):
                        assignment.shirt_number = shirt_number or None
                        needs_commit = True
                    if jacket_number is not None and assignment.jacket_number != (jacket_number or None):
                        assignment.jacket_number = jacket_number or None
                        needs_commit = True
                    if cap_number is not None and assignment.cap_number != (cap_number or None):
                        assignment.cap_number = cap_number or None
                        needs_commit = True
                if needs_commit:
                    try:
                        await db.commit()
                    except Exception as exc:
                        await db.rollback()
                        logger.error("Error reconciliando check-in: %s", exc)
        return {"status": "checked_in", "log_id": str(existing_log.id), "reconciled": True}

    # Validar conflictos de uniform ANTES de guardar
    conflict = await _check_uniform_conflicts(
        db, event_id, assignment_id, shirt_number, jacket_number, cap_number
    )
    if conflict:
        raise HTTPException(409, conflict)

    log = AttendanceLog(
        event_id=event_id,
        operator_id=operator_id,
        assignment_id=assignment_id,
        jornada_id=jornada_id_res,
        # [TZ] AWARE en UTC (antes naive utcnow(): en un host con TZ Bogotá
        # asyncpg lo interpretaba como local y quedaba 5h adelantado).
        check_in_time=datetime.now(timezone.utc),
        check_in_method=method,
        verified_by=user.id,
        is_offline=False,
    )
    db.add(log)

    # Update assignment status to checked_in + save uniform
    if assignment_id:
        assignment = await db.get(EventAssignment, assignment_id)
        if assignment:
            # --- Resolver coordinador (admitted_by) ---
            # Prioridad: coordinator del payload > programmed_by > valor previo
            if coordinator:
                assignment.admitted_by = coordinator
                # Backfill programmed_by si estaba vacío (para historico)
                if not assignment.programmed_by:
                    assignment.programmed_by = coordinator
            elif not assignment.admitted_by:
                assignment.admitted_by = assignment.programmed_by

            # --- Validar cupo del coordinador (admitted_by) ---
            # [JORNADAS] el cupo es POR JORNADA: se cuentan las personas de
            # ESTE día (cada jornada arranca con el cupo completo). Se
            # excluye al propio operador (su re-check-in de otro día ya
            # tiene su propio conteo en esa jornada).
            target_coord = assignment.admitted_by or assignment.programmed_by
            if target_coord:
                ok, msg, info = await _check_coordinator_quota(
                    db, event_id, target_coord,
                    exclude_operator_id=assignment.operator_id,
                    jornada_id=jornada_id_res,
                )
                if not ok and force_overquota:
                    # Confirmado por el usuario en el front: registrar en sobrecupo.
                    logger.info(
                        "Check-in en sobrecupo para %s en evento %s (%s)",
                        target_coord, event_id, msg,
                    )
                    overquota = True
                    overquota_coord = target_coord
                elif not ok:
                    # Listar coordinadores con cupo disponible para sugerir
                    suggestions = await _suggest_available_coordinators(
                        db, event_id, jornada_id=jornada_id_res
                    )
                    raise HTTPException(
                        409,
                        detail={
                            "error": "QUOTA_FULL",
                            "message": msg,
                            "coordinator": target_coord,
                            "suggestions": suggestions,
                        },
                    )

            role_change_note = await _apply_role_change(db, assignment, role_id)
            stage_change_note = await _apply_stage_change(db, assignment, stage)

            assignment.status = "checked_in"
            if shirt_number is not None:
                assignment.shirt_number = shirt_number or None
            if jacket_number is not None:
                assignment.jacket_number = jacket_number or None
            if cap_number is not None:
                assignment.cap_number = cap_number or None

    # El log se construyo antes de validar el cupo del coordinador, asi que
    # los marcadores (sobrecupo / cambio de rol / cambio de etapa) se asignan
    # aqui (antes del commit). Se unen con '|' para poder combinarlos.
    notes_parts = []
    if overquota:
        notes_parts.append(f"sobrecupo:{overquota_coord}")
    if role_change_note:
        notes_parts.append(role_change_note)
    if stage_change_note:
        notes_parts.append(stage_change_note)
    if notes_parts:
        log.notes = "|".join(notes_parts)

    try:
        await db.commit()
    except IntegrityError as exc:
        # Race condition: dos check-in simultaneos del mismo operador
        await db.rollback()
        logger.warning("Check-in duplicado (race condition) op=%s: %s", operator_id, exc.orig)
        raise HTTPException(409, "Operador ya registrado (concurrencia)")
    except Exception as exc:
        await db.rollback()
        safe_http_error(
            status_code=500,
            client_message="Error interno del servidor",
            log_detail="Error al guardar check-in",
            exc=exc,
        )

    # --- Notificar por WebSocket a las vistas en tiempo real ---
    try:
        await ws_manager.publish_broadcast(
            str(event_id),
            "checkin",
            {
                "operator_id": str(operator_id),
                "assignment_id": str(assignment_id) if assignment_id else None,
                "status": "checked_in",
                "method": method,
                "by": f"{user.first_name} {user.last_name}",
            },
        )
    except Exception as exc:
        logger.warning("[ws] no se pudo emitir evento checkin: %s", exc)

    return {"status": "checked_in", "log_id": str(log.id), "overquota": overquota}


async def _suggest_available_coordinators(
    db: AsyncSession, event_id: uuid.UUID, jornada_id: uuid.UUID | None = None,
):
    """Lista coordinadores con cupo disponible para sugerir reasignación.

    [JORNADAS] La disponibilidad es de ESA jornada (mismo criterio del
    guard de cupo que la originó).
    """
    quotas = await _get_coordinator_quotas(db, event_id, jornada_id=jornada_id)
    return [
        {"coordinator": q["coordinator"], "available": q["available"], "quota": q["quota"]}
        for q in quotas
        if q["available"] > 0
    ]


@router.get("/events/{event_id}/coordinator-quotas")
async def get_coordinator_quotas_endpoint(
    event_id: uuid.UUID,
    stage: str = Query(None, description="Filtrar por etapa: previa|avanzada|evento|desmontaje"),
    jornada_id: Optional[uuid.UUID] = Query(None, description="[JORNADAS] Conteos de ESA jornada (cada día es distinto); sin filtro = consolidado del evento por persona"),
    db: AsyncSession = Depends(get_db),
    user=Depends(get_current_user),
):
    """Endpoint público (autenticado) para obtener cupos + conteo en vivo.

    Usado por las tarjetas UI de check-in para mostrar el estado de cada
    coordinador en tiempo real. Con ?stage= los cupos, programados y
    check-ins responden a la etapa seleccionada. Con ?jornada_id= los
    conteos responden a ESA jornada (el cupo se consume aparte por día);
    sin ella, consolidado del evento por personas distintas.
    """
    await _resolve_staff_access(db, user, event_id)

    quotas = await _get_coordinator_quotas(db, event_id, stage=stage, jornada_id=jornada_id)
    return {
        "event_id": str(event_id),
        "stage": stage,
        "jornada_id": str(jornada_id) if jornada_id else None,
        "quotas": quotas,
        "updated_at": datetime.utcnow().isoformat(),
    }


# ============================================================
#  LOG DE INGRESOS — export CSV + Excel (misma fuente de datos)
# ============================================================
# Columnas compartidas por ambos formatos. El botón 📥 Descargar del
# check-in usa el .xlsx: un CSV no se abre confiablemente en Excel en
# todos los equipos (';' solo separa si el separador de listas regional
# es ';' y la línea 'sep=;' tras el BOM hace que algunos Excel ignoren
# la detección UTF-8 → tildes rotas: "TelÃ©fono"). El Excel siempre sale
# con columnas y tildes correctas.
LOG_HEADER = [
    "Fecha Ingreso", "Operador", "Documento", "Teléfono", "Coordinador",
    "Sobrecupo", "Rol", "Cambio de Rol", "Cambio de Etapa", "Etapa", "Estado",
    "Método", "Offline", "Registrado Por",
]
_LOG_METHOD_LABELS = {
    "manual": "Manual",
    "qr": "Código QR",
    "offline": "Offline",
}
_LOG_STATUS_LABELS = {
    "pending": "Pendiente",
    "confirmed": "Confirmado",
    "checked_in": "Ingresó",
    "rejected": "Rechazado",
    "standby": "En espera",
    "no_show": "No asistió",
    "sin_acreditacion": "Sin acreditación",
}
_LOG_STAGE_LABELS = {
    "previa": "Previa",
    "avanzada": "Avanzada",
    "evento": "Evento",
    "desmontaje": "Desmontaje",
}


def _log_pretty(value, mapping):
    v = (value or "").strip()
    return mapping.get(v.lower(), v)


def _log_sobrecupo_cell(notes):
    """Siempre visible: 'No' = dentro de cupo; 'SÍ (COORD)' = sobre el cupo."""
    if (notes or "").startswith("sobrecupo:"):
        coord = notes.split(":", 1)[1].strip()
        return f"SÍ ({coord})" if coord else "SÍ"
    return "No"


def _log_role_change_cell(notes):
    """'OLD -> NEW' si hubo cambio de rol en el check-in, '' si no."""
    _, role_change, _ = _parse_log_notes(notes)
    return role_change.replace("->", " -> ") if role_change else ""


def _log_stage_change_cell(notes):
    """'OLD -> NEW' si hubo cambio de etapa en el check-in, '' si no."""
    _, _, stage_change = _parse_log_notes(notes)
    return stage_change.replace("->", " -> ") if stage_change else ""


def _fmt_bogota(dt):
    """[TZ] 'Fecha Ingreso' en hora Colombia (UTC-5).

    El dato se guarda en UTC; mostrarlo en UTC deja el archivo 5 horas
    detrás del reloj del staff (y del log en pantalla, que muestra hora
    local) — con check-ins cerca de medianoche hasta cambiaba de día.
    """
    if dt is None:
        return ""
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=timezone.utc)  # legacy naive = UTC
    return dt.astimezone(CO_TZ).strftime("%d/%m/%Y %H:%M")


async def _attendance_log_rows(db, event_id, jornada_id=None):
    """Consulta el log de ingresos del evento, más reciente primero."""
    from sqlalchemy.orm import aliased
    from app.models.roles import Role

    Verifier = aliased(User)
    base_q = (
        select(AttendanceLog, EventAssignment, Operator, User, Role, Verifier)
        .outerjoin(EventAssignment, EventAssignment.id == AttendanceLog.assignment_id)
        .outerjoin(Operator, Operator.id == AttendanceLog.operator_id)
        .outerjoin(User, User.id == Operator.user_id)
        .outerjoin(Role, Role.id == EventAssignment.role_id)
        .outerjoin(Verifier, Verifier.id == AttendanceLog.verified_by)
        .where(AttendanceLog.event_id == event_id)
    )
    # [JORNADAS] filtro opcional por jornada
    if jornada_id:
        base_q = base_q.where(AttendanceLog.jornada_id == jornada_id)
    result = await db.execute(
        base_q.order_by(
            AttendanceLog.check_in_time.desc().nullslast(),
            AttendanceLog.created_at.desc(),
        )
    )
    return result.all()


def _log_row_cells(log, assignment, operator, op_user, role, verifier):
    """Las 14 celdas de una fila del log (idénticas en CSV y Excel)."""
    return [
        _fmt_bogota(log.check_in_time),
        f"{op_user.first_name} {op_user.last_name}".strip() if op_user else "-",
        (op_user.document_number or "") if op_user else "",
        (op_user.phone or "") if op_user else "",
        (
            getattr(assignment, "admitted_by", None)
            or getattr(assignment, "programmed_by", None)
            or ""
        ) if assignment else "",
        _log_sobrecupo_cell(log.notes),
        role.name if role else "",
        _log_role_change_cell(log.notes),
        _log_stage_change_cell(log.notes),
        _LOG_STAGE_LABELS.get(
            getattr(assignment, "stage", None) or DEFAULT_STAGE,
            getattr(assignment, "stage", "") or "Evento",
        ),
        _log_pretty(assignment.status, _LOG_STATUS_LABELS) if assignment else "",
        _log_pretty(log.check_in_method, _LOG_METHOD_LABELS),
        "Sí" if log.is_offline else "No",
        f"{verifier.first_name} {verifier.last_name}".strip() if verifier else "",
    ]


@router.get("/events/{event_id}/attendance-log.csv")
async def export_attendance_log_csv(
    event_id: uuid.UUID,
    jornada_id: Optional[uuid.UUID] = Query(None, description="[JORNADAS] filtrar por jornada"),
    db: AsyncSession = Depends(get_db),
    user=Depends(get_current_user),
):
    """Descarga el log completo de ingresos (check-ins) del evento en CSV.

    Accesible para el mismo staff que ve la página de check-in
    (admin/superadmin/checkin/intendencia/coordinador/operador-checkin).

    El botón del check-in usa el .xlsx (ver abajo): este CSV queda para
    scripts/automatizaciones — en Excel depende de la configuración
    regional del equipo (';' + BOM) y la línea 'sep=;' no es 100% fiable.
    """
    await _resolve_staff_access(db, user, event_id)
    rows = await _attendance_log_rows(db, event_id, jornada_id)

    output = io.StringIO()
    writer = csv.writer(output, delimiter=";")
    # 'sep=;' como PRIMERA línea: Excel separa por celdas en CUALQUIER
    # configuración regional. Sin ella, si el Windows/Excel del usuario usa
    # ',' como separador de listas (formato regional inglés), el archivo
    # abre TODO en una sola columna y parece "descargado separado por
    # comas". Excel lee esta línea como metadato y no la muestra.
    output.write("sep=;\r\n")
    writer.writerow(LOG_HEADER)
    for row in rows:
        writer.writerow(_log_row_cells(*row))

    stamp = datetime.utcnow().strftime("%Y%m%d_%H%M")
    filename = f"log_ingresos_{str(event_id)[:8]}_{stamp}.csv"
    return StreamingResponse(
        io.BytesIO(output.getvalue().encode("utf-8-sig")),
        media_type="text/csv",
        headers={"Content-Disposition": f"attachment; filename={filename}"},
    )


@router.get("/events/{event_id}/attendance-log.xlsx")
async def export_attendance_log_xlsx(
    event_id: uuid.UUID,
    jornada_id: Optional[uuid.UUID] = Query(None, description="[JORNADAS] filtrar por jornada"),
    db: AsyncSession = Depends(get_db),
    user=Depends(get_current_user),
):
    """Descarga el log completo de ingresos (check-ins) del evento en Excel.

    Es el formato del botón 📥 Descargar del check-in. Un CSV no se abre
    confiablemente en Excel en todos los equipos:
    - el ';' solo separa en columnas si el separador de listas regional
      del Windows/Excel es ';' (es-CO); con ',' abre todo en una columna;
    - la línea 'sep=;' tras el BOM UTF-8 hace que algunos Excel ignoren
      la detección del BOM → decodifica como ANSI → tildes rotas
      ("Teléfono" → "TelÃ©fono").

    El .xlsx siempre abre con columnas separadas y tildes correctas en
    cualquier equipo/Excel/Google Sheets. Misma data, columnas y orden
    que el CSV (más reciente primero, hora Colombia).
    """
    await _resolve_staff_access(db, user, event_id)
    rows = await _attendance_log_rows(db, event_id, jornada_id)

    from openpyxl import Workbook
    from openpyxl.styles import Font
    from openpyxl.utils import get_column_letter

    wb = Workbook()
    ws = wb.active
    ws.title = "Log de ingresos"
    ws.append(LOG_HEADER)
    for cell in ws[1]:
        cell.font = Font(bold=True)
    for row in rows:
        ws.append(_log_row_cells(*row))

    # Anchos legibles + fila de encabezado fija al hacer scroll
    widths = [17, 32, 16, 16, 18, 14, 24, 24, 24, 14, 14, 14, 10, 22]
    for i, w in enumerate(widths, start=1):
        ws.column_dimensions[get_column_letter(i)].width = w
    ws.freeze_panes = "A2"

    buf = io.BytesIO()
    wb.save(buf)
    stamp = datetime.now(timezone.utc).strftime("%Y%m%d_%H%M")
    filename = f"log_ingresos_{str(event_id)[:8]}_{stamp}.xlsx"
    return StreamingResponse(
        io.BytesIO(buf.getvalue()),
        media_type="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
        headers={"Content-Disposition": f"attachment; filename={filename}"},
    )


@router.patch("/assignments/{assignment_id}/reassign")
async def reassign_coordinator(
    assignment_id: uuid.UUID,
    payload: dict,
    db: AsyncSession = Depends(get_db),
    user=Depends(get_current_user),
):
    """Reasigna un operador a otro coordinador (cambia admitted_by).

    Permite mover un operador cuando su coordinador original está lleno.
    Solo actualiza admitted_by; el programmed_by se conserva histórico.
    """
    new_coordinator = (payload.get("new_coordinator") or "").strip().upper()
    if not new_coordinator:
        raise HTTPException(400, "new_coordinator requerido")

    # reason opcional para el audit log (distingue cambios manuales post-checkin)
    reason = (payload.get("reason") or "").strip() or "Cupo lleno - reasignación automática en check-in"

    assignment = await db.get(EventAssignment, assignment_id)
    if not assignment:
        raise HTTPException(404, "Asignación no encontrada")

    # Validar permisos de staff para el evento de la asignación
    await _resolve_staff_access(db, user, assignment.event_id)

    # Verificar cupo del nuevo coordinador. force_overquota permite la cesion
    # aunque el cupo destino este lleno (misma semantica que en check-in:
    # el cupo es informativo y nunca debe dejar al staff sin salida).
    force = bool(payload.get("force_overquota", False))
    overquota = False
    # [JORNADAS] el cupo es POR JORNADA: la disponibilidad del coordinador
    # destino se evalúa en la jornada de ESTA asignación (cada día es
    # distinto). Se excluye al operador que se transfiere.
    ok, msg, info = await _check_coordinator_quota(
        db, assignment.event_id, new_coordinator,
        exclude_operator_id=assignment.operator_id,
        jornada_id=assignment.jornada_id,
    )
    if not ok:
        if not force:
            raise HTTPException(409, detail={"error": "QUOTA_FULL", "message": msg})
        overquota = True
        logger.info(
            "Reasignacion en sobrecupo hacia %s en evento %s (%s)",
            new_coordinator, assignment.event_id, msg,
        )

    old = assignment.admitted_by
    assignment.admitted_by = new_coordinator

    try:
        await db.commit()
    except Exception as exc:
        await db.rollback()
        safe_http_error(
            status_code=500,
            client_message="Error interno del servidor",
            log_detail="Error en reasignación de coordinador",
            exc=exc,
        )

    # --- Registrar cesión en audit log ---
    try:
        from app.services.events import _add_audit_log
        await _add_audit_log(
            db,
            event_id=assignment.event_id,
            user_id=user.id,
            action="coordinator_reassign",
            changes={
                "assignment_id": str(assignment.id),
                "operator_id": str(assignment.operator_id),
                "old_coordinator": old,
                "new_coordinator": new_coordinator,
                "reason": reason,
                "overquota": overquota,
            },
        )
        await db.commit()
    except Exception as exc:
        await db.rollback()
        logger.warning("No se pudo registrar audit log de reasignación: %s", exc)

    # --- Notificar por WebSocket (reasignación de coordinador) ---
    try:
        await ws_manager.publish_broadcast(
            str(assignment.event_id),
            "reassign",
            {
                "assignment_id": str(assignment.id),
                "old_coordinator": old,
                "new_coordinator": new_coordinator,
            },
        )
    except Exception as exc:
        logger.warning("[ws] no se pudo emitir reassign: %s", exc)

    return {
        "status": "reassigned",
        "assignment_id": str(assignment.id),
        "old_coordinator": old,
        "new_coordinator": new_coordinator,
        "overquota": overquota,
        "message": f"{old or 'Sin coordinador'} cedió el operador a {new_coordinator}",
    }


async def _attendance_log_for_assignment(
    db: AsyncSession, assignment: EventAssignment,
) -> AttendanceLog | None:
    """[JORNADAS] AttendanceLog que corresponde a ESTA asignación.

    Un operador que trabaja varios días tiene UN log POR jornada
    (uq_attendance_event_jornada_operator). Esta búsqueda era antes por
    (evento, operador) con ``scalar_one_or_none``: con 2+ jornadas lanzaba
    ``MultipleResultsFound`` → 500 al cambiar rol/etapa (reportado en
    producción con check-in multi-día).

    Resolución:
      1. Log de la MISMA jornada de la asignación (la nota queda en el día
         que se está gestionando).
      2. Fallback (asignación sin jornada o log legacy con jornada NULL):
         el log MÁS RECIENTE del operador en el evento.
    """
    base_q = select(AttendanceLog).where(
        AttendanceLog.event_id == assignment.event_id,
        AttendanceLog.operator_id == assignment.operator_id,
    )
    if assignment.jornada_id:
        log = (
            await db.execute(
                base_q.where(AttendanceLog.jornada_id == assignment.jornada_id)
            )
        ).scalar_one_or_none()
        if log is not None:
            return log
    return (
        await db.execute(
            base_q.order_by(
                AttendanceLog.check_in_time.desc().nulls_last(),
                AttendanceLog.created_at.desc(),
            )
        )
    ).scalars().first()


@router.patch("/assignments/{assignment_id}/role")
async def change_assignment_role(
    assignment_id: uuid.UUID,
    payload: dict,
    db: AsyncSession = Depends(get_db),
    user=Depends(get_current_user),
):
    """Cambia el rol de un operador en el evento (antes o después del check-in).

    Actualiza EventAssignment.role_id y, si ya hay check-in, anota el cambio
    en el AttendanceLog existente (notes: 'cambio_rol:OLD->NEW') para que
    aparezca en el log de ingresos y en el CSV.
    """
    from app.models.roles import Role

    new_role_id = _to_uuid(payload.get("role_id"))
    if not new_role_id:
        raise HTTPException(400, "role_id requerido")

    assignment = await db.get(EventAssignment, assignment_id)
    if not assignment:
        raise HTTPException(404, "Asignación no encontrada")

    await _resolve_staff_access(db, user, assignment.event_id)

    new_role = await db.get(Role, new_role_id)
    if not new_role:
        raise HTTPException(404, "Rol no encontrado")

    old_role = await db.get(Role, assignment.role_id) if assignment.role_id else None
    old_name = old_role.name if old_role else "Sin rol"

    if assignment.role_id and str(assignment.role_id) == str(new_role_id):
        return {
            "status": "unchanged",
            "assignment_id": str(assignment.id),
            "old_role": old_name,
            "new_role": new_role.name,
        }

    assignment.role_id = new_role_id

    # Anotar en el log de asistencia si ya hizo check-in
    role_note = f"cambio_rol:{old_name}->{new_role.name}"
    if assignment.status == "checked_in":
        # [JORNADAS] log de ESTA jornada (multi-día → varios logs, ver helper)
        log = await _attendance_log_for_assignment(db, assignment)
        if log:
            parts = [p for p in (log.notes or "").split("|") if p]
            parts.append(role_note)
            log.notes = "|".join(parts)

    try:
        await db.commit()
    except Exception as exc:
        await db.rollback()
        safe_http_error(
            status_code=500,
            client_message="Error interno del servidor",
            log_detail="Error al cambiar rol de asignación",
            exc=exc,
        )

    # --- Audit log ---
    try:
        from app.services.events import _add_audit_log
        await _add_audit_log(
            db,
            event_id=assignment.event_id,
            user_id=user.id,
            action="role_change",
            changes={
                "assignment_id": str(assignment.id),
                "operator_id": str(assignment.operator_id),
                "old_role": old_name,
                "new_role": new_role.name,
                "reason": (payload.get("reason") or "").strip() or "Cambio manual en check-in",
            },
        )
        await db.commit()
    except Exception as exc:
        await db.rollback()
        logger.warning("No se pudo registrar audit log de cambio de rol: %s", exc)

    # --- Notificar por WebSocket (cambio de rol) ---
    try:
        await ws_manager.publish_broadcast(
            str(assignment.event_id),
            "role_change",
            {
                "assignment_id": str(assignment.id),
                "old_role": old_name,
                "new_role": new_role.name,
                "by": f"{user.first_name} {user.last_name}",
            },
        )
    except Exception as exc:
        logger.warning("[ws] no se pudo emitir role_change: %s", exc)

    return {
        "status": "role_changed",
        "assignment_id": str(assignment.id),
        "old_role": old_name,
        "new_role": new_role.name,
        "message": f"Rol cambiado de {old_name} a {new_role.name}",
    }


@router.patch("/assignments/{assignment_id}/stage")
async def change_assignment_stage(
    assignment_id: uuid.UUID,
    payload: dict,
    db: AsyncSession = Depends(get_db),
    user=Depends(get_current_user),
):
    """Cambia la etapa de un operador en el evento (antes o después del check-in).

    Actualiza EventAssignment.stage y, si ya hay check-in, anota el cambio
    en el AttendanceLog existente (notes: 'cambio_etapa:OLD->NEW') para que
    aparezca en el log de ingresos y en el CSV.
    """
    new_stage = (payload.get("stage") or "").strip().lower()
    if not new_stage:
        raise HTTPException(400, "stage requerido")
    if new_stage not in EVENT_STAGES:
        raise HTTPException(400, f"Etapa inválida: {new_stage}")

    assignment = await db.get(EventAssignment, assignment_id)
    if not assignment:
        raise HTTPException(404, "Asignación no encontrada")

    await _resolve_staff_access(db, user, assignment.event_id)

    old_stage = assignment.stage or DEFAULT_STAGE
    if old_stage == new_stage:
        return {
            "status": "unchanged",
            "assignment_id": str(assignment.id),
            "old_stage": old_stage,
            "new_stage": new_stage,
        }

    assignment.stage = new_stage

    # Anotar en el log de asistencia si ya hizo check-in
    stage_note = f"cambio_etapa:{old_stage}->{new_stage}"
    if assignment.status == "checked_in":
        # [JORNADAS] log de ESTA jornada (multi-día → varios logs, ver helper)
        log = await _attendance_log_for_assignment(db, assignment)
        if log:
            parts = [p for p in (log.notes or "").split("|") if p]
            parts.append(stage_note)
            log.notes = "|".join(parts)

    try:
        await db.commit()
    except Exception as exc:
        await db.rollback()
        safe_http_error(
            status_code=500,
            client_message="Error interno del servidor",
            log_detail="Error al cambiar etapa de asignación",
            exc=exc,
        )

    # --- Audit log ---
    try:
        from app.services.events import _add_audit_log
        await _add_audit_log(
            db,
            event_id=assignment.event_id,
            user_id=user.id,
            action="stage_change",
            changes={
                "assignment_id": str(assignment.id),
                "operator_id": str(assignment.operator_id),
                "old_stage": old_stage,
                "new_stage": new_stage,
                "reason": (payload.get("reason") or "").strip() or "Cambio manual en check-in",
            },
        )
        await db.commit()
    except Exception as exc:
        await db.rollback()
        logger.warning("No se pudo registrar audit log de cambio de etapa: %s", exc)

    # --- Notificar por WebSocket (cambio de etapa) ---
    try:
        await ws_manager.publish_broadcast(
            str(assignment.event_id),
            "stage_change",
            {
                "assignment_id": str(assignment.id),
                "old_stage": old_stage,
                "new_stage": new_stage,
                "by": f"{user.first_name} {user.last_name}",
            },
        )
    except Exception as exc:
        logger.warning("[ws] no se pudo emitir stage_change: %s", exc)

    return {
        "status": "stage_changed",
        "assignment_id": str(assignment.id),
        "old_stage": old_stage,
        "new_stage": new_stage,
        "message": f"Etapa cambiada de {old_stage} a {new_stage}",
    }


@router.patch("/assignments/{assignment_id}/uniform")
async def update_uniform(
    assignment_id: uuid.UUID,
    payload: dict,
    db: AsyncSession = Depends(get_db),
    user=Depends(get_current_user),
):
    """Edita la indumentaria asignada a un operador (incluso después del check-in)."""
    assignment = await db.get(EventAssignment, assignment_id)
    if not assignment:
        raise HTTPException(404, "Asignación no encontrada")

    staff_role = await _resolve_staff_access(
        db, user, assignment.event_id, allow_checkin=True
    )
    if not _can_manage_uniform(user, staff_role):
        raise HTTPException(403, "Sin permisos para editar indumentaria")

    shirt_number = payload.get("shirt_number") if "shirt_number" in payload else assignment.shirt_number
    jacket_number = payload.get("jacket_number") if "jacket_number" in payload else assignment.jacket_number
    cap_number = payload.get("cap_number") if "cap_number" in payload else assignment.cap_number

    # Validar conflictos de uniform (excluyendo la asignación actual)
    conflict = await _check_uniform_conflicts(
        db, assignment.event_id, assignment_id, shirt_number, jacket_number, cap_number
    )
    if conflict:
        raise HTTPException(409, conflict)

    if "shirt_number" in payload:
        assignment.shirt_number = payload["shirt_number"] or None
    if "jacket_number" in payload:
        assignment.jacket_number = payload["jacket_number"] or None
    if "cap_number" in payload:
        assignment.cap_number = payload["cap_number"] or None

    try:
        await db.commit()
    except IntegrityError as exc:
        # Race condition: dos staff asignaron el mismo numero
        await db.rollback()
        logger.warning("Conflicto de uniform (race condition) assignment=%s: %s", assignment_id, exc.orig)
        raise HTTPException(409, "Número de indumentaria ya asignado a otro operador (concurrencia)")

    # Recargar para reflejar el estado final commiteado
    await db.refresh(assignment)

    # --- Notificar por WebSocket (indumentaria actualizada) ---
    try:
        await ws_manager.publish_broadcast(
            str(assignment.event_id),
            "uniform",
            {
                "assignment_id": str(assignment.id),
                "shirt_number": assignment.shirt_number,
                "jacket_number": assignment.jacket_number,
                "cap_number": assignment.cap_number,
                "by": f"{user.first_name} {user.last_name}",
            },
        )
    except Exception as exc:
        logger.warning("[ws] no se pudo emitir uniform_update: %s", exc)

    return {
        "status": "updated",
        "assignment_id": str(assignment.id),
        "shirt_number": assignment.shirt_number,
        "jacket_number": assignment.jacket_number,
        "cap_number": assignment.cap_number,
    }


async def _build_coordinator_map(db: AsyncSession, event_id: uuid.UUID):
    """Construye el mapeo de coordinadores para un evento (Opción A: por área).

    Retorna:
        area_to_coord: dict {area: (coordinator_full_name, role_name)}
        general_coord: tuple (name, role_name) del Coordinador General (nivel 1) o None
    """
    from app.models.roles import Role

    # Buscar asignaciones del evento cuyo rol sea coordinador (nivel <= 2)
    result = await db.execute(
        select(EventAssignment, Operator, User, Role)
        .join(Operator, Operator.id == EventAssignment.operator_id)
        .join(User, User.id == Operator.user_id)
        .join(Role, Role.id == EventAssignment.role_id)
        .where(
            EventAssignment.event_id == event_id,
            Role.hierarchy_level <= 2,
        )
    )

    area_to_coord = {}
    general_coord = None
    for assignment, operator, op_user, role in result.all():
        full_name = f"{op_user.first_name} {op_user.last_name}"
        if role.hierarchy_level == 1:
            # Coordinador General — fallback global
            general_coord = (full_name, role.name)
        elif role.area:
            # Coordinador de área — mapea área -> coordinador
            if role.area not in area_to_coord:
                area_to_coord[role.area] = (full_name, role.name)

    return area_to_coord, general_coord


def _register_presence(event_id: str, device_id: str, user_name: str):
    """Registra que un dispositivo está viendo el check-in del evento (Fase 3)."""
    if not device_id:
        device_id = "anon"
    now = time.time()
    if event_id not in _checkin_presence:
        _checkin_presence[event_id] = {}
    _checkin_presence[event_id][device_id] = (now, user_name)


def _get_active_viewers(event_id: str):
    """Cuenta y lista dispositivos activos en el check-in del evento (Fase 3).

    Un dispositivo se considera activo si hizo polling en los últimos
    PRESENCE_TTL_SECONDS segundos (default 15s).
    """
    now = time.time()
    presence = _checkin_presence.get(event_id, {})
    active = {
        did: (ts, name)
        for did, (ts, name) in presence.items()
        if now - ts <= PRESENCE_TTL_SECONDS
    }
    _checkin_presence[event_id] = active
    viewers = [
        {"device_id": did, "user_name": name}
        for did, (_, name) in active.items()
    ]
    return len(active), viewers


@router.get("/events/{event_id}/checkin-status")
async def get_checkin_status(
    event_id: uuid.UUID,
    device_id: str = Query(default=None, description="ID del dispositivo (Fase 3)"),
    db: AsyncSession = Depends(get_db),
    user=Depends(get_current_user),
):
    """Endpoint ligero para polling en tiempo real del check-in (Fase 1 + Fase 3).

    Fase 1: retorna solo status + uniform por asignación (payload pequeño).
    Fase 3: registra presencia del dispositivo y retorna:
      - active_viewers: cuántas personas están viendo el check-in ahora
      - recent_activity: últimos ingresos registrados (en cualquier dispositivo)
    """
    await _resolve_staff_access(db, user, event_id)

    # --- Fase 3: registrar presencia ---
    viewer_name = f"{user.first_name} {user.last_name}" if getattr(user, "first_name", None) else (user.email or "Usuario")
    _register_presence(str(event_id), device_id or "anon", viewer_name)
    active_count, viewers = _get_active_viewers(str(event_id))

    # --- Fase 1: status + uniform + rol por asignación ---
    from app.models.roles import Role
    result = await db.execute(
        select(EventAssignment, Role)
        .outerjoin(Role, Role.id == EventAssignment.role_id)
        .where(EventAssignment.event_id == event_id)
    )
    assignment_rows = result.all()

    # --- Fase 3: log compartido de ingresos recientes (otros dispositivos) ---
    recent_activity = []
    try:
        recent_result = await db.execute(
            select(AttendanceLog, Operator)
            .join(Operator, Operator.id == AttendanceLog.operator_id)
            .where(AttendanceLog.event_id == event_id)
            .order_by(
                AttendanceLog.check_in_time.desc().nullslast(),
                AttendanceLog.created_at.desc(),
            )
            .limit(15)
        )
        for log, op in recent_result.all():
            overquota_coord, role_change, stage_change = _parse_log_notes(log.notes)
            recent_activity.append({
                "operator_name": f"{op.user.first_name} {op.user.last_name}" if op.user else "—",
                "check_in_time": log.check_in_time.isoformat() if log.check_in_time else None,
                "method": log.check_in_method,
                "overquota": overquota_coord is not None,
                "coordinator": overquota_coord,
                "role_change": role_change,
                "stage_change": stage_change,
            })
    except Exception:
        # No bloquear el polling si falla el log
        pass

    return {
        "event_id": str(event_id),
        "updated_at": datetime.utcnow().isoformat(),
        "active_viewers": active_count,
        "viewers": viewers,
        "recent_activity": recent_activity,
        "assignments": [
            {
                "id": str(a.id),
                "status": a.status,
                "shirt_number": a.shirt_number,
                "jacket_number": a.jacket_number,
                "cap_number": a.cap_number,
                "role_id": str(a.role_id) if a.role_id else None,
                "role_name": r.name if r else None,
            }
            for a, r in assignment_rows
        ],
    }
