"""Auth router — login, register, refresh, logout, change password."""
import json
import uuid
from datetime import datetime, timezone, timedelta

from fastapi import APIRouter, Depends, HTTPException, Request, status
from sqlalchemy import select, delete, func
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import selectinload

from app.database import get_db
from app.models.users import User
from app.models.operators import Operator
from app.models.roles import Role
from app.models.audit import AuditLog
from app.services.consents import (
    client_ip,
    pending_consent_types,
    record_register_consents,
    user_agent,
)
from app.models.blocked_document import BlockedDocument
from app.models.password_reset import PasswordResetToken
from app.schemas.auth import (
    LoginRequest, LoginResponse, UserBrief,
    RegisterRequest, RegisterResponse,
    RefreshTokenRequest,
    ChangePasswordRequest,
    OperatorRegisterRequest,
)
from app.services.auth import (
    hash_password, verify_password, authenticate_user,
    create_access_token, create_refresh_token,
    decode_token, revoke_token, SESSION_REPLACED_DETAIL,
    default_operator_password,
)
from app.services.photos import save_operator_photo
from app.services.documents import save_rut_pdf, save_id_document_photo
from app.services.referrals import register_referral, ReferralError
from app.dependencies.auth import (
    get_current_user,
    get_current_active_user,
    require_superadmin,
    require_superadmin_or_admin,
    require_owner,
)
from app.dependencies.rate_limit import limiter

router = APIRouter(prefix="/api/auth", tags=["Authentication"])


def _build_login_response(
    user: User,
    legal_pending: list | None = None,
    must_change_password: bool = False,
) -> LoginResponse:
    """Build a LoginResponse with tokens and user data."""
    role_name = user.role.name if user.role else None
    access = create_access_token(user.id, user.email, user.user_type, role_name, session_epoch=user.session_epoch or 0)
    refresh = create_refresh_token(user.id, user.email, session_epoch=user.session_epoch or 0)

    return LoginResponse(
        access_token=access["token"],
        refresh_token=refresh["token"],
        token_type="bearer",
        expires_in=access["expires_in"],
        user=UserBrief(
            id=user.id,
            email=user.email,
            first_name=user.first_name,
            last_name=user.last_name,
            user_type=user.user_type,
            role_name=role_name,
        ),
        legal_pending=legal_pending or [],
        must_change_password=must_change_password,
    )


def _uses_default_operator_password(user: User) -> bool:
    """[SEGURIDAD] True si el operador aún usa la contraseña autogenerada del
    import (NumDocumento + TipoDocumento).

    Detección stateless (sin bandera en BD): el hash almacenado aún verifica
    contra el patrón autogenerado. Funciona retroactivamente para todos los
    operadores importados y deja de cumplirse apenas cambia la contraseña.
    """
    if user.user_type != "operator" or not user.document_number:
        return False
    auto_pw = default_operator_password(user.document_number, user.document_type)
    return verify_password(auto_pw, user.password_hash)


@router.post("/login", response_model=LoginResponse)
@limiter.limit("20/minute")
async def login(request: Request, body: LoginRequest = None, db: AsyncSession = Depends(get_db)):
    """Authenticate user by document number and return JWT tokens."""
    user = await authenticate_user(db, body.document_number, body.password)
    if not user:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Documento o contraseña incorrectos",
        )

    # Si el operador aún no ha sido aprobado, no emitir tokens.
    # Mensaje claro para que sepa que su solicitud está en revisión.
    if not user.is_approved:
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Tu registro está pendiente de aprobación por el administrador. Inténtalo más tarde.",
        )

    # Veto: si el operador está vetado, no puede iniciar sesión.
    if user.user_type == "operator":
        op_result = await db.execute(
            select(Operator).where(Operator.user_id == user.id)
        )
        operator_profile = op_result.scalar_one_or_none()
        if operator_profile and operator_profile.is_banned:
            raise HTTPException(
                status_code=status.HTTP_403_FORBIDDEN,
                detail="Tu cuenta ha sido vetada. Contacta al administrador para más información.",
            )

    # [SESIÓN ÚNICA] El bump de epoch invalida TODOS los tokens previos del
    # usuario (access y refresh, cualquier dispositivo): la sesión nueva
    # reemplaza a la anterior.
    user.session_epoch = (user.session_epoch or 0) + 1

    # Update last login
    user.last_login = datetime.now(timezone.utc).isoformat()
    await db.commit()

    # Audit log
    audit = AuditLog(
        user_id=user.id,
        action="login",
        resource_type="user",
        resource_id=user.id,
        details="Login exitoso",
    )
    db.add(audit)
    await db.commit()

    # [LEGAL] Pendientes del usuario: T&C/política sin aceptación de la versión
    # activa (usuarios registrados antes del sistema de evidencias).
    legal_pending = await pending_consent_types(db, user.id)

    # [SEGURIDAD] Credenciales autogeneradas del import (NumDocumento +
    # TipoDocumento): la UI redirige de inmediato al cambio obligatorio.
    must_change = _uses_default_operator_password(user)

    return _build_login_response(user, legal_pending, must_change_password=must_change)


@router.post("/register", response_model=RegisterResponse, status_code=status.HTTP_201_CREATED)
@limiter.limit("3/minute")
async def register_operator(request: Request, body: OperatorRegisterRequest = None, db: AsyncSession = Depends(get_db)):
    """Public registration for operators (from landing page)."""
    # [LEGAL] Consentimientos validados EN EL SERVIDOR (H2): una petición HTTP
    # directa sin las aceptaciones explícitas se rechaza — no basta el JS del
    # formulario. La evidencia se registra abajo (record_register_consents).
    if not body:
        raise HTTPException(status_code=400, detail="Cuerpo de la solicitud requerido")
    if not body.accept_data_treatment:
        raise HTTPException(
            status_code=400,
            detail="Debes autorizar el tratamiento de tus datos personales (Ley 1581 de 2012) para registrarte",
        )
    if not body.accept_terms:
        raise HTTPException(
            status_code=400,
            detail="Debes aceptar los Términos y Condiciones de la plataforma para registrarte",
        )
    # Check if email already exists (only active users)
    existing = await db.execute(
        select(User).where(User.email == body.email, User.is_active == True)
    )
    if existing.scalar_one_or_none():
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail="El correo electrónico ya está registrado",
        )

    # Check if document number already exists (only active users)
    existing = await db.execute(
        select(User).where(User.document_number == body.document_number, User.is_active == True)
    )
    if existing.scalar_one_or_none():
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail="El número de documento ya está registrado",
        )

    # Referral code (opcional): validar ANTES de crear nada (fail-fast).
    referral_code_obj = None
    if body.referral_code:
        from app.services.referrals import validate_code
        try:
            referral_code_obj = await validate_code(db, body.referral_code)
        except ReferralError as exc:
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail=exc.message,
            )

    # Check if document number is blocked
    blocked = await db.execute(
        select(BlockedDocument).where(
            BlockedDocument.document_number == body.document_number,
            BlockedDocument.document_type == body.document_type,
            BlockedDocument.is_active == True,
        )
    )
    if blocked.scalar_one_or_none():
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Este documento ha sido bloqueado. Contacte al administrador.",
        )

    # GHOST TAKEOVER: si el documento pertenece a un operador "solo evento"
    # (usuario fantasma inactivo creado por Incorporación Rápida), la
    # persona REAL toma esa cuenta en vez de duplicarla: se reactiva el
    # user, se completa el perfil y las asignaciones del evento donde fue
    # registrado quedan a su nombre (misma FK de operator).
    ghost_user = None
    ghost_operator = None
    inactive_r = await db.execute(
        select(User, Operator)
        .join(Operator, Operator.user_id == User.id)
        .where(
            User.document_number == body.document_number,
            User.is_active == False,
            Operator.event_only == True,
        )
    )
    _ghost_row = inactive_r.first()
    if _ghost_row:
        ghost_user, ghost_operator = _ghost_row

    # Create user (pending approval — superadmin must review RUT)
    if ghost_user is not None:
        # Takeover del fantasma: misma fila de user/operator, datos reales.
        ghost_user.email = body.email
        ghost_user.password_hash = hash_password(body.password)
        ghost_user.first_name = body.first_name
        ghost_user.last_name = body.last_name
        ghost_user.phone = body.phone
        ghost_user.document_type = body.document_type
        ghost_user.is_verified = True
        ghost_user.is_approved = False
        ghost_user.is_active = True  # reactivar: deja de ser fantasma
        user = ghost_user
        await db.flush()
    else:
        user = User(
            email=body.email,
            password_hash=hash_password(body.password),
            first_name=body.first_name,
            last_name=body.last_name,
            phone=body.phone,
            document_type=body.document_type,
            document_number=body.document_number,
            user_type="operator",
            is_verified=True,
            is_approved=False,
        )
        db.add(user)
        await db.flush()

    # Security: filtrar roles event-only de experience_roles (aunque el frontend
    # no los muestre, un usuario malicioso podría enviarlos por API).
    # Se valida ANTES de guardar archivos para no dejar huérfanos en disco.
    filtered_role_ids = []
    if body.experience_roles:
        role_ids = [str(r) for r in body.experience_roles]
        result = await db.execute(
            select(Role.id).where(
                Role.id.in_([uuid.UUID(r) for r in role_ids]),
                Role.is_event_only == False,
                Role.is_active == True,
            )
        )
        filtered_role_ids = [str(r) for r in result.scalars().all()]
        if len(filtered_role_ids) != len(role_ids):
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail="Uno o más roles seleccionados no son válidos para registro",
            )

    # Process and save the mandatory photo (validates + normalizes)
    photo_name, thumb_name = save_operator_photo(body.photo_data, user.id)

    # RUT opcional: si no viene, el operador tiene 15 días para subirlo
    # desde su perfil (operators.rut_deadline_at); vencido el plazo no
    # puede asignarse a nuevos eventos (ver Operator.rut_blocked).
    rut_path = save_rut_pdf(body.rut_data, user.id) if body.rut_data else None
    rut_deadline = None if rut_path else datetime.utcnow() + timedelta(days=15)

    # Cédula: fotos obligatorias frente y dorso (valida + comprime a WebP)
    id_doc_front_path = save_id_document_photo(body.id_document_front_data, user.id, "front")
    id_doc_back_path = save_id_document_photo(body.id_document_back_data, user.id, "back")

    # Create operator profile (o completa el perfil del ghost tomado)
    if ghost_operator is not None:
        ghost_operator.eps_id = body.eps_id
        ghost_operator.pension_fund_id = body.pension_fund_id
        ghost_operator.city = body.city
        ghost_operator.address = body.address
        ghost_operator.locality = body.locality
        ghost_operator.blood_type = body.blood_type
        ghost_operator.birth_date = body.birth_date
        ghost_operator.gender = body.gender
        ghost_operator.emergency_contact_name = body.emergency_contact_name
        ghost_operator.emergency_contact_phone = body.emergency_contact_phone
        ghost_operator.whatsapp = body.whatsapp
        ghost_operator.has_protocol_experience = body.has_protocol_experience
        ghost_operator.event_size_experience = body.event_size_experience
        ghost_operator.education_level = body.education_level
        ghost_operator.shirt_size = body.shirt_size
        ghost_operator.jacket_size = body.jacket_size
        ghost_operator.experience_roles = json.dumps(filtered_role_ids) if filtered_role_ids else None
        ghost_operator.photo_path = photo_name
        ghost_operator.photo_thumbnail_path = thumb_name
        ghost_operator.rut_path = rut_path
        ghost_operator.rut_deadline_at = rut_deadline
        ghost_operator.id_document_front_path = id_doc_front_path
        ghost_operator.id_document_back_path = id_doc_back_path
        ghost_operator.event_only = False  # deja de ser "solo evento"
        operator = ghost_operator
        await db.flush()
    else:
        operator = Operator(
            user_id=user.id,
            eps_id=body.eps_id,
            pension_fund_id=body.pension_fund_id,
            city=body.city,
            address=body.address,
            locality=body.locality,
            blood_type=body.blood_type,
            birth_date=body.birth_date,
            gender=body.gender,
            emergency_contact_name=body.emergency_contact_name,
            emergency_contact_phone=body.emergency_contact_phone,
            whatsapp=body.whatsapp,
            has_protocol_experience=body.has_protocol_experience,
            event_size_experience=body.event_size_experience,
            education_level=body.education_level,
            shirt_size=body.shirt_size,
            jacket_size=body.jacket_size,
            experience_roles=json.dumps(filtered_role_ids) if filtered_role_ids else None,
            photo_path=photo_name,
            photo_thumbnail_path=thumb_name,
            rut_path=rut_path,
            rut_deadline_at=rut_deadline,
            id_document_front_path=id_doc_front_path,
            id_document_back_path=id_doc_back_path,
        )
        db.add(operator)
        await db.flush()
    # Materializa operator.id (default Python) ANTES de usarlo en el referido;
    # sin este flush, referred_operator_id llegaría None y el INSERT fallaría.

    # Audit log
    audit = AuditLog(
        action="register",
          resource_type="user",
        resource_id=user.id,
        details=f"Operador registrado: {body.email}",
        ip_address=client_ip(request),
        user_agent=user_agent(request),
    )
    db.add(audit)

    # [LEGAL] Evidencia probatoria: aceptación de T&C + autorización de datos
    # con versión/hash del documento, IP, user-agent y hora servidor+UTC.
    # commit=False: misma transacción del registro (todo o nada).
    await record_register_consents(db, user=user, request=request)

    # Referido (opcional): crear relación referido→referente en la MISMA
    # transacción (commit=False). Si falla, no queda nada a medias.
    if referral_code_obj is not None:
        try:
            await register_referral(
                db,
                code=body.referral_code,
                referred_operator_id=operator.id,
                user_id=user.id,
                commit=False,
            )
        except ReferralError as exc:
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail=exc.message,
            )

    await db.commit()

    return RegisterResponse(
        id=user.id,
        email=body.email,
        message="Registro recibido. Tu solicitud está pendiente de aprobación por el administrador.",
    )


@router.post("/refresh")
async def refresh_token(request: RefreshTokenRequest, db: AsyncSession = Depends(get_db)):
    """Refresh access token using a valid refresh token."""
    payload = decode_token(request.refresh_token)
    if not payload or payload.get("type") != "refresh":
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Refresh token inválido",
        )

    # Check if refresh token is revoked
    jti = payload.get("jti")
    if jti:
        from app.services.auth import is_token_revoked
        if await is_token_revoked(db, jti):
            raise HTTPException(
                status_code=status.HTTP_401_UNAUTHORIZED,
                detail="Refresh token revocado",
            )

    user_id = payload.get("sub")
    result = await db.execute(
        select(User).options(selectinload(User.role)).where(
            User.id == uuid.UUID(user_id), User.is_active == True
        )
    )
    user = result.scalar_one_or_none()
    if not user:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Usuario no encontrado",
        )

    # [SESIÓN ÚNICA] El refresh de una sesión reemplazada por otro login no
    # puede renovar (mensaje distintivo para que el frontend no reintente).
    if payload.get("epoch", 0) != (user.session_epoch or 0):
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail=SESSION_REPLACED_DETAIL,
        )

    # Revoke old refresh token
    if jti:
        await revoke_token(db, jti, user.id, reason="refresh")

    # Issue new tokens
    role_name = user.role.name if user.role else None
    access = create_access_token(user.id, user.email, user.user_type, role_name, session_epoch=user.session_epoch or 0)
    refresh = create_refresh_token(user.id, user.email, session_epoch=user.session_epoch or 0)

    return {
        "access_token": access["token"],
        "refresh_token": refresh["token"],
        "token_type": "bearer",
        "expires_in": access["expires_in"],
    }


@router.post("/logout")
async def logout(
    request: Request,
    user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
):
    """Logout real — invalida la sesión activa (una sesión por usuario).

    - Bump de ``session_epoch``: invalida el access y el refresh de la
      sesión actual en cualquier dispositivo.
    - Revoca el jti del access (cabecera) y, si viene en el body, el del
      refresh: ``{"refresh_token": "..."}``.
    - Deja registro en AuditLog. (Reemplaza el stub 501 — hallazgo #29.)
    """
    # jti del access token actual
    auth_header = request.headers.get("authorization", "")
    access_jti = None
    if auth_header.lower().startswith("bearer "):
        payload = decode_token(auth_header[7:].strip())
        if payload:
            access_jti = payload.get("jti")

    # Bump de epoch: mata la sesión activa completa.
    user.session_epoch = (user.session_epoch or 0) + 1

    # Revocar el access (y el refresh si el cliente lo envía).
    if access_jti:
        await revoke_token(db, access_jti, user.id, reason="logout")
    try:
        body = await request.json()
    except Exception:
        body = None
    if body and body.get("refresh_token"):
        rpayload = decode_token(body["refresh_token"])
        if rpayload and rpayload.get("sub") == str(user.id) and rpayload.get("jti"):
            await revoke_token(db, rpayload["jti"], user.id, reason="logout")

    audit = AuditLog(
        user_id=user.id,
        action="logout",
        resource_type="user",
        resource_id=user.id,
        details="Logout real (session epoch bump)",
    )
    db.add(audit)
    await db.commit()

    return {"message": "Sesión cerrada exitosamente"}


@router.post("/logout/{jti}")
async def logout_by_jti(
    jti: str,
    user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
):
    """Revoke a specific token by JTI."""
    await revoke_token(db, jti, user.id, reason="logout")

    audit = AuditLog(
        user_id=user.id,
        action="logout",
        resource_type="user",
        resource_id=user.id,
    )
    db.add(audit)
    await db.commit()

    return {"message": "Sesión cerrada exitosamente"}


@router.post("/change-password")
async def change_password(
    request: ChangePasswordRequest,
    user: User = Depends(get_current_active_user),
    db: AsyncSession = Depends(get_db),
):
    """Change password for the current user."""
    if not verify_password(request.current_password, user.password_hash):
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Contraseña actual incorrecta",
        )

    if request.new_password != request.confirm_new_password:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Las contraseñas nuevas no coinciden",
        )

    # [SEGURIDAD] La nueva contraseña no puede ser la misma actual...
    if verify_password(request.new_password, user.password_hash):
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="La nueva contraseña debe ser diferente a la actual",
        )

    # ...ni la autogenerada del import (NumDocumento + TipoDocumento): sin esto
    # el operador "cambiaría" la contraseña por el mismo valor y el login
    # seguiría exigiendo el cambio.
    if user.user_type == "operator" and user.document_number:
        auto_pw = default_operator_password(user.document_number, user.document_type)
        if request.new_password == auto_pw:
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail="La nueva contraseña no puede ser la autogenerada (número de documento + tipo de documento)",
            )

    user.password_hash = hash_password(request.new_password)
    await db.commit()

    audit = AuditLog(
        user_id=user.id,
        action="change_password",
        resource_type="user",
        resource_id=user.id,
    )
    db.add(audit)
    await db.commit()

    return {"message": "Contraseña actualizada exitosamente"}


@router.get("/password-status")
async def password_status(user: User = Depends(get_current_active_user)):
    """[SEGURIDAD] Indica si la cuenta aún usa la contraseña autogenerada.

    La página de perfil del operador lo consulta al cargar: si es True lo
    redirige al cambio obligatorio aunque ya tenga sesión abierta (p. ej.
    sesiones iniciadas antes de que existiera esta regla).
    """
    must_change = _uses_default_operator_password(user)
    return {"must_change_password": must_change}


