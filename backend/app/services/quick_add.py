"""Incorporación Rápida: operadores "solo evento" (usuarios fantasma).

Flujo ⚡ del detalle de evento: permite al staff registrar en el mismo
detalle del evento a una persona que llegó "de última hora" sin registro
previo, creando un usuario FANTASMA:

  - user.is_active = False        → no puede iniciar sesión
  - user.email    = NULL          → no recibe correos, no colisiona
  - password aleatoria desconocida → nadie puede hacerse pasar por él
  - operator.event_only = True    → marcado para purga automática

El ghost vive únicamente mientras tenga una asignación ACTIVA en algún
evento. Cuando la última asignación se elimina (o se borra el evento),
`purge_orphan_event_only_operators` lo borra físicamente junto con su
usuario, evitando basura en el directorio de operadores.

Si el documento ya pertenece a un operador REAL registrado, no se crea
ningún ghost: se asigna el existente (mode="existing") y el admin ve la
diferencia en la respuesta.
"""
import secrets
import uuid
from datetime import datetime, timezone
from typing import Optional

from fastapi import HTTPException
from sqlalchemy import select, text
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from app.models.events import DEFAULT_STAGE, EVENT_STAGES, EventAssignment, EventJornada, EventStaffNeed
from app.models.operators import Operator
from app.models.users import User
from app.schemas.events import QuickAddRequest, QuickAddResponse
from app.services.auth import hash_password
from app.services.operator_import import _normalize_doc_type


