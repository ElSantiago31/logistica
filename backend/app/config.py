from pydantic import model_validator
from pydantic_settings import BaseSettings, SettingsConfigDict
from typing import List


class Settings(BaseSettings):
    """Application settings loaded from .env file."""

    # Database
    POSTGRES_HOST: str = "localhost"
    POSTGRES_PORT: int = 5432
    POSTGRES_DB: str = "logistica"
    POSTGRES_USER: str = "logistica"
    POSTGRES_PASSWORD: str = "logistica_dev_2024"
    DATABASE_URL: str = ""
    TEST_DATABASE_URL: str = ""

    # JWT — vacío por defecto: fail-safe si falta la variable de entorno en producción
    JWT_SECRET_KEY: str = ""
    JWT_ALGORITHM: str = "HS256"
    JWT_ACCESS_TOKEN_EXPIRE_MINUTES: int = 30
    JWT_REFRESH_TOKEN_EXPIRE_DAYS: int = 7

    # Zenvia WhatsApp API
    ZENVIA_API_KEY: str = ""
    ZENVIA_API_URL: str = "https://api.zenvia.com/v2"
    ZENVIA_CHANNEL_ID: str = ""
    ZENVIA_WEBHOOK_TOKEN: str = ""

    # Zenvia template names (must match templates created in Zenvia dashboard)
    ZENVIA_TEMPLATE_INVITATION: str = "event_invitation"
    ZENVIA_TEMPLATE_REMINDER_1D: str = "reminder_1d"
    ZENVIA_TEMPLATE_REMINDER_5D: str = "reminder_5d"

    # Confirmation keywords (operators text these to confirm/reject via WhatsApp)
    ZENVIA_CONFIRM_KEYWORDS: str = "CONFIRMAR,SI,SÍ,CONFIRMO,CONFIRM"
    ZENVIA_REJECT_KEYWORDS: str = "RECHAZAR,NO,RECHAZO,REJECT"

    # App — DEBUG=False por defecto (fail-safe: producción segura salvo que se indique lo contrario)
    APP_NAME: str = "Logistica"
    APP_VERSION: str = "1.0.0"
    DEBUG: bool = False
    ALLOWED_ORIGINS: str = "http://localhost:8000"

    # JS_SUFFIX se deriva AUTOMÁTICAMENTE de DEBUG (fail-safe):
    #   - DEBUG=True  → ""     (sirve auth.js legible, ideal para depurar en dev)
    #   - DEBUG=False → ".min" (sirve auth.min.js minificado/ofuscado en prod)
    # Se puede sobreescribir explícitamente con JS_SUFFIX en .env, pero si queda
    # vacío, la regla de DEBUG prevalece para evitar exponer código legible en prod.
    JS_SUFFIX: str = ""

    # Feature flags
    FEATURE_PAYROLL_ENABLED: bool = True

    # Photos
    PHOTOS_DIR: str = "./data/photos"
    PHOTOS_THUMBNAIL_DIR: str = "./data/photos/thumbnails"
    PHOTO_MAX_SIZE_MB: int = 5
    # Compresión WebP (mismo criterio que las cédulas): foto completa y miniatura
    # se guardan directamente en .webp — menor peso y sin archivos dobles.
    PHOTO_WEBP_QUALITY: int = 82
    PHOTO_THUMB_WEBP_QUALITY: int = 80

    # Static assets base dir (sirve también imágenes de contenido de la home)
    STATIC_DIR: str = "./data/static"
    CONTENT_IMAGES_DIR: str = "./data/static/content"
    CONTENT_MAX_IMAGES: int = 50

    # RUT (Registro Único Tributario) — PDF obligatorio en el registro
    RUT_DIR: str = "./data/rut"
    RUT_MAX_SIZE_MB: int = 5
    # Compresión del PDF del RUT
    RUT_COMPRESS_DPI: int = 150
    RUT_COMPRESS_QUALITY: int = 75

    # Cédula (documento de identidad) — fotos frente/dorso obligatorias en el registro
    ID_DOC_DIR: str = "./data/id_docs"
    ID_DOC_MAX_SIZE_MB: int = 5
    # Compresión: WebP color (mantiene tintas de la cédula) — mínimo espacio en disco
    ID_DOC_MAX_DIM: int = 1400
    ID_DOC_WEBP_QUALITY: int = 70

    # pgAdmin — password vacío por defecto (fail-safe)
    PGADMIN_EMAIL: str = "admin@logistica.com"
    PGADMIN_PASSWORD: str = ""
    PGADMIN_PORT: int = 5050

    # SMTP (email sender — para responder PQRSF)
    # SMTP_ENABLED=False por defecto (fail-safe): en dev solo loggea sin enviar.
    SMTP_ENABLED: bool = False
    SMTP_HOST: str = ""
    SMTP_PORT: int = 587
    SMTP_USER: str = ""
    SMTP_PASSWORD: str = ""
    SMTP_FROM: str = "no-reply@ayceventos.com.co"
    SMTP_USE_TLS: bool = True
    PQRSF_REPLY_TO: str = "info@ayceventos.com.co"

    # Notificación por email de solicitudes de contacto (formulario público del landing)
    # Direcciones separadas por coma. Vacío por defecto (fail-safe): no se envía nada.
    CONTACT_NOTIFY_EMAILS: str = ""
    # Destinatarios de notificación de NUEVAS PQRSF (separadas por coma).
    # Si queda vacío, se usa CONTACT_NOTIFY_EMAILS como fallback (mismo
    # equipo que atiende las solicitudes de contacto atiende las PQRSF).
    PQRSF_NOTIFY_EMAILS: str = ""

    # SEO — dominio canónico (sin www; nginx redirige www → no-www con 301)
    # y GA4 opcional. GA_MEASUREMENT_ID vacío = NO se emite el script gtag.js.
    SITE_URL: str = "https://ayceventos.com.co"
    GA_MEASUREMENT_ID: str = ""

    # Optimizacion automatica de imagenes de contenido (subidas via panel):
    # se re-codifican a WebP con la calidad/dimension indicadas al subirlas.
    CONTENT_IMAGE_MAX_DIM: int = 1920
    CONTENT_IMAGE_WEBP_QUALITY: int = 82

    @model_validator(mode="after")
    def _derive_js_suffix(self):
        """Deriva JS_SUFFIX automáticamente de DEBUG si no se seteó explícitamente.

        Fail-safe: en producción (DEBUG=False) sin JS_SUFFIX, fuerza ".min" para
        servir siempre los assets minificados/ofuscados, evitando exponer código
        JS legible con comentarios y nombres de variables en el navegador.
        """
        if not self.JS_SUFFIX:
            # Solo setear el sufijo si los .min.js existen en el directorio JS.
            # Evita 404 en entornos donde no se ejecutó `npm run build`.
            import os
            _js_dir = os.path.join(
                os.path.dirname(os.path.dirname(os.path.abspath(__file__))),
                "..", "frontend", "js",
            )
            _has_min = os.path.isdir(_js_dir) and any(
                f.endswith(".min.js") for f in os.listdir(_js_dir)
            )
            self.JS_SUFFIX = ".min" if (not self.DEBUG and _has_min) else ""
        return self

    @property
    def allowed_origins_list(self) -> List[str]:
        return [origin.strip() for origin in self.ALLOWED_ORIGINS.split(",")]

    @property
    def contact_notify_list(self) -> List[str]:
        """Destinatarios de notificación de solicitudes de contacto.

        Parsea CONTACT_NOTIFY_EMAILS (separadas por coma). Devuelve [] si no
        hay destinatarios configurados → el endpoint omite el envío silenciosamente.
        """
        if not self.CONTACT_NOTIFY_EMAILS:
            return []
        return [
            email.strip()
            for email in self.CONTACT_NOTIFY_EMAILS.split(",")
            if email.strip()
        ]

    @property
    def pqrsf_notify_list(self) -> List[str]:
        """Destinatarios de notificación de nuevas PQRSF.

        Parsea PQRSF_NOTIFY_EMAILS (separadas por coma). Si está vacío,
        hace fallback a CONTACT_NOTIFY_EMAILS (mismo equipo de solicitudes).
        Devuelve [] si no hay destinatarios → se omite el envío silenciosamente.
        """
        raw = self.PQRSF_NOTIFY_EMAILS or self.CONTACT_NOTIFY_EMAILS
        if not raw:
            return []
        return [
            email.strip()
            for email in raw.split(",")
            if email.strip()
        ]

    @property
    def effective_database_url(self) -> str:
        if self.DATABASE_URL:
            return self.DATABASE_URL
        return (
            f"postgresql+asyncpg://{self.POSTGRES_USER}:{self.POSTGRES_PASSWORD}"
            f"@{self.POSTGRES_HOST}:{self.POSTGRES_PORT}/{self.POSTGRES_DB}"
        )

    @property
    def effective_test_database_url(self) -> str:
        if self.TEST_DATABASE_URL:
            return self.TEST_DATABASE_URL
        return (
            f"postgresql+asyncpg://{self.POSTGRES_USER}:{self.POSTGRES_PASSWORD}"
            f"@{self.POSTGRES_HOST}:{self.POSTGRES_PORT}/{self.POSTGRES_DB}_test"
        )

    model_config = SettingsConfigDict(
        env_file=".env",
        env_file_encoding="utf-8",
        case_sensitive=True,
    )

    # Placeholders conocidos que NUNCA deben usarse en producción
    _INSECURE_JWT_PLACEHOLDERS = frozenset({
        "",
        "change-me-in-production",
        "changeme",
        "secret",
    })

    def validate_for_production(self) -> None:
        """Fail-safe: impide arrancar en producción con secretos débiles o ausentes.

        Se invoca al importar el módulo. Si DEBUG=False (producción) y el
        JWT_SECRET_KEY está vacío o es un placeholder conocido, lanza RuntimeError
        con un mensaje claro en lugar de arrancar con un secreto predecible.
        """
        if self.DEBUG:
            return
        if self.JWT_SECRET_KEY in self._INSECURE_JWT_PLACEHOLDERS:
            raise RuntimeError(
                "JWT_SECRET_KEY no está configurado o usa un valor inseguro. "
                "Genera uno con: python -c \"import secrets; print(secrets.token_hex(32))\" "
                "y defínelo en el archivo .env antes de arrancar en producción."
            )


settings = Settings()
settings.validate_for_production()