# --- Superadmin: Manage Admins ---
@router.post("/admins", status_code=status.HTTP_201_CREATED)
async def create_admin(
    request: dict,
    current_user: User = Depends(require_superadmin_or_admin),
    db: AsyncSession = Depends(get_db),
):
    """Create a new staff user.

    - Owner may create: superadmin, admin, checkin, web_admin, gerencia.
    - SuperAdmin may create: admin, checkin, web_admin, gerencia (NO superadmin).
    - Admin may create: checkin only.
    - El rol Owner nunca se asigna por API (bootstrap: scripts.promote_owner).
    """
    required = ["first_name", "last_name", "document_number", "password"]
    for f in required:
        if not request.get(f):
            raise HTTPException(status_code=400, detail=f"Campo requerido: {f}")

    # Validate password minimum length
    if len(request["password"]) < 6:
        raise HTTPException(status_code=400, detail="La contraseña debe tener al menos 6 caracteres")

    # Check duplicate document
    existing = await db.execute(
        select(User).where(User.document_number == request["document_number"])
    )
    if existing.scalar_one_or_none():
        raise HTTPException(status_code=409, detail="El número de documento ya está registrado")

    # Check duplicate email if provided
    email = (request.get("email") or "").strip() or None
    if email:
        existing = await db.execute(
            select(User).where(User.email == email)
        )
        if existing.scalar_one_or_none():
            raise HTTPException(status_code=409, detail="El correo electrónico ya está registrado")

    # Jerarquía Owner/SuperAdmin: Owner crea cualquier staff (incl. SuperAdmin);
    # superadmin crea staff SIN SuperAdmin; admin solo checkin. El rol Owner
    # jamás se asigna por API (bootstrap: scripts.promote_owner).
    from app import permissions
    requested_type = request.get("user_type", permissions.CHECKIN)
    if permissions.is_owner(current_user):
        allowed_create = permissions.CREATABLE_BY_OWNER  # {superadmin, admin, checkin, web_admin, gerencia}
    elif permissions.is_superadmin(current_user):
        allowed_create = permissions.CREATABLE_BY_SUPERADMIN  # {admin, checkin, web_admin, gerencia}
    elif permissions.is_admin(current_user):
        allowed_create = permissions.CREATABLE_BY_ADMIN       # {checkin}
    else:
        allowed_create = set()
    if requested_type == permissions.OWNER:
        raise HTTPException(status_code=403, detail="El rol Owner no se asigna por API (usar scripts.promote_owner)")
    if requested_type == permissions.SUPERADMIN and not permissions.is_owner(current_user):
        # Antes se degradaba silenciosamente a checkin; ahora se rechaza explícito.
        raise HTTPException(status_code=403, detail="Solo el Owner puede crear cuentas SuperAdmin")
    user_type = requested_type if requested_type in allowed_create else permissions.CHECKIN

    user = User(
        email=email,
        password_hash=hash_password(request["password"]),
        first_name=request["first_name"],
        last_name=request["last_name"],
        phone=request.get("phone"),
        document_type=request.get("document_type", "CC"),
        document_number=request["document_number"],
        user_type=user_type,
        is_verified=True,
        is_approved=True,
        is_active=True,
    )
    db.add(user)
    await db.commit()
    await db.refresh(user)

    audit = AuditLog(user_id=current_user.id, action="create_admin", resource_type="user", resource_id=user.id, details=f"Admin creado: {user.first_name} {user.last_name}")
    db.add(audit)
    await db.commit()

    return {"id": str(user.id), "message": "Administrador creado exitosamente"}


@router.get("/admins")
async def list_admins(
    current_user: User = Depends(require_superadmin_or_admin),
    db: AsyncSession = Depends(get_db),
):
    """List all staff users.

    - SuperAdmin: sees everyone (superadmin, admin, checkin).
    - Admin: sees everyone too (needed to manage checkin users), but the
      frontend hides edit/delete actions on admin/superadmin rows.
    """
    from app import permissions

    result = await db.execute(
        select(User).where(User.user_type.in_(sorted(permissions.ALL_STAFF))).order_by(User.created_at.desc())
    )
    admins = result.scalars().all()
    return [{"id": str(a.id), "email": a.email, "first_name": a.first_name, "last_name": a.last_name,
             "document_number": a.document_number, "phone": a.phone, "user_type": a.user_type,
             "is_active": a.is_active, "last_login": str(a.last_login) if a.last_login else None} for a in admins]


