import logging
import os
from contextlib import asynccontextmanager

from fastapi import Depends, FastAPI, Request
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import HTMLResponse
from fastapi.staticfiles import StaticFiles
from fastapi.templating import Jinja2Templates
from sqlalchemy.ext.asyncio import AsyncSession

from slowapi import _rate_limit_exceeded_handler
from slowapi.errors import RateLimitExceeded

from app.config import settings
from app.core.errors import register_exception_handlers
from app.core.webp_static import WebPStaticFiles
from app.database import get_db

# [FOTOS-WEBP] Registrar MIME de .webp: la imagen python:3.11-slim no lo conoce
# y StaticFiles lo serviría como text/plain (con X-Content-Type-Options: nosniff
# el navegador BLOQUEA la imagen). En producción nginx sirve /static/photos/
# directamente, esto cubre dev y cualquier path de fallback del backend.
import mimetypes
mimetypes.add_type("image/webp", ".webp")
from app.dependencies.rate_limit import limiter
from app.routers import auth as auth_router
from app.routers import operators as operators_router
from app.routers import catalogs as catalogs_router
from app.routers import events as events_router
from app.routers import whatsapp as whatsapp_router
from app.routers import sync as sync_router
from app.routers import payroll as payroll_router
from app.routers import reports as reports_router
from app.routers import coordinator as coordinator_router
from app.routers import incidents as incidents_router
from app.routers import content as content_router
from app.routers import pqrsf as pqrsf_router
from app.routers import seo as seo_router
from app.routers import referrals as referrals_router
from app.routers import legal as legal_router
from app.routers import monitoring as monitoring_router
from app.websockets import router as ws_router

# Logging: hacer visibles los logs de la app (app.*) en consola/Docker.
# Sin esto, el root logger queda en WARNING y mensajes INFO como los de
# email_sender ([EMAIL] Enviado OK) nunca aparecen en el servidor.
logging.basicConfig(
    level=logging.INFO,
    format='%(asctime)s %(levelname)s %(name)s: %(message)s',
)


@asynccontextmanager
async def lifespan(app: FastAPI):
    """Startup/shutdown lifecycle events."""
    os.makedirs(settings.PHOTOS_DIR, exist_ok=True)
    os.makedirs(settings.PHOTOS_THUMBNAIL_DIR, exist_ok=True)
    os.makedirs(settings.RUT_DIR, exist_ok=True)
    os.makedirs(settings.ID_DOC_DIR, exist_ok=True)
    yield


app = FastAPI(
    title=settings.APP_NAME,
    version=settings.APP_VERSION,
    docs_url="/docs" if settings.DEBUG else None,
    redoc_url="/redoc" if settings.DEBUG else None,
    lifespan=lifespan,
)

# Rate limit error handler
app.state.limiter = limiter
app.add_exception_handler(RateLimitExceeded, _rate_limit_exceeded_handler)

# Seguridad: registrar handlers globales que evitan filtrar stack traces
# e información interna en las respuestas HTTP (500 genérico controlado).
register_exception_handlers(app)

# Register routers
app.include_router(auth_router.router)
app.include_router(operators_router.router)
app.include_router(catalogs_router.router)
app.include_router(events_router.router)
app.include_router(whatsapp_router.router)
app.include_router(sync_router.router)
app.include_router(payroll_router.router)
app.include_router(reports_router.router)
app.include_router(coordinator_router.router)
app.include_router(incidents_router.router)
app.include_router(content_router.router)
app.include_router(pqrsf_router.router)
app.include_router(seo_router.router)
app.include_router(monitoring_router.router)
app.include_router(monitoring_router.page_router)
app.include_router(referrals_router.router)
app.include_router(referrals_router.page_router)
app.include_router(ws_router.router)
app.include_router(legal_router.router)

# Templates Jinja2
TEMPLATES_DIR = os.path.join(os.path.dirname(__file__), "templates")
templates = Jinja2Templates(directory=TEMPLATES_DIR)

# Inyectar sufijo de versión de JS en TODOS los templates:
# - Producción (DEBUG=False): sirve *.min.js (minificados/ofuscados)
# - Desarrollo (DEBUG=True): sirve *.js originales (legibles para debug)
# Uso en templates: <script src="/static/js/auth{{ js_suffix }}.js"></script>
templates.env.globals["js_suffix"] = settings.JS_SUFFIX

# SEO: dominio canónico (canonical/OG/JSON-LD) y GA4 opcional (vacío = sin gtag)
templates.env.globals["site_url"] = settings.SITE_URL.rstrip("/")
templates.env.globals["ga_id"] = settings.GA_MEASUREMENT_ID

# Frontend static dirs
# Apuntan a /frontend/ en la RAÃZ del repo (fuente única de verdad).
# En Docker, el Dockerfile copia frontend/js/ completa a /app/frontend/js/.
FRONTEND_PUBLIC = os.path.join(os.path.dirname(os.path.dirname(__file__)), "frontend", "public")
FRONTEND_JS = os.path.join(os.path.dirname(os.path.dirname(__file__)), "frontend", "js")
os.makedirs(FRONTEND_PUBLIC, exist_ok=True)
os.makedirs(FRONTEND_JS, exist_ok=True)

# Asegurar que los directorios de datos existan ANTES de montarlos con StaticFiles,
# ya que StaticFiles valida la existencia al crear la instancia (en tiempo de importación),
# no cuando arranca el servidor (lifespan).
for _d in (settings.PHOTOS_DIR, settings.PHOTOS_THUMBNAIL_DIR, settings.RUT_DIR, settings.ID_DOC_DIR):
    os.makedirs(_d, exist_ok=True)

# Asegurar existencia del directorio de imágenes de contenido (static)
os.makedirs(settings.CONTENT_IMAGES_DIR, exist_ok=True)

# Mount static files for photos and RUT PDFs
app.mount("/static/photos", StaticFiles(directory=settings.PHOTOS_DIR), name="photos")
app.mount("/static/rut", StaticFiles(directory=settings.RUT_DIR), name="rut")
app.mount("/static/id_docs", StaticFiles(directory=settings.ID_DOC_DIR), name="id_docs")
app.mount("/static/content", StaticFiles(directory=settings.CONTENT_IMAGES_DIR), name="content_images")
# Negociacion WebP: sirve el .webp hermano si el navegador lo soporta y existe.
# Las URL siguen siendo .jpg (og:image intacto para crawlers sociales).
app.mount("/static/frontend", WebPStaticFiles(directory=FRONTEND_PUBLIC), name="frontend_static")
app.mount("/static/js", StaticFiles(directory=FRONTEND_JS), name="frontend_js")

# CORS configuration
app.add_middleware(
    CORSMiddleware,
    allow_origins=settings.allowed_origins_list,
    allow_credentials=True,
    allow_methods=["*"],
    allow_headers=["*"],
)


# Security headers middleware
@app.middleware("http")
async def add_security_headers(request, call_next):
    response = await call_next(request)
    response.headers["X-Content-Type-Options"] = "nosniff"
    response.headers["X-Frame-Options"] = "DENY"
    response.headers["X-XSS-Protection"] = "1; mode=block"
    response.headers["Referrer-Policy"] = "strict-origin-when-cross-origin"
    response.headers["Permissions-Policy"] = "camera=(self), microphone=(), geolocation=(self)"
    # Prevenir cache de JS con bugs antiguos: el navegador debe revalidar
    # SIEMPRE con el servidor (ETag/Last-Modified) antes de usar una versión
    # cacheada. Así, al subir auth.js?v=20260704, todos los navegadores lo
    # notan al instante sin editar a mano el versionado de cada plantilla.
    if request.url.path.startswith("/static/js/"):
        response.headers["Cache-Control"] = "no-cache, must-revalidate"
        response.headers["Pragma"] = "no-cache"
        response.headers["Expires"] = "0"
    # SEO: las rutas privadas/ internas NO deben indexarse en buscadores.
    # X-Robots-Tag aplica a nivel HTTP (más fiable que meta tags en templates
    # que cargan contenido dinámico). La home y páginas públicas quedan fuera.
    _noindex_prefixes = ("/admin", "/api", "/coordinador", "/staff", "/test-ui", "/colaboradores", "/docs", "/redoc")
    if request.url.path.startswith(_noindex_prefixes):
        response.headers["X-Robots-Tag"] = "noindex, nofollow"
    return response


