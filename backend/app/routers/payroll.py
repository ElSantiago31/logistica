"""Payroll router — evaluations, payable list, sign, pay, invoice, sync."""
import re
import uuid
import time
import logging
import unicodedata
from datetime import datetime, timezone, timedelta

from fastapi import APIRouter, Depends, HTTPException, Query
from fastapi.responses import StreamingResponse
from sqlalchemy import select, func
from sqlalchemy.orm import load_only
from sqlalchemy.ext.asyncio import AsyncSession

# Zona horaria Bogotá (UTC-5, Colombia no usa horario de verano)
BOGOTA_TZ = timezone(timedelta(hours=-5))


def _now_bogota() -> datetime:
    """Hora actual en zona horaria Bogotá (UTC-5).

    REEMPLAZA a datetime.utcnow() para evitar el bug de que PostgreSQL
    interpret el naive datetime como hora local.
    """
    return datetime.now(BOGOTA_TZ)


def _to_bogota_iso(dt) -> str | None:
    """Convierte un datetime a ISO 8601 con offset Bogotá (-05:00).

    Maneja 3 casos:
    1. None → None
    2. Naive datetime (sin tzinfo) → se asume UTC y se convierte a Bogotá
    3. Datetime con tzinfo → se convierte a Bogotá

    Nota: Los registros antiguos (con datetime.utcnow()) pueden tener el
    offset mal aplicado por PostgreSQL. Los nuevos usan _now_bogota().
    """
    if dt is None:
        return None
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=timezone.utc)
    return dt.astimezone(BOGOTA_TZ).isoformat()

from app.core.errors import safe_http_error  # noqa: E402
from app.database import get_db  # noqa: E402
from app.dependencies.auth import get_current_user
from app.models.events import Event, EventAssignment, EventStaffNeed, EventJornada
from app.models.operators import Operator
from app.models.payroll import Evaluation, PayrollRecord
from app.models.incidents import OperatorIncident, OperatorBan
from app.models.roles import Role
from app.models.users import User
from app.websockets.manager import manager as ws_manager

logger = logging.getLogger(__name__)
router = APIRouter(prefix="/api/payroll", tags=["Payroll"])

_PERMITTED = ("admin", "superadmin", "owner")

# [ROL CHECKIN] Acceso limitado a nómina: puede listar operadores,
# firmar, sincronizar offline (solo firma), ver status en vivo,
# descargar planilla y registrar devolución de uniformes. NO confirma
# pagos ni genera facturas (eso queda para admin/superadmin).
_PERMITTED_SIGN = ("admin", "superadmin", "owner", "checkin")

# [ROL CONSULTA] Solo lectura: VER la nómina del evento (listado payable,
# status en vivo) y DESCARGAR/IMPRIMIR la planilla. Sin firmas, pagos,
# facturas ni uniformes. (checkin ya tenía estos 3 desde el acceso limitado)
_PERMITTED_VIEW = ("admin", "superadmin", "owner", "checkin", "consulta")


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


# ============================================================
# EVALUATIONS (sin cambios — sigue igual que antes)
# ============================================================

@router.post("/evaluations")
async def create_evaluation(
    payload: dict,
    db: AsyncSession = Depends(get_db),
    user=Depends(get_current_user),
):
    """Create post-event evaluation for an operator."""
    if user.user_type not in _PERMITTED:
        raise HTTPException(403, "Sin permisos")

    scores = [
        payload.get("punctuality_score", 3),
        payload.get("performance_score", 3),
        payload.get("appearance_score", 3),
        payload.get("attitude_score", 3),
    ]
    overall = round(sum(scores) / len(scores), 2)

    evaluation = Evaluation(
        event_id=payload["event_id"],
        operator_id=payload["operator_id"],
        evaluated_by=user.id,
        punctuality_score=scores[0],
        performance_score=scores[1],
        appearance_score=scores[2],
        attitude_score=scores[3],
        overall_score=overall,
        comments=payload.get("comments"),
        would_hire_again=payload.get("would_hire_again", True),
    )
    db.add(evaluation)
    await db.commit()

    return {"id": str(evaluation.id), "overall_score": overall}


@router.get("/evaluations/{event_id}")
async def get_evaluations(
    event_id: uuid.UUID,
    db: AsyncSession = Depends(get_db),
    user=Depends(get_current_user),
):
    """Get all evaluations for an event."""
    if user.user_type not in _PERMITTED:
        raise HTTPException(403, "Sin permisos")

    result = await db.execute(
        select(Evaluation, Operator, User)
        .join(Operator, Operator.id == Evaluation.operator_id)
        .join(User, User.id == Operator.user_id)
        .where(Evaluation.event_id == event_id)
    )
    rows = result.all()

    return {
        "evaluations": [
            {
                "id": str(evl.id),
                "operator_name": f"{u.first_name} {u.last_name}",
                "punctuality": evl.punctuality_score,
                "performance": evl.performance_score,
                "appearance": evl.appearance_score,
                "attitude": evl.attitude_score,
                "overall": evl.overall_score,
                "would_hire": evl.would_hire_again,
                "comments": evl.comments,
            }
            for evl, op, u in rows
        ],
        "total": len(rows),
    }


# ============================================================
# PAYROLL — LISTA DE OPERADORES PAGABLES
# ============================================================

async def _load_jornada_map(db: AsyncSession, event_id: uuid.UUID) -> dict[str, tuple[str, int]]:
    """[JORNADAS] Mapa {jornada_id_str: (label_hoja, orden)} del evento.

    label_hoja: 'DIA 1 — 16/11/2026' (label de la jornada o JORNADA n, más
    fecha local Colombia). Orden cronológico = EventJornada.orden.
    """
    from app.models.events import EventJornada

    jor_r = await db.execute(
        select(EventJornada)
        .where(EventJornada.event_id == event_id)
        .order_by(EventJornada.orden)
    )
    out: dict[str, tuple[str, int]] = {}
    for i, j in enumerate(jor_r.scalars().all()):
        f = j.fecha
        fdate = f.astimezone(BOGOTA_TZ).date() if f.tzinfo else f.date()
        base = (j.label or f"JORNADA {j.orden or (i + 1)}").strip().upper()
        out[str(j.id)] = (f"{base} — {fdate.strftime('%d/%m/%Y')}", j.orden if j.orden is not None else i)
    return out


@router.get("/events/{event_id}/payable")
async def get_payable_operators(
    event_id: uuid.UUID,
    jornada_id: uuid.UUID | None = None,
    db: AsyncSession = Depends(get_db),
    user=Depends(get_current_user),
):
    """Lista operadores confirmed/checked_in con su cargo y monto a pagar.

    Estructura compatible con el buscador offline del frontend (mismo formato
    que /api/sync/events/{event_id}/offline-data).

    [JORNADAS] ``jornada_id``: filtra las asignaciones a una jornada (día)
    del evento. None = todo el evento (comportamiento previo).
    """
    if user.user_type not in _PERMITTED_VIEW:
        raise HTTPException(403, "Sin permisos")

    event = await db.get(Event, event_id)
    if not event:
        raise HTTPException(404, "Evento no encontrado")

    # [JORNADAS] validar jornada + mapa de labels
    jornada_map = await _load_jornada_map(db, event_id)
    if jornada_id and str(jornada_id) not in jornada_map:
        raise HTTPException(400, "La jornada indicada no pertenece a este evento")

    # Asignaciones pagables: SOLO operadores con check-in físico realizado.
    # Los estados confirmed/rejected/no_show/sin_acreditacion NO se incluyen
    # en nómina (el operador debe hacer check-in antes de poder firmar/cobrar).
    result = await db.execute(
        select(EventAssignment, Operator, User, Role)
        .join(Operator, Operator.id == EventAssignment.operator_id)
        .join(User, User.id == Operator.user_id)
        .outerjoin(Role, Role.id == EventAssignment.role_id)
        .where(
            EventAssignment.event_id == event_id,
            EventAssignment.status == "checked_in",
        )
    )
    rows = result.all()

    # [NÓMINA-V2] Mapa de coordinadores del evento (por área)
    area_to_coord, general_coord = await _build_coordinator_map(db, event_id)

    # Mapa staff_needs para tarifa por rol
    needs_result = await db.execute(
        select(EventStaffNeed).where(EventStaffNeed.event_id == event_id)
    )
    rate_by_role: dict[str, float] = {}
    for need in needs_result.scalars().all():
        rate_by_role[str(need.role_id)] = need.rate_per_shift or 0.0

    # Mapa de registros de pago existentes
    # [OPTIMIZACIÓN] load_only: NUNCA cargar signature_data (blob ~50KB) en la
    # carga inicial de nómina. Solo necesitamos status, id, invoice_number y un
    # booleano de si hay firma. Con 800 operadores esto evita transferir ~40MB.
    rec_result = await db.execute(
        select(PayrollRecord)
        .options(load_only(
            PayrollRecord.id,
            PayrollRecord.operator_id,
            PayrollRecord.assignment_id,
            PayrollRecord.status,
            PayrollRecord.invoice_number,
        ))
        .where(PayrollRecord.event_id == event_id)
    )
    # has_signature se infiere de status (signed/paid implica firma presente)
    # [DOBLE TURNO] Mapa por ASIGNACION (no por operador): un operador con
    # doble turno tiene 2 asignaciones y cada una lleva su propio estado de
    # firma/pago independiente.
    records_by_assign: dict[str, PayrollRecord] = {
        str(r.assignment_id): r for r in rec_result.scalars().all() if r.assignment_id
    }

    # [DOBLE TURNO] Ya NO se infiere de las asignaciones: el doble turno se
    # registra como NOVEDAD (incidente tipo "doble_turno") desde el módulo
    # de novedades. El badge aparece únicamente para operadores con esa
    # novedad en este evento, y SOLO en la fila de la ÚLTIMA jornada donde
    # fueron registrados (donde la novedad se registra y se liquida).
    double_result = await db.execute(
        select(OperatorIncident.operator_id)
        .where(
            OperatorIncident.event_id == event_id,
            OperatorIncident.incident_type == "doble_turno",
        )
        .distinct()
    )
    double_turno_ops = {str(oid) for (oid,) in double_result.all()}

    # Última jornada (mayor orden) de cada operador según sus filas.
    # jornada NULL (legacy) cuenta como la más temprana: -1.
    last_jor_by_op: dict[str, tuple[str | None, int]] = {}
    for _assignment, _operator, _u, _r in rows:
        _oid = str(_operator.id)
        _jkey = str(_assignment.jornada_id) if _assignment.jornada_id else None
        _orden = jornada_map[_jkey][1] if _jkey and _jkey in jornada_map else -1
        _prev = last_jor_by_op.get(_oid)
        if _prev is None or _orden >= _prev[1]:
            last_jor_by_op[_oid] = (_jkey, _orden)

    operators = []
    for assignment, operator, op_user, role in rows:
        op_id_str = str(operator.id)
        # [DOBLE TURNO] jornada de esta fila (None = legacy sin jornada)
        row_jor_id = str(assignment.jornada_id) if assignment.jornada_id else None
        # [JORNADAS] filtro opcional por jornada (día) del evento
        if jornada_id and str(assignment.jornada_id or "") != str(jornada_id):
            continue
        jor_label, _jor_orden = (
            jornada_map.get(str(assignment.jornada_id), ("", 99))
            if assignment.jornada_id else ("", 99)
        )
        # Tarifa: rate_applied > rate_per_shift del rol > 0
        rate = assignment.rate_applied
        if rate is None and role:
            rate = rate_by_role.get(str(role.id), 0.0)
        if rate is None:
            rate = 0.0

        record = records_by_assign.get(str(assignment.id))

        # [NÓMINA-V2] Coordinador VIGENTE: admitted_by (quien lo admite en
        # check-in; lo actualiza "Cambiar Coordinador") tiene prioridad.
        # Fallback: programmed_by (histórico) → mapping por área → "Sin asignar".
        coord_name = assignment.admitted_by or assignment.programmed_by
        if not coord_name:
            coord_name = general_coord[0] if general_coord else "Sin asignar"
            if role and role.area and role.area in area_to_coord:
                coord_name = area_to_coord[role.area][0]

        operators.append({
            "assignment_id": str(assignment.id),
            "operator_id": op_id_str,
            "full_name": f"{op_user.first_name} {op_user.last_name}",
            "document_number": op_user.document_number or "",
            "role_name": role.name if role else "Operador",
            "status": assignment.status,
            "photo_url": operator.photo_thumbnail_path,
            "payment_amount": float(rate),
            "payroll_status": record.status if record else "pending",
            "payroll_record_id": str(record.id) if record else None,
            "invoice_number": record.invoice_number if record else None,
            "has_signature": bool(record and record.status in ("signed", "paid")),
            "coordinator_name": coord_name,  # [NÓMINA-V2]
            # [DOBLE TURNO] NOVEDAD "doble_turno" registrada en el módulo de
            # novedades; visible SOLO en la última jornada del operador.
            "stage": getattr(assignment, "stage", None) or "evento",
            "double_shift": (
                op_id_str in double_turno_ops
                and last_jor_by_op.get(op_id_str, (None, -1))[0] == row_jor_id
            ),
            # [JORNADAS] jornada de esta asignación (para filtro/tabs de nómina)
            "jornada_id": row_jor_id,
            "jornada_label": jor_label or None,
            # Uniformes asignados por intendencia
            "shirt_number": assignment.shirt_number or None,
            "jacket_number": assignment.jacket_number or None,
            "cap_number": assignment.cap_number or None,
            "uniform_returned_at": assignment.uniform_returned_at,  # NULL = pendiente
        })

    total = sum(o["payment_amount"] for o in operators)
    signed = sum(1 for o in operators if o["payroll_status"] in ("signed", "paid"))
    paid = sum(1 for o in operators if o["payroll_status"] == "paid")

    return {
        "event_id": str(event_id),
        "event_name": event.name,
        "operators": operators,
        "total": len(operators),
        "total_payroll": total,
        "total_signed": signed,
        "total_paid": paid,
    }


# ============================================================
# PAYROLL — FIRMAR
# ============================================================

@router.post("/assignments/{assignment_id}/sign")
async def sign_payroll(
    assignment_id: uuid.UUID,
    payload: dict,
    db: AsyncSession = Depends(get_db),
    user=Depends(get_current_user),
):
    """Guarda la firma del operador (base64 PNG) en su PayrollRecord."""
    if user.user_type not in _PERMITTED_SIGN:
        raise HTTPException(403, "Sin permisos")

    signature_data = payload.get("signature_data")
    if not signature_data:
        raise HTTPException(400, "signature_data requerido (base64 PNG)")

    assignment = await db.get(EventAssignment, assignment_id)
    if not assignment:
        raise HTTPException(404, "Asignación no encontrada")

    # Buscar registro existente
    result = await db.execute(
        select(PayrollRecord).where(PayrollRecord.assignment_id == assignment_id)
    )
    record = result.scalar_one_or_none()

    if record and record.status == "paid":
        raise HTTPException(409, "El operador ya fue pagado, no se puede cambiar la firma")

    # Datos de tarifa (snapshot) — NO editable desde frontend, viene del evento
    role_name = None
    payment_amount = assignment.rate_applied or 0.0
    if assignment.role_id:
        role = await db.get(Role, assignment.role_id)
        if role:
            role_name = role.name
        if not payment_amount:
            need_result = await db.execute(
                select(EventStaffNeed).where(
                    EventStaffNeed.event_id == assignment.event_id,
                    EventStaffNeed.role_id == assignment.role_id,
                )
            )
            need = need_result.scalar_one_or_none()
            if need and need.rate_per_shift:
                payment_amount = need.rate_per_shift

    if record:
        record.signature_data = signature_data
        record.status = "signed"
        record.signed_at = _now_bogota()
        record.signed_by = user.id
        record.role_name_snapshot = role_name or record.role_name_snapshot
        if not record.payment_amount:
            record.payment_amount = payment_amount
    else:
        record = PayrollRecord(
            event_id=assignment.event_id,
            operator_id=assignment.operator_id,
            assignment_id=assignment.id,
            role_name_snapshot=role_name,
            payment_amount=payment_amount,
            signature_data=signature_data,
            status="signed",
            signed_at=_now_bogota(),
            signed_by=user.id,
            is_offline=payload.get("is_offline", False),
            device_id=payload.get("device_id"),
        )
        db.add(record)

    try:
        await db.commit()
    except Exception as exc:
        await db.rollback()
        safe_http_error(
            status_code=500,
            client_message="Error interno del servidor",
            log_detail="Error al firmar nómina",
            exc=exc,
        )

    # --- Notificar por WebSocket (firma de nómina) ---
    try:
        await ws_manager.publish_broadcast(
            str(assignment.event_id),
            "payroll_signed",
            {
                "assignment_id": str(assignment.id),
                "operator_id": str(assignment.operator_id),
                "record_id": str(record.id),
                "by": f"{user.first_name} {user.last_name}",
            },
        )
    except Exception as exc:
        logger.warning("[ws] no se pudo emitir payroll_signed: %s", exc)

    return {
        "status": "signed",
        "record_id": str(record.id),
        "signed_at": record.signed_at.isoformat() if record.signed_at else None,
    }


@router.patch("/assignments/{assignment_id}/uniform-return")
async def toggle_uniform_return(
    assignment_id: uuid.UUID,
    db: AsyncSession = Depends(get_db),
    user=Depends(get_current_user),
):
    """Marcar/desmarcar uniforme como devuelto por intendencia (toggle).

    Si uniform_returned_at es NULL → marca con fecha actual (devuelto).
    Si tiene fecha → NULL (pendiente de devolución).
    """
    if user.user_type not in _PERMITTED_SIGN:
        raise HTTPException(403, "Sin permisos")

    assignment = await db.get(EventAssignment, assignment_id)
    if not assignment:
        raise HTTPException(404, "Asignación no encontrada")

    # Toggle: si tiene fecha, quítala; si no, ponla
    if assignment.uniform_returned_at:
        assignment.uniform_returned_at = None
    else:
        assignment.uniform_returned_at = _now_bogota()

    await db.commit()
    await db.refresh(assignment)

    # --- Notificar por WebSocket (devolución de uniforme) ---
    try:
        await ws_manager.publish_broadcast(
            str(assignment.event_id),
            "uniform_return",
            {
                "assignment_id": str(assignment.id),
                "returned": assignment.uniform_returned_at is not None,
                "uniform_returned_at": _to_bogota_iso(assignment.uniform_returned_at),
                "by": f"{user.first_name} {user.last_name}",
            },
        )
    except Exception as exc:
        logger.warning("[ws] no se pudo emitir uniform_return: %s", exc)

    return {
        "assignment_id": str(assignment.id),
        "uniform_returned_at": _to_bogota_iso(assignment.uniform_returned_at),
        "returned": assignment.uniform_returned_at is not None,
    }


# ============================================================
# PAYROLL — PAGAR + GENERAR FACTURA
# ============================================================

def _sanitize_event_name(name: str) -> str:
    """Sanitiza el nombre del evento para usarlo en el número de factura.

    - Espacios → guion bajo '_'
    - Acentos removidos (á→a, é→e, ñ→n, etc.)
    - Mayúsculas
    - Solo alfanuméricos, '_' y '-'
    """
    if not name:
        name = "EVENTO"
    # Quitar acentos
    name = unicodedata.normalize("NFKD", name)
    name = name.encode("ascii", "ignore").decode("ascii")
    # Espacios → _
    name = name.strip().replace(" ", "_")
    # Múltiples _ consecutivos → uno solo
    name = re.sub(r"_+", "_", name)
    # Solo alfanuméricos, _ y -
    name = re.sub(r"[^A-Z0-9_\-]", "", name.upper())
    # Quitar _ al inicio/final
    name = name.strip("_-")
    return name or "EVENTO"


async def _generate_invoice_number(db: AsyncSession, event_id: uuid.UUID) -> str:
    """Genera un número de factura secuencial por evento.

    Formato: FAC_{Evento_Sanitizado}_{0001}
    Ejemplo: FAC_BODA_CARLOS_Y_MARIA_0001
    """
    event = await db.get(Event, event_id)
    event_slug = _sanitize_event_name(event.name if event else "")
    prefix = f"FAC_{event_slug}_"

    # Contar facturas existentes con ese prefijo en el evento
    result = await db.execute(
        select(func.count(PayrollRecord.id)).where(
            PayrollRecord.event_id == event_id,
            PayrollRecord.invoice_number.like(f"{prefix}%"),
        )
    )
    count = result.scalar() or 0
    return f"{prefix}{count + 1:04d}"


@router.post("/records/{record_id}/pay")
async def pay_payroll(
    record_id: uuid.UUID,
    db: AsyncSession = Depends(get_db),
    user=Depends(get_current_user),
):
    """Marca el registro como pagado y genera el número de factura."""
    if user.user_type not in _PERMITTED:
        raise HTTPException(403, "Sin permisos")

    record = await db.get(PayrollRecord, record_id)
    if not record:
        raise HTTPException(404, "Registro no encontrado")

    if record.status == "paid":
        # Idempotente: ya pagado, retornar la factura existente
        return {
            "status": "paid",
            "record_id": str(record.id),
            "invoice_number": record.invoice_number,
            "paid_at": record.paid_at.isoformat() if record.paid_at else None,
        }

    if not record.signature_data:
        raise HTTPException(409, "El operador debe firmar antes de pagar")

    record.status = "paid"
    record.paid_at = _now_bogota()
    record.paid_by = user.id
    record.invoice_number = await _generate_invoice_number(db, record.event_id)

    try:
        await db.commit()
    except Exception as exc:
        await db.rollback()
        safe_http_error(
            status_code=500,
            client_message="Error interno del servidor",
            log_detail="Error al pagar nómina / generar factura",
            exc=exc,
        )

    # --- Notificar por WebSocket (pago de nómina) ---
    try:
        await ws_manager.publish_broadcast(
            str(record.event_id),
            "payroll_paid",
            {
                "record_id": str(record.id),
                "operator_id": str(record.operator_id),
                "invoice_number": record.invoice_number,
                "by": f"{user.first_name} {user.last_name}",
            },
        )
    except Exception as exc:
        logger.warning("[ws] no se pudo emitir payroll_paid: %s", exc)

    return {
        "status": "paid",
        "record_id": str(record.id),
        "invoice_number": record.invoice_number,
        "paid_at": record.paid_at.isoformat() if record.paid_at else None,
    }


# ============================================================
# PAYROLL — FACTURA / RECIBO
# ============================================================

@router.get("/invoices/{record_id}")
async def get_invoice(
    record_id: uuid.UUID,
    db: AsyncSession = Depends(get_db),
    user=Depends(get_current_user),
):
    """Devuelve todos los datos para renderizar la factura imprimible.

    [JORNADAS] "Fecha Evento" del recibo = el DÍA (jornada) de la asignación
    pagada — el pago es por día en eventos multi-jornada. Fallback a
    ``event.start_date``. ``jornada_label`` permite mostrar el día junto al
    nombre del evento en la vista previa.
    """
    if user.user_type not in _PERMITTED:
        raise HTTPException(403, "Sin permisos")

    record = await db.get(PayrollRecord, record_id)
    if not record:
        raise HTTPException(404, "Registro no encontrado")

    event = await db.get(Event, record.event_id)
    operator = await db.get(Operator, record.operator_id)
    op_user = await db.get(User, operator.user_id) if operator else None

    # [JORNADAS] día (jornada) de la asignación pagada
    event_date_iso = _to_bogota_iso(event.start_date) if event and event.start_date else None
    jornada_label = None
    if record.assignment_id:
        assignment = await db.get(EventAssignment, record.assignment_id)
        if assignment and assignment.jornada_id:
            jornada = await db.get(EventJornada, assignment.jornada_id)
            if jornada:
                event_date_iso = _to_bogota_iso(jornada.fecha)
                jornada_label = (jornada.label or f"JORNADA {jornada.orden or ''}").strip().upper()

    return {
        "invoice_number": record.invoice_number,
        "paid_at": _to_bogota_iso(record.paid_at),
        "payment_amount": record.payment_amount,
        "role_name": record.role_name_snapshot,
        "signature_data": record.signature_data,
        "operator_name": f"{op_user.first_name} {op_user.last_name}" if op_user else "—",
        "operator_document": op_user.document_number if op_user else "",
        "operator_phone": op_user.phone if op_user else "",
        "event_name": event.name if event else "",
        "event_location": event.location if event else "",
        "event_date": event_date_iso,
        "jornada_label": jornada_label,
        "company": "A&C Eventos",
    }


# ============================================================
# PAYROLL — SINCRONIZACIÓN OFFLINE
# ============================================================

@router.post("/sync")
async def sync_payroll_offline(
    payload: dict,
    db: AsyncSession = Depends(get_db),
    user=Depends(get_current_user),
):
    """Sincroniza firmas y pagos registrados offline.

    payload: { records: [{ assignment_id, operator_id, event_id, signature_data,
                            payment_amount, role_name, status, device_id }] }
    """
    if user.user_type not in _PERMITTED_SIGN:
        raise HTTPException(403, "Sin permisos")

    records = payload.get("records", [])
    if not records:
        return {"synced": 0, "failed": 0, "total": 0}

    synced = 0
    failed = 0

    for idx, rec in enumerate(records):
        try:
            assignment_id = _to_uuid(rec.get("assignment_id"))
            if not assignment_id:
                failed += 1
                continue

            # ¿Ya existe registro para esta asignación?
            result = await db.execute(
                select(PayrollRecord).where(PayrollRecord.assignment_id == assignment_id)
            )
            existing = result.scalar_one_or_none()

            signature_data = rec.get("signature_data")
            status = rec.get("status", "signed")
            # [ROL CHECKIN] El rol checkin solo firma: cualquier registro
            # offline "paid" desde un dispositivo checkin se degrada a
            # "signed" (el pago lo confirma admin/superadmin en la nómina).
            if user.user_type == "checkin":
                status = "signed"

            if existing:
                # Solo actualizar si está en estado anterior
                if existing.status == "pending":
                    existing.signature_data = signature_data or existing.signature_data
                    existing.status = status
                    existing.signed_at = _now_bogota()
                    existing.signed_by = user.id
                    existing.is_offline = True
                    if status == "paid" and not existing.invoice_number:
                        existing.paid_at = _now_bogota()
                        existing.paid_by = user.id
                        existing.invoice_number = await _generate_invoice_number(db, existing.event_id)
                elif existing.status == "signed" and status == "paid":
                    existing.status = "paid"
                    existing.paid_at = _now_bogota()
                    existing.paid_by = user.id
                    existing.invoice_number = await _generate_invoice_number(db, existing.event_id)
            else:
                # Crear nuevo registro
                new_status = status if status in ("signed", "paid") else "signed"
                invoice_number = None
                paid_at = None
                if new_status == "paid":
                    event_id = _to_uuid(rec.get("event_id"))
                    if event_id:
                        invoice_number = await _generate_invoice_number(db, event_id)
                    paid_at = _now_bogota()

                new_record = PayrollRecord(
                    event_id=_to_uuid(rec.get("event_id")),
                    operator_id=_to_uuid(rec.get("operator_id")),
                    assignment_id=assignment_id,
                    role_name_snapshot=rec.get("role_name"),
                    payment_amount=float(rec.get("payment_amount", 0)),
                    signature_data=signature_data,
                    status=new_status,
                    signed_at=_now_bogota(),
                    signed_by=user.id,
                    paid_at=paid_at,
                    paid_by=user.id if paid_at else None,
                    invoice_number=invoice_number,
                    is_offline=True,
                    device_id=rec.get("device_id"),
                )
                db.add(new_record)

            await db.commit()
            synced += 1
        except Exception as exc:
            await db.rollback()
            # Log sin exponer el payload completo (rec puede contener signature_data base64)
            logger.error(
                "Error sincronizando payroll record #%d (assignment_id=%s): %s",
                idx, assignment_id, exc,
            )
            failed += 1

    # --- Notificar por WebSocket (batch sync offline de nómina) ---
    if synced > 0:
        first_event = _to_uuid(records[0].get("event_id"))
        if first_event:
            try:
                await ws_manager.publish_broadcast(
                    str(first_event),
                    "payroll_sync",
                    {
                        "synced": synced,
                        "failed": failed,
                        "total": len(records),
                        "by": f"{user.first_name} {user.last_name}",
                    },
                )
            except Exception as exc:
                logger.warning("[ws] no se pudo emitir payroll_sync: %s", exc)

    return {"synced": synced, "failed": failed, "total": len(records)}


# ============================================================
# [NÓMINA-V2 - inicio] POLLING TIEMPO REAL + PRESENCIA
# ============================================================
# Réplica del patrón de checkin_presence (sync.py) aplicado a nómina.
# Permite detectar en tiempo real si otro dispositivo ya firmó/pagó un
# operador, para evitar doble pago cuando hay varios usuarios simultáneos.


async def _build_coordinator_map(db: AsyncSession, event_id: uuid.UUID):
    """Construye el mapeo de coordinadores para un evento (por área).

    Copia del helper equivalente en sync.py para mantener sincronizado
    el mapeo de áreas a coordinadores en el endpoint /payable.

    Retorna:
        area_to_coord: dict {area: (coordinator_full_name, role_name)}
        general_coord: tuple (name, role_name) del Coordinador General (nivel 1) o None
    """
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


# {event_id_str: {device_id: (last_seen_epoch, user_name)}}
_payroll_presence: dict = {}
PAYROLL_PRESENCE_TTL_SECONDS = 15


def _register_payroll_presence(event_id: str, device_id: str, user_name: str):
    """Registra que un dispositivo está viendo la nómina del evento."""
    if not device_id:
        device_id = "anon"
    now = time.time()
    if event_id not in _payroll_presence:
        _payroll_presence[event_id] = {}
    _payroll_presence[event_id][device_id] = (now, user_name)


def _get_active_payroll_viewers(event_id: str):
    """Cuenta y lista dispositivos activos en la nómina del evento.

    Un dispositivo se considera activo si hizo polling en los últimos
    PAYROLL_PRESENCE_TTL_SECONDS segundos (default 15s).
    """
    now = time.time()
    presence = _payroll_presence.get(event_id, {})
    active = {
        did: (ts, name)
        for did, (ts, name) in presence.items()
        if now - ts <= PAYROLL_PRESENCE_TTL_SECONDS
    }
    _payroll_presence[event_id] = active
    viewers = [
        {"device_id": did, "user_name": name}
        for did, (_, name) in active.items()
    ]
    return len(active), viewers