@router.put("/admins/{admin_id}")
async def update_admin(
    admin_id: uuid.UUID,
    request: dict,
    current_user: User = Depends(require_superadmin_or_admin),
    db: AsyncSession = Depends(get_db),
):
    """Update a staff user.

    - SuperAdmin may edit any staff user and set roles to admin/checkin.
    - Admin may ONLY edit checkin users (cannot touch admin/superadmin).
    - Nobody can self-promote to "superadmin" via this endpoint.
    """
    from app import permissions

    result = await db.execute(select(User).where(User.id == admin_id))
    admin = result.scalar_one_or_none()
    if not admin:
        raise HTTPException(status_code=404, detail="Usuario no encontrado")

    # Admin can only modify checkin users (never admin/superadmin).
    if permissions.is_admin(current_user) and admin.user_type not in (permissions.CHECKIN,):
        raise HTTPException(status_code=403, detail="Solo puedes editar usuarios checkin")

    # Jerarquía Owner/SuperAdmin:
    # - Una cuenta Owner solo puede ser editada por su propio dueño (self-edit).
    # - Editar una cuenta SuperAdmin ajena (incl. is_active/contraseña) exige
    #   ser Owner: cierra la puerta trasera de desactivar superadmins por aquí.
    if permissions.is_owner(admin) and current_user.id != admin.id:
        raise HTTPException(status_code=403, detail="Solo el propio Owner puede editar su cuenta")
    if permissions.is_superadmin(admin) and current_user.id != admin.id and not permissions.is_owner(current_user):
        raise HTTPException(status_code=403, detail="Solo el Owner puede editar una cuenta SuperAdmin")

    # SECURITY: validate user_type changes to prevent privilege escalation.
    # Nota: si el frontend reenvía el mismo user_type que ya tiene el usuario
    # (caso típico cuando un superadmin edita su propia cuenta), no hay cambio
    # real de rol y omitimos la validación para permitir el guardado.
    if "user_type" in request and request["user_type"] != admin.user_type:
        new_type = request["user_type"]
        if permissions.is_owner(current_user):
            allowed_update = permissions.CREATABLE_BY_OWNER | {permissions.ADMIN}
        elif permissions.is_superadmin(current_user):
            allowed_update = permissions.CREATABLE_BY_SUPERADMIN | {permissions.ADMIN}
        elif permissions.is_admin(current_user):
            allowed_update = permissions.CREATABLE_BY_ADMIN  # {checkin}
        else:
            allowed_update = set()
        # El rol Owner no se asigna NI se quita por API (bootstrap con
        # scripts.promote_owner); su degradación también está protegida por
        # la regla de último Owner activo más abajo.
        if new_type == permissions.OWNER:
            raise HTTPException(status_code=403, detail="El rol Owner no se asigna por API")
        if permissions.is_owner(admin) and new_type != permissions.OWNER:
            # Auto-degradación del Owner: no dejar el sistema sin Owners activos.
            active_owners = await db.execute(
                select(func.count()).select_from(User).where(
                    User.user_type == permissions.OWNER, User.is_active == True
                )
            )
            if (active_owners.scalar() or 0) < 2:
                raise HTTPException(status_code=403, detail="No puedes dejar el sistema sin Owners activos")
        # Solo el Owner asigna el rol SuperAdmin; degradar a un SuperAdmin
        # existente también requiere Owner (jerarquía).
        if new_type == permissions.SUPERADMIN and not permissions.is_owner(current_user):
            raise HTTPException(status_code=403, detail="Solo el Owner puede asignar el rol SuperAdmin")
        if permissions.is_superadmin(admin) and not permissions.is_owner(current_user):
            raise HTTPException(status_code=403, detail="Solo el Owner puede cambiar el rol de un SuperAdmin")
        if new_type not in allowed_update:
            raise HTTPException(status_code=403, detail=f"No tienes permiso para asignar el rol '{new_type}'")
        admin.user_type = new_type

    for field in ["first_name", "last_name", "phone", "is_active", "document_type"]:
        if field in request:
            setattr(admin, field, request[field])

    # Document number (with duplicate check on change)
    if "document_number" in request and request["document_number"] != admin.document_number:
        new_doc = request["document_number"]
        existing = await db.execute(
            select(User).where(User.document_number == new_doc, User.id != admin.id)
        )
        if existing.scalar_one_or_none():
            raise HTTPException(status_code=409, detail="El número de documento ya está registrado")
        admin.document_number = new_doc

    # Email (with duplicate check on change).
    # El email es opcional: si se envía vacío, se limpia (NULL) — nunca se
    # genera un correo sintético automáticamente.
    if "email" in request:
        new_email = (request.get("email") or "").strip() or None
        if new_email and new_email != admin.email:
            existing = await db.execute(
                select(User).where(User.email == new_email, User.id != admin.id)
            )
            if existing.scalar_one_or_none():
                raise HTTPException(status_code=409, detail="El correo electrónico ya está registrado")
        admin.email = new_email

    if request.get("password"):
        if len(request["password"]) < 6:
            raise HTTPException(status_code=400, detail="La contraseña debe tener al menos 6 caracteres")
        admin.password_hash = hash_password(request["password"])

    await db.commit()
    return {"message": "Administrador actualizado"}