async def quick_add_operator(
    db: AsyncSession,
    event_id: uuid.UUID,
    payload: QuickAddRequest,
    admin_display: Optional[str] = None,
) -> QuickAddResponse:
    """Crea (o reutiliza) un operador y lo asigna confirmado al evento.

    Reglas:
      1. Documento ya registrado como operador real (con CUALQUIER tipo de
         documento guardado, p. ej. "CEDULA" proveniente de importaciones
         Excel o "PA") → asignar existente (mode="existing"). NUNCA se
         crea un ghost sobre un documento real. La búsqueda es SOLO por
         número: document_number es UNIQUE global en la BD.
      2. Documento ya registrado como ghost (event_only) de otro evento →
         reutilizar el ghost (mode="ghost").
      3. Documento nuevo → crear usuario fantasma + operador event_only
         (mode="ghost").
      4. Ya asignado a ESTE evento (etapa 'evento', activo) → 409.

    El rol/rate se toman del primer staff_need de etapa 'evento' del
    evento (si existe) para que el contador quantity_confirmed cuadre.
    """
    doc_type = _normalize_doc_type(payload.document_type)
    doc_number = payload.document_number.strip()

    # Etapa destino: la etapa se define ahora en el check-in, así que el
    # quick-add puede indicarla. Default: evento (comportamiento previo).
    stage = (payload.stage or "").strip().lower() or DEFAULT_STAGE
    if stage not in EVENT_STAGES:
        raise HTTPException(400, f"Etapa inválida: {stage}")

    # [JORNADAS] jornada destino: payload (validada) o la primera del evento.
    jor_res = await db.execute(
        select(EventJornada)
        .where(EventJornada.event_id == event_id)
        .order_by(EventJornada.orden)
    )
    event_jornadas = jor_res.scalars().all()
    jornada_id = payload.jornada_id
    if jornada_id:
        if jornada_id not in {j.id for j in event_jornadas}:
            raise HTTPException(400, "La jornada indicada no pertenece a este evento")
    elif event_jornadas:
        jornada_id = event_jornadas[0].id

    # --- Buscar usuario existente por documento ---
    # IMPORTANTE: buscar SOLO por número. El índice ix_users_document_number
    # es UNIQUE global (migración inicial) y los tipos guardados no siempre
    # son canónicos: importaciones Excel guardan "CEDULA" o "PA" mientras
    # el formulario envía "CC"/"PP". Filtrar también por tipo hacía que no
    # se encontrara al usuario y el INSERT del ghost violara el UNIQUE → 500.
    res = await db.execute(
        select(User).where(User.document_number == doc_number)
    )
    existing_user = res.scalar_one_or_none()

    mode = "ghost"
    operator: Optional[Operator] = None

    if existing_user is not None:
        # Cargar perfil de operador (si lo tiene)
        op_res = await db.execute(
            select(Operator).where(Operator.user_id == existing_user.id)
        )
        operator = op_res.scalar_one_or_none()

        if operator is not None and not operator.event_only:
            # Operador REAL registrado → asignar existente, jamás ghost.
            mode = "existing"

    # --- Verificar asignación previa en este evento (etapa evento) ---
    if operator is not None:
        dup = await db.execute(
            select(EventAssignment).where(
                EventAssignment.event_id == event_id,
                EventAssignment.operator_id == operator.id,
                EventAssignment.stage == DEFAULT_STAGE,
                EventAssignment.jornada_id == jornada_id,
                EventAssignment.is_active.is_(True),
            )
        )
        if dup.scalar_one_or_none() is not None:
            raise HTTPException(
                status_code=409,
                detail=f"El documento {doc_number} ya está asignado a este evento",
            )

    # --- Rol/tarifa: primer staff_need de la etapa destino ---
    # [JORNADAS] preferir el need de la jornada; fallback sin jornada.
    need_base_q = select(EventStaffNeed).where(
        EventStaffNeed.event_id == event_id,
        EventStaffNeed.stage == stage,
    )
    need = None
    if jornada_id:
        need_res = await db.execute(
            need_base_q.where(EventStaffNeed.jornada_id == jornada_id)
            .order_by(EventStaffNeed.created_at)
            .limit(1)
        )
        need = need_res.scalar_one_or_none()
        if need is None:
            need_res = await db.execute(
                need_base_q.where(EventStaffNeed.jornada_id.is_(None))
                .order_by(EventStaffNeed.created_at)
                .limit(1)
            )
            need = need_res.scalar_one_or_none()
    if need is None:
        need_res = await db.execute(
            need_base_q.order_by(EventStaffNeed.created_at).limit(1)
        )
        need = need_res.scalar_one_or_none()
    role_id = need.role_id if need else None
    rate = need.rate_per_shift if need else None

    first_name = payload.primer_nombre.strip()
    last_name = " ".join(
        p for p in [payload.primer_apellido, payload.segundo_apellido] if p and p.strip()
    ).strip()
    if payload.segundo_nombre and payload.segundo_nombre.strip():
        first_name = f"{first_name} {payload.segundo_nombre.strip()}"

    # --- Crear ghost si aplica ---
    # IntegrityError → 409: protege contra doble-clic del staff y contra
    # dos agregando el mismo documento simultáneamente (carrera TOCTOU).
    try:
        if operator is None:
            if existing_user is None:
                ghost_user = User(
                    email=None,
                    password_hash=hash_password(secrets.token_urlsafe(24)),
                    first_name=first_name[:100],
                    last_name=(last_name or "SIN APELLIDO")[:100],
                    phone=None,
                    document_type=doc_type,
                    document_number=doc_number,
                    user_type="operator",
                    role_id=role_id,
                    is_verified=False,
                    is_approved=False,
                    is_active=False,  # fantasma: no puede iniciar sesión
                )
                db.add(ghost_user)
                await db.flush()
                user = ghost_user
            else:
                # User sin perfil Operator (raro) → reutilizar user
                user = existing_user

            operator = Operator(
                user_id=user.id,
                event_only=True,  # ← marca de purga
            )
            db.add(operator)
            await db.flush()
        else:
            user = existing_user

        # --- Crear asignación confirmada ---
        now = datetime.now(timezone.utc)
        assignment = EventAssignment(
            event_id=event_id,
            operator_id=operator.id,
            role_id=role_id,
            rate_applied=rate,
            status="confirmed",
            stage=stage,
            jornada_id=jornada_id,
            confirmed_at=now,
            is_active=True,
            reminder_sent=False,
            admitted_by=(admin_display or "QUICK-ADD")[:100],
            programmed_by="Colab A&C",
        )
        db.add(assignment)
        await db.flush()

        # --- Recalcular quantity_confirmed del staff_need usado ---
        if need is not None and role_id is not None:
            cnt = await db.execute(
                select(EventAssignment.id).where(
                    EventAssignment.event_id == event_id,
                    EventAssignment.role_id == role_id,
                    EventAssignment.stage == stage,
                    EventAssignment.status == "confirmed",
                    EventAssignment.is_active.is_(True),
                )
            )
            need.quantity_confirmed = len(cnt.all())
            await db.flush()

        await db.commit()
    except IntegrityError:
        await db.rollback()
        raise HTTPException(
            status_code=409,
            detail=(
                "El documento ya fue registrado mientras se procesaba la "
                "solicitud (posible doble clic). Verifique la lista e "
                "intente de nuevo."
            ),
        )
    await db.refresh(assignment)
    await db.refresh(operator)
    await db.refresh(user)

    role_name = None
    if role_id is not None:
        rn = await db.execute(
            text("SELECT name FROM roles WHERE id = :rid"), {"rid": str(role_id)}
        )
        row = rn.first()
        role_name = row.name if row else None

    full_name = f"{user.first_name} {user.last_name or ''}".strip()
    return QuickAddResponse(
        assignment_id=str(assignment.id),
        operator_id=str(operator.id),
        user_id=str(user.id),
        full_name=full_name,
        document_number=doc_number,
        role_id=str(role_id) if role_id else None,
        role_name=role_name,
        mode=mode,
        status="confirmed",
    )


async def purge_orphan_event_only_operators(db: AsyncSession) -> int:
    """Borra físicamente los operadores event_only sin asignaciones activas.

    Un ghost solo vive mientras tenga ≥1 asignación is_active=true. Al
    quedarse sin asignaciones (event borrado, asignación eliminada) se
    elimina junto con su usuario fantasma (is_active=false).

    Retorna la cantidad de operadores purgados. Seguro de llamar en
    cualquier momento: nunca toca operadores reales (event_only=false)
    ni usuarios activos.
    """
    res = await db.execute(text("""
        DELETE FROM operators
        WHERE event_only = true
          AND id NOT IN (
              SELECT operator_id FROM event_assignments
              WHERE is_active = true AND operator_id IS NOT NULL
          )
        RETURNING user_id
    """))
    user_ids = [str(r.user_id) for r in res.fetchall()]
    if user_ids:
        await db.execute(text(
            "DELETE FROM users WHERE id = ANY(:ids) AND is_active = false"
        ), {"ids": user_ids})
    await db.commit()
    return len(user_ids)