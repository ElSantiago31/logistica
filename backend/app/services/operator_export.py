# -*- coding: utf-8 -*-
"""Servicio de exportación de operadores a Excel (.xlsx).

Dos modalidades (ver routers/operators.py /export/basic y /export/full):
- Básica: 1 hoja con los datos esenciales (consulta ágil).
- Completa: 7 hojas (operadores, participaciones, novedades, vetos,
  evaluaciones, pagos, referidos).

Diseño para grandes volúmenes y cancelación real:
- Consultas por lotes (BATCH_SIZE) con ORDER BY determinista: no se
  carga toda la BD en memoria.
- Relaciones resueltas con diccionarios prefetch (roles, usuarios,
  operadores, jornadas) — sin N+1.
- ``cancel_check()`` (async) se invoca entre lotes: si el cliente ya se
  desconectó se lanza ExportCancelled y NO se serializa el workbook.
- El .xlsx se construye en memoria (BytesIO): sin archivos temporales.

Seguridad:
- NUNCA se exportan password_hash, session_epoch, tokens, rutas internas
  de archivos ni firmas (signature_data); la tenencia de documentos se
  exporta como flags Sí/No.
- ``_safe_text`` neutraliza la inyección de fórmulas de Excel (=, +, -, @).
- Documentos y teléfonos se escriben como texto ('@') para conservar
  ceros iniciales.
"""
import io
import json
from datetime import datetime, timedelta, timezone

from openpyxl import Workbook
from openpyxl.styles import Alignment, Font, PatternFill
from openpyxl.utils import get_column_letter
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.models.eps import EPS
from app.models.events import Event, EventAssignment, EventJornada
from app.models.incidents import OperatorBan, OperatorIncident
from app.models.operators import Operator
from app.models.payroll import Evaluation, PayrollRecord
from app.models.pension_fund import PensionFund
from app.models.referrals import Referral, ReferralCode
from app.models.roles import Role
from app.models.users import User

BATCH_SIZE = 1000
# Colombia = UTC-5 fijo (sin DST); mismo criterio que novedades_excel._to_bogota.
# No se usa ZoneInfo porque el entorno Windows/venv no incluye tzdata.
COLOMBIA_TZ = timezone(timedelta(hours=-5), name="COT")

# Formatos de celda
TEXT_FMT = "@"                 # texto puro: conserva ceros iniciales
DATE_FMT = "DD/MM/YYYY"
DATETIME_FMT = "DD/MM/YYYY HH:MM"
MONEY_FMT = "#,##0"

# Encabezados (tono institucional, mismo espíritu de novedades_excel)
HEADER_FONT = Font(bold=True, color="FFFFFF", size=10)
HEADER_FILL = PatternFill("solid", start_color="5D4224", end_color="5D4224")
HEADER_ALIGN = Alignment(horizontal="center", vertical="center", wrap_text=True)
TITLE_FONT = Font(bold=True, size=11)

# Etiquetas legibles (mismos mapas que usa la UI)
ASSIGN_STATUS = {
    "invited": "Invitado", "confirmed": "Confirmado", "rejected": "Rechazado",
    "standby": "En espera", "no_show": "No asistió", "checked_in": "Check-in",
    "sin_acreditacion": "Sin acreditación",
}
STAGE_LABELS = {
    "previa": "Previa", "avanzada": "Montaje avanzada",
    "evento": "Evento", "desmontaje": "Desmontaje",
}
EDU_LABELS = {
    "primaria": "Primaria", "secundaria": "Secundaria", "tecnico": "Técnico",
    "tecnologo": "Tecnólogo", "universitario": "Universitario",
    "postgrado": "Postgrado",
}
INCIDENT_LABELS = {
    "doble_turno": "Doble turno", "llegada_tarde": "Llegada tarde",
    "salida_anticipada": "Salida anticipada", "incumplimiento": "Incumplimiento",
    "llamado_atencion": "Llamado de atención", "observacion": "Observación",
    "otro": "Otro", "veto": "Veto",
}


class ExportCancelled(Exception):
    """El cliente canceló la descarga (conexión cerrada) antes de terminar."""


# ------------------------------------------------------------------
# Helpers de escritura
# ------------------------------------------------------------------

def _now_bogota() -> datetime:
    return datetime.now(COLOMBIA_TZ)


def now_colombia() -> datetime:
    """Fecha/hora actual de Colombia (pública: la usa el router)."""
    return _now_bogota()


def _safe_text(value):
    """Neutraliza inyección de fórmulas (OWASP CSV/Excel injection).

    openpyxl interpreta strings que inician con '=' como fórmulas; los
    prefijos +, -, @ y tab/CR también son riesgosos en Excel.
    """
    if value is None:
        return None
    s = str(value)
    if s[:1] in ("=", "+", "-", "@", "\t", "\r"):
        return "'" + s
    return s


def _ensure_text(value):
    """Garantiza escritura como texto (documentos/teléfonos)."""
    return None if value is None else str(value)


def _naive(dt):
    """openpyxl no soporta datetimes con tzinfo: normaliza a naive."""
    if dt is None:
        return None
    if getattr(dt, "tzinfo", None) is not None:
        return dt.replace(tzinfo=None)
    return dt


def _si_no(value) -> str:
    return "Sí" if value else "No"


def _combined_state(u: User, op) -> str:
    """Mismo criterio del directorio/detalle: veto > bloqueo > pendiente."""
    if op is not None and op.is_banned:
        return "Vetado"
    if not u.is_active:
        return "Bloqueado"
    if not u.is_approved:
        return "Pendiente de aprobación"
    return "Activo"


def _rut_state(op) -> str:
    if op is None:
        return "—"
    if op.rut_path:
        return "Cargado"
    days = op.rut_days_remaining  # property: None sin plazo activo
    if days is not None:
        return f"Pendiente ({days} días)"
    return "No cargado"


def _add_sheet(wb: Workbook, title: str, headers: list, first: bool = False):
    """Crea la hoja: fila 1 = título (placeholder), fila 2 = encabezados."""
    ws = wb.active if first else wb.create_sheet(title=title)
    if first:
        ws.title = title
    ws.append([title])
    ws.append([_safe_text(h) for h in headers])
    for cell in ws[2]:
        cell.font = HEADER_FONT
        cell.fill = HEADER_FILL
        cell.alignment = HEADER_ALIGN
    ws.freeze_panes = "A3"
    for i, h in enumerate(headers, start=1):
        ws.column_dimensions[get_column_letter(i)].width = max(12, min(38, int(len(str(h)) * 1.2) + 4))
    return ws


def _finish_sheet(ws, title: str, total: int, stamp: str):
    ws["A1"] = f"{title} — Generado: {stamp} — {total} registro(s)"
    ws["A1"].font = TITLE_FONT


def _fmt_row(ws, text_cols=(), date_cols=(), datetime_cols=(), money_cols=()):
    """Aplica formatos de celda a la última fila escrita."""
    r = ws.max_row
    for c in text_cols:
        ws.cell(row=r, column=c).number_format = TEXT_FMT
    for c in date_cols:
        ws.cell(row=r, column=c).number_format = DATE_FMT
    for c in datetime_cols:
        ws.cell(row=r, column=c).number_format = DATETIME_FMT
    for c in money_cols:
        ws.cell(row=r, column=c).number_format = MONEY_FMT


def _dump(wb: Workbook) -> bytes:
    buf = io.BytesIO()
    wb.save(buf)
    return buf.getvalue()


# ------------------------------------------------------------------
# Consultas por lotes + prefetch (sin N+1)
# ------------------------------------------------------------------

async def _batched(db: AsyncSession, stmt, cancel_check):
    """Itera el statement por lotes offset/limit, comprobando cancelación.

    ``stmt`` DEBE traer order_by determinista para que la paginación por
    offset sea estable.
    """
    skip = 0
    while True:
        await cancel_check()
        rows = (await db.execute(stmt.offset(skip).limit(BATCH_SIZE))).all()
        if not rows:
            return
        for row in rows:
            yield row
        if len(rows) < BATCH_SIZE:
            return
        skip += BATCH_SIZE


async def _roles_map(db: AsyncSession) -> dict:
    rows = await db.execute(select(Role.id, Role.name))
    return {rid: name for rid, name in rows.all()}


async def _user_names(db: AsyncSession, cancel_check) -> dict:
    """{user_id: 'Nombre Apellido'} — grabadores/evaluadores/vetadores."""
    out = {}
    stmt = select(User.id, User.first_name, User.last_name).order_by(User.created_at)
    async for uid, fn, ln in _batched(db, stmt, cancel_check):
        out[uid] = f"{fn} {ln}".strip()
    return out


