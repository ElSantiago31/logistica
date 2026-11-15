"""FastAPI dependencies for authentication and authorization."""
import uuid
from fastapi import Depends, HTTPException, status, Header
from fastapi.security import HTTPBearer, HTTPAuthorizationCredentials
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import selectinload

from app.database import get_db
from app.models.users import User
from app.services.auth import decode_token, is_token_revoked, SESSION_REPLACED_DETAIL
from app.config import settings

security_scheme = HTTPBearer()


async def get_current_user(
    credentials: HTTPAuthorizationCredentials = Depends(security_scheme),
    db: AsyncSession = Depends(get_db),
) -> User:
    """Extract and validate the current user from the JWT token."""
    token = credentials.credentials
    payload = decode_token(token)

    if payload is None:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Token inválido o expirado",
            headers={"WWW-Authenticate": "Bearer"},
        )

    # Verify it's an access token
    if payload.get("type") != "access":
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Se requiere token de acceso",
        )

    # Check if token is revoked
    jti = payload.get("jti")
    if jti and await is_token_revoked(db, jti):
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Token revocado",
        )

    # Get user
    user_id = payload.get("sub")
    if not user_id:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Token malformado",
        )

    result = await db.execute(
        select(User).options(selectinload(User.role)).where(
            User.id == uuid.UUID(user_id), User.is_active == True
        )
    )
    user = result.scalar_one_or_none()

    if user is None:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Usuario no encontrado",
        )

    # [SESIÓN ÚNICA] El token pertenece a una sesión reemplazada por un login
    # más reciente en otro dispositivo. Mensaje distintivo: el frontend NO
    # debe reintentar con refresh ni tocar datos locales (modo offline).
    if payload.get("epoch", 0) != (user.session_epoch or 0):
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail=SESSION_REPLACED_DETAIL,
        )

    return user


async def get_current_active_user(
    user: User = Depends(get_current_user),
) -> User:
    """Verify the user is active and approved."""
    if not user.is_verified:
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Cuenta no verificada",
        )
    if not user.is_approved:
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Cuenta no aprobada por administrador",
        )
    return user


def require_roles(*allowed_roles: str):
    """Dependency factory that checks if the current user has one of the allowed roles."""
    async def role_checker(user: User = Depends(get_current_active_user)) -> User:
        if user.user_type not in allowed_roles:
            raise HTTPException(
                status_code=status.HTTP_403_FORBIDDEN,
                detail=f"Rol '{user.user_type}' no tiene permiso. Requiere: {', '.join(allowed_roles)}",
            )
        return user
    return role_checker


# Convenience dependencies
# OWNER hereda TODO lo de superadmin: toda dependencia que incluye
# "superadmin" incluye también "owner".
require_superadmin = require_roles("superadmin", "owner")
require_superadmin_or_admin = require_roles("superadmin", "admin", "owner")
require_any_role = require_roles("superadmin", "admin", "checkin", "operator", "owner")
require_content_manager = require_roles("superadmin", "admin", "web_admin", "owner")
require_owner = require_roles("owner")

# Módulo ⚠️ Incidencias (/api/incidents): el staff de puerta (rol checkin;
# intendencia quedó fusionada en check-in) consulta y registra novedades/vetos
# en tiempo real. Las acciones destructivas (eliminar novedad, reactivar veto)
# siguen protegidas con require_superadmin_or_admin.
require_incidents_staff = require_roles("superadmin", "admin", "checkin", "owner")