@router.delete("/admins/{admin_id}", status_code=status.HTTP_204_NO_CONTENT)
async def delete_admin(
    admin_id: uuid.UUID,
    current_user: User = Depends(require_superadmin_or_admin),
    db: AsyncSession = Depends(get_db),
):
    """Deactivate a staff user.

    Reglas (jerarquía Owner/SuperAdmin):
    - Un Owner solo puede ser desactivado por sí mismo, y solo si queda
      al menos otro Owner activo (protección de último Owner).
    - Un SuperAdmin solo puede ser desactivado por un Owner o por sí mismo.
    - Un admin solo puede desactivar usuarios checkin.
    """
    from app import permissions

    result = await db.execute(select(User).where(User.id == admin_id))
    admin = result.scalar_one_or_none()
    if not admin:
        raise HTTPException(status_code=404, detail="Usuario no encontrado")

    # Jerarquía Owner/SuperAdmin:
    # - Nadie desactiva a un Owner ajeno; el Owner solo a sí mismo y con
    #   protección de último Owner activo.
    # - Un SuperAdmin ajeno solo puede ser desactivado por un Owner.
    if permissions.is_owner(admin) and current_user.id != admin.id:
        raise HTTPException(
            status_code=403,
            detail="Solo el propio Owner puede desactivar su cuenta",
        )

    if permissions.is_superadmin(admin) and current_user.id != admin.id and not permissions.is_owner(current_user):
        raise HTTPException(
            status_code=403,
            detail="Solo el Owner puede desactivar a un SuperAdmin",
        )

    if permissions.is_owner(admin):
        active_owners = await db.execute(
            select(func.count()).select_from(User).where(
                User.user_type == permissions.OWNER,
                User.is_active == True,
                User.id != admin.id,
            )
        )
        if (active_owners.scalar() or 0) < 1:
            raise HTTPException(
                status_code=403,
                detail="No puedes dejar el sistema sin Owners activos",
            )

    # Admin can only deactivate checkin users.
    if permissions.is_admin(current_user) and admin.user_type != permissions.CHECKIN:
        raise HTTPException(status_code=403, detail="Solo puedes desactivar usuarios checkin")

    admin.is_active = False
    await db.commit()


@router.delete("/admins/{admin_id}/permanent")
async def delete_admin_permanent(
    admin_id: uuid.UUID,
    current_user: User = Depends(require_owner),
    db: AsyncSession = Depends(get_db),
):
    """Permanently delete a staff user (hard delete).

    Reglas (jerarquía Owner/SuperAdmin):
    - Solo el Owner elimina permanentemente (los superadmins ya no pueden).
    - Los SuperAdmins SÍ se pueden eliminar permanentemente (solo por Owner):
    así se retiran del sistema cuentas superadmin sobrantes.
    - Los Owners NUNCA se eliminan permanentemente (solo se desactivan).
    - No se puede eliminar a sí mismo.
    - Limpia registros relacionados antes de eliminar.
    """
    from app import permissions
    from app.models.events import EventStaffAssignment
    from sqlalchemy import text

    result = await db.execute(select(User).where(User.id == admin_id))
    admin = result.scalar_one_or_none()
    if not admin:
        raise HTTPException(status_code=404, detail="Usuario no encontrado")

    # Los Owners no se eliminan permanentemente (protección de la jerarquía):
    # su retiro del sistema es por desactivación.
    if permissions.is_owner(admin):
        raise HTTPException(
            status_code=403,
            detail="Un Owner no se puede eliminar permanentemente. Usa desactivar.",
        )

    # No se puede eliminar a sí mismo permanentemente.
    if admin.id == current_user.id:
        raise HTTPException(
            status_code=403,
            detail="No puedes eliminar tu propia cuenta permanentemente. Usa desactivar en su lugar.",
        )

    admin_name = f"{admin.first_name} {admin.last_name}"
    admin_email = admin.email

    # Nullify SET NULL references (compatibilidad con SQLite)
    set_null_refs = [
        ("events", "created_by"),
        ("event_audit_logs", "user_id"),
        ("operator_incidents", "recorded_by"),
        ("operator_bans", "banned_by"),
        ("operator_bans", "unbanned_by"),
        ("evaluations", "evaluated_by"),
        ("payroll_records", "signed_by"),
        ("payroll_records", "paid_by"),
        ("sync_sessions", "synced_by"),
        ("attendance_log", "verified_by"),
        ("blocked_documents", "blocked_by"),
        ("blocked_documents", "operator_user_id"),
        ("audit_log", "user_id"),
    ]
    for table_name, col in set_null_refs:
        try:
            await db.execute(
                text(f"UPDATE {table_name} SET {col} = NULL WHERE {col} = :uid"),
                {"uid": str(admin_id)},
            )
        except Exception:
            pass  # Tabla o columna podría no existir

    # Eliminar registros con CASCADE
    await db.execute(delete(EventStaffAssignment).where(EventStaffAssignment.user_id == admin_id))
    await db.execute(delete(Operator).where(Operator.user_id == admin_id))
    await db.execute(delete(PasswordResetToken).where(PasswordResetToken.user_id == admin_id))
    try:
        await db.execute(text("DELETE FROM revoked_tokens WHERE user_id = :uid"), {"uid": str(admin_id)})
    except Exception:
        pass

    # Finalmente, eliminar el usuario
    await db.execute(delete(User).where(User.id == admin_id))

    # Audit log
    audit = AuditLog(
        user_id=current_user.id,
        action="delete_admin_permanent",
        resource_type="user",
        resource_id=admin_id,
        details=f"Usuario eliminado permanentemente: {admin_name} ({admin_email})",
    )
    db.add(audit)
    await db.commit()

    return {"message": f"Usuario '{admin_name}' eliminado permanentemente"}