async def _operator_labels(db: AsyncSession, cancel_check) -> dict:
    """{operator_id: (documento, nombre)} — para hojas de relaciones."""
    out = {}
    stmt = (
        select(Operator.id, User.document_number, User.first_name, User.last_name)
        .join(User, Operator.user_id == User.id)
        .order_by(Operator.created_at)
    )
    async for oid, doc, fn, ln in _batched(db, stmt, cancel_check):
        out[oid] = (doc or "s/d", f"{fn} {ln}".strip())
    return out


async def _jornada_dates(db: AsyncSession) -> dict:
    """{jornada_id: date} — tabla pequeña, una sola consulta."""
    rows = await db.execute(select(EventJornada.id, EventJornada.fecha))
    return {jid: (f.date() if f else None) for jid, f in rows.all()}


def _exp_role_names(op, roles: dict) -> str:
    if op is None or not op.experience_roles:
        return ""
    try:
        ids = json.loads(op.experience_roles)
    except (ValueError, TypeError):
        return ""
    return ", ".join(roles[i] for i in ids if i in roles)


# ------------------------------------------------------------------
# Modalidad BÁSICA — 1 hoja
# ------------------------------------------------------------------

BASIC_HEADERS = [
    "Nombre completo", "Tipo documento", "Número documento", "Teléfono",
    "WhatsApp", "Email", "Ciudad", "Estado", "Rol", "EPS", "Fecha registro",
]


async def generate_basic_export(db: AsyncSession, cancel_check) -> tuple[bytes, int]:
    """Excel básico: todos los operadores (sin paginación), 1 hoja."""
    stamp = _now_bogota().strftime("%d/%m/%Y %H:%M")
    roles = await _roles_map(db)
    wb = Workbook()
    ws = _add_sheet(wb, "Operadores", BASIC_HEADERS, first=True)

    stmt = (
        select(User, Operator, EPS, PensionFund)
        .outerjoin(Operator, Operator.user_id == User.id)
        .outerjoin(EPS, Operator.eps_id == EPS.id)
        .outerjoin(PensionFund, Operator.pension_fund_id == PensionFund.id)
        .where(User.user_type == "operator")
        .order_by(User.document_number.asc().nullslast(), User.created_at.asc())
    )
    total = 0
    async for u, op, eps, pf in _batched(db, stmt, cancel_check):
        ws.append([
            _safe_text(f"{u.first_name} {u.last_name}".strip()),
            _ensure_text(u.document_type),
            _ensure_text(u.document_number),
            _ensure_text(u.phone),
            _ensure_text(op.whatsapp if op else None),
            _safe_text(u.email),
            _safe_text(op.city if op else None),
            _combined_state(u, op),
            _safe_text(roles.get(u.role_id) if u.role_id else None),
            _safe_text(eps.name if eps else None),
            u.created_at.date() if u.created_at else None,
        ])
        _fmt_row(ws, text_cols=(3, 4, 5), date_cols=(11,))
        total += 1

    _finish_sheet(ws, "Operadores", total, stamp)
    return _dump(wb), total


# ------------------------------------------------------------------
# Modalidad COMPLETA — 7 hojas
# ------------------------------------------------------------------

FULL_OP_HEADERS = [
    "Nombre", "Apellido", "Tipo documento", "Número documento",
    "Fecha nacimiento", "Género", "RH", "Teléfono", "WhatsApp", "Email",
    "Dirección", "Ciudad", "Localidad", "Contacto emergencia",
    "Tel. emergencia", "Nivel educativo", "Roles con experiencia",
    "Exp. protocolo", "Tamaño eventos", "Talla camisa", "Talla chaqueta",
    "EPS", "Fondo pensión", "Estado", "Aprobado", "Cuenta activa",
    "Vetado", "Verificado", "Solo evento", "Background check", "RUT",
    "Tiene foto", "Cédula frente", "Cédula dorso", "Calificación",
    "Total eventos", "Notas", "Fecha registro", "Último login",
]


async def _sheet_operadores(db, wb, cancel_check, roles, stamp) -> int:
    ws = _add_sheet(wb, "Operadores", FULL_OP_HEADERS, first=True)
    stmt = (
        select(User, Operator, EPS, PensionFund)
        .outerjoin(Operator, Operator.user_id == User.id)
        .outerjoin(EPS, Operator.eps_id == EPS.id)
        .outerjoin(PensionFund, Operator.pension_fund_id == PensionFund.id)
        .where(User.user_type == "operator")
        .order_by(User.document_number.asc().nullslast(), User.created_at.asc())
    )
    total = 0
    async for u, op, eps, pf in _batched(db, stmt, cancel_check):
        ws.append([
            _safe_text(u.first_name),
            _safe_text(u.last_name),
            _ensure_text(u.document_type),
            _ensure_text(u.document_number),
            op.birth_date if op else None,
            _safe_text(op.gender if op else None),
            _ensure_text(op.blood_type if op else None),
            _ensure_text(u.phone),
            _ensure_text(op.whatsapp if op else None),
            _safe_text(u.email),
            _safe_text(op.address if op else None),
            _safe_text(op.city if op else None),
            _safe_text(op.locality if op else None),
            _safe_text(op.emergency_contact_name if op else None),
            _ensure_text(op.emergency_contact_phone if op else None),
            EDU_LABELS.get(op.education_level, op.education_level) if op and op.education_level else None,
            _safe_text(_exp_role_names(op, roles)),
            ("—" if op is None or op.has_protocol_experience is None
             else _si_no(op.has_protocol_experience)),
            _safe_text(op.event_size_experience if op else None),
            _ensure_text(op.shirt_size if op else None),
            _ensure_text(op.jacket_size if op else None),
            _safe_text(eps.name if eps else None),
            _safe_text(pf.name if pf else None),
            _combined_state(u, op),
            _si_no(u.is_approved),
            _si_no(u.is_active),
            _si_no(op.is_banned) if op else "—",
            _si_no(u.is_verified),
            _si_no(op.event_only) if op else "—",
            _safe_text(op.background_check_status if op else None),
            _rut_state(op),
            _si_no(op.photo_path) if op else "—",
            _si_no(op.id_document_front_path) if op else "—",
            _si_no(op.id_document_back_path) if op else "—",
            op.rating_avg if op else None,
            op.total_events if op else None,
            _safe_text(op.notes if op else None),
            u.created_at.date() if u.created_at else None,
            _ensure_text(u.last_login),
        ])
        _fmt_row(
            ws,
            text_cols=(3, 4, 7, 8, 9, 15, 20, 21),
            date_cols=(5, 39),
            money_cols=(),
        )
        total += 1
    _finish_sheet(ws, "Operadores", total, stamp)
    return total


# ------------------------------------------------------------------
# Hojas de relaciones (una fila por registro asociado)
# ------------------------------------------------------------------

PART_HEADERS = [
    "Documento", "Operador", "Evento", "Fecha evento", "Jornada", "Etapa",
    "Estado", "Rol", "Tarifa", "Programado por", "Admitido por",
    "No. camisa", "No. chaqueta", "No. gorra", "Invitado el", "Confirmado el",
]


async def _sheet_participaciones(db, wb, cancel_check, op_labels, jornadas, roles, stamp) -> int:
    ws = _add_sheet(wb, "Participaciones", PART_HEADERS)
    stmt = (
        select(EventAssignment, Event)
        .join(Event, EventAssignment.event_id == Event.id)
        .order_by(EventAssignment.operator_id, Event.start_date.desc(),
                  EventAssignment.created_at)
    )
    total = 0
    async for a, ev in _batched(db, stmt, cancel_check):
        doc, name = op_labels.get(a.operator_id, ("s/d", ""))
        ws.append([
            _ensure_text(doc),
            _safe_text(name),
            _safe_text(ev.name),
            ev.start_date.date() if ev.start_date else None,
            jornadas.get(a.jornada_id) if a.jornada_id else None,
            STAGE_LABELS.get(a.stage, a.stage),
            ASSIGN_STATUS.get(a.status, a.status),
            _safe_text(roles.get(a.role_id) if a.role_id else None),
            a.rate_applied if a.rate_applied is not None else None,
            _safe_text(a.programmed_by),
            _safe_text(a.admitted_by),
            _ensure_text(a.shirt_number),
            _ensure_text(a.jacket_number),
            _ensure_text(a.cap_number),
            _naive(a.invited_at),
            _naive(a.confirmed_at),
        ])
        _fmt_row(ws, text_cols=(1, 12, 13, 14), date_cols=(4, 5),
                 datetime_cols=(15, 16), money_cols=(9,))
        total += 1
    _finish_sheet(ws, "Participaciones", total, stamp)
    return total


INCIDENT_HEADERS = [
    "Documento", "Operador", "Evento", "Fecha evento", "Tipo", "Es veto",
    "Descripción", "Registrado por", "Fecha registro",
]


async def _sheet_novedades(db, wb, cancel_check, op_labels, user_names, stamp) -> int:
    ws = _add_sheet(wb, "Novedades", INCIDENT_HEADERS)
    stmt = (
        select(OperatorIncident, Event)
        .join(Event, OperatorIncident.event_id == Event.id)
        .order_by(OperatorIncident.operator_id, OperatorIncident.created_at)
    )
    total = 0
    async for inc, ev in _batched(db, stmt, cancel_check):
        doc, name = op_labels.get(inc.operator_id, ("s/d", ""))
        ws.append([
            _ensure_text(doc),
            _safe_text(name),
            _safe_text(ev.name),
            ev.start_date.date() if ev.start_date else None,
            INCIDENT_LABELS.get(inc.incident_type, inc.incident_type),
            _si_no(inc.is_veto),
            _safe_text(inc.description),
            _safe_text(user_names.get(inc.recorded_by)),
            _naive(inc.created_at),
        ])
        _fmt_row(ws, text_cols=(1,), date_cols=(4,), datetime_cols=(9,))
        total += 1
    _finish_sheet(ws, "Novedades", total, stamp)
    return total


BAN_HEADERS = [
    "Documento", "Operador", "Motivo", "Observaciones", "Estado",
    "Vetado por", "Fecha veto", "Reactivado por", "Fecha reactivación",
    "Motivo reactivación",
]


async def _sheet_vetos(db, wb, cancel_check, op_labels, user_names, stamp) -> int:
    ws = _add_sheet(wb, "Vetos", BAN_HEADERS)
    stmt = select(OperatorBan).order_by(OperatorBan.operator_id, OperatorBan.created_at)
    total = 0
    # select de UNA sola entidad → cada Row trae un solo elemento: (b,)
    async for (b,) in _batched(db, stmt, cancel_check):
        doc, name = op_labels.get(b.operator_id, ("s/d", ""))
        ws.append([
            _ensure_text(doc),
            _safe_text(name),
            _safe_text(b.reason),
            _safe_text(b.observations),
            "Activo" if b.is_active else "Reactivado",
            _safe_text(user_names.get(b.banned_by)),
            _naive(b.created_at),
            _safe_text(user_names.get(b.unbanned_by)),
            _naive(b.unbanned_at),
            _safe_text(b.unban_reason),
        ])
        _fmt_row(ws, text_cols=(1,), datetime_cols=(7, 9))
        total += 1
    _finish_sheet(ws, "Vetos", total, stamp)
    return total


EVAL_HEADERS = [
    "Documento", "Operador", "Evento", "Puntualidad", "Desempeño",
    "Presentación", "Actitud", "Promedio", "Contrataría de nuevo",
    "Comentarios", "Evaluador", "Fecha",
]


async def _sheet_evaluaciones(db, wb, cancel_check, op_labels, user_names, stamp) -> int:
    ws = _add_sheet(wb, "Evaluaciones", EVAL_HEADERS)
    stmt = (
        select(Evaluation, Event)
        .join(Event, Evaluation.event_id == Event.id)
        .order_by(Evaluation.operator_id, Evaluation.created_at)
    )
    total = 0
    async for e, ev in _batched(db, stmt, cancel_check):
        doc, name = op_labels.get(e.operator_id, ("s/d", ""))
        ws.append([
            _ensure_text(doc),
            _safe_text(name),
            _safe_text(ev.name),
            e.punctuality_score,
            e.performance_score,
            e.appearance_score,
            e.attitude_score,
            e.overall_score,
            _si_no(e.would_hire_again),
            _safe_text(e.comments),
            _safe_text(user_names.get(e.evaluated_by)),
            _naive(e.created_at),
        ])
        _fmt_row(ws, text_cols=(1,), datetime_cols=(12,))
        total += 1
    _finish_sheet(ws, "Evaluaciones", total, stamp)
    return total


PAY_HEADERS = [
    "Documento", "Operador", "Evento", "Rol", "Monto", "Estado",
    "Factura", "Firmado el", "Pagado el",
]


async def _sheet_pagos(db, wb, cancel_check, op_labels, stamp) -> int:
    ws = _add_sheet(wb, "Pagos", PAY_HEADERS)
    stmt = (
        select(PayrollRecord, Event)
        .join(Event, PayrollRecord.event_id == Event.id)
        .order_by(PayrollRecord.operator_id, PayrollRecord.created_at)
    )
    total = 0
    async for p, ev in _batched(db, stmt, cancel_check):
        doc, name = op_labels.get(p.operator_id, ("s/d", ""))
        ws.append([
            _ensure_text(doc),
            _safe_text(name),
            _safe_text(ev.name),
            _safe_text(p.role_name_snapshot),
            p.payment_amount,
            p.status,
            _ensure_text(p.invoice_number),
            _naive(p.signed_at),
            _naive(p.paid_at),
        ])
        _fmt_row(ws, text_cols=(1, 7), datetime_cols=(8, 9), money_cols=(5,))
        total += 1
    _finish_sheet(ws, "Pagos", total, stamp)
    return total


REF_HEADERS = [
    "Relación", "Documento", "Operador", "Código", "Detalle",
    "Código activo", "Fecha",
]


async def _sheet_referidos(db, wb, cancel_check, op_labels, stamp) -> int:
    ws = _add_sheet(wb, "Referidos", REF_HEADERS)
    # Como referido: se registró con el código de otro operador
    stmt = select(Referral).order_by(Referral.referred_operator_id)
    total = 0
    # select de UNA sola entidad → cada Row trae un solo elemento: (r,)
    async for (r,) in _batched(db, stmt, cancel_check):
        doc, name = op_labels.get(r.referred_operator_id, ("s/d", ""))
        _, ref_name = op_labels.get(r.referrer_operator_id, ("", ""))
        ws.append([
            "Referido (se registró con código)",
            _ensure_text(doc),
            _safe_text(name),
            _ensure_text(r.code_used),
            _safe_text(f"Referente: {ref_name}" if ref_name else None),
            "—",
            _naive(r.registered_at),
        ])
        _fmt_row(ws, text_cols=(2, 4), datetime_cols=(7,))
        total += 1
    # Como referente: tiene su propio código
    stmt2 = select(ReferralCode).order_by(ReferralCode.operator_id)
    async for (c,) in _batched(db, stmt2, cancel_check):
        doc, name = op_labels.get(c.operator_id, ("s/d", ""))
        ws.append([
            "Referente (tiene código)",
            _ensure_text(doc),
            _safe_text(name),
            _ensure_text(c.code),
            "Código propio para compartir",
            _si_no(c.is_active),
            _naive(c.created_at),
        ])
        _fmt_row(ws, text_cols=(2, 4), datetime_cols=(7,))
        total += 1
    _finish_sheet(ws, "Referidos", total, stamp)
    return total


async def generate_full_export(db: AsyncSession, cancel_check) -> tuple[bytes, int]:
    """Excel completo: 7 hojas con TODO el perfil y sus relaciones."""
    stamp = _now_bogota().strftime("%d/%m/%Y %H:%M")
    roles = await _roles_map(db)
    user_names = await _user_names(db, cancel_check)
    op_labels = await _operator_labels(db, cancel_check)
    jornadas = await _jornada_dates(db)

    wb = Workbook()
    total_ops = await _sheet_operadores(db, wb, cancel_check, roles, stamp)
    await _sheet_participaciones(db, wb, cancel_check, op_labels, jornadas, roles, stamp)
    await _sheet_novedades(db, wb, cancel_check, op_labels, user_names, stamp)
    await _sheet_vetos(db, wb, cancel_check, op_labels, user_names, stamp)
    await _sheet_evaluaciones(db, wb, cancel_check, op_labels, user_names, stamp)
    await _sheet_pagos(db, wb, cancel_check, op_labels, stamp)
    await _sheet_referidos(db, wb, cancel_check, op_labels, stamp)
    return _dump(wb), total_ops
