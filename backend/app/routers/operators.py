import io
import json
import uuid
from typing import Optional
from fastapi import APIRouter, Depends, HTTPException, Request, status, UploadFile, File, Query
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.database import get_db
from app.models.users import User
from app.models.operators import Operator
from app.models.roles import Role
from app.schemas.operators import OperatorResponse, OperatorListResponse, OperatorAdminUpdateRequest
from app.services.operators import (
    get_operators, get_operator, update_operator, delete_operator, 
    upload_operator_photo, block_operator, unblock_operator, search_blocked_documents
)
from app.services.photos import save_operator_photo_bytes, delete_operator_photos
from app.services.documents import delete_rut_pdf, delete_id_document_photos, save_rut_pdf_bytes
from app.models.audit import AuditLog
from app.dependencies.auth import get_current_active_user, require_superadmin_or_admin, require_superadmin
from app.dependencies.rate_limit import limiter

router = APIRouter(prefix="/api/operators", tags=["Operators"])


# --- Dashboard Stats ---

@router.get("/dashboard/stats")
async def dashboard_stats(
    current_user: User = Depends(require_superadmin_or_admin),
    db: AsyncSession = Depends(get_db),
):
    """Get dashboard statistics: active events, total operators, operators grouped by role."""
    from app.models.events import Event
    from app.models.roles import Role
    from sqlalchemy import func
    import json as json_mod

    active_events_result = await db.execute(
        select(func.count()).select_from(Event).where(
            Event.status.in_(["published", "in_progress"])
        )
    )
    active_events = active_events_result.scalar() or 0

    total_ops_result = await db.execute(
        select(func.count()).select_from(Operator).join(User, Operator.user_id == User.id).where(User.is_active == True)
    )
    total_operators = total_ops_result.scalar() or 0

    roles_result = await db.execute(select(Role).order_by(Role.name))
    roles = roles_result.scalars().all()

    ops_result = await db.execute(
        select(Operator, User).join(User, Operator.user_id == User.id).where(User.is_active == True)
    )
    all_operators = ops_result.all()

    sin_experiencia = []
    for op, user in all_operators:
        has_role = False
        if op.experience_roles:
            try:
                exp_roles = json_mod.loads(op.experience_roles)
                if exp_roles:
                    has_role = True
            except (json_mod.JSONDecodeError, TypeError):
                pass
        if not has_role:
            sin_experiencia.append({
                "id": str(user.id),
                "name": f"{user.first_name} {user.last_name}",
                "phone": user.phone or "",
                "city": op.city or "",
                "photo_thumbnail_path": op.photo_thumbnail_path or None,
            })

    operators_by_role = []
    for role in roles:
        members = []
        for op, user in all_operators:
            if op.experience_roles:
                try:
                    exp_roles = json_mod.loads(op.experience_roles)
                    if str(role.id) in exp_roles:
                        members.append({
                            "id": str(user.id),
                            "name": f"{user.first_name} {user.last_name}",
                            "phone": user.phone or "",
                            "city": op.city or "",
                            "photo_thumbnail_path": op.photo_thumbnail_path or None,
                        })
                except (json_mod.JSONDecodeError, TypeError):
                    pass
        operators_by_role.append({
            "role_id": str(role.id),
            "role_name": role.name,
            "role_slug": role.slug,
            "count": len(members),
            "members": members,
        })

    return {
        "active_events": active_events,
        "total_operators": total_operators,
        "operators_by_role": operators_by_role,
        "sin_experiencia": sin_experiencia,
    }


# --- Operator Self-Service Profile (MUST be before /{user_id}) ---

@router.get("/me/profile")
async def get_my_profile(
    current_user: User = Depends(get_current_active_user),
    db: AsyncSession = Depends(get_db),
):
    """Get current operator's own profile."""
    result = await db.execute(
        select(Operator).where(Operator.user_id == current_user.id)
    )
    operator = result.scalar_one_or_none()
    return {
        "email": current_user.email,
        "user": {
            "first_name": current_user.first_name,
            "last_name": current_user.last_name,
            "document_type": current_user.document_type,
            "document_number": current_user.document_number,
            "phone": current_user.phone,
        },
        "operator": {
            "eps_id": str(operator.eps_id) if operator and operator.eps_id else None,
            "pension_fund_id": str(operator.pension_fund_id) if operator and operator.pension_fund_id else None,
            "city": operator.city if operator else None,
            "address": operator.address if operator else None,
            "locality": operator.locality if operator else None,
            "whatsapp": operator.whatsapp if operator else None,
            "blood_type": operator.blood_type if operator else None,
            "emergency_contact_name": operator.emergency_contact_name if operator else None,
            "emergency_contact_phone": operator.emergency_contact_phone if operator else None,
            "has_protocol_experience": operator.has_protocol_experience if operator else None,
            "event_size_experience": operator.event_size_experience if operator else None,
            "shirt_size": operator.shirt_size if operator else None,
            "jacket_size": operator.jacket_size if operator else None,
            "experience_roles": operator.experience_roles if operator else None,
            "photo_path": operator.photo_path if operator else None,
            "photo_thumbnail_path": operator.photo_thumbnail_path if operator else None,
            # Estado del RUT (registro opcional con plazo de 15 días)
            "rut_path": operator.rut_path if operator else None,
            "has_rut": bool(operator.rut_path) if operator else False,
            "rut_deadline_at": str(operator.rut_deadline_at) if operator and operator.rut_deadline_at else None,
            "rut_days_remaining": operator.rut_days_remaining if operator else None,
        } if operator else {},
    }