@router.post("/forgot-password")
@limiter.limit("5/minute")
async def forgot_password(
    request: Request,
    db: AsyncSession = Depends(get_db),
):
    """Request password reset — verifies document number + phone.

    SECURITY (CRIT-2 fix): No longer returns a JWT. Instead, creates an opaque
    server-side PasswordResetToken record and returns only its UUID id (reset_id).
    This id cannot be used to authenticate against the API.
    """
    data = await request.json()
    document_number = data.get("document_number", "").strip()
    phone = data.get("phone", "").strip()

    if not document_number or not phone:
        raise HTTPException(status_code=400, detail="Documento y teléfono son requeridos")

    # Find user by document and phone
    result = await db.execute(
        select(User).where(
            User.document_number == document_number,
            User.phone == phone,
            User.is_active == True,
        )
    )
    user = result.scalar_one_or_none()
    if not user:
        # Don't reveal if user exists or not
        return {"message": "Si los datos son correctos, se generó un token de recuperación"}

    # Create opaque, single-use, server-side reset token (NOT a JWT)
    reset_record = PasswordResetToken(
        user_id=user.id,
        expires_at=datetime.now(timezone.utc) + timedelta(minutes=15),
    )
    db.add(reset_record)
    await db.commit()
    await db.refresh(reset_record)

    return {
        "message": "Datos verificados",
        "reset_id": str(reset_record.id),
        "user_name": f"{user.first_name} {user.last_name}",
    }


@router.post("/reset-password")
@limiter.limit("10/minute")
async def reset_password(
    request: Request,
    db: AsyncSession = Depends(get_db),
):
    """Reset password using a valid opaque reset_id.

    SECURITY (CRIT-2 fix): Validates the server-side PasswordResetToken
    (exists, not expired, not used). Marks it as used (single-use).
    """
    data = await request.json()
    reset_id = data.get("reset_id", "")
    new_password = data.get("new_password", "")
    confirm_password = data.get("confirm_password", "")

    if not reset_id or not new_password:
        raise HTTPException(status_code=400, detail="ID de reset y nueva contraseña son requeridos")

    if new_password != confirm_password:
        raise HTTPException(status_code=400, detail="Las contraseñas no coinciden")

    if len(new_password) < 6:
        raise HTTPException(status_code=400, detail="La contraseña debe tener al menos 6 caracteres")

    # Validate opaque reset_id (exists, not expired, not used)
    try:
        reset_uuid = uuid.UUID(reset_id)
    except (ValueError, AttributeError):
        raise HTTPException(status_code=401, detail="ID de recuperación inválido")

    result = await db.execute(
        select(PasswordResetToken).where(
            PasswordResetToken.id == reset_uuid,
            PasswordResetToken.is_active == True,
        )
    )
    reset_record = result.scalar_one_or_none()
    if not reset_record:
        raise HTTPException(status_code=401, detail="ID de recuperación inválido")

    # Check expiry
    if datetime.now(timezone.utc) > reset_record.expires_at:
        raise HTTPException(status_code=401, detail="El ID de recuperación ha expirado")

    # Check single-use
    if reset_record.used_at is not None:
        raise HTTPException(status_code=401, detail="Este ID de recuperación ya fue utilizado")

    # Get user
    result = await db.execute(
        select(User).where(User.id == reset_record.user_id, User.is_active == True)
    )
    user = result.scalar_one_or_none()
    if not user:
        raise HTTPException(status_code=404, detail="Usuario no encontrado")

    # Change password
    user.password_hash = hash_password(new_password)

    # Mark token as used (single-use)
    reset_record.used_at = datetime.now(timezone.utc)

    audit = AuditLog(
        user_id=user.id,
        action="password_reset",
        resource_type="user",
        resource_id=user.id,
        details="Contraseña restablecida",
    )
    db.add(audit)
    await db.commit()

    return {"message": "Contraseña actualizada exitosamente"}


@router.get("/me", response_model=UserBrief)
async def get_me(user: User = Depends(get_current_active_user)):
    """Get current user info."""
    role_name = user.role.name if user.role else None
    return UserBrief(
        id=user.id,
        email=user.email,
        first_name=user.first_name,
        last_name=user.last_name,
        user_type=user.user_type,
        role_name=role_name,
    )