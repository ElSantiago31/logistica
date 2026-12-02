"""Event service - CRUD and assignment logic."""
import json
import uuid
from datetime import datetime, timezone, timedelta
from typing import Optional, List

# Colombia timezone (UTC-5)
COLOMBIA_TZ = timezone(timedelta(hours=-5))


def _fmt_audit_dt(val) -> str:
    """Normaliza un datetime para el audit log en hora local de Colombia."""
    try:
        dt = datetime.fromisoformat(str(val).replace('Z', '+00:00'))
    except (ValueError, TypeError):
        return str(val)
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=COLOMBIA_TZ)
    return dt.astimezone(COLOMBIA_TZ).strftime('%d/%m/%Y %I:%M %p')


def _same_instant(a, b) -> bool:
    """Compara dos datetimes como instantes UTC (naive = hora Colombia)."""
    da = datetime.fromisoformat(str(a).replace('Z', '+00:00'))
    db = datetime.fromisoformat(str(b).replace('Z', '+00:00'))
    if da.tzinfo is None:
        da = da.replace(tzinfo=COLOMBIA_TZ)
    if db.tzinfo is None:
        db = db.replace(tzinfo=COLOMBIA_TZ)
    return da.astimezone(timezone.utc) == db.astimezone(timezone.utc)


from sqlalchemy import select, func, and_
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import selectinload

from app.models.events import (
    Event, EventStaffNeed, EventAssignment, EventAuditLog, EventCoordinatorQuota,
    EventJornada,
    EVENT_STAGES, DEFAULT_STAGE,
)
from fastapi import HTTPException

from app.models.operators import Operator
from app.models.roles import Role
from app.models.users import User
from app.services.referrals import get_referrer_operator_of
from app.schemas.events import EventCreate, EventUpdate


async def _add_audit_log(db: AsyncSession, event_id: uuid.UUID, user_id: uuid.UUID,
                         action: str, changes: dict = None):
    """Helper to create an audit log entry."""
    user_result = await db.execute(select(User).where(User.id == user_id))
    user = user_result.scalar_one_or_none()
    user_name = f"{user.first_name} {user.last_name}" if user else "Sistema"
    log = EventAuditLog(
        event_id=event_id,
        user_id=user_id,
        action=action,
        changes=json.dumps(changes, ensure_ascii=False, default=str) if changes else None,
        user_name=user_name,
    )
    db.add(log)


async def _resolve_coordinator(db: AsyncSession, any_id: uuid.UUID) -> Optional[Operator]:
    """Resuelve un operador-coordinador a partir de un ID que puede ser
    `operators.id` o `users.id` (user_id). Devuelve el objeto Operator o None.

    El frontend históricamente envía el user_id (lo que devuelve /api/operators
    como `id`), mientras que las FKs apuntan a operators.id. Esta función
    tolera ambos para evitar ForeignKeyViolationError.
    """
    result = await db.execute(
        select(Operator).where(
            (Operator.id == any_id) | (Operator.user_id == any_id)
        )
    )
    return result.scalar_one_or_none()


async def _resolve_coordinator_name(db: AsyncSession, any_id: uuid.UUID) -> Optional[str]:
    """Resuelve el nombre en MAYÚSCULAS del operador-coordinador.

    Acepta `operator_id` (operators.id) o `user_id` (users.id).
    """
    operator = await _resolve_coordinator(db, any_id)
    if not operator:
        return None
    u_result = await db.execute(select(User).where(User.id == operator.user_id))
    user = u_result.scalar_one_or_none()
    if not user:
        return None
    return f"{user.first_name} {user.last_name}".upper()


async def _save_coordinator_quotas(
    db: AsyncSession, event_id: uuid.UUID, quotas_data: list,
) -> List[dict]:
    """Reemplaza las quotas de coordinadores de un evento (delete + insert).

    `quotas_data` es una lista de dicts/objetos con dos modos mutuamente excluyentes:
      - {operator_id, quota}: coordinador real (con FK). Se resuelve el operador
        y se guarda el nombre en MAYÚSCULAS.
      - {coordinator_name, quota}: coordinador legacy (texto libre, sin FK).
        Se conserva tal cual, NO se hace matching con ningún operador.
    Devuelve un resumen para el audit log.
    """
    # Borrar quotas existentes del evento.
    existing = await db.execute(
        select(EventCoordinatorQuota).where(EventCoordinatorQuota.event_id == event_id)
    )
    for q in existing.scalars().all():
        await db.delete(q)
    await db.flush()

    summary = []
    seen_keys = set()  # dedup por (coordinador, stage) dentro del payload
    for q in quotas_data:
        # Extraer campos según sea dict o modelo Pydantic.
        if isinstance(q, dict):
            operator_id = q.get("operator_id")
            coordinator_name = q.get("coordinator_name")
            quota = q.get("quota")
            stage = q.get("stage") or DEFAULT_STAGE
        else:
            operator_id = getattr(q, "operator_id", None)
            coordinator_name = getattr(q, "coordinator_name", None)
            quota = getattr(q, "quota", None)
            stage = getattr(q, "stage", None) or DEFAULT_STAGE
        if stage not in EVENT_STAGES:
            stage = DEFAULT_STAGE

        # Modo 1: coordinador real (con FK).
        if operator_id:
            operator = await _resolve_coordinator(db, operator_id)
            if not operator:
                continue  # operador inválido, se omite
            u_result = await db.execute(select(User).where(User.id == operator.user_id))
            user = u_result.scalar_one_or_none()
            name = f"{user.first_name} {user.last_name}".upper() if user else None
            if not name:
                continue
            key = (str(operator.id), stage)
            if key in seen_keys:
                continue
            seen_keys.add(key)
            ecq = EventCoordinatorQuota(
                event_id=event_id,
                coordinator_operator_id=operator.id,
                coordinator=name,
                quota=int(quota),
                stage=stage,
            )
            db.add(ecq)
            summary.append({"operator_id": str(operator.id), "coordinator": name, "quota": int(quota), "stage": stage})

        # Modo 2: coordinador legacy (texto libre, sin FK).
        elif coordinator_name:
            name = str(coordinator_name).strip().upper()
            if not name:
                continue
            key = (name, stage)
            if key in seen_keys:
                continue
            seen_keys.add(key)
            ecq = EventCoordinatorQuota(
                event_id=event_id,
                coordinator_operator_id=None,  # sin FK
                coordinator=name,
                quota=int(quota),
                stage=stage,
            )
            db.add(ecq)
            summary.append({"operator_id": None, "coordinator": name, "quota": int(quota), "stage": stage})

    return summary


async def _count_used_by_coordinator(
    db: AsyncSession, event_id: uuid.UUID,
    operator_id: uuid.UUID = None,
    coordinator_name: str = None,
    stage: str = None,
) -> int:
    """Cuenta cuántos OPERADORES confirmados/activos admitió este coordinador.

    Antes contaba TODAS las asignaciones (invited, rejected, no_show, cancelled,
    inactivas) lo que inflaba el "usado" del cupo. Ahora solo cuenta las que
    realmente ocupan el cupo: status IN ('confirmed', 'checked_in') y activas.
    Esto se alinea con cómo se calcula quantity_confirmed en event_staff_needs.

    [JORNADAS] Cuenta PERSONAS (operador DISTINCT): la misma persona con
    asignaciones en varias jornadas (una por día) —o en varias etapas—
    consume UN solo cupo del coordinador, no uno por fila.

    Soporta dos modos de matching:
      - operator_id (FK): cuenta por admitted_by_operator_id (flujo nuevo).
      - coordinator_name (legacy): cuenta por admitted_by ILIKE (coordinadores
        antiguos que solo tienen texto libre, sin FK).
    Si se pasa operator_id, se usa la FK (más confiable). Si solo se pasa
    coordinator_name, se cuenta por nombre (mayúsculas, comparación ILIKE).

    stage: si se pasa, cuenta solo asignaciones de esa etapa (cupos por etapa).
    """
    _extra = [EventAssignment.stage == stage] if stage else []

    if operator_id:
        result = await db.execute(
            select(func.count(func.distinct(EventAssignment.operator_id))).select_from(EventAssignment)
            .where(
                EventAssignment.event_id == event_id,
                EventAssignment.admitted_by_operator_id == operator_id,
                EventAssignment.status.in_(["confirmed", "checked_in"]),
                EventAssignment.is_active == True,
                *_extra,
            )
        )
        return int(result.scalar() or 0)

    # Fallback legacy: contar por admitted_by (texto libre).
    if coordinator_name:
        result = await db.execute(
            select(func.count(func.distinct(EventAssignment.operator_id))).select_from(EventAssignment)
            .where(
                EventAssignment.event_id == event_id,
                func.upper(func.coalesce(EventAssignment.admitted_by, "")).ilike(coordinator_name.upper()),
                EventAssignment.status.in_(["confirmed", "checked_in"]),
                EventAssignment.is_active == True,
                *_extra,
            )
        )
        return int(result.scalar() or 0)

    return 0


async def _validate_role_ids(db: AsyncSession, role_ids: set[uuid.UUID]) -> None:
    """Valida que todos los role_id existan en la tabla roles.

    Evita un 500 (ForeignKeyViolation) cuando el frontend envia IDs de roles
    de otra base de datos / cache del navegador: en su lugar responde 400.
    """
    if not role_ids:
        return
    rows = (await db.execute(
        select(Role.id).where(Role.id.in_(list(role_ids)))
    )).scalars().all()
    missing = role_ids - set(rows)
    if missing:
        raise HTTPException(
            400,
            "Roles inválidos (no existen): actualice la página y seleccione "
            "los roles de nuevo. IDs: " + ", ".join(sorted(str(m) for m in missing)),
        )


async def create_event(db: AsyncSession, data: EventCreate, user_id: uuid.UUID) -> Event:
    """Create event with staff needs."""
    await _validate_role_ids(db, {n.role_id for n in data.staff_needs})
    event = Event(
        name=data.name,
        description=data.description,
        location=data.location,
        address=data.address,
        city=data.city,
        start_date=data.start_date,
        end_date=data.end_date,
        setup_date=data.setup_date,
        client_name=data.client_name,
        client_phone=data.client_phone,
        notes=data.notes,
        created_by=user_id,
        status="draft",
    )
    db.add(event)
    await db.flush()

    # [JORNADAS] Crear jornadas del evento. Sin payload → 1 jornada por
    # defecto (= start_date): comportamiento actual para eventos de 1 fecha.
    jornada_ids: dict = {}
    if getattr(data, "jornadas", None):
        for idx, j in enumerate(data.jornadas):
            jor = EventJornada(
                event_id=event.id, fecha=j.fecha, label=j.label,
                orden=j.orden or idx,
            )
            db.add(jor)
            await db.flush()
            jornada_ids[jor.fecha.date()] = jor.id
    else:
        jor = EventJornada(event_id=event.id, fecha=data.start_date, orden=0)
        db.add(jor)
        await db.flush()
        jornada_ids[jor.fecha.date()] = jor.id
    default_jornada_id = next(iter(jornada_ids.values()))

    def _resolve_jornada(need):
        """Valida la jornada de un need del payload de CREACIÓN.

        Prioridad: jornada_id (validada contra las jornadas recién creadas) >
        jornada_fecha (referencia por FECHA: en el create los IDs aún no los
        conoce el cliente, así que apunta a la jornada de esa fecha dentro
        del mismo request) > default (primera jornada).
        """
        jid = getattr(need, "jornada_id", None)
        if jid is not None:
            if jid not in jornada_ids.values():
                raise HTTPException(400, "jornada_id no pertenece a este evento")
            return jid
        jf = getattr(need, "jornada_fecha", None)
        if jf is not None:
            if jf not in jornada_ids:
                raise HTTPException(
                    400, "jornada_fecha no coincide con ninguna jornada del evento"
                )
            return jornada_ids[jf]
        return default_jornada_id

    staff_summary = []
    # Merge defensivo: duplicados (role_id, stage, jornada) en el payload se suman.
    merged_needs: dict[tuple, dict] = {}
    for need in data.staff_needs:
        stage = need.stage or DEFAULT_STAGE
        jid = _resolve_jornada(need)
        key = (need.role_id, stage, jid)
        if key in merged_needs:
            merged_needs[key]["quantity_needed"] += need.quantity_needed
            continue
        merged_needs[key] = {
            "role_id": need.role_id,
            "quantity_needed": need.quantity_needed,
            "rate_per_shift": need.rate_per_shift,
            "education_level": need.education_level,
            "stage": stage,
            "jornada_id": jid,
        }
    for m in merged_needs.values():
        sn = EventStaffNeed(event_id=event.id, **m)
        db.add(sn)
        staff_summary.append({
            "role_id": str(m["role_id"]), "qty": m["quantity_needed"],
            "education_level": m["education_level"], "stage": m["stage"],
            "jornada_id": str(m["jornada_id"]),
        })

    # Coordinator quotas (nuevo flujo)
    quota_summary = []
    if data.coordinator_quotas:
        quota_summary = await _save_coordinator_quotas(db, event.id, data.coordinator_quotas)

    # Audit log
    await _add_audit_log(db, event.id, user_id, "created", {
        "name": data.name, "location": data.location, "city": data.city,
        "staff_needs": staff_summary,
        "coordinator_quotas": quota_summary,
    })

    await db.commit()
    await db.refresh(event)
    return event


async def update_event(db: AsyncSession, event_id: uuid.UUID, data: EventUpdate,
                       user_id: uuid.UUID = None) -> Optional[Event]:
    """Update event fields including staff needs. Registers audit log."""
    event = await db.get(Event, event_id)
    if not event:
        return None

    # Capture old values for audit
    old_status = event.status
    old_values = {
        "name": event.name, "location": event.location, "address": event.address,
        "city": event.city, "start_date": str(event.start_date), "setup_date": str(event.setup_date) if event.setup_date else None,
        "end_date": str(event.end_date), "client_name": event.client_name,
        "client_phone": event.client_phone, "description": event.description,
        "notes": event.notes, "status": event.status,
    }

    update_data = data.model_dump(exclude_unset=True)

    # Handle staff_needs and coordinator_quotas separately
    staff_needs_data = update_data.pop('staff_needs', None)
    coordinator_quotas_data = update_data.pop('coordinator_quotas', None)
    jornadas_data = update_data.pop('jornadas', None)

    # Track changed fields (normalize datetimes to avoid false positives)
    changed_fields = {}
    for key, value in update_data.items():
        old_val = old_values.get(key)
        # Normalize datetime comparison (comparar instantes UTC; naive = hora Colombia)
        if key in ('start_date', 'end_date', 'setup_date'):
            try:
                if not _same_instant(old_val, value):
                    changed_fields[key] = {"antes": _fmt_audit_dt(old_val), "despues": _fmt_audit_dt(value)}
                    new_dt = datetime.fromisoformat(str(value).replace('Z', '+00:00'))
                    if new_dt.tzinfo is None:
                        new_dt = new_dt.replace(tzinfo=COLOMBIA_TZ)
                    setattr(event, key, new_dt.astimezone(timezone.utc))
                # Mismo instante (solo difiere zona horaria): no registrar ni reescribir
                continue
            except (ValueError, TypeError):
                pass
        if str(old_val if old_val is not None else '') != str(value if value is not None else ''):
            changed_fields[key] = {"antes": old_val, "despues": value}
        setattr(event, key, value)

    # Determine action type
    if 'status' in update_data and update_data['status'] != old_status:
        action = "status_changed"
    elif staff_needs_data is not None:
        action = "staff_updated"
    elif changed_fields:
        action = "updated"
    else:
        action = "updated"

    # [JORNADAS] Reemplazo de jornadas (patrón staff_needs). Corre ANTES del
    # merge de needs/quotas para que estos validen jornada_id contra el set
    # NUEVO de jornadas (evita FK violation si el payload quita una jornada a
    # la que apuntaba un need: da 400 claro en vez de 500 al commit).
    # Protección del histórico: NO se puede quitar una jornada que ya tiene
    # asignaciones.
    if jornadas_data is not None:
        old_jor_r = await db.execute(
            select(EventJornada).where(EventJornada.event_id == event_id).order_by(EventJornada.orden)
        )
        old_jornadas = old_jor_r.scalars().all()

        # [JORNADAS] Payload vacío = evento de 1 día (el editor oculta su
        # única jornada): igual que en create, se asume 1 jornada = start_date.
        # Evita borrar la jornada backfill al guardar un evento de 1 día.
        if not jornadas_data:
            sd = event.start_date
            if sd.tzinfo is None:
                sd = sd.replace(tzinfo=COLOMBIA_TZ)
            jornadas_data = [{"fecha": sd, "label": None, "orden": 1}]

        # Normalizar payload a dicts con fecha.date()
        norm: dict = {}
        for idx, j in enumerate(jornadas_data):
            jd = j if isinstance(j, dict) else j
            f = jd.get('fecha') if isinstance(jd, dict) else getattr(jd, 'fecha')
            fd = f.date() if hasattr(f, 'date') else f
            if fd in norm:
                raise HTTPException(400, "Hay jornadas con fechas duplicadas")
            norm[fd] = {
                "fecha": f,
                "label": jd.get('label') if isinstance(jd, dict) else getattr(jd, 'label', None),
                "orden": (jd.get('orden') if isinstance(jd, dict) else getattr(jd, 'orden', 0)) or idx,
            }

        # Jornadas en uso (con asignaciones) no se pueden quitar.
        for j in old_jornadas:
            if j.fecha.date() in norm:
                continue
            used = await db.execute(
                select(func.count(EventAssignment.id)).where(EventAssignment.jornada_id == j.id)
            )
            if (used.scalar() or 0) > 0:
                raise HTTPException(
                    409,
                    f"La jornada del {j.fecha.date()} tiene asignaciones y no puede eliminarse",
                )

        # [JORNADAS] Firmas comparables por FECHA (YYYY-MM-DD) en orden, ANTES
        # de mutar (norm se consume en el loop de reuso). Comparar la fecha y
        # no la representación del datetime evita falsos positivos cuando el
        # payload trae el mismo día en otra zona horaria (13:00+00:00 ==
        # 08:00-05:00).
        old_dates = [j.fecha.date().isoformat() for j in old_jornadas]
        new_dates = [fd.isoformat() for fd in norm]

        # Reusar fila existente si la fecha se mantiene (conserva id);
        # borrar las que ya no están; crear las nuevas.
        for j in old_jornadas:
            fd = j.fecha.date()
            if fd in norm:
                jd = norm.pop(fd)
                j.label = jd["label"]
                j.orden = jd["orden"]
            else:
                await db.delete(j)
        await db.flush()
        for jd in norm.values():
            db.add(EventJornada(
                event_id=event_id, fecha=jd["fecha"], label=jd["label"], orden=jd["orden"],
            ))
        await db.flush()
        # Registrar SOLO si las fechas cambiaron; el historial muestra fechas
        # legibles (YYYY-MM-DD) en vez de datetimes con zonas horarias.
        if old_dates != new_dates:
            changed_fields["jornadas"] = {"antes": old_dates, "despues": new_dates}

    # Update staff needs if provided
    if staff_needs_data is not None:
        # Get old staff for audit (with role names)
        result = await db.execute(
            select(EventStaffNeed).where(EventStaffNeed.event_id == event_id)
        )
        existing = result.scalars().all()
        old_staff = []
        for sn in existing:
            role_r = await db.execute(select(Role).where(Role.id == sn.role_id))
            r = role_r.scalar_one_or_none()
            old_staff.append({
                "role_id": str(sn.role_id),
                "role_name": r.name if r else "Desconocido",
                "qty": sn.quantity_needed,
                "rate": sn.rate_per_shift,
                "education_level": sn.education_level,
                "stage": sn.stage or DEFAULT_STAGE,
            })
        # Validar roles ANTES de borrar los needs existentes (si falla,
        # el evento conserva su plan de personal original).
        await _validate_role_ids(db, {n['role_id'] for n in staff_needs_data})

        for sn in existing:
            await db.delete(sn)
        await db.flush()

        # Merge defensivo: duplicados (role_id, stage) en el payload se suman.
        # [JORNADAS] la clave incluye la jornada (validada contra el evento).
        jor_r = await db.execute(
            select(EventJornada).where(EventJornada.event_id == event_id).order_by(EventJornada.orden)
        )
        event_jornadas = jor_r.scalars().all()
        valid_jids = {j.id for j in event_jornadas}
        fecha_to_jid = {j.fecha.date(): j.id for j in event_jornadas}
        default_jid = event_jornadas[0].id if event_jornadas else None
        merged: dict[tuple, dict] = {}
        for need in staff_needs_data:
            stage = need.get('stage') or DEFAULT_STAGE
            jid = need.get('jornada_id')
            if jid is not None and jid not in valid_jids:
                raise HTTPException(400, "jornada_id no pertenece a este evento")
            if jid is None:
                # [JORNADAS] referencia por FECHA (la UI create/edit no siempre
                # conoce los IDs, p. ej. jornadas recién agregadas en el PUT).
                jf = need.get('jornada_fecha')
                if jf is not None:
                    fd = jf.date() if hasattr(jf, 'date') else jf
                    jid = fecha_to_jid.get(fd)
                    if jid is None:
                        raise HTTPException(
                            400, "jornada_fecha no coincide con ninguna jornada del evento"
                        )
            if jid is None:
                jid = default_jid
            key = (need['role_id'], stage, jid)
            if key in merged:
                merged[key]['quantity_needed'] += need['quantity_needed']
                continue
            merged[key] = {
                'role_id': need['role_id'],
                'quantity_needed': need['quantity_needed'],
                'rate_per_shift': need.get('rate_per_shift'),
                'education_level': need.get('education_level'),
                'stage': stage,
                'jornada_id': jid,
            }

        new_staff = []
        for m in merged.values():
            role_r = await db.execute(select(Role).where(Role.id == m['role_id']))
            r = role_r.scalar_one_or_none()
            sn = EventStaffNeed(event_id=event_id, **m)
            db.add(sn)
            new_staff.append({
                "role_id": str(m['role_id']),
                "role_name": r.name if r else "Desconocido",
                "qty": m['quantity_needed'],
                "rate": m.get('rate_per_shift'),
                "education_level": m.get('education_level'),
                "stage": m['stage'],
            })

        old_sig = sorted((str(s.get('role_id')), str(s.get('stage') or ''), int(s.get('qty') or 0), round(float(s.get('rate') or 0), 2), str(s.get('education_level') or '')) for s in old_staff)
        new_sig = sorted((str(s.get('role_id')), str(s.get('stage') or ''), int(s.get('qty') or 0), round(float(s.get('rate') or 0), 2), str(s.get('education_level') or '')) for s in new_staff)
        if old_sig != new_sig:
            changed_fields["staff_needs"] = {"antes": old_staff, "despues": new_staff}

    # Update coordinator quotas if provided (nuevo flujo)
    if coordinator_quotas_data is not None:
        old_quotas_r = await db.execute(
            select(EventCoordinatorQuota).where(EventCoordinatorQuota.event_id == event_id)
        )
        old_quotas = []
        for q in old_quotas_r.scalars().all():
            name = await _resolve_coordinator_name(db, q.coordinator_operator_id) if q.coordinator_operator_id else q.coordinator
            old_quotas.append({"coordinator": name or q.coordinator, "quota": q.quota})
        new_quotas = await _save_coordinator_quotas(db, event_id, coordinator_quotas_data)
        old_qsig = sorted((str(q.get('coordinator')), int(q.get('quota') or 0)) for q in old_quotas)
        new_qsig = sorted((str(q.get('coordinator')), int(q.get('quota') or 0)) for q in new_quotas)
        if old_qsig != new_qsig:
            changed_fields["coordinator_quotas"] = {"antes": old_quotas, "despues": new_quotas}
            if action == "updated" and not changed_fields.get("staff_needs"):
                action = "staff_updated"

    # Audit log
    if user_id and changed_fields:
        await _add_audit_log(db, event_id, user_id, action, changed_fields)

    await db.commit()
    await db.refresh(event)
    return event


async def get_audit_logs(db: AsyncSession, event_id: uuid.UUID, limit: int = 50) -> List[dict]:
    """Get audit logs for an event."""
    result = await db.execute(
        select(EventAuditLog)
        .where(EventAuditLog.event_id == event_id)
        .order_by(EventAuditLog.created_at.desc())
        .limit(limit)
    )
    logs = result.scalars().all()

    items = []
    for log in logs:
        changes = None
        if log.changes:
            try:
                changes = json.loads(log.changes)
            except (json.JSONDecodeError, TypeError):
                changes = log.changes
        items.append({
            "id": str(log.id),
            "action": log.action,
            "user_name": log.user_name or "Sistema",
            "changes": changes,
            "created_at": log.created_at.isoformat() if log.created_at else None,
        })
    return items


async def get_event(db: AsyncSession, event_id: uuid.UUID) -> Optional[dict]:
    """Get event with staff needs and computed totals. Auto-updates status based on dates."""
    result = await db.execute(
        select(Event)
        .options(
            selectinload(Event.staff_needs).selectinload(EventStaffNeed.role),
            selectinload(Event.jornadas),
        )
        .where(Event.id == event_id)
    )
    event = result.scalar_one_or_none()
    if not event:
        return None

    # Auto-update status based on dates (using Colombia timezone)
    now = datetime.now(COLOMBIA_TZ)
    start = event.start_date.astimezone(COLOMBIA_TZ) if event.start_date.tzinfo else event.start_date.replace(tzinfo=COLOMBIA_TZ)
    end = event.end_date.astimezone(COLOMBIA_TZ) if event.end_date.tzinfo else event.end_date.replace(tzinfo=COLOMBIA_TZ)
    status_changed = False
    if event.status == 'published' and start <= now:
        event.status = 'in_progress'
        status_changed = True
    elif event.status == 'in_progress' and end <= now:
        event.status = 'completed'
        status_changed = True
    if status_changed:
        await db.commit()
        await db.refresh(event)

    total_needed = sum(sn.quantity_needed for sn in event.staff_needs)
    total_confirmed = sum(sn.quantity_confirmed for sn in event.staff_needs)

    staff_needs = []
    for sn in event.staff_needs:
        staff_needs.append({
            "id": sn.id,
            "role_id": sn.role_id,
            "role_name": sn.role.name if sn.role else None,
            "quantity_needed": sn.quantity_needed,
            "quantity_confirmed": sn.quantity_confirmed,
            "rate_per_shift": sn.rate_per_shift,
            "education_level": sn.education_level,
            "stage": sn.stage or DEFAULT_STAGE,
            "jornada_id": sn.jornada_id,
        })

    # [JORNADAS] lista ordenada del evento (1 por defecto en eventos 1-fecha).
    jornadas = [
        {
            "id": j.id,
            "fecha": j.fecha,
            "label": j.label,
            "orden": j.orden,
        }
        for j in sorted(event.jornadas, key=lambda x: (x.orden, x.fecha))
    ]

    # Coordinator quotas con conteo used/available (nuevo flujo).
    coord_quotas_r = await db.execute(
        select(EventCoordinatorQuota).where(EventCoordinatorQuota.event_id == event_id)
    )
    coordinator_quotas = []
    for q in coord_quotas_r.scalars().all():
        # Conteo de "usados": por FK (flujo nuevo) o por nombre (legacy),
        # contando SOLO asignaciones de la etapa del cupo.
        if q.coordinator_operator_id:
            used = await _count_used_by_coordinator(db, event_id, q.coordinator_operator_id, stage=q.stage)
        elif q.coordinator:
            # Coordinador legacy (sin FK) → contar por admitted_by ILIKE.
            used = await _count_used_by_coordinator(db, event_id, coordinator_name=q.coordinator, stage=q.stage)
        else:
            used = 0
        available = (q.quota - used) if q.quota is not None else None
        coordinator_quotas.append({
            "id": q.id,
            "event_id": event_id,
            "coordinator_operator_id": q.coordinator_operator_id,
            "coordinator": q.coordinator,
            "quota": q.quota,
            "stage": q.stage or DEFAULT_STAGE,
            "jornada_id": q.jornada_id,
            "used": used,
            "available": available,
        })

    # Resumen por etapa (needs + cuotas).
    by_stage: dict[str, dict] = {}
    for sn in event.staff_needs:
        st = sn.stage or DEFAULT_STAGE
        d = by_stage.setdefault(st, {"needed": 0, "confirmed": 0, "quota_total": 0, "quota_used": 0})
        d["needed"] += sn.quantity_needed
        d["confirmed"] += sn.quantity_confirmed
    for q in coordinator_quotas:
        st = q.get("stage") or DEFAULT_STAGE
        d = by_stage.setdefault(st, {"needed": 0, "confirmed": 0, "quota_total": 0, "quota_used": 0})
        d["quota_total"] += q.get("quota") or 0
        d["quota_used"] += q.get("used") or 0

    return {
        "id": event.id,
        "name": event.name,
        "slug": event.slug,
        "description": event.description,
        "location": event.location,
        "address": event.address,
        "city": event.city,
        "start_date": event.start_date,
        "end_date": event.end_date,
        "setup_date": event.setup_date,
        "status": event.status,
        "created_by": event.created_by,
        "client_name": event.client_name,
        "client_phone": event.client_phone,
        "notes": event.notes,
        "staff_needs": staff_needs,
        "jornadas": jornadas,
        "coordinator_quotas": coordinator_quotas,
        "total_staff_needed": total_needed,
        "total_confirmed": total_confirmed,
        "by_stage": by_stage,
        "created_at": event.created_at,
    }


async def list_events(
    db: AsyncSession, status: Optional[str] = None, limit: int = 20, offset: int = 0
) -> tuple[List[dict], int]:
    """List events with filters."""
    query = select(Event).options(selectinload(Event.staff_needs))
    count_query = select(func.count()).select_from(Event)

    if status:
        query = query.where(Event.status == status)
        count_query = count_query.where(Event.status == status)

    query = query.order_by(Event.created_at.desc()).limit(limit).offset(offset)
    total = (await db.execute(count_query)).scalar()
    result = await db.execute(query)
    events = result.scalars().all()

    items = []
    now = datetime.now(COLOMBIA_TZ)
    status_updates = []
    for e in events:
        # Auto-correct status based on dates
        start = e.start_date.astimezone(COLOMBIA_TZ) if e.start_date.tzinfo else e.start_date.replace(tzinfo=COLOMBIA_TZ)
        end = e.end_date.astimezone(COLOMBIA_TZ) if e.end_date.tzinfo else e.end_date.replace(tzinfo=COLOMBIA_TZ)
        if e.status == 'in_progress' and start > now:
            e.status = 'published'
            status_updates.append(e)
        elif e.status == 'published' and start <= now and end > now:
            e.status = 'in_progress'
            status_updates.append(e)
        elif e.status == 'in_progress' and end <= now:
            e.status = 'completed'
            status_updates.append(e)

        total_needed = sum(sn.quantity_needed for sn in e.staff_needs)
        total_confirmed = sum(sn.quantity_confirmed for sn in e.staff_needs)
        by_stage: dict[str, dict] = {}
        for sn in e.staff_needs:
            st = sn.stage or DEFAULT_STAGE
            d = by_stage.setdefault(st, {"needed": 0, "confirmed": 0})
            d["needed"] += sn.quantity_needed
            d["confirmed"] += sn.quantity_confirmed
        items.append({
            "id": e.id,
            "name": e.name,
            "slug": e.slug,
            "description": e.description,
            "location": e.location,
            "address": e.address,
            "city": e.city,
            "start_date": e.start_date,
            "end_date": e.end_date,
            "setup_date": e.setup_date,
            "status": e.status,
            "created_by": e.created_by,
            "client_name": e.client_name,
            "client_phone": e.client_phone,
            "notes": e.notes,
            "staff_needs": [],
            "total_staff_needed": total_needed,
            "total_confirmed": total_confirmed,
            "by_stage": by_stage,
            "created_at": e.created_at,
        })
    if status_updates:
        await db.commit()
    return items, total


async def assign_operators(
    db: AsyncSession, event_id: uuid.UUID, operator_ids: List[uuid.UUID],
    role_id: Optional[uuid.UUID] = None, rate: Optional[float] = None,
    programmed_by_operator_id: Optional[uuid.UUID] = None,
    programmed_by_name: Optional[str] = None,
    stage: str = DEFAULT_STAGE,
    jornada_id: Optional[uuid.UUID] = None,
    todas_jornadas: bool = False,
) -> List[EventAssignment]:
    """Assign operators to an event. operator_ids can be user_ids or operator_ids.
    If no rate is provided, uses the rate_per_shift from EventStaffNeed for the role.

    programmed_by_operator_id (nuevo flujo): operador-coordinador que
    programa/admite a estos operadores. Si se provee, se estampan las FKs
    programmed_by_operator_id / admitted_by_operator_id y los strings
    programmed_by / admitted_by (nombre en MAYÚSCULAS del coordinador).
    El cupo es informativo: nunca bloquea la asignación.

    programmed_by_name (fallback): nombre del coordinador en texto libre.
    Se usa cuando NO hay operator_id (cuotas legacy) o cuando la FK no se
    pudo resolver, para garantizar que SIEMPRE quede estampado el nombre
    en programmed_by / admitted_by. Se normaliza a MAYÚSCULAS.

    stage: etapa del evento (previa | avanzada | evento | desmontaje).
    Un mismo operador puede tener una asignación por etapa (doble turno).

    jornada_id [JORNADAS]: jornada (día) a la que se asignan. None → primera
    jornada del evento (compatibilidad). Un mismo operador puede tener una
    asignación por (jornada, etapa): en un evento de 3 días puede trabajar
    los 3 días. Raises ValueError si la jornada no pertenece al evento.

    todas_jornadas [JORNADAS]: crea UNA asignación por CADA jornada del
    evento (el operador queda programado para todos los días). Si llega junto
    a jornada_id, gana jornada_id.
    """
    if stage not in EVENT_STAGES:
        stage = DEFAULT_STAGE
    # [JORNADAS] Resolver jornada: explícita (validada) o la primera del
    # evento. El backfill garantiza ≥1 jornada por evento; sin jornadas
    # (edge) se deja NULL = comportamiento pre-jornadas.
    jor_result = await db.execute(
        select(EventJornada)
        .where(EventJornada.event_id == event_id)
        .order_by(EventJornada.orden)
    )
    event_jornadas = jor_result.scalars().all()
    if jornada_id:
        if jornada_id not in {j.id for j in event_jornadas}:
            raise ValueError("La jornada indicada no pertenece a este evento")
    elif event_jornadas:
        jornada_id = event_jornadas[0].id
    # [JORNADAS] todas_jornadas → una asignación por CADA jornada del evento.
    # El dedup por (evento, jornada, etapa) sigue aplicando por jornada.
    if todas_jornadas and event_jornadas:
        jornada_targets = [j.id for j in event_jornadas]
    else:
        jornada_targets = [jornada_id]
    # Resolver coordinador (si vino el nuevo flujo): objeto Operator + nombre.
    coord_operator: Optional[Operator] = None
    coord_name: Optional[str] = None
    if programmed_by_operator_id:
        coord_operator = await _resolve_coordinator(db, programmed_by_operator_id)
        if coord_operator:
            coord_name = await _resolve_coordinator_name(db, programmed_by_operator_id)
    # Fallback: si no se resolvió nombre por FK, usar el nombre en texto libre.
    if not coord_name and programmed_by_name:
        coord_name = str(programmed_by_name).strip().upper() or None
    # Auto-fill rate from EventStaffNeed if not provided (prioriza jornada+etapa,
    # luego cualquier jornada de la misma etapa, fallback a cualquier etapa del rol).
    if not rate and role_id:
        need_stage_q = select(EventStaffNeed).where(
            EventStaffNeed.event_id == event_id,
            EventStaffNeed.role_id == role_id,
            EventStaffNeed.stage == stage,
        )
        staff_need = None
        if jornada_id:
            sn_result = await db.execute(
                need_stage_q.where(EventStaffNeed.jornada_id == jornada_id)
            )
            staff_need = sn_result.scalar_one_or_none()
        if not (staff_need and staff_need.rate_per_shift):
            sn_result = await db.execute(
                need_stage_q.order_by(EventStaffNeed.created_at)
            )
            staff_need = sn_result.scalars().first()
        if not (staff_need and staff_need.rate_per_shift):
            sn_result = await db.execute(
                select(EventStaffNeed)
                .where(
                    EventStaffNeed.event_id == event_id,
                    EventStaffNeed.role_id == role_id,
                )
                .order_by(EventStaffNeed.created_at)
            )
            staff_need = sn_result.scalars().first()
        if staff_need and staff_need.rate_per_shift:
            rate = staff_need.rate_per_shift

    # Guard: el evento debe existir.
    current_event = await db.get(Event, event_id)
    if not current_event:
        return []

    assignments = []
    unavailable = []
    for uid in operator_ids:
        # Resolve: could be user_id or operator_id
        op_result = await db.execute(
            select(Operator).where(
                (Operator.id == uid) | (Operator.user_id == uid)
            )
        )
        operator = op_result.scalar_one_or_none()
        if not operator:
            continue

        # RUT vencido: operador registrado sin RUT cuyo plazo de gracia
        # (rut_deadline_at) ya expiró. No puede asignarse a NUEVOS eventos;
        # las asignaciones existentes y el check-in siguen funcionando.
        # Se desbloquea solo cuando sube el RUT desde su perfil (POST /me/rut).
        if operator.rut_blocked:
            unavailable.append({
                "operator_id": str(operator.id),
                "user_id": str(operator.user_id),
                "conflict_event": None,
                "conflict_event_id": None,
                "reason": "RUT pendiente: el plazo para subirlo venció. El operador debe subirlo desde su perfil.",
            })
            continue

        # NOTA: un operador PUEDE estar asignado a varios eventos con fechas
        # solapadas (decisión de negocio 2026-10). El solapamiento ya no
        # bloquea aquí; list_available_operators() lo reporta como aviso
        # informativo (available=false) para el dashboard del coordinador.
        # F11 — Atribución por referido: si NO hay coordinador explícito
        # (R1) y el operador tiene referente, el referente se estampa para
        # ESTA asignación. Variables locales por iteración para no filtrar
        # al siguiente operador del lote.
        op_coord_operator = coord_operator
        op_coord_name = coord_name
        if not op_coord_operator and not op_coord_name:
            referrer = await get_referrer_operator_of(db, operator.id)
            if referrer:
                op_coord_operator = referrer
                op_coord_name = await _resolve_coordinator_name(db, referrer.id)

        # [JORNADAS] Una asignación por jornada objetivo (1 por defecto; todas
        # las del evento con todas_jornadas). Dedup (evento, jornada, etapa):
        # el mismo operador puede tener una asignación por día y por etapa.
        for jt in jornada_targets:
            existing = await db.execute(
                select(EventAssignment).where(
                    EventAssignment.event_id == event_id,
                    EventAssignment.operator_id == operator.id,
                    EventAssignment.stage == stage,
                    EventAssignment.jornada_id == jt,
                )
            )
            if existing.scalar_one_or_none():
                continue
            assignment_kwargs = dict(
                event_id=event_id,
                operator_id=operator.id,
                role_id=role_id,
                status="invited",
                invited_at=datetime.now(timezone.utc),
                rate_applied=rate,
                stage=stage,
                jornada_id=jt,
            )
            # Estampar coordinador (explícito o referente F11) si se resolvió.
            if op_coord_operator:
                assignment_kwargs["programmed_by_operator_id"] = op_coord_operator.id
                assignment_kwargs["admitted_by_operator_id"] = op_coord_operator.id
            # Siempre estampar los strings (FK resuelta o nombre legacy/fallback).
            if op_coord_name:
                assignment_kwargs["programmed_by"] = op_coord_name
                assignment_kwargs["admitted_by"] = op_coord_name
            assignment = EventAssignment(**assignment_kwargs)
            db.add(assignment)
            assignments.append(assignment)

    await db.commit()
    if unavailable:
        # Return assignments but also signal unavailable operators
        return assignments, unavailable
    return assignments, []


async def get_assignments(db: AsyncSession, event_id: uuid.UUID) -> List[dict]:
    """Get all assignments for an event.

    Usa un solo query con JOINs (evita el problema N+1: antes ejecutaba
    3 queries por asignacion; ahora 1 query total).
    """
    result = await db.execute(
        select(EventAssignment, Operator, User, Role)
        .join(Operator, Operator.id == EventAssignment.operator_id)
        .join(User, User.id == Operator.user_id)
        .outerjoin(Role, Role.id == EventAssignment.role_id)
        .where(EventAssignment.event_id == event_id)
        .order_by(EventAssignment.status, EventAssignment.invited_at)
    )
    rows = result.all()

    # [DOBLE TURNO] Ya NO se calcula automáticamente por etapas/asignaciones:
    # el doble turno se registra como NOVEDAD (incidente tipo "doble_turno")
    # desde el módulo de novedades. El badge aparece únicamente para
    # operadores con esa novedad en este evento, y SOLO en la fila de la
    # ÚLTIMA jornada donde fueron registrados (donde se registra y se paga).
    from app.models.incidents import OperatorIncident

    inc_r = await db.execute(
        select(OperatorIncident.operator_id)
        .where(
            OperatorIncident.event_id == event_id,
            OperatorIncident.incident_type == "doble_turno",
        )
        .distinct()
    )
    double_turno_ops = {row[0] for row in inc_r.all()}

    # Última jornada (mayor orden) de cada operador según sus asignaciones.
    # jornada NULL (legacy) cuenta como la más temprana: -1.
    jor_r = await db.execute(
        select(EventJornada.id, EventJornada.orden)
        .where(EventJornada.event_id == event_id)
    )
    jornada_orden = {
        str(jid): (orden if orden is not None else 0) for jid, orden in jor_r.all()
    }
    last_jor_by_op: dict = {}
    for a, _op, _user, _role in rows:
        _jkey = str(a.jornada_id) if a.jornada_id else None
        _orden = jornada_orden.get(_jkey, -1) if _jkey else -1
        _prev = last_jor_by_op.get(a.operator_id)
        if _prev is None or _orden >= _prev[1]:
            last_jor_by_op[a.operator_id] = (_jkey, _orden)

    items = []
    for a, op, user, role in rows:
        items.append({
            "id": a.id,
            "event_id": a.event_id,
            "operator_id": a.operator_id,
            "operator_user_id": str(op.user_id) if op else None,
            "role_id": a.role_id,
            "role_name": role.name if role else None,
            "operator_name": f"{user.first_name} {user.last_name}" if user else "N/A",
            "operator_phone": user.phone if user else None,
            "status": a.status,
            "invited_at": a.invited_at,
            "confirmed_at": a.confirmed_at,
            "rate_applied": a.rate_applied,
            "stage": a.stage or DEFAULT_STAGE,
            "jornada_id": a.jornada_id,
            # [DOBLE TURNO] NOVEDAD "doble_turno" registrada en el módulo de
            # novedades; visible SOLO en la última jornada del operador.
            "double_shift": (
                a.operator_id in double_turno_ops
                and last_jor_by_op.get(a.operator_id, (None, -1))[0]
                == (str(a.jornada_id) if a.jornada_id else None)
            ),
            "operator_first_name": user.first_name if user else None,
            "operator_last_name": user.last_name if user else None,
            "operator_document_number": user.document_number if user else None,
            "operator_document_type": user.document_type if user else None,
            "shirt_number": a.shirt_number,
            "jacket_number": a.jacket_number,
            "cap_number": a.cap_number,
            "is_event_only": bool(op.event_only) if op else False,
        })
    return items


async def list_available_operators(
    db: AsyncSession, event_id: uuid.UUID, stage: Optional[str] = None
) -> List[dict]:
    """Lista operadores disponibles para asignar a un evento.

    - Excluye los ya asignados al evento (si stage se pasa, solo los de esa
      etapa: un operador en otra etapa puede volver a asignarse = doble turno).
    - Marca los que tienen solapamiento con otro evento en las mismas fechas.
    """
    current_event = await db.get(Event, event_id)
    if not current_event:
        return []

    # Operadores ya asignados a este evento (para excluirlos).
    assigned_q = select(EventAssignment.operator_id).where(
        EventAssignment.event_id == event_id
    )
    if stage:
        assigned_q = assigned_q.where(EventAssignment.stage == stage)
    assigned_r = await db.execute(assigned_q)
    assigned_ids = {row[0] for row in assigned_r.all()}

    # Todos los operadores activos.
    result = await db.execute(
        select(Operator, User)
        .join(User, User.id == Operator.user_id)
        .where(Operator.is_active == True)
        .order_by(User.first_name, User.last_name)
    )

    out = []
    for op, u in result.all():
        if op.id in assigned_ids:
            continue
        # Verificar solapamiento con otros eventos.
        overlap_r = await db.execute(
            select(EventAssignment)
            .join(Event, EventAssignment.event_id == Event.id)
            .where(
                EventAssignment.operator_id == op.id,
                EventAssignment.status.in_(["invited", "confirmed", "checked_in", "standby"]),
                Event.status.in_(["draft", "published", "in_progress"]),
                Event.start_date < current_event.end_date,
                Event.end_date > current_event.start_date,
            )
        )
        overlap = overlap_r.scalars().first()
        out.append({
            "operator_id": str(op.id),
            "user_id": str(op.user_id),
            "name": f"{u.first_name} {u.last_name}",
            "document_number": u.document_number,
            "phone": u.phone,
            "available": overlap is None,
            "conflict_event_id": str(overlap.event_id) if overlap else None,
        })
    return out


async def delete_event(db: AsyncSession, event_id: uuid.UUID) -> bool:
    """Elimina un evento y purga ghosts huérfanos.

    Al borrarse el evento mueren sus asignaciones (CASCADE); los
    operadores "solo evento" (event_only) que quedaron sin ninguna
    asignación activa se purgan aquí mismo junto con su usuario
    fantasma, para no dejar basura en el directorio.
    """
    event = await db.get(Event, event_id)
    if not event:
        return False
    await db.delete(event)
    await db.commit()

    from app.services.quick_add import purge_orphan_event_only_operators
    await purge_orphan_event_only_operators(db)
    return True
