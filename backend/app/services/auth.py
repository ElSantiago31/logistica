"""Authentication service — JWT tokens, password hashing, validation."""
import uuid
from datetime import datetime, timedelta, timezone

import jwt
from jwt.exceptions import InvalidTokenError
from passlib.context import CryptContext
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import selectinload

from app.config import settings
from app.models.users import User
from app.models.audit import RevokedToken

pwd_context = CryptContext(schemes=["bcrypt"], deprecated="auto")

# [SESIÓN ÚNICA] Mensaje distintivo cuando un token pertenece a una sesión
# reemplazada por un login más reciente en otro dispositivo. El frontend lo
# usa para NO reintentar refresh y avisar al usuario sin tocar datos locales.
SESSION_REPLACED_DETAIL = "Sesión reemplazada por otro dispositivo"


# --- Password utilities ---
def hash_password(password: str) -> str:
    return pwd_context.hash(password)


def verify_password(plain: str, hashed: str) -> bool:
    return pwd_context.verify(plain, hashed)


def _strip_accents(s: str) -> str:
    """Quita acentos/tildes (misma lógica que operator_import._strip_accents)."""
    import unicodedata

    if not s:
        return ""
    nfkd = unicodedata.normalize("NFKD", s)
    return "".join(c for c in nfkd if not unicodedata.combining(c))


def default_operator_password(document_number: str, document_type: str) -> str:
    """Contraseña autogenerada por el import de operadores (única fuente de verdad).

    Patrón: NumeroDocumento + TipoDocumento (sin acentos, tipo en MAYÚSCULAS).
    Ejemplo: 1027522598 + CC = "1027522598CC".

    El login la usa para detectar cuentas que aún no tienen contraseña propia
    y exigir el cambio obligatorio (ver ``routers/auth.login``).
    """
    doc = _strip_accents(str(document_number or "")).strip()
    tipo = _strip_accents(str(document_type or "")).strip().upper()
    return f"{doc}{tipo}"


# --- JWT utilities ---
def create_access_token(user_id: uuid.UUID, email: str | None, user_type: str, role_name: str | None = None, expires_delta_minutes: int | None = None, session_epoch: int = 0) -> dict:
    """Create access token and return dict with token + expiry."""
    jti = str(uuid.uuid4())
    exp_minutes = expires_delta_minutes or settings.JWT_ACCESS_TOKEN_EXPIRE_MINUTES
    expires = datetime.now(timezone.utc) + timedelta(minutes=exp_minutes)
    payload = {
        "sub": str(user_id),
        "email": email,
        "type": "access",
        "role": user_type,
        "role_name": role_name,
        "jti": jti,
        "epoch": session_epoch,
        "exp": expires,
        "iat": datetime.now(timezone.utc),
    }
    token = jwt.encode(payload, settings.JWT_SECRET_KEY, algorithm=settings.JWT_ALGORITHM)
    return {
        "token": token,
        "jti": jti,
        "expires_in": exp_minutes * 60,
    }


def create_refresh_token(user_id: uuid.UUID, email: str | None, session_epoch: int = 0) -> dict:
    """Create refresh token."""
    jti = str(uuid.uuid4())
    expires = datetime.now(timezone.utc) + timedelta(days=settings.JWT_REFRESH_TOKEN_EXPIRE_DAYS)
    payload = {
        "sub": str(user_id),
        "email": email,
        "type": "refresh",
        "jti": jti,
        "epoch": session_epoch,
        "exp": expires,
        "iat": datetime.now(timezone.utc),
    }
    token = jwt.encode(payload, settings.JWT_SECRET_KEY, algorithm=settings.JWT_ALGORITHM)
    return {
        "token": token,
        "jti": jti,
    }


def decode_token(token: str) -> dict | None:
    """Decode and validate a JWT token. Returns payload or None."""
    try:
        payload = jwt.decode(token, settings.JWT_SECRET_KEY, algorithms=[settings.JWT_ALGORITHM])
        return payload
    except InvalidTokenError:
        return None


async def is_token_revoked(db: AsyncSession, jti: str) -> bool:
    """Check if a token has been revoked."""
    result = await db.execute(
        select(RevokedToken).where(RevokedToken.token_jti == jti)
    )
    return result.scalar_one_or_none() is not None


async def revoke_token(db: AsyncSession, jti: str, user_id: uuid.UUID, reason: str = "logout") -> None:
    """Revoke a token by adding it to the revoked tokens table."""
    revoked = RevokedToken(
        token_jti=jti,
        user_id=user_id,
        revoked_at=datetime.now(timezone.utc),
        reason=reason,
    )
    db.add(revoked)
    await db.commit()


async def authenticate_user(db: AsyncSession, document_number: str, password: str) -> User | None:
    """Authenticate a user by document number and password. Returns User or None.

    Carga el rol con selectinload para evitar MissingGreenlet al acceder
    user.role.name en el endpoint de login (async lazy-load crash -> 500).
    """
    result = await db.execute(
        select(User).options(selectinload(User.role)).where(
            User.document_number == document_number, User.is_active == True
        )
    )
    user = result.scalar_one_or_none()
    if not user:
        return None
    if not verify_password(password, user.password_hash):
        return None
    return user