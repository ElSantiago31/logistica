# A&C Logística — Gestión de Personal Eventual

Sistema web para la **producción de eventos**: enrola operadores, los asigna a eventos por **jornada (fecha)** y **etapa**, hace **check-in con escáner QR/PDF417** (con modo offline PWA), envía **invitaciones y recordatorios por WhatsApp**, y calcula **nómina/planillas de pago** (Excel/PDF) — con consolidados por evento, por jornada y por etapa.

> App name: **AyC Eventos — Gestión de Personal Eventual** (`APP_NAME` en `.env`).

---

## ✨ Funcionalidades principales

| Módulo | Descripción |
|---|---|
| **Operadores** | Autorregistro con validación de documentos (cédula frente/dorso, RUT, EPS/ARL), aprobación de admins, historial de participación y evaluaciones. |
| **Eventos multi-jornada** | Un evento tiene N fechas (jornadas). Personal requerido, cupos de coordinador, check-in, asistencia y nómina se gestionan **por jornada**, con consolidado del evento. UI con **pestañas por fecha** (mismo patrón que las etapas). |
| **Etapas** | `previa / avanzada / evento / desmontaje`: personal distinto por etapa; el mismo operador en varias etapas genera doble turno (se paga por etapa). |
| **Check-in** | Escáner QR/PDF417 en el browser, **PWA offline** (IndexedDB/Dexie) con sincronización por lotes, un registro de asistencia **por jornada** y reconcile anti-duplicados. WebSocket en tiempo real. |
| **WhatsApp (Zenvia)** | Invitaciones y recordatorios con plantillas; confirmación/rechazo por palabras clave vía webhook. |
| **Nómina** | Planilla de pago por coordinador (Excel), facturas individuales/masivas (PDF), fotos de firmas, filtro por jornada/etapa. |
| **Referidos** | Códigos de referente con cuotas por evento e importación desde planilla F11. |
| **Panel de contenido** | Landing pública editable (servicios, galería, noticias, hero), **PQRSF** con respuestas por email, SEO. |
| **Gerencia** | Monitoreo en vivo de eventos y reportes para dirección. |
| **Auditoría** | Historial de cambios por evento (quién, cuándo, antes → después) y logs de seguridad. |

---

## 🧱 Stack

- **Backend:** FastAPI 0.111 (Python), Uvicorn, SQLAlchemy 2 async (asyncpg), Alembic, PyJWT + passlib/bcrypt, slowapi (rate limit), openpyxl/reportlab/PyMuPDF (Excel/PDF), httpx (Zenvia), aiosmtplib (email).
- **Base de datos:** PostgreSQL 16.
- **Frontend:** Jinja2 (server-rendered) + Tailwind CSS, Vanilla JS + HTMX, Dexie.js (PWA offline), html5-qrcode. Minificación con Terser en el build de Docker (`JS_SUFFIX=.min`).
- **Infra:** Docker Compose (dev y prod), Nginx + Let's Encrypt (certbot).

---

## 📁 Estructura del repositorio

```
├── backend/
│   ├── app/
│   │   ├── routers/        # endpoints (auth, events, operators, payroll, sync, …)
│   │   ├── services/       # lógica de negocio
│   │   ├── models/         # SQLAlchemy (async)
│   │   ├── schemas/        # Pydantic
│   │   ├── templates/      # Jinja2 (admin, gerencia, landing)
│   │   ├── websockets/     # tiempo real (check-in, intendencia, nómina)
│   │   └── dependencies/   # auth, rate limit, db
│   ├── alembic/            # migraciones
│   ├── tests/              # pytest async (33 suites E2E/API)
│   ├── scripts/            # utilidades (p. ej. promote_owner.py)
│   ├── requirements.txt
│   └── run_server.py       # levanta uvicorn (auto-venv, reload)
├── frontend/               # JS público + build (Terser) + Tailwind
├── nginx/  certbot/        # proxy inverso y SSL (producción)
├── docs/                   # documentación por módulo (ver índice abajo)
├── docker-compose.yml      # desarrollo (postgres :5433 + pgAdmin :5050)
├── docker-compose.prod.yml # producción (postgres, backend, nginx, certbot)
└── deploy.sh
```

---

## 🚀 Puesta en marcha local

**Requisitos:** Python 3.11+, Docker (para PostgreSQL), Node.js (solo si modificas el frontend minificado).

1. **Base de datos** (contenedor de desarrollo):

   ```bash
   docker compose up -d postgres
   # PostgreSQL queda expuesto en localhost:5433 (mapeo del compose dev)
   ```

2. **Entorno y variables:**

   ```bash
   python -m venv backend/venv
   # Windows: backend\venv\Scripts\pip install -r backend/requirements.txt
   # Linux:   backend/venv/bin/pip install -r backend/requirements.txt
   cp .env.example .env    # ajusta credenciales y DATABASE_URL (puerto 5433)
   ```

3. **Migraciones:**

   ```bash
   cd backend
   alembic upgrade head
   ```

4. **Servidor** (usa el venv automáticamente y hace hot-reload):

   ```bash
   python run_server.py
   # API + admin panel en http://127.0.0.1:8000  (docs interactivas: /docs)
   ```

5. **Primer usuario owner** (rol máximo, para inicializar el panel):

   ```bash
   cd backend
   python scripts/promote_owner.py <documento>
   ```

> Guía detallada: [`docs/SETUP_LOCAL.md`](docs/SETUP_LOCAL.md) · [`docs/GUIA_DESARROLLO.md`](docs/GUIA_DESARROLLO.md)

---

## ✅ Tests

Tests E2E/API contra PostgreSQL (usan `TEST_DATABASE_URL`):

```bash
cd backend
python -m pytest tests -q
```

Suites destacadas: jornadas multi-día (27), check-in por etapa (8), nómina, referidos/cuotas F11, importación de operadores, aprobaciones, PQRSF, seguridad (sesión única, roles owner/consulta).

---

## 🏭 Despliegue (VPS)

```bash
git pull
docker compose -f docker-compose.prod.yml up -d --build
```

El build de producción minifica el JS (Terser), sirve assets con sufijo `.min` y monta volúmenes persistentes para fotos y contenido.

Runbook completo: [`docs/RUNBOOK_VPS.md`](docs/RUNBOOK_VPS.md) · [`docs/GUIA_DESPLIEGUE.md`](docs/GUIA_DESPLIEGUE.md)

---

## 👥 Roles

`owner` > `superadmin` > `admin` (gestión completa) · `gerencia` (monitoreo/reportes) · `coordinador` (admite personal en sus cupos) · `checkin` (puerta: check-in e indumentaria) · `content_manager` (landing/PQRSF) · `consulta` (solo lectura) · `operator` (portal del operador).

---

## 📚 Documentación

| Documento | Contenido |
|---|---|
| [`docs/ARQUITECTURA.md`](docs/ARQUITECTURA.md) | Visión general, stack, diagramas de despliegue |
| [`docs/BACKEND_APIS.md`](docs/BACKEND_APIS.md) | Endpoints y contratos |
| [`docs/BACKEND_MODELOS.md`](docs/BACKEND_MODELOS.md) | Modelo de datos |
| [`docs/SETUP_LOCAL.md`](docs/SETUP_LOCAL.md) | Instalación paso a paso |
| [`docs/RUNBOOK_VPS.md`](docs/RUNBOOK_VPS.md) | Operación y despliegue en producción |
| [`docs/FASE4.0_EVENTOS.md`](docs/FASE4.0_EVENTOS.md) | Módulo de eventos |
| [`docs/FASE5_ETAPAS.md`](docs/FASE5_ETAPAS.md) | Etapas y doble turno |
| [`docs/FRONTEND_PWA.md`](docs/FRONTEND_PWA.md) | PWA offline y sincronización |
| [`docs/REFERIDOS.md`](docs/REFERIDOS.md) | Referidos y cuotas F11 |
| [`docs/PQRSF.md`](docs/PQRSF.md) | Peticiones, quejas y reclamos |
| [`docs/GERENCIA.md`](docs/GERENCIA.md) | Panel de gerencia |
| [`IMPLEMENTATION-PLAN.md`](IMPLEMENTATION-PLAN.md) | Plan maestro del feature multi-jornada |

---

## ⚠️ Seguridad

- **Nunca** subas `.env` al repositorio (usa `.env.example` como plantilla).
- Genera `JWT_SECRET_KEY` nuevo por entorno (`openssl rand -hex 32`).
- Contraseñas con bcrypt; JWT con access+refresh y sesión única; rate limiting en endpoints sensibles; auditoría de acciones.

