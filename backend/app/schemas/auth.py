"""Pydantic schemas for authentication."""
import uuid
from datetime import date, datetime
from typing import Optional

from pydantic import BaseModel, EmailStr, Field


# --- Login ---
class LoginRequest(BaseModel):
    document_number: str = Field(..., min_length=5, max_length=20, description="Número de documento")
    password: str = Field(..., min_length=6, max_length=100)


class LoginResponse(BaseModel):
    access_token: str
    refresh_token: str
    token_type: str = "bearer"
    expires_in: int
    user: "UserBrief"
    # [LEGAL] Documentos pendientes de aceptación (usuarios existentes): la UI
    # redirige a la pantalla de re-aceptación cuando no está vacía.
    legal_pending: list[str] = []
    # [SEGURIDAD] True si el operador aún usa la contraseña autogenerada por el
    # import (NumDocumento+TipoDocumento): la UI redirige de inmediato al
    # cambio obligatorio (/enrolamiento/cambiar-password).
    must_change_password: bool = False


class UserBrief(BaseModel):
    id: uuid.UUID
    email: Optional[str] = None
    first_name: str
    last_name: str
    user_type: str
    role_name: Optional[str] = None

    model_config = {"from_attributes": True}


# --- Register ---
class RegisterRequest(BaseModel):
    email: EmailStr
    password: str = Field(..., min_length=8, max_length=100)
    confirm_password: str = Field(..., min_length=8, max_length=100)
    first_name: str = Field(..., min_length=2, max_length=100)
    last_name: str = Field(..., min_length=2, max_length=100)
    phone: str = Field(..., min_length=7, max_length=20)
    document_type: str = Field(default="CC", max_length=10)
    document_number: str = Field(..., min_length=5, max_length=20)
    referral_code: Optional[str] = Field(
        default=None, max_length=30,
        description="Código de referido opcional, ej: AC-SANTIAGO-8F3K",
    )


class RegisterResponse(BaseModel):
    id: uuid.UUID
    email: str
    message: str


# --- Token ---
class RefreshTokenRequest(BaseModel):
    refresh_token: str


class TokenPayload(BaseModel):
    sub: str  # user_id
    email: Optional[str] = None
    type: str  # access | refresh
    role: Optional[str] = None
    jti: str  # unique token identifier
    exp: int
    iat: int


# --- Change Password ---
class ChangePasswordRequest(BaseModel):
    current_password: str = Field(..., min_length=6)
    new_password: str = Field(..., min_length=8, max_length=100)
    confirm_new_password: str = Field(..., min_length=8, max_length=100)


# --- Operator Registration (public landing) ---
class OperatorRegisterRequest(BaseModel):
    email: EmailStr
    password: str = Field(..., min_length=6, max_length=100)
    first_name: str = Field(..., min_length=2, max_length=100)
    last_name: str = Field(..., min_length=2, max_length=100)
    phone: str = Field(..., min_length=7, max_length=20)
    document_type: str = Field(default="CC", max_length=10)
    document_number: str = Field(..., min_length=5, max_length=20)
    # Foto obligatoria — Data URL (data:image/jpeg;base64,...) o base64 puro
    photo_data: str = Field(..., min_length=100, description="Foto del operador en base64 (data URL)")
    # RUT opcional — Data URL (data:application/pdf;base64,...) o base64 puro.
    # Si no se envía, el operador tiene 15 días para subirlo desde su perfil
    # (operators.rut_deadline_at); vencido el plazo no puede asignarse a eventos.
    rut_data: Optional[str] = Field(None, min_length=100, description="PDF del RUT en base64 (data URL). Opcional: plazo de 15 días para subirlo.")
    # Cédula obligatoria — fotos frente y dorso (data URL de imagen)
    id_document_front_data: str = Field(..., min_length=100, description="Foto de la cédula (frente) en base64 (data URL)")
    id_document_back_data: str = Field(..., min_length=100, description="Foto de la cédula (dorso) en base64 (data URL)")
    # [LEGAL] Consentimientos exigidos EN EL BACKEND (H2 de la auditoría): una
    # petición directa sin estas banderas explícitas es rechazada con 400.
    accept_data_treatment: bool = Field(
        False, description="Autorización previa, expresa e informada (Ley 1581 art. 9-10)"
    )
    accept_terms: bool = Field(
        False, description="Aceptación de los Términos y Condiciones de la plataforma"
    )
    eps_id: Optional[uuid.UUID] = None
    pension_fund_id: Optional[uuid.UUID] = None
    birth_date: Optional[date] = None
    gender: Optional[str] = Field(None, max_length=20, description="Género: Femenino, Masculino")
    address: Optional[str] = None
    city: Optional[str] = None
    locality: Optional[str] = None
    blood_type: Optional[str] = None
    emergency_contact_name: Optional[str] = None
    emergency_contact_phone: Optional[str] = None
    whatsapp: Optional[str] = None
    has_protocol_experience: Optional[bool] = None
    event_size_experience: Optional[str] = None
    education_level: Optional[str] = None
    shirt_size: Optional[str] = None
    jacket_size: Optional[str] = None
    experience_roles: Optional[list[str]] = None  # list of role IDs
    referral_code: Optional[str] = Field(
        default=None, max_length=30,
        description="Codigo de referido opcional, ej: AC-SANTIAGO-8F3K",
    )