@router.put("/me/profile")
async def update_my_profile(
    update_data: dict,
    current_user: User = Depends(get_current_active_user),
    db: AsyncSession = Depends(get_db),
):
    """Update current operator's own profile."""
    if "phone" in update_data and update_data["phone"]:
        current_user.phone = update_data["phone"]

    result = await db.execute(
        select(Operator).where(Operator.user_id == current_user.id)
    )
    operator = result.scalar_one_or_none()
    if not operator:
        operator = Operator(user_id=current_user.id)
        db.add(operator)
        await db.flush()

    field_map = [
        "eps_id", "pension_fund_id", "city", "address", "locality", "whatsapp",
        "blood_type", "emergency_contact_name", "emergency_contact_phone",
        "has_protocol_experience", "event_size_experience",
        "shirt_size", "jacket_size",
    ]
    for field in field_map:
        if field in update_data and update_data[field] is not None:
            val = update_data[field]
            if field in ("eps_id", "pension_fund_id") and val:
                val = uuid.UUID(val)
            if field == "has_protocol_experience":
                val = val == "true" if isinstance(val, str) else bool(val)
            setattr(operator, field, val)

    if "experience_roles" in update_data and update_data["experience_roles"]:
        roles = update_data["experience_roles"]
        # Security: filtrar roles event-only (no permitidos en perfil de operador).
        valid_roles = await db.execute(
            select(Role.id).where(
                Role.id.in_([uuid.UUID(str(r)) for r in roles]),
                Role.is_event_only == False,
                Role.is_active == True,
            )
        )
        valid_ids = [str(r) for r in valid_roles.scalars().all()]
        if len(valid_ids) != len(roles):
            raise HTTPException(
                status_code=400,
                detail="Uno o más roles seleccionados no son válidos",
            )
        operator.experience_roles = json.dumps(valid_ids)

    await db.commit()
    return {"message": "Perfil actualizado correctamente"}


@router.post("/me/rut")
async def upload_my_rut(
    rut: UploadFile = File(...),
    current_user: User = Depends(get_current_active_user),
    db: AsyncSession = Depends(get_db),
):
    """Self-service RUT upload from the operator's own profile.

    Para operadores que se registraron sin RUT (ahora opcional): valida,
    comprime y guarda el PDF; al subirlo se limpia el plazo
    (rut_deadline_at) y se desbloquea la asignación a eventos.
    """
    from app.config import settings

    if current_user.user_type != "operator":
        raise HTTPException(status_code=403, detail="Solo los operadores pueden subir su RUT")

    result = await db.execute(
        select(Operator).where(Operator.user_id == current_user.id)
    )
    operator = result.scalar_one_or_none()
    if not operator:
        raise HTTPException(status_code=404, detail="Perfil de operador no encontrado")

    # Validación básica (el servicio re-valida magic bytes + comprime)
    rut.file.seek(0, 2)
    file_size = rut.file.tell()
    rut.file.seek(0)
    if file_size > settings.RUT_MAX_SIZE_MB * 1024 * 1024:
        raise HTTPException(
            status_code=400,
            detail=f"Archivo muy grande. Máximo {settings.RUT_MAX_SIZE_MB}MB.",
        )
    if rut.content_type not in ("application/pdf",):
        raise HTTPException(status_code=400, detail="Formato inválido. El RUT debe ser un archivo PDF.")

    try:
        contents = await rut.read()
        delete_rut_pdf(operator.rut_path)  # borrar archivo anterior si existía
        operator.rut_path = save_rut_pdf_bytes(contents, current_user.id)
        operator.rut_deadline_at = None  # RUT cargado: el plazo deja de aplicar
        await db.commit()
    except HTTPException:
        raise
    except Exception as e:
        raise HTTPException(status_code=500, detail=f"Error procesando el RUT: {str(e)}")

    return {
        "message": "RUT actualizado correctamente",
        "rut_path": operator.rut_path,
        "has_rut": True,
        "rut_days_remaining": None,
    }


# --- Pending approvals (superadmin/admin) ---

@router.get("/pending")
async def list_pending_approvals(
    current_user: User = Depends(require_superadmin_or_admin),
    db: AsyncSession = Depends(get_db),
):
    """Lista operadores pendientes de aprobación (is_approved=False).

    Devuelve el perfil COMPLETO del registro —datos personales, ubicación,
    contacto, contacto de emergencia, seguridad social (EPS/pensión),
    perfil profesional (educación, roles con experiencia, protocolo),
    tallas, referido y rutas de documentos— para que el admin pueda
    revisar TODA la solicitud antes de aprobar/rechazar.
    """
    from sqlalchemy.orm import selectinload
    from app.models.referrals import Referral

    result = await db.execute(
        select(Operator, User)
        .join(User, Operator.user_id == User.id)
        .options(
            selectinload(Operator.eps),
            selectinload(Operator.pension_fund),
        )
        .where(
            User.is_approved == False,
            User.is_active == True,
            User.user_type == "operator",
        )
        .order_by(User.created_at.desc())
    )
    rows = result.all()

    # experience_roles guarda IDs → traducir a nombres legibles
    role_rows = await db.execute(select(Role))
    roles_by_id = {str(r.id): r.name for r in role_rows.scalars().all()}

    def _role_names(raw_ids):
        try:
            ids = json.loads(raw_ids) if raw_ids else []
        except (ValueError, TypeError):
            ids = []
        return [roles_by_id[i] for i in ids if i in roles_by_id]

    # Referidos: {operator_id referido → (código usado, nombre del referente)}
    ref_map: dict = {}
    if rows:
        ref_rows = await db.execute(
            select(
                Referral.referred_operator_id,
                Referral.code_used,
                User.first_name,
                User.last_name,
            )
            .join(Operator, Referral.referrer_operator_id == Operator.id)
            .join(User, Operator.user_id == User.id)
            .where(Referral.referred_operator_id.in_([op.id for op, _ in rows]))
        )
        for ref_op_id, code, fn, ln in ref_rows.all():
            ref_map[str(ref_op_id)] = {"code": code, "referrer_name": f"{fn} {ln}".strip()}

    items = []
    for op, u in rows:
        ref = ref_map.get(str(op.id))
        items.append({
            "user_id": str(u.id),
            "operator_id": str(op.id),
            "full_name": f"{u.first_name} {u.last_name}",
            "email": u.email,
            "document_type": u.document_type,
            "document_number": u.document_number,
            "phone": u.phone,
            # Documentos (revisión visual)
            "photo_path": op.photo_path,
            "photo_thumbnail_path": op.photo_thumbnail_path,
            "rut_path": op.rut_path,
            "rut_days_remaining": op.rut_days_remaining,
            "id_document_front_path": op.id_document_front_path,
            "id_document_back_path": op.id_document_back_path,
            # [REVISIÓN COMPLETA] perfil del registro
            "birth_date": str(op.birth_date) if op.birth_date else None,
            "gender": op.gender,
            "blood_type": op.blood_type,
            "address": op.address,
            "city": op.city,
            "locality": op.locality,
            "whatsapp": op.whatsapp,
            "education_level": op.education_level,
            "shirt_size": op.shirt_size,
            "jacket_size": op.jacket_size,
            "has_protocol_experience": op.has_protocol_experience,
            "event_size_experience": op.event_size_experience,
            "emergency_contact_name": op.emergency_contact_name,
            "emergency_contact_phone": op.emergency_contact_phone,
            "eps_name": op.eps.name if op.eps else None,
            "pension_fund_name": op.pension_fund.name if op.pension_fund else None,
            "experience_role_names": _role_names(op.experience_roles),
            "referral_code": ref["code"] if ref else None,
            "referrer_name": ref["referrer_name"] if ref else None,
            "created_at": str(u.created_at) if u.created_at else None,
        })
    return {"items": items, "total": len(items)}


@router.get("/pending/count")
async def count_pending_approvals(
    current_user: User = Depends(require_superadmin_or_admin),
    db: AsyncSession = Depends(get_db),
) -> dict:
    """Contador liviano de pendientes para el badge de la pestaña.

    Solo un COUNT en BD (sin perfiles/documentos): la página de operadores lo
    consulta al cargar y cada 60s — traer el listado completo para un número
    era desperdicio. Misma regla de permisos que /pending.
    """
    from sqlalchemy import func

    result = await db.execute(
        select(func.count())
        .select_from(User)
        .where(
            User.is_approved == False,  # noqa: E712
            User.is_active == True,  # noqa: E712
            User.user_type == "operator",
        )
    )
    return {"total": result.scalar() or 0}


@router.post("/{user_id}/approve")
async def approve_operator(
    user_id: uuid.UUID,
    current_user: User = Depends(require_superadmin_or_admin),
    db: AsyncSession = Depends(get_db),
):
    """Aprueba un operador pendiente (is_approved=False → True)."""
    result = await db.execute(select(User).where(User.id == user_id))
    user = result.scalar_one_or_none()
    if not user:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Usuario no encontrado")
    if user.user_type != "operator":
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail="Solo se pueden aprobar operadores")
    if user.is_approved:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail="El operador ya está aprobado")

    user.is_approved = True

    audit = AuditLog(
        user_id=current_user.id,
        action="approve_operator",
        resource_type="user",
        resource_id=user.id,
        details=f"Operador aprobado: {user.first_name} {user.last_name}",
    )
    db.add(audit)
    await db.commit()

    return {"message": "Operador aprobado exitosamente"}


@router.post("/{user_id}/reject")
async def reject_operator(
    user_id: uuid.UUID,
    request: dict = None,
    current_user: User = Depends(require_superadmin_or_admin),
    db: AsyncSession = Depends(get_db),
):
    """Rechaza un operador pendiente — desactiva la cuenta + limpia archivos + auditoría.

    Body opcional: { "reason": "motivo del rechazo" }
    """
    result = await db.execute(select(User).where(User.id == user_id))
    user = result.scalar_one_or_none()
    if not user:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Usuario no encontrado")
    if user.user_type != "operator":
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail="Solo se pueden rechazar operadores")
    if user.is_approved:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail="El operador ya está aprobado")

    reason = (request or {}).get("reason", "Rechazado por administrador")

    # Obtener perfil para limpiar archivos
    op_result = await db.execute(select(Operator).where(Operator.user_id == user_id))
    operator = op_result.scalar_one_or_none()
    if operator:
        delete_operator_photos(operator.photo_path, operator.photo_thumbnail_path)
        delete_rut_pdf(operator.rut_path)
        delete_id_document_photos(operator.id_document_front_path, operator.id_document_back_path)
        operator.photo_path = None
        operator.photo_thumbnail_path = None
        operator.rut_path = None
        operator.id_document_front_path = None
        operator.id_document_back_path = None

    # Soft delete
    user.is_active = False

    audit = AuditLog(
        user_id=current_user.id,
        action="reject_operator",
        resource_type="user",
        resource_id=user.id,
        details=f"Operador rechazado: {user.first_name} {user.last_name}. Motivo: {reason}",
    )
    db.add(audit)
    await db.commit()

    return {"message": "Operador rechazado exitosamente"}


# --- Admin endpoints ---

@router.get("/blocked/search")
async def search_blocked(
    search: Optional[str] = Query(None, min_length=1),
    current_user: User = Depends(require_superadmin_or_admin),
    db: AsyncSession = Depends(get_db),
):
    """Search blocked documents."""
    results = await search_blocked_documents(db, search=search)
    return {"items": results, "total": len(results)}


@router.get("/search")
async def search_operators_for_staff(
    q: str = Query(..., min_length=2, description="Buscar por nombre o cédula"),
    limit: int = Query(10, ge=1, le=50),
    current_user: User = Depends(require_superadmin_or_admin),
    db: AsyncSession = Depends(get_db),
):
    """Busca operadores por nombre o cédula.

    Pensado para el buscador de la sección 'Personal del Sistema' al crear/editar
    eventos: permite asignar operadores (y usuarios checkin/intendencia) como
    checkin de un evento.
    Devuelve {user_id, full_name, document_number, photo}.
    """
    from sqlalchemy import or_, func as sql_func

    term = f"%{q.strip().lower()}%"
    result = await db.execute(
        select(User, Operator)
        .outerjoin(Operator, Operator.user_id == User.id)
        .where(
            User.user_type.in_(["operator", "checkin"]),
            User.is_active == True,
            or_(
                sql_func.lower(User.first_name).like(term),
                sql_func.lower(User.last_name).like(term),
                User.document_number.ilike(term),
            ),
        )
        .limit(limit)
    )
    rows = result.all()
    return {
        "items": [
            {
                "user_id": str(u.id),
                "full_name": f"{u.first_name} {u.last_name}",
                "document_number": u.document_number,
                "photo": op.photo_thumbnail_path if op else None,
            }
            for u, op in rows
        ],
        "total": len(rows),
    }


@router.get("/coordinators")
async def list_coordinators(
    current_user: User = Depends(require_superadmin_or_admin),
    db: AsyncSession = Depends(get_db),
):
    """Lista candidatos para coordinador de evento (selector de cupos).

    Devuelve operadores y coordinadores activos para poder asignarles cupos en
    crear/editar evento. Un operador común puede ser elegido como coordinador.

    Criterio (OR):
      - Operadores activos (user_type='operator') con perfil Operator.
      - Usuarios cuyo rol tiene hierarchy_level 1 (Coordinador General) o
        2 (Coordinador de área) con perfil Operator.

    Campos: operator_id, user_id, full_name, document_number, phone, user_type.
    Los coordinadores legacy (importados de Excel, sin FK) se manejan como
    texto libre en el frontend, no aparecen acá.
    """
    from sqlalchemy import or_

    result = await db.execute(
        select(Operator, User)
        .join(User, User.id == Operator.user_id)
        .outerjoin(Role, User.role_id == Role.id)
        .where(
            User.is_active == True,
            # [APROBACION] solo operadores aprobados pueden ser coordinadores:
            # un registrado pendiente de revisión no debe aparecer en el
            # selector de cupos.
            User.is_approved == True,
            or_(
                User.user_type == "operator",
                Role.hierarchy_level.in_([1, 2]),
            ),
        )
        .order_by(User.first_name, User.last_name)
    )
    rows = result.all()
    return {
        "items": [
            {
                "operator_id": str(op.id),
                "user_id": str(u.id),
                "full_name": f"{u.first_name} {u.last_name}",
                "document_number": u.document_number,
                "phone": u.phone,
                "user_type": u.user_type,
            }
            for op, u in rows
        ],
        "total": len(rows),
    }


@router.get("/", response_model=OperatorListResponse)
async def list_operators(
    skip: int = Query(0, ge=0),
    limit: int = Query(100, ge=1, le=1000),
    is_approved: Optional[bool] = Query(None),
    is_active: bool = Query(True),
    search: Optional[str] = Query(None, min_length=1),
    experience_role_id: Optional[str] = Query(None),
    role_level: Optional[str] = Query(None, description="Filtrar por nivel(es) jerárquicos de rol (csv, e.g. '1,2')"),
    city: Optional[str] = Query(None, description="Filtrar por ciudad del operador"),
    education_level: Optional[str] = Query(None, description="Filtrar por nivel educativo minimo"),
    exclude_event_id: Optional[str] = Query(None, description="Excluir operadores ya asignados a este evento"),
    exclude_stage: Optional[str] = Query(None, description="Con exclude_event_id: excluir solo los de esta etapa (permite doble turno)"),
    current_user: User = Depends(get_current_active_user),
    db: AsyncSession = Depends(get_db)
):
    """List all operators. Supports search, city filter, education level filter, and role filter."""
    # [ROL CONSULTA] puede listar operadores (solo lectura).
    if current_user.user_type not in ("superadmin", "owner", "admin", "consulta"):
        raise HTTPException(status_code=403, detail="Sin permisos")
    operators, total = await get_operators(
        db, skip, limit, is_approved, is_active,
        search=search, experience_role_id=experience_role_id,
        role_level=role_level,
        city=city, education_level=education_level,
        exclude_event_id=exclude_event_id,
        exclude_stage=exclude_stage,
    )
    return OperatorListResponse(items=operators, total=total)

@router.get("/{user_id}/evaluations")
async def get_operator_evaluations(
    user_id: uuid.UUID,
    skip: int = Query(0, ge=0, description="Número de registros a omitir"),
    limit: int = Query(10, ge=1, le=100, description="Máximo de registros a devolver"),
    current_user: User = Depends(get_current_active_user),
    db: AsyncSession = Depends(get_db),
):
    """Obtiene el historial de evaluaciones de un operador (paginado).

    Devuelve las evaluaciones que el operador ha recibido, con datos
    del evento, el evaluador y los puntajes. Ordenado por fecha descendente.

    Paginación vía skip/limit. El resumen agregado siempre se calcula sobre
    TODAS las evaluaciones (no solo la página actual).
    """
    from app.models.payroll import Evaluation
    from app.models.events import Event

    is_admin = current_user.user_type in ("superadmin", "owner", "admin")
    if not is_admin and current_user.id != user_id:
        raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail="Not enough permissions")

    # Obtener operator_id desde user_id
    op_result = await db.execute(select(Operator).where(Operator.user_id == user_id))
    operator = op_result.scalar_one_or_none()
    if not operator:
        return {"evaluations": [], "summary": None, "total": 0, "skip": skip, "limit": limit}

    # --- Resumen agregado (sobre TODAS las evaluaciones) ---
    from sqlalchemy import func as sa_func
    summary_result = await db.execute(
        select(
            sa_func.count(Evaluation.id),
            sa_func.avg(Evaluation.overall_score),
            sa_func.sum(sa_func.cast(Evaluation.would_hire_again, sa_func.Integer)),
        ).where(Evaluation.operator_id == operator.id)
    )
    total_evals, avg_score, would_hire_sum = summary_result.one()

    summary = None
    if total_evals and total_evals > 0:
        summary = {
            "total_evaluations": total_evals,
            "avg_overall": round(float(avg_score), 2) if avg_score else 0,
            "would_hire_rate": round((int(would_hire_sum or 0) / total_evals) * 100, 0),
        }

    # --- Evaluaciones paginadas ---
    result = await db.execute(
        select(Evaluation, Event, User)
        .join(Event, Evaluation.event_id == Event.id)
        .join(User, Evaluation.evaluated_by == User.id)
        .where(Evaluation.operator_id == operator.id)
        .order_by(Event.start_date.desc())
        .offset(skip)
        .limit(limit)
    )
    rows = result.all()

    evals = []
    for evl, ev, evaluator in rows:
        evals.append({
            "id": str(evl.id),
            "event_name": ev.name,
            "event_date": ev.start_date.isoformat() if ev.start_date else None,
            "evaluator_name": f"{evaluator.first_name} {evaluator.last_name}".strip(),
            "punctuality": evl.punctuality_score,
            "performance": evl.performance_score,
            "appearance": evl.appearance_score,
            "attitude": evl.attitude_score,
            "overall": evl.overall_score,
            "would_hire_again": evl.would_hire_again,
            "comments": evl.comments,
        })

    return {
        "evaluations": evals,
        "summary": summary,
        "total": int(total_evals or 0),
        "skip": skip,
        "limit": limit,
    }


@router.get("/{user_id}/events")
async def get_operator_event_history(
    user_id: uuid.UUID,
    skip: int = Query(0, ge=0, description="Número de participaciones a omitir"),
    limit: int = Query(10, ge=1, le=50, description="Máximo de participaciones a devolver"),
    current_user: User = Depends(get_current_active_user),
    db: AsyncSession = Depends(get_db),
):
    """Historial de participación de un operador en eventos.

    [SOLO CHECK-IN] Únicamente participaciones con estado 'checked_in'
    (el operador realmente asistió): invitaciones, confirmaciones sin
    asistencia, no_show y standby NO hacen parte del historial.
    Una fila por asignación (el doble turno genera una fila por etapa).
    Ordenado por fecha del evento descendente. Paginación vía skip/limit.
    Permisos: mismo criterio que el detalle del operador (staff con lectura,
    incluida consulta, o el propio operador).
    """
    from sqlalchemy import func as sa_func
    from app.models.events import EventAssignment, Event
    from app.models.roles import Role

    # [ROL CONSULTA] puede consultar (solo lectura), como en el detalle.
    is_admin = current_user.user_type in ("superadmin", "owner", "admin", "consulta")
    if not is_admin and current_user.id != user_id:
        raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail="Not enough permissions")

    # Obtener operator_id desde user_id (mismo patrón que evaluations).
    op_result = await db.execute(select(Operator).where(Operator.user_id == user_id))
    operator = op_result.scalar_one_or_none()
    if not operator:
        return {"events": [], "total": 0, "skip": skip, "limit": limit}

    # Total de participaciones con check-in (todas, no solo la página).
    total_result = await db.execute(
        select(sa_func.count(EventAssignment.id)).where(
            EventAssignment.operator_id == operator.id,
            EventAssignment.status == "checked_in",
        )
    )
    total = int(total_result.scalar() or 0)

    # Participaciones paginadas, ordenadas por fecha del evento desc.
    result = await db.execute(
        select(EventAssignment, Event, Role)
        .join(Event, EventAssignment.event_id == Event.id)
        .outerjoin(Role, EventAssignment.role_id == Role.id)
        .where(
            EventAssignment.operator_id == operator.id,
            EventAssignment.status == "checked_in",
        )
        .order_by(Event.start_date.desc(), EventAssignment.created_at.desc())
        .offset(skip)
        .limit(limit)
    )
    rows = result.all()

    stage_labels = {
        "previa": "Previa",
        "avanzada": "Montaje avanzada",
        "evento": "Evento",
        "desmontaje": "Desmontaje",
    }
    events = []
    for assignment, event, role in rows:
        events.append({
            "assignment_id": str(assignment.id),
            "event_id": str(event.id),
            "event_name": event.name,
            "event_date": event.start_date.isoformat() if event.start_date else None,
            "event_city": event.city,
            "event_status": event.status,
            "role_name": role.name if role else None,
            "stage": assignment.stage,
            "stage_label": stage_labels.get(assignment.stage, assignment.stage),
            "status": assignment.status,
            "rate_applied": assignment.rate_applied,
            "admitted_by": assignment.admitted_by,
        })

    return {"events": events, "total": total, "skip": skip, "limit": limit}


@router.get("/{user_id}/block-info")
async def get_block_info(
    user_id: uuid.UUID,
    current_user: User = Depends(require_superadmin_or_admin),
    db: AsyncSession = Depends(get_db),
):
    """Get block information for a specific operator."""
    from app.models.blocked_document import BlockedDocument
    blocks = await db.execute(
        select(BlockedDocument).where(
            BlockedDocument.operator_user_id == user_id,
            BlockedDocument.is_active == True,
        ).order_by(BlockedDocument.created_at.desc())
    )
    active_blocks = blocks.scalars().all()
    if not active_blocks:
        return {"blocked": False, "blocks": []}
    return {
        "blocked": True,
        "blocks": [
            {
                "id": str(b.id),
                "document_type": b.document_type,
                "document_number": b.document_number,
                "reason": b.reason,
                "blocked_by": str(b.blocked_by) if b.blocked_by else None,
                "created_at": str(b.created_at),
            }
            for b in active_blocks
        ],
    }


@router.get("/{user_id}", response_model=OperatorResponse)
async def get_operator_details(
    user_id: uuid.UUID,
    current_user: User = Depends(get_current_active_user),
    db: AsyncSession = Depends(get_db)
):
    """Get details of a specific operator."""
    # [ROL CONSULTA] puede consultar el detalle de cualquier operador
    # (solo lectura). OWNER hereda el acceso de admin (fix de jerarquía).
    is_admin = current_user.user_type in ("superadmin", "owner", "admin", "consulta")
    if not is_admin and current_user.id != user_id:
        raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail="Not enough permissions")

    # Admins can see inactive (blocked) operators
    operator = await get_operator(db, user_id, include_inactive=is_admin)
    if not operator:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Operator not found")
        
    return operator

@router.put("/{user_id}", response_model=OperatorResponse)
async def update_operator_profile(
    user_id: uuid.UUID,
    update_data: OperatorAdminUpdateRequest,
    current_user: User = Depends(get_current_active_user),
    db: AsyncSession = Depends(get_db)
):
    """Update operator profile. Admins can update more fields than the operator themselves."""
    # OWNER hereda el acceso de admin (fix de jerarquía). CONSULTA NO puede.
    is_admin = current_user.user_type in ("superadmin", "owner", "admin")
    if not is_admin and current_user.id != user_id:
        raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail="Not enough permissions")

    # Admins can update inactive (blocked) operators
    operator = await get_operator(db, user_id, include_inactive=is_admin)
    if not operator:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Operator not found")

    updated_operator = await update_operator(db, user_id, update_data, is_admin=is_admin)
    return updated_operator

@router.delete("/{user_id}", status_code=status.HTTP_204_NO_CONTENT)
async def remove_operator(
    user_id: uuid.UUID,
    current_user: User = Depends(require_superadmin_or_admin),
    db: AsyncSession = Depends(get_db)
):
    """Soft delete an operator. Requires admin role."""
    success = await delete_operator(db, user_id)
    if not success:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Operator not found")

@router.post("/{user_id}/photo", response_model=OperatorResponse)
async def upload_photo(
    user_id: uuid.UUID,
    photo: UploadFile = File(...),
    current_user: User = Depends(get_current_active_user),
    db: AsyncSession = Depends(get_db)
):
    """Upload a profile photo for the operator (authenticated)."""
    import os
    from app.config import settings

    if current_user.user_type not in ("superadmin", "owner", "admin") and current_user.id != user_id:
        raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail="Not enough permissions")

    # Get operator profile directly
    op_result = await db.execute(select(Operator).where(Operator.user_id == user_id))
    operator = op_result.scalar_one_or_none()
    if not operator:
        raise HTTPException(status_code=404, detail="Operator not found")

    # Validate
    photo.file.seek(0, 2)
    file_size = photo.file.tell()
    photo.file.seek(0)
    if file_size > 5 * 1024 * 1024:
        raise HTTPException(status_code=400, detail="Archivo muy grande. Max 5MB.")
    if photo.content_type not in ["image/jpeg", "image/png", "image/webp"]:
        raise HTTPException(status_code=400, detail="Tipo invalido. Solo JPEG, PNG, WEBP.")

    try:
        contents = await photo.read()
        # Delete old photo files first (if any)
        delete_operator_photos(operator.photo_path, operator.photo_thumbnail_path)
        # Use centralized service — compresses + generates thumbnail
        photo_url, thumb_url = save_operator_photo_bytes(contents, user_id)
        operator.photo_path = photo_url
        operator.photo_thumbnail_path = thumb_url
        await db.commit()
        # Return fresh operator data
        operator = await get_operator(db, user_id)
        return operator
    except HTTPException:
        raise
    except Exception as e:
        raise HTTPException(status_code=500, detail=f"Error procesando imagen: {str(e)}")


@router.delete("/{user_id}/photo", status_code=status.HTTP_200_OK)
async def delete_operator_photo(
    user_id: uuid.UUID,
    current_user: User = Depends(require_superadmin_or_admin),
    db: AsyncSession = Depends(get_db),
):
    """Delete an operator's profile photo (admin only).

    Removes the photo + thumbnail files from disk and clears the DB fields.
    Useful when an operator uploads an incorrect or inappropriate photo.
    """
    op_result = await db.execute(select(Operator).where(Operator.user_id == user_id))
    operator = op_result.scalar_one_or_none()
    if not operator:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Operador no encontrado")

    if not operator.photo_path:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="El operador no tiene foto asignada",
        )

    # Delete files from disk (safe if already missing)
    delete_operator_photos(operator.photo_path, operator.photo_thumbnail_path)

    # Clear DB fields
    operator.photo_path = None
    operator.photo_thumbnail_path = None
    await db.commit()

    return {"message": "Foto eliminada correctamente"}