@app.get("/health")
async def health_check():
    """Health check endpoint.

    En producción (DEBUG=False) NO expone el nombre ni la versión de la app
    para no revelar información del stack a posibles atacantes.
    """
    if settings.DEBUG:
        return {
            "status": "healthy",
            "app": settings.APP_NAME,
            "version": settings.APP_VERSION,
        }
    return {"status": "healthy"}


# --- HTML Routes ---

@app.get("/test-ui", response_class=HTMLResponse)
async def test_ui(request: Request):
    return templates.TemplateResponse("test.html", {"request": request})


@app.get("/enrolamiento", response_class=HTMLResponse)
async def enrollment_page(request: Request):
    return templates.TemplateResponse("landing/index.html", {"request": request})


@app.get("/politica-tratamiento-datos", response_class=HTMLResponse)
async def data_treatment_policy(request: Request):
    """Pública: Política de tratamiento de datos personales (Ley 1581 de 2012)."""
    return templates.TemplateResponse("landing/politica_datos.html", {"request": request})


@app.get("/terminos", response_class=HTMLResponse)
async def terms_and_conditions(request: Request):
    """Pública: Términos y Condiciones de la plataforma."""
    return templates.TemplateResponse("landing/terminos.html", {"request": request})


@app.get("/aviso-privacidad", response_class=HTMLResponse)
async def privacy_notice(request: Request):
    """Pública: Aviso de privacidad para el momento de la captura (D.1377 art. 14)."""
    return templates.TemplateResponse("landing/aviso_privacidad.html", {"request": request})


@app.get("/requisitos-legales", response_class=HTMLResponse)
async def legal_requirements(request: Request):
    """Re-aceptación de T&C/Política para usuarios existentes (Fase 6)."""
    return templates.TemplateResponse("landing/requisitos_legales.html", {"request": request})


@app.get("/enrolamiento/success", response_class=HTMLResponse)
async def enrollment_success(request: Request):
    return templates.TemplateResponse("landing/success.html", {"request": request})


@app.get("/enrolamiento/login", response_class=HTMLResponse)
async def operator_login(request: Request):
    return templates.TemplateResponse("landing/operator_login.html", {"request": request})


@app.get("/enrolamiento/forgot-password", response_class=HTMLResponse)
async def forgot_password_page(request: Request):
    return templates.TemplateResponse("landing/forgot_password.html", {"request": request})


@app.get("/enrolamiento/cambiar-password", response_class=HTMLResponse)
async def change_password_page(request: Request):
    """Cambio obligatorio de contraseña: operadores con credenciales
    autogeneradas por el import (NumDocumento + TipoDocumento)."""
    return templates.TemplateResponse("landing/cambiar_password.html", {"request": request})


@app.get("/enrolamiento/perfil", response_class=HTMLResponse)
async def operator_profile(request: Request):
    return templates.TemplateResponse("landing/operator_profile.html", {"request": request})


@app.get("/admin", response_class=HTMLResponse)
async def admin_page(request: Request):
    return templates.TemplateResponse("admin/index.html", {"request": request})

@app.get("/admin/contenido", response_class=HTMLResponse)
async def admin_content_manager(request: Request):
    return templates.TemplateResponse(
        "admin/content_manager.html",
        {"request": request},
    )

@app.get("/admin/login", response_class=HTMLResponse)
async def admin_login(request: Request):
    return templates.TemplateResponse("admin/login.html", {"request": request})


@app.get("/admin/operators", response_class=HTMLResponse)
async def admin_operators(request: Request):
    return templates.TemplateResponse("admin/operators.html", {"request": request})


@app.get("/admin/operator/{op_id}", response_class=HTMLResponse)
async def admin_operator_detail(request: Request, op_id: str):
    return templates.TemplateResponse("admin/operator_detail.html", {"request": request})


@app.get("/admin/superadmin", response_class=HTMLResponse)
async def admin_superadmin(request: Request):
    return templates.TemplateResponse("admin/superadmin.html", {"request": request})


@app.get("/admin/events", response_class=HTMLResponse)
async def admin_events(request: Request):
    return templates.TemplateResponse("admin/events.html", {"request": request})


@app.get("/admin/events/{event_id}/incidencias", response_class=HTMLResponse)
async def admin_incidents(request: Request, event_id: str):
    """Módulo de incidencias y vetos asociado a un evento."""
    return templates.TemplateResponse("admin/incidents.html", {"request": request, "event_id": event_id})


@app.get("/admin/incidencias", response_class=HTMLResponse)
async def admin_incidents_legacy(request: Request):
    """Redirección de compatibilidad: las incidencias ahora viven dentro del evento."""
    from fastapi.responses import RedirectResponse
    return RedirectResponse(url="/admin/events", status_code=307)


@app.get("/admin/events/create", response_class=HTMLResponse)
async def admin_event_create(request: Request):
    return templates.TemplateResponse("admin/event_create.html", {"request": request})


@app.get("/admin/events/{event_id}", response_class=HTMLResponse)
async def admin_event_detail(request: Request, event_id: str):
    return templates.TemplateResponse("admin/event_detail.html", {"request": request, "event_id": event_id})


@app.get("/admin/events/{event_id}/edit", response_class=HTMLResponse)
async def admin_event_edit(request: Request, event_id: str):
    return templates.TemplateResponse("admin/event_edit.html", {"request": request, "event_id": event_id})


@app.get("/admin/events/{event_id}/checkin", response_class=HTMLResponse)
async def admin_checkin(request: Request, event_id: str):
    return templates.TemplateResponse("admin/checkin.html", {"request": request, "event_id": event_id})


@app.get("/admin/events/{event_id}/payroll", response_class=HTMLResponse)
async def admin_payroll(request: Request, event_id: str):
    return templates.TemplateResponse("admin/payroll.html", {
        "request": request,
        "event_id": event_id,
        "payroll_enabled": settings.FEATURE_PAYROLL_ENABLED,
    })


@app.get("/admin/events/{event_id}/intendencia")
async def admin_intendencia(event_id: str):
    """Redirección: intendencia quedó fusionada en check-in."""
    from fastapi.responses import RedirectResponse
    return RedirectResponse(url=f"/admin/events/{event_id}/checkin", status_code=307)


@app.get("/staff", response_class=HTMLResponse)
async def staff_dashboard(request: Request):
    """Dashboard para usuarios checkin - solo sus eventos asignados."""
    return templates.TemplateResponse("admin/staff_dashboard.html", {"request": request})


@app.get("/coordinador", response_class=HTMLResponse)
async def coordinator_dashboard(request: Request):
    """Panel del coordinador: lista de eventos donde es coordinador."""
    return templates.TemplateResponse("coordinator/dashboard.html", {"request": request})


@app.get("/coordinador/evento/{event_id}", response_class=HTMLResponse)
async def coordinator_event(request: Request, event_id: str):
    """Panel del coordinador: equipo a evaluar en un evento."""
    return templates.TemplateResponse("coordinator/evaluate.html", {
        "request": request,
        "event_id": event_id,
    })


@app.get("/", response_class=HTMLResponse)
async def root(request: Request, db: AsyncSession = Depends(get_db)):
    """Root — Landing principal de la empresa (SSR con contenido desde la BD)."""
    from app.services import content as content_service
    try:
        content = await content_service.get_homepage_content(db)
    except Exception:
        # Si la tabla aún no existe (pre-migración), servir home sin datos.
        content = {"sections": {}, "services": [], "news": [], "gallery": []}
    return templates.TemplateResponse(
        "landing/home.html",
        {"request": request, "content": content},
    )


@app.get("/colaboradores", response_class=HTMLResponse)
async def collaborators_landing(request: Request):
    """Sub-landing de colaboradores/operadores."""
    return templates.TemplateResponse("landing/collaborators.html", {"request": request})