@router.get("/events/{event_id}/status")
async def get_payroll_status(
    event_id: uuid.UUID,
    device_id: str = Query(default=None, description="ID del dispositivo"),
    db: AsyncSession = Depends(get_db),
    user=Depends(get_current_user),
):
    """Endpoint ligero para polling en tiempo real de la nómina (anti-doble-pago).

    Retorna solo el estado de pago por asignación (payload pequeño), más
    presencia de dispositivos y pagos recientes.
    """
    if user.user_type not in _PERMITTED_VIEW:
        raise HTTPException(403, "Sin permisos")

    # --- Registrar presencia ---
    viewer_name = (
        f"{user.first_name} {user.last_name}"
        if getattr(user, "first_name", None)
        else (user.email or "Usuario")
    )
    _register_payroll_presence(str(event_id), device_id or "anon", viewer_name)
    active_count, viewers = _get_active_payroll_viewers(str(event_id))

    # --- Estado de pago por asignación ---
    # [OPTIMIZACIÓN] Solo columnas ligeras: NUNCA cargar signature_data (blob ~50KB)
    # en el polling. La BD evalúa "IS NOT NULL" y devuelve solo un booleano.
    # Con 800 operadores esto baja el payload de ~40MB a unos pocos KB por polling.
    result = await db.execute(
        select(
            PayrollRecord.id,
            PayrollRecord.assignment_id,
            PayrollRecord.operator_id,
            PayrollRecord.status,
            PayrollRecord.signature_data.is_not(None).label("has_signature"),
            PayrollRecord.invoice_number,
            PayrollRecord.payment_amount,
        ).where(PayrollRecord.event_id == event_id)
    )
    records = result.all()

    # --- Pagos recientes (cualquier dispositivo) ---
    recent_payments = []
    try:
        recent_result = await db.execute(
            select(PayrollRecord, Operator, User)
            .join(Operator, Operator.id == PayrollRecord.operator_id)
            .join(User, User.id == Operator.user_id)
            .where(
                PayrollRecord.event_id == event_id,
                PayrollRecord.status == "paid",
            )
            .order_by(PayrollRecord.paid_at.desc())
            .limit(15)
        )
        for rec, op, op_user in recent_result.all():
            recent_payments.append({
                "operator_name": f"{op_user.first_name} {op_user.last_name}",
                "invoice_number": rec.invoice_number,
                "paid_at": _to_bogota_iso(rec.paid_at),
                "payment_amount": float(rec.payment_amount),
            })
    except Exception:
        pass

    return {
        "event_id": str(event_id),
        "updated_at": datetime.utcnow().isoformat(),
        "active_viewers": active_count,
        "viewers": viewers,
        "recent_payments": recent_payments,
        "records": [
            {
                "assignment_id": str(r.assignment_id) if r.assignment_id else None,
                "operator_id": str(r.operator_id),
                "record_id": str(r.id),
                "status": r.status,
                "has_signature": bool(r.has_signature),
                "invoice_number": r.invoice_number,
                "payment_amount": float(r.payment_amount),
            }
            for r in records
        ],
    }
# ============================================================
# [NÓMINA-V2 - fin]


# ============================================================
# PLANILLA DE PAGO POR COORDINADOR (Excel .xlsx)
# ============================================================
# Genera un Excel a partir de la plantilla
# ``Planilla_Logistica_Eventos.xlsx`` (con logo y formato). Se crea una hoja
# por cada coordinador, paginada a 20 operadores por hoja.
# Solo se incluyen operadores con status='checked_in'.

# Valores válidos para los modos de generación de planilla
_PLANILLA_GROUP_BY = {"coordinator", "role", "coordinator_role", "none", "stage", "jornada"}
_PLANILLA_SORT_BY = {"lastname", "document"}
# Etapas válidas para el filtro ``stage`` de la planilla
_PLANILLA_STAGES = {"previa", "avanzada", "evento", "desmontaje"}


@router.get("/events/{event_id}/planilla-coordinador")
async def download_planilla_coordinador(
    event_id: uuid.UUID,
    group_by: str = "coordinator",
    sort_by: str = "lastname",
    format: str = "xlsx",
    with_signatures: bool = False,
    stage: str | None = None,
    jornada_id: uuid.UUID | None = None,
    db: AsyncSession = Depends(get_db),
    user=Depends(get_current_user),
):
    """Descarga la planilla de pago en Excel (.xlsx) o PDF (.pdf).

    Modos (combinables):

    - ``format``:
        - ``"xlsx"`` (default): Excel con plantilla corporativa.
        - ``"pdf"``: PDF horizontal (una página por cada 20 operadores).
    - ``group_by``:
        - ``"coordinator"`` (default): una hoja por coordinador.
        - ``"role"``: una hoja por cada rol.
        - ``"coordinator_role"``: una hoja por combinación coordinador-rol.
        - ``"stage"``: una hoja por etapa (PREVIA, MONTAJE AVANZADA,
          EVENTO, DESMONTAJE) en orden cronológico. Un operador con doble
          turno (asignado a dos etapas) aparece en ambas hojas.
        - ``"jornada"`` [JORNADAS]: una hoja por jornada (día) del evento
          en orden cronológico (DIA 1, DIA 2, ...). Un operador que trabajó
          varios días aparece una vez por jornada.
        - ``"none"``: lista única (no agrupar), hojas tituladas con el evento.
    - ``sort_by``:
        - ``"lastname"`` (default): ordenado por apellido.
        - ``"document"``: ordenado por número de cédula.
    - ``with_signatures``:
        - ``true``: embebe las firmas (base64 PNG de ``PayrollRecord``) en la
          columna L de cada operador que tenga firma. Las filas con firma
          aumentan de altura para que la imagen sea legible.
        - ``false`` (default): columna L en blanco (planilla para firmar a mano).

    Solo incluye operadores con ``status='checked_in'``. Si una hoja tiene
    más de 20 operadores, se generan hojas/páginas adicionales paginadas.

    Requiere permisos admin/superadmin.
    """
    # Validar parámetros (defensa en profundidad)
    group_by = (group_by or "coordinator").strip().lower()
    sort_by = (sort_by or "lastname").strip().lower()
    format = (format or "xlsx").strip().lower()
    if group_by not in _PLANILLA_GROUP_BY:
        raise HTTPException(
            400,
            f"group_by inválido '{group_by}'. Valores válidos: "
            f"{sorted(_PLANILLA_GROUP_BY)}",
        )
    if sort_by not in _PLANILLA_SORT_BY:
        raise HTTPException(
            400,
            f"sort_by inválido '{sort_by}'. Valores válidos: "
            f"{sorted(_PLANILLA_SORT_BY)}",
        )
    if format not in ("xlsx", "pdf"):
        raise HTTPException(
            400,
            f"format inválido '{format}'. Valores válidos: ['pdf', 'xlsx']",
        )
    # Filtro opcional por etapa (None = todas las etapas)
    stage_filter = (stage or "").strip().lower() or None
    if stage_filter is not None and stage_filter not in _PLANILLA_STAGES:
        raise HTTPException(
            400,
            f"stage inválido '{stage_filter}'. Valores válidos: "
            f"{sorted(_PLANILLA_STAGES)}",
        )
    # [JORNADAS] filtro opcional por jornada (None = todas las jornadas).
    # La validación contra el evento se hace tras cargar el evento (abajo),
    # aquí solo se normaliza.
    jornada_filter = str(jornada_id) if jornada_id else None

    if user.user_type not in _PERMITTED_VIEW:
        raise HTTPException(403, "Sin permisos")

    # --- Consultas a BD y construcción de datos ---
    # Envolver TODO en try/except para que cualquier error de BD (columna
    # faltante, FK rota, etc.) se loguee con traceback completo en vez de
    # escapar al handler global que solo dice "Error interno del servidor".
    try:
        event = await db.get(Event, event_id)
        if not event:
            raise HTTPException(404, "Evento no encontrado")

        logger.info(
            "[planilla] evento=%s format=%s group_by=%s sort_by=%s signatures=%s jornada=%s",
            event.name, format, group_by, sort_by, with_signatures, jornada_filter,
        )

        # [JORNADAS] validar jornada + mapa id → (label_hoja, orden)
        jornada_map = await _load_jornada_map(db, event_id)
        if jornada_filter and jornada_filter not in jornada_map:
            raise HTTPException(400, "La jornada indicada no pertenece a este evento")

        # [JORNADAS] id → fecha de cada jornada. La FECHA del encabezado de la
        # planilla es la del DÍA que se está descargando (el pago/liquidación es
        # por jornada), NO la fecha de inicio del evento: con filtro
        # jornada_id=Día 2 el encabezado debe mostrar la fecha del Día 2.
        # Sin filtro → start_date del evento (comportamiento previo).
        jor_fecha: dict = {}
        if jornada_filter or group_by == "jornada":
            from app.models.events import EventJornada as _EventJornada

            jor_r = await db.execute(
                select(_EventJornada).where(_EventJornada.event_id == event_id)
            )
            jor_fecha = {str(j.id): j.fecha for j in jor_r.scalars().all()}
        planilla_date = jor_fecha.get(jornada_filter) if jornada_filter else None
        if planilla_date is None:
            planilla_date = event.start_date

        # Operadores checked_in del evento, con datos para la planilla
        result = await db.execute(
            select(EventAssignment, Operator, User, Role)
            .join(Operator, Operator.id == EventAssignment.operator_id)
            .join(User, User.id == Operator.user_id)
            .outerjoin(Role, Role.id == EventAssignment.role_id)
            .where(
                EventAssignment.event_id == event_id,
                EventAssignment.status == "checked_in",
            )
        )
        rows = result.all()
        logger.info("[planilla] %d operadores checked_in encontrados", len(rows))

        # Mapear áreas a coordinadores del evento
        area_to_coord, general_coord = await _build_coordinator_map(db, event_id)

        # --- Consultar novedades y vetos para resaltar filas en la planilla ---
        # [DOBLE TURNO] Las novedades tipo "doble_turno" NO pintan amarillo:
        # se marcan con el relleno azul (double_shift) en la última jornada.
        inc_result = await db.execute(
            select(OperatorIncident.operator_id)
            .where(
                OperatorIncident.event_id == event_id,
                OperatorIncident.incident_type != "doble_turno",
            )
            .distinct()
        )
        ops_with_incident = {str(oid) for (oid,) in inc_result.all()}

        ban_result = await db.execute(
            select(OperatorBan.operator_id)
            .where(OperatorBan.is_active.is_(True))
            .distinct()
        )
        banned_ops = {str(oid) for (oid,) in ban_result.all()}

        # --- Tarifas por rol (rate_per_shift definido al crear el evento) ---
        # Se usan para llenar la columna L (VALOR) de la planilla cuando la
        # asignación no trae rate_applied congelado (ej. $100.000 por turno).
        need_result = await db.execute(
            select(EventStaffNeed).where(EventStaffNeed.event_id == event_id)
        )
        rate_by_role: dict[str, float | None] = {}
        for _need in need_result.scalars():
            rate_by_role[str(_need.role_id)] = _need.rate_per_shift

        # --- Consultar firmas de nómina (solo si with_signatures=True) ---
        signatures_by_op: dict[str, str | None] = {}
        if with_signatures:
            sig_result = await db.execute(
                select(PayrollRecord.operator_id, PayrollRecord.signature_data)
                .where(
                    PayrollRecord.event_id == event_id,
                    PayrollRecord.signature_data.is_not(None),
                )
            )
            signatures_by_op = {
                str(oid): sig for (oid, sig) in sig_result.all()
            }
    except HTTPException:
        raise
    except Exception as exc:
        logger.exception("[planilla] Error en consulta de datos: %s", exc)
        safe_http_error(
            status_code=500,
            client_message="Error al consultar los datos de la planilla",
            log_detail="Error consultando datos para planilla",
            exc=exc,
        )

    # [DOBLE TURNO] Ya NO se infiere de las asignaciones: el doble turno se
    # registra como NOVEDAD (incidente tipo "doble_turno") desde el módulo
    # de novedades. En la planilla impresa (relleno azul) aparece únicamente
    # quien tiene esa novedad en este evento, y SOLO en la fila de la
    # ÚLTIMA jornada donde fue registrado (donde se registra y se liquida).
    double_result = await db.execute(
        select(OperatorIncident.operator_id)
        .where(
            OperatorIncident.event_id == event_id,
            OperatorIncident.incident_type == "doble_turno",
        )
        .distinct()
    )
    double_turno_ops = {str(oid) for (oid,) in double_result.all()}

    # Última jornada (mayor orden) de cada operador según sus filas.
    # jornada NULL (legacy) cuenta como la más temprana: -1.
    last_jor_by_op: dict[str, tuple[str | None, int]] = {}
    for _a, _op, _u, _r in rows:
        _oid = str(_op.id)
        _jkey = str(_a.jornada_id) if _a.jornada_id else None
        _orden = jornada_map[_jkey][1] if _jkey and _jkey in jornada_map else -1
        _prev = last_jor_by_op.get(_oid)
        if _prev is None or _orden >= _prev[1]:
            last_jor_by_op[_oid] = (_jkey, _orden)

    # Construir lista plana de operadores (con su coordinator_name)
    operators: list[dict] = []
    for assignment, operator, op_user, role in rows:
        # Coordinador VIGENTE: admitted_by (actualizado por check-in y por
        # "Cambiar Coordinador") tiene prioridad sobre el histórico
        # programmed_by (p. ej. "Colab A&C" de la Incorporación Rápida).
        # Fallback: mapping por área → "Sin asignar".
        coord_name = assignment.admitted_by or assignment.programmed_by
        if not coord_name:
            coord_name = general_coord[0] if general_coord else "Sin asignar"
            if role and role.area and role.area in area_to_coord:
                coord_name = area_to_coord[role.area][0]

        op_id_str = str(operator.id)
        # [DOBLE TURNO] jornada de esta fila (None = legacy sin jornada)
        row_jor_id = str(assignment.jornada_id) if assignment.jornada_id else None
        # Etapa de la asignación (previa/avanzada/evento/desmontaje).
        op_stage = getattr(assignment, "stage", None) or "evento"
        # Tarifa de este turno: rate_applied (congelada al asignar) o la del
        # rol definida al crear el evento (rate_per_shift, ej. $100.000/turno).
        shift_rate = assignment.rate_applied
        if shift_rate is None and role:
            shift_rate = rate_by_role.get(str(role.id))
        # Filtro opcional por etapa: saltar asignaciones de otras etapas.
        if stage_filter and op_stage != stage_filter:
            continue
        # [JORNADAS] filtro opcional por jornada: saltar asignaciones de
        # otros días. Label/orden para group_by="jornada".
        if jornada_filter and str(assignment.jornada_id or "") != jornada_filter:
            continue
        jor_label, jor_orden = (
            jornada_map.get(str(assignment.jornada_id), ("", 99))
            if assignment.jornada_id else ("", 99)
        )
        operators.append({
            # Campos separados (first_name/last_name) para que la planilla
            # los use directamente SIN tener que re-dividir full_name (lo cual
            # rompía los nombres compuestos: "Ronald Santiago" → "Ronald").
            "first_name": op_user.first_name or "",
            "last_name": op_user.last_name or "",
            "full_name": f"{op_user.first_name} {op_user.last_name}",
            "document_number": op_user.document_number or "",
            "address": operator.address or "",
            "phone": op_user.phone or "",
            "coordinator_name": coord_name,
            "role_name": role.name if role else "Operador",
            "jacket_number": assignment.jacket_number or "",
            "cap_number": assignment.cap_number or "",
            # Etapa del evento (para group_by="stage")
            "stage": op_stage,
            # [JORNADAS] jornada de esta asignación (para group_by="jornada")
            "jornada_label": jor_label or "SIN JORNADA",
            "jornada_orden": jor_orden,
            # [JORNADAS] fecha de la jornada: la FECHA del encabezado de la
            # hoja cuando se agrupa por día (cada hoja = un pago de ese día).
            "jornada_fecha": jor_fecha.get(str(assignment.jornada_id)),
            # Doble turno: NOVEDAD "doble_turno" registrada en el módulo
            # de novedades; visible SOLO en la última jornada del operador.
            "double_shift": (
                op_id_str in double_turno_ops
                and last_jor_by_op.get(op_id_str, (None, -1))[0] == row_jor_id
            ),
            # Valor de este turno para la columna L (VALOR) de la planilla.
            "rate": float(shift_rate) if shift_rate is not None else None,
            # Flags para resaltar filas en la planilla impresa:
            #   rojo = vetado (is_banned), amarillo = tiene novedad (has_incident),
            #   azul = doble turno (X2 turnos/pagos).
            # El veto tiene prioridad visual sobre la novedad.
            "is_banned": op_id_str in banned_ops,
            "has_incident": op_id_str in ops_with_incident,
            # Firma base64 PNG (solo presente cuando with_signatures=True y
            # el operador tiene un PayrollRecord con firma guardada).
            "signature_data": signatures_by_op.get(op_id_str),
        })

    # --- Generar el archivo (Excel o PDF según ``format``) ---
    # Ambos formatos comparten la MISMA lógica de agrupación/ordenamiento,
    # por lo que el contenido y orden de operadores es idéntico.

    # Sanitizar nombre del evento para el filename
    safe_name = _sanitize_event_name(event.name)
    # Sufijo del filename según el modo (para distinguir descargas)
    mode_suffix = ""
    if group_by == "none":
        mode_suffix = f"_por{'Cedula' if sort_by == 'document' else 'Apellido'}"
    elif group_by == "role":
        mode_suffix = f"_porRol{'Cedula' if sort_by == 'document' else 'Apellido'}"
    elif group_by == "coordinator_role":
        mode_suffix = f"_porCoordyRol{'Cedula' if sort_by == 'document' else 'Apellido'}"
    elif group_by == "stage":
        mode_suffix = f"_porEtapa{'Cedula' if sort_by == 'document' else 'Apellido'}"
    elif group_by == "jornada":
        mode_suffix = f"_porJornada{'Cedula' if sort_by == 'document' else 'Apellido'}"
    elif sort_by == "document":
        mode_suffix = "_porCedula"
    if stage_filter:
        # Sufijo de etapa para distinguir descargas filtradas (ej. solo evento).
        _stage_suffix = {
            "previa": "Previa", "avanzada": "MontajeAvanzada",
            "evento": "Evento", "desmontaje": "Desmontaje",
        }
        mode_suffix += f"_solo{_stage_suffix[stage_filter]}"
    if jornada_filter:
        # [JORNADAS] sufijo con el número de la jornada (Día 1, Día 2, ...)
        try:
            _jor_idx = list(jornada_map.keys()).index(jornada_filter) + 1
        except ValueError:
            _jor_idx = 0
        mode_suffix += f"_soloDia{_jor_idx}"

    if format == "pdf":
        # --- Generar PDF ---
        from app.services.planilla_pdf import generate_planilla_pdf

        try:
            file_bytes = generate_planilla_pdf(
                event_name=event.name,
                event_date=planilla_date,
                event_location=event.location,
                operators=operators,
                group_by=group_by,
                sort_by=sort_by,
                with_signatures=with_signatures,
            )
        except Exception as exc:
            safe_http_error(
                status_code=500,
                client_message="Error al generar la planilla PDF",
                log_detail="Error generando planilla PDF",
                exc=exc,
            )

        filename = f"Planilla_{safe_name}{mode_suffix}.pdf"
        media_type = "application/pdf"
    else:
        # --- Generar Excel (default) ---
        from app.services.planilla_excel import generate_planilla_xlsx

        try:
            file_bytes = generate_planilla_xlsx(
                event_name=event.name,
                event_date=planilla_date,
                event_location=event.location,
                operators=operators,
                group_by=group_by,
                sort_by=sort_by,
                with_signatures=with_signatures,
            )
        except FileNotFoundError as exc:
            logger.error("Plantilla no encontrada: %s", exc)
            raise HTTPException(500, "Plantilla de planilla no encontrada en el servidor")
        except Exception as exc:
            safe_http_error(
                status_code=500,
                client_message="Error al generar la planilla",
                log_detail="Error generando planilla Excel",
                exc=exc,
            )

        filename = f"Planilla_{safe_name}{mode_suffix}.xlsx"
        media_type = "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet"

    return StreamingResponse(
        iter([file_bytes]),
        media_type=media_type,
        headers={"Content-Disposition": f'attachment; filename="{filename}"'},
    )


# ============================================================
# ENDPOINT DE DIAGNÓSTICO TEMPORAL
# ============================================================
# Ejecuta cada paso de la planilla por separado y devuelve JSON con el estado
# de cada uno. Permite identificar exactamente dónde falla sin necesidad de
# acceder a los logs del VPS.


@router.get("/events/{event_id}/planilla-debug")
async def planilla_debug(
    event_id: uuid.UUID,
    db: AsyncSession = Depends(get_db),
    user=Depends(get_current_user),
):
    """Diagnóstico: ejecuta cada paso de la planilla y reporta errores.

    TEMPORAL: eliminar o comentar después de diagnosticar.
    """
    if user.user_type not in _PERMITTED:
        raise HTTPException(403, "Sin permisos")

    report: dict = {"steps": [], "errors": []}

    def _ok(msg: str, data=None):
        entry = {"step": msg, "status": "ok"}
        if data is not None:
            entry["data"] = data
        report["steps"].append(entry)

    def _fail(msg: str, exc: Exception):
        import traceback
        report["steps"].append({
            "step": msg,
            "status": "FAIL",
            "error": str(exc),
            "traceback": traceback.format_exc(),
        })
        report["errors"].append(msg)

    # Paso 1: obtener evento
    try:
        event = await db.get(Event, event_id)
        if not event:
            report["steps"].append({"step": "get_event", "status": "404"})
            return report
        _ok("get_event", {"name": event.name, "start_date": str(event.start_date)})
    except Exception as exc:
        _fail("get_event", exc)
        return report

    # Paso 2: consultar operadores checked_in
    try:
        result = await db.execute(
            select(EventAssignment, Operator, User, Role)
            .join(Operator, Operator.id == EventAssignment.operator_id)
            .join(User, User.id == Operator.user_id)
            .outerjoin(Role, Role.id == EventAssignment.role_id)
            .where(
                EventAssignment.event_id == event_id,
                EventAssignment.status == "checked_in",
            )
        )
        rows = result.all()
        _ok("query_operators", {"count": len(rows)})
    except Exception as exc:
        _fail("query_operators", exc)
        return report

    # Paso 3: _build_coordinator_map
    try:
        area_to_coord, general_coord = await _build_coordinator_map(db, event_id)
        _ok("build_coordinator_map", {
            "areas": list(area_to_coord.keys()),
            "general": general_coord[0] if general_coord else None,
        })
    except Exception as exc:
        _fail("build_coordinator_map", exc)

    # Paso 4: consultar incidencias
    try:
        inc_result = await db.execute(
            select(OperatorIncident.operator_id)
            .where(OperatorIncident.event_id == event_id)
            .distinct()
        )
        ops_with_incident = {str(oid) for (oid,) in inc_result.all()}
        _ok("query_incidents", {"count": len(ops_with_incident)})
    except Exception as exc:
        _fail("query_incidents", exc)

    # Paso 5: consultar vetos
    try:
        ban_result = await db.execute(
            select(OperatorBan.operator_id)
            .where(OperatorBan.is_active.is_(True))
            .distinct()
        )
        banned_ops = {str(oid) for (oid,) in ban_result.all()}
        _ok("query_bans", {"count": len(banned_ops)})
    except Exception as exc:
        _fail("query_bans", exc)

    # Paso 6: construir lista de operadores
    try:
        operators = []
        for assignment, operator, op_user, role in rows:
            coord_name = assignment.admitted_by or assignment.programmed_by
            if not coord_name:
                coord_name = general_coord[0] if general_coord else "Sin asignar"
                if role and role.area and role.area in area_to_coord:
                    coord_name = area_to_coord[role.area][0]

            operators.append({
                "first_name": op_user.first_name or "",
                "last_name": op_user.last_name or "",
                "full_name": f"{op_user.first_name} {op_user.last_name}",
                "document_number": op_user.document_number or "",
                "coordinator_name": coord_name,
                "role_name": role.name if role else "Operador",
            })
        _ok("build_operators_list", {"count": len(operators)})
    except Exception as exc:
        _fail("build_operators_list", exc)
        return report

    # Paso 7: generar Excel
    try:
        from app.services.planilla_excel import generate_planilla_xlsx
        xlsx_bytes = generate_planilla_xlsx(
            event_name=event.name,
            event_date=event.start_date,
            event_location=event.location,
            operators=operators,
            group_by="coordinator",
            sort_by="lastname",
        )
        _ok("generate_xlsx", {"size_bytes": len(xlsx_bytes)})
    except Exception as exc:
        _fail("generate_xlsx", exc)

    # Paso 8: generar PDF
    try:
        from app.services.planilla_pdf import generate_planilla_pdf
        pdf_bytes = generate_planilla_pdf(
            event_name=event.name,
            event_date=event.start_date,
            event_location=event.location,
            operators=operators,
            group_by="coordinator",
            sort_by="lastname",
        )
        _ok("generate_pdf", {"size_bytes": len(pdf_bytes)})
    except Exception as exc:
        _fail("generate_pdf", exc)

    report["success"] = len(report["errors"]) == 0
    return report


# ============================================================
# FACTURAS PDF MASIVAS (ZIP)
# ============================================================
# Genera un ZIP con un PDF por cada operador pagado con firma.
# Cada PDF tiene el diseño carta (no térmico) con la firma embebida.

@router.get("/events/{event_id}/invoices-bulk")
async def download_invoices_bulk(
    event_id: uuid.UUID,
    jornada_id: uuid.UUID | None = None,
    db: AsyncSession = Depends(get_db),
    user=Depends(get_current_user),
):
    """Descarga un ZIP con las facturas PDF del evento.

    Filtro: status='paid' AND signature_data IS NOT NULL.
    [JORNADAS] ``jornada_id``: solo los recibos PAGADOS de ese día (los
    registros de pago se crean por asignación/jornada — se paga por día).
    Sin filtro = todos los días del evento.
    Requiere permisos admin/superadmin.
    """
    if user.user_type not in _PERMITTED:
        raise HTTPException(403, "Sin permisos")

    event = await db.get(Event, event_id)
    if not event:
        raise HTTPException(404, "Evento no encontrado")

    # [JORNADAS] validar jornada + mapa id → (label_hoja, orden)
    jornada_map = await _load_jornada_map(db, event_id)
    if jornada_id and str(jornada_id) not in jornada_map:
        raise HTTPException(400, "La jornada indicada no pertenece a este evento")

    # [JORNADAS] id → fecha: el "Fecha Evento" de cada recibo es el DÍA pagado
    jor_fecha: dict = {}
    if jornada_map:
        jor_r = await db.execute(
            select(EventJornada).where(EventJornada.event_id == event_id)
        )
        jor_fecha = {str(j.id): j.fecha for j in jor_r.scalars().all()}

    # Consultar facturas pagadas con firma (+ jornada del assignment)
    invoices_q = (
        select(PayrollRecord, Operator, User, EventAssignment.jornada_id)
        .join(Operator, Operator.id == PayrollRecord.operator_id)
        .join(User, User.id == Operator.user_id)
        .outerjoin(EventAssignment, EventAssignment.id == PayrollRecord.assignment_id)
        .where(
            PayrollRecord.event_id == event_id,
            PayrollRecord.status == "paid",
            PayrollRecord.signature_data.is_not(None),
        )
        .order_by(User.first_name, User.last_name)
    )
    if jornada_id:
        # Solo los pagos de esa jornada (los registros sin assignment, edge
        # legacy, quedan fuera del filtro por día)
        invoices_q = invoices_q.where(EventAssignment.jornada_id == jornada_id)
    result = await db.execute(invoices_q)

    invoices_data = []
    for rec, op, op_user, rec_jor_id in result.all():
        jid = str(rec_jor_id) if rec_jor_id else None
        # [JORNADAS] "Fecha Evento" = el día pagado; fallback start_date
        event_date_iso = (
            _to_bogota_iso(jor_fecha[jid]) if jid and jid in jor_fecha
            else (_to_bogota_iso(event.start_date) if event.start_date else None)
        )
        invoices_data.append({
            "invoice_number": rec.invoice_number,
            "paid_at": _to_bogota_iso(rec.paid_at),
            "payment_amount": float(rec.payment_amount or 0),
            "role_name": rec.role_name_snapshot,
            "signature_data": rec.signature_data,
            "operator_name": f"{op_user.first_name} {op_user.last_name}",
            "operator_document": op_user.document_number or "",
            "operator_phone": op_user.phone or "",
            "event_name": event.name,
            "event_location": event.location or "",
            "event_date": event_date_iso,
            "company": "A&C Eventos",
        })

    if not invoices_data:
        raise HTTPException(
            404,
            "No hay facturas pagadas con firma para la jornada indicada"
            if jornada_id
            else "No hay facturas pagadas con firma para este evento",
        )

    # Generar ZIP
    from app.services.invoice_pdf import generate_invoices_zip

    try:
        zip_bytes = generate_invoices_zip(
            invoices_data, event_name=event.name,
        )
    except Exception as exc:
        safe_http_error(
            status_code=500,
            client_message="Error al generar las facturas",
            log_detail="Error generando ZIP de facturas",
            exc=exc,
        )

    safe_name = _sanitize_event_name(event.name)
    # [JORNADAS] sufijo con el número de la jornada (Día 1, Día 2, ...)
    jor_suffix = ""
    if jornada_id:
        _jor_idx = list(jornada_map.keys()).index(str(jornada_id)) + 1
        jor_suffix = f"_Dia{_jor_idx}"
    filename = f"Recibos_de_Caja_{safe_name}{jor_suffix}.zip"

    return StreamingResponse(
        iter([zip_bytes]),
        media_type="application/zip",
        headers={"Content-Disposition": f'attachment; filename="{filename}"'},
    )


# ============================================================
# EXCEL DE NOVEDADES (Incidencias del evento)
# ============================================================
# Genera un Excel plano (.xlsx) con todas las novedades registradas para el
# evento, listo para imprimir y llevar registro físico.

@router.get("/events/{event_id}/novedades-excel")
async def download_novedades_excel(
    event_id: uuid.UUID,
    db: AsyncSession = Depends(get_db),
    user=Depends(get_current_user),
):
    """Descarga un Excel con todas las novedades (incidencias) del evento.

    Incluye novedades operativas y vetos marcados desde el módulo de
    incidencias. Ordenado por fecha ascendente (las más antiguas primero).

    Requiere permisos admin/superadmin.
    """
    if user.user_type not in _PERMITTED:
        raise HTTPException(403, "Sin permisos")

    event = await db.get(Event, event_id)
    if not event:
        raise HTTPException(404, "Evento no encontrado")

    # Consultar todas las novedades del evento con datos del operador y
    # del usuario que registró la novedad. Usamos alias porque User aparece
    # dos veces (usuario del operador vs. usuario que registró la novedad).
    from sqlalchemy.orm import aliased
    OpUser = aliased(User)
    RecorderUser = aliased(User)

    result = await db.execute(
        select(OperatorIncident, Operator, OpUser, RecorderUser)
        .join(Operator, Operator.id == OperatorIncident.operator_id)
        .join(OpUser, OpUser.id == Operator.user_id)
        .outerjoin(RecorderUser, RecorderUser.id == OperatorIncident.recorded_by)
        .where(OperatorIncident.event_id == event_id)
        .order_by(OperatorIncident.created_at.asc())
    )
    rows = result.all()

    # Construir lista de novedades para el Excel
    novedades: list[dict] = []
    for inc, operator, op_user, recorder_user in rows:
        novedades.append({
            "created_at": inc.created_at,
            "operator_name": f"{op_user.first_name} {op_user.last_name}".strip() if op_user else "—",
            "operator_document": op_user.document_number if op_user else "",
            "incident_type": inc.incident_type,
            "description": inc.description or "",
            "recorder_name": (
                f"{recorder_user.first_name} {recorder_user.last_name}".strip()
                if recorder_user else None
            ),
            "is_veto": inc.is_veto,
        })

    # Generar el Excel
    from app.services.novedades_excel import generate_novedades_xlsx

    try:
        xlsx_bytes = generate_novedades_xlsx(
            event_name=event.name,
            event_date=event.start_date,
            event_location=event.location,
            novedades=novedades,
        )
    except Exception as exc:
        safe_http_error(
            status_code=500,
            client_message="Error al generar el Excel de novedades",
            log_detail="Error generando Excel de novedades",
            exc=exc,
        )

    safe_name = _sanitize_event_name(event.name)
    filename = f"Novedades_{safe_name}.xlsx"

    return StreamingResponse(
        iter([xlsx_bytes]),
        media_type="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
        headers={"Content-Disposition": f'attachment; filename="{filename}"'},
    )