@router.post("/{user_id}/block")
async def block_operator_endpoint(
    user_id: uuid.UUID,
    request: dict,
    current_user: User = Depends(require_superadmin_or_admin),
    db: AsyncSession = Depends(get_db),
):
    """Block an operator — adds their document to the blocked list and deactivates them."""
    reason = request.get("reason", "Bloqueado por administrador")
    success = await block_operator(db, user_id, current_user.id, reason=reason)
    if not success:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Operador no encontrado")
    return {"message": "Operador bloqueado exitosamente"}


@router.post("/{user_id}/unblock")
async def unblock_operator_endpoint(
    user_id: uuid.UUID,
    current_user: User = Depends(require_superadmin_or_admin),
    db: AsyncSession = Depends(get_db),
):
    """Unblock a previously blocked operator — reactivates their account."""
    success = await unblock_operator(db, user_id)
    if not success:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Operador no encontrado")
    return {"message": "Operador desbloqueado exitosamente"}


# --- Exportación Excel de operadores (básica / completa) ---

XLSX_MEDIA_TYPE = "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet"


async def _run_operator_export(
    request: Request,
    db: AsyncSession,
    current_user: User,
    body: dict,
    kind: str,
):
    """Lógica común de /export/basic y /export/full.

    1. Verifica la contraseña del usuario autenticado en el backend
       (verify_password de passlib/bcrypt — mismo mecanismo del login y
       de la eliminación de eventos). La contraseña NO se loguea ni
       persiste en ningún lado.
    2. Genera el Excel con cancelación real: entre lotes se comprueba
       request.is_disconnected(); si el cliente abortó, se lanza
       ExportCancelled, NO se serializa el workbook y no se envía nada.
    3. Audita el resultado en AuditLog (sin datos personales).
    """
    from fastapi.responses import Response
    from app.services.auth import verify_password
    from app.services.operator_export import (
        generate_basic_export, generate_full_export, ExportCancelled, now_colombia,
    )

    action = f"export_operators_{kind}"
    password = str((body or {}).get("password") or "")

    # [PERMISOS + CONTRASEÑA] siempre en backend, nunca en frontend.
    if not verify_password(password, current_user.password_hash):
        db.add(AuditLog(
            user_id=current_user.id, action=action, resource_type="operator",
            details="resultado: password_incorrecta",
        ))
        await db.commit()
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Contraseña incorrecta. Exportación cancelada.",
        )

    async def cancel_check():
        if await request.is_disconnected():
            raise ExportCancelled()

    try:
        if kind == "basic":
            data, total = await generate_basic_export(db, cancel_check)
        else:
            data, total = await generate_full_export(db, cancel_check)
    except ExportCancelled:
        db.add(AuditLog(
            user_id=current_user.id, action=action, resource_type="operator",
            details="resultado: cancelada por el usuario",
        ))
        await db.commit()
        raise HTTPException(status_code=499, detail="Exportación cancelada por el usuario")

    db.add(AuditLog(
        user_id=current_user.id, action=action, resource_type="operator",
        details=f"resultado: completada; operadores: {total}",
    ))
    await db.commit()

    stamp = now_colombia().strftime("%Y%m%d_%H%M")
    prefix = "operadores_basicos" if kind == "basic" else "operadores_completos"
    filename = f"{prefix}_{stamp}.xlsx"
    return Response(
        content=data,
        media_type=XLSX_MEDIA_TYPE,
        headers={"Content-Disposition": f'attachment; filename="{filename}"'},
    )


@router.post("/export/basic")
@limiter.limit("10/minute")
async def export_operators_basic(
    request: Request,
    body: dict = None,
    current_user: User = Depends(require_superadmin_or_admin),
    db: AsyncSession = Depends(get_db),
):
    """Exporta TODOS los operadores a Excel (.xlsx) — modalidad básica.

    1 hoja con los datos esenciales (nombre, documento, contacto, ciudad,
    estado, rol, EPS). Requiere confirmar la contraseña actual en el body
    ({"password": "..."}). Solo Administrador o superior.
    """
    return await _run_operator_export(request, db, current_user, body, "basic")


@router.post("/export/full")
@limiter.limit("10/minute")
async def export_operators_full(
    request: Request,
    body: dict = None,
    current_user: User = Depends(require_superadmin_or_admin),
    db: AsyncSession = Depends(get_db),
):
    """Exporta TODOS los operadores a Excel (.xlsx) — modalidad completa.

    7 hojas: Operadores (perfil completo), Participaciones, Novedades,
    Vetos, Evaluaciones, Pagos y Referidos. Requiere confirmar la
    contraseña actual en el body ({"password": "..."}). Solo Administrador
    o superior.
    """
    return await _run_operator_export(request, db, current_user, body, "full")
