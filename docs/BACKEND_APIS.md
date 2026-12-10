# Backend — Routers, APIs y Servicios

> Documentación de todos los endpoints REST, servicios y esquemas del sistema.
> Última actualización: Junio 2026

---

## 1. Visión General

El backend expone una API REST bajo el prefijo `/api/*` y sirve templates HTML con Jinja2. Los routers se registran en `app/main.py`.

### Estructura

```
app/
├── routers/          # Endpoints (controllers)
│   ├── auth.py       # Prefijo: /api/auth
│   ├── operators.py  # Prefijo: /api/operators
│   ├── events.py     # Prefijo: /api/events
│   ├── catalogs.py   # Prefijo: /api/catalogs
│   ├── whatsapp.py   # Prefijo: /api/whatsapp
│   ├── sync.py       # Prefijo: /api/sync
│   ├── payroll.py    # Prefijo: /api/payroll
│   └── reports.py    # Prefijo: /api/reports
├── services/         # Lógica de negocio
├── schemas/          # Validación Pydantic
└── dependencies/     # Middleware/Dependencias
```

### Autenticación

Todos los endpoints protegidos usan `Depends(get_current_user)` o variantes:
- `get_current_user` — Decodifica JWT, retorna usuario (puede no estar activo)
- `get_current_active_user` — Verifica que el usuario esté activo
- `require_superadmin` — superadmin u owner
- `require_owner` — Solo owner (jerarquía superior)

### Rate Limiting

Algunos endpoints usan `@limiter.limit("N/minute")` via slowapi:
- Login: 5 req/min
- Registro: 3 req/min

---

## 2. Auth Router (`/api/auth`)

**Archivo:** `app/routers/auth.py`

### Endpoints Públicos

| Método | Ruta | Descripción | Rate Limit |
|---|---|---|---|
| `POST` | `/api/auth/login` | Login con documento + contraseña | 5/min |
| `POST` | `/api/auth/register` | Registro público de operadores | 3/min |
| `POST` | `/api/auth/refresh` | Refrescar access token | — |
| `POST` | `/api/auth/forgot-password` | Solicitar reset (documento + teléfono) | — |
| `POST` | `/api/auth/reset-password` | Resetear contraseña con token | — |

### Endpoints Protegidos

| Método | Ruta | Auth | Descripción |
|---|---|---|---|
| `POST` | `/api/auth/logout/{jti}` | User | Revocar token por JTI |
| `POST` | `/api/auth/logout` | Active User | **Logout real**: bump de `session_epoch` (invalida access+refresh de la sesión) + revoca jti del access y del refresh del body. Body opcional `{"refresh_token"}` |
| `POST` | `/api/auth/change-password` | Active User | Cambiar contraseña. **[SEGURIDAD]** Rechaza 400 si la nueva es igual a la actual o (operadores) igual a la autogenerada del import |
| `GET` | `/api/auth/password-status` | Active User | **[SEGURIDAD]** `{must_change_password: bool}` — true si el operador aún usa la contraseña autogenerada (doc+tipo). El guard del perfil lo usa para redirigir al cambio obligatorio |

**[CAMBIO OBLIGATORIO]** Operadores importados por Excel nacen con contraseña `NumDocumento+TipoDocumento` (ej: `1027522598CC`). El login responde `must_change_password=true` (detección stateless: el hash aún verifica contra ese patrón — funciona retroactivamente, sin migración) y la UI redirige de inmediato a `/enrolamiento/cambiar-password?next=…` (antes del paso legal, si aplica). La detección deja de cumplirse apenas el operador cambia su contraseña. Solo aplica a `user_type=operator` (staff nunca).

**[SESIÓN ÚNICA]** Cada login incrementa `users.session_epoch` → los tokens (access y refresh) de sesiones anteriores quedan invalidados en cualquier dispositivo. Los 3 puntos de validación (`get_current_user`, `/refresh`, WS) rechazan con `401 {"detail": "Sesión reemplazada por otro dispositivo"}` (mensaje distintivo que el frontend usa para avisar sin borrar datos offline). Tokens pre-deploy (sin claim `epoch`) siguen válidos como epoch 0.
| `GET` | `/api/auth/me` | Active User | Info del usuario actual |

### Endpoints Superadmin / Owner

| Método | Ruta | Descripción |
|---|---|---|
| `POST` | `/api/auth/admins` | Crear staff (según jerarquía, ver tabla) |
| `GET` | `/api/auth/admins` | Listar staff |
| `PUT` | `/api/auth/admins/{admin_id}` | Actualizar staff (según jerarquía) |
| `DELETE` | `/api/auth/admins/{admin_id}` | Desactivar staff (según jerarquía) |
| `DELETE` | `/api/auth/admins/{admin_id}/permanent` | Hard delete — **solo Owner** |

Jerarquía Owner/SuperAdmin (el Owner hereda TODO lo de superadmin):

| Acción | Owner | Superadmin | Admin |
|---|---|---|---|
| Crear / promover / degradar SuperAdmin | ✅ | ❌ 403 | ❌ |
| Desactivar SuperAdmin ajeno | ✅ | ❌ 403 | ❌ |
| Hard delete (cualquier staff, nunca Owners) | ✅ | ❌ 403 | ❌ |
| Editar cuenta Owner ajena | ❌ (solo self) | ❌ 403 | ❌ |
| Crear admin / web_admin / gerencia / checkin | ✅ | ✅ | solo checkin |

Protecciones: el rol Owner **no se asigna por API** (bootstrap: `python -m scripts.promote_owner <documento>`, idempotente) · los Owners nunca se eliminan permanentemente · no se puede dejar el sistema sin Owners activos (ni por auto-desactivación ni por auto-degradación).

### Rol Consulta (solo lectura)

Ver e **imprimir nómina** y **consultar operadores**. Sin escritura en ningún endpoint. Creable por Owner/Superadmin desde `/admin/superadmin`.

| Módulo | Puede ✅ | Bloqueado ❌ (403) |
|---|---|---|
| Nómina | `GET /events/{id}/payable`, `GET /events/{id}/status`, `GET /events/{id}/planilla-coordinador` (+ Imprimir PDF de la página) | firmar, pagar, facturas (individual/bulk), sync, uniformes, evaluaciones, planilla-debug, novedades |
| Operadores | `GET /api/operators/`, `GET /{user_id}` (detalle con RUT/cédulas) | PUT, DELETE, approve/reject, foto, bloquear |
| Eventos | `GET /api/events/` (solo para navegar: botón "Nómina" por evento) | crear/editar/eliminar/asignar/importar |

UI: login redirige a `/admin/operators` · nav muestra solo Eventos y Operadores · nómina en modo "Solo lectura" (mantiene Imprimir y descarga de planilla) · `_PERMITTED_VIEW` en `payroll.py` es la fuente de verdad de nómina.

### Detalle de Endpoints

#### `POST /api/auth/login`
```json
// Request
{ "document_number": "12345678", "password": "mipassword" }

// Response 200
{
  "access_token": "eyJ...",
  "refresh_token": "eyJ...",
  "token_type": "bearer",
  "expires_in": 900,
  "user": {
    "id": "uuid", "email": "...", "first_name": "...",
    "last_name": "...", "user_type": "operator", "role_name": "Bouncer"
  }
}
```
- Registra audit log (`action: "login"`)
- Actualiza `last_login`

#### `POST /api/auth/register`
```json
// Request (OperatorRegisterRequest)
{
  "email": "...", "password": "...", "first_name": "...", "last_name": "...",
  "phone": "...", "document_type": "CC", "document_number": "...",
  "eps_id": "uuid", "arl_id": "uuid", "city": "...", "address": "...",
  "locality": "...", "blood_type": "O+", "emergency_contact_name": "...",
  "emergency_contact_phone": "...", "whatsapp": "...",
  "has_protocol_experience": true, "event_size_experience": "500",
  "education_level": "secundaria", "shoe_size": "42", "shirt_size": "M",
  "pants_size": "32", "jacket_size": "M", "experience_roles": ["uuid1", "uuid2"]
}
```
- Crea `User` + `Operator` en una transacción
- Auto-aprueba (`is_verified=True, is_approved=True`)
- `experience_roles` se serializa como JSON string
- Valida duplicados de email y documento (solo activos)
- Registra audit log (`action: "register"`)

#### `POST /api/auth/forgot-password`
- Verifica documento + teléfono (no revela si existe)
- Genera token JWT de recuperación (15 min)
- Retorna token para que el frontend muestre formulario de reset

#### `POST /api/auth/change-password`
- Requiere contraseña actual
- Valida que nueva contraseña y confirmación coincidan
- Registra audit log

---

## 3. Operators Router (`/api/operators`)

**Archivo:** `app/routers/operators.py`

### Endpoints del Operador (autenticado como operador)

| Método | Ruta | Descripción |
|---|---|---|
| `GET` | `/api/operators/me` | Dashboard del operador |
| `GET` | `/api/operators/profile` | Obtener mi perfil |
| `PUT` | `/api/operators/profile` | Actualizar mi perfil |
| `POST` | `/api/operators/photo/enrollment` | Subir foto durante enrolamiento |
| `GET` | `/api/operators/me/profile` | Mi perfil completo (incluye estado RUT: `has_rut`, `rut_days_remaining`, `rut_deadline_at`) |
| `POST` | `/api/operators/me/rut` | Subir RUT en PDF (self-service). Limpia `rut_deadline_at` y desbloquea la asignación a eventos |

### Endpoints Admin (coordinator/superadmin)

| Método | Ruta | Descripción |
|---|---|---|
| `GET` | `/api/operators/` | Listar operadores (con filtros) |
| `GET` | `/api/operators/{id}` | Detalle de operador |
| `GET` | `/api/operators/{id}/events` | **Historial de participación en eventos** (paginado `skip`/`limit`, orden fecha desc; una fila por asignación → doble turno visible; campos: evento, rol, etapa, estado, tarifa, coordinador). Permisos: owner/superadmin/admin/consulta o self |
| `PUT` | `/api/operators/{id}` | Actualizar perfil operador |
| `DELETE` | `/api/operators/{id}` | Desactivar operador (soft delete) |
| `POST` | `/api/operators/{id}/photo` | Subir foto de operador |

### Aprobación de operadores (SuperAdmin/Admin)

| Método | Ruta | Permiso | Descripción |
|---|---|---|---|
| `GET` | `/api/operators/pending` | SuperAdmin/Admin | Listar pendientes con el **perfil completo de registro**: datos personales (nacimiento, género, RH), ubicación (dirección/ciudad/localidad), contacto + emergencia, EPS/pensión, educación/roles/experiencia/tallas, referido (`referral_code`, `referrer_name`) y rutas de documentos |
| `POST` | `/api/operators/{id}/approve` | SuperAdmin/Admin | Aprobar operador pendiente (`is_approved=True`) |
| `POST` | `/api/operators/{id}/reject` | SuperAdmin/Admin | Rechazar operador pendiente (desactiva cuenta + limpia archivos; body opcional `{"reason": "..."}`) |

> UI: pestaña "⏳ Pendientes" en `/admin/operators` (visible para `admin` y `superadmin`).

### Funciones Auxiliares
- `save_operator_photo()` / `save_operator_photo_bytes()` (services/photos.py) — Guardan la foto con Pillow como **WebP** (completa máx 1024px q82 + miniatura 256×256 q80, EXIF corregido, nombre `op_<uid>_<rand>.webp` con sufijo único anti-caché-rancia). Migración de fotos antiguas JPEG/PNG: `scripts/optimize_photos_webp.py` (no destructivo, reanudable). Entrega: nginx cachea `/static/photos/` 7d y el SW usa stale-while-revalidate.

---

## 4. Events Router (`/api/events`)

**Archivo:** `app/routers/events.py`

| Método | Ruta | Auth | Descripción |
|---|---|---|---|
| `POST` | `/api/events/` | User | Crear evento |
| `GET` | `/api/events/` | User | Listar eventos (con filtros) |
| `GET` | `/api/events/{id}` | User | Detalle del evento |
| `PUT` | `/api/events/{id}` | User | Actualizar evento |
| `DELETE` | `/api/events/{id}` | User | Eliminar evento |
| `POST` | `/api/events/{id}/assign` | User | Asignar operadores al evento |
| `POST` | `/api/events/{id}/quick-add` | Admin/Superadmin | ⚡ Incorporación Rápida: registra persona de última hora como operador "solo evento" (ghost) y lo asigna confirmado a la etapa `evento`. Reutiliza operador real si el documento ya existe (`mode=existing`). 409 si ya está asignado. |
| `GET` | `/api/events/{id}/availability` | User | Verificar disponibilidad de operadores |
| `GET` | `/api/events/{id}/assignments` | User | Listar asignaciones del evento |


### Etapas de evento (FASE 5)

Needs, cuotas y asignaciones soportan `stage`: `previa` | `avanzada` | `evento` | `desmontaje` (default `evento`; cualquier payload sin `stage` equivale a `evento` -> compatible con clientes legacy). Detalle completo en [FASE5_ETAPAS.md](FASE5_ETAPAS.md).

- `POST /api/events/` y `PUT /api/events/{id}`: needs/quotas con `stage`; unicidad `(role, stage)` y `(coordinador, stage)`.
- `GET /api/events/{id}` y listado: incluye `stage` en cada need/quota/assignment y bloque `by_stage` con `needed`/`confirmed`/`quota_total`/`quota_used` por etapa.
- `POST /api/events/{id}/assign`: body acepta `stage` opcional (flujo actual: la UI ya no la envía; la etapa se define en el check-in); dedup por `(event, stage, operator)`; tarifa autollenada por `(event, role, stage)` con fallback; respuesta con `double_shift` (**novedad "doble_turno"** registrada en el módulo de novedades; visible solo en la última jornada del operador).
- ⚡ **Incorporación Rápida (`POST /{id}/quick-add`)**: crea usuario fantasma (`is_active=false`, `email=NULL`, password aleatoria) + `operator.event_only=true`, asignación `confirmed` en etapa `evento` con rol/tarifa del primer staff_need de esa etapa. Si el documento ya pertenece a un operador real, asigna el existente (`mode="existing"`); si ya está asignado al evento → `409`. Purga automática: al eliminar la última asignación o el evento, el ghost se borra físicamente (junto a su usuario). `GET /{id}/assignments` incluye `is_event_only` por fila (badge "SOLO EVENTO" en el admin). Si la persona después se registra con ese documento, toma la cuenta y hereda la asignación.
- Import Excel: columna opcional `ETAPA` (default `evento`; valor invalido -> warning + `evento`); cupo del coordinador consume solo de la etapa de la fila.
- Check-in (`/api/sync/events/{id}/checkin`): asignaciones identificadas por `(assignment_id, stage)`; un operador puede tener check-in en varias etapas. El check-in acepta `stage` opcional para mover al operador a la etapa en la que realmente ingresa.
- `PATCH /api/sync/assignments/{id}/stage`: cambia la etapa de una asignación antes o después del check-in (`{"stage": "desmontaje"}`). Si ya hay check-in, anota `cambio_etapa:OLD->NEW` en el AttendanceLog (visible en el log de ingresos y su CSV).
- `GET /api/sync/events/{id}/attendance-log.xlsx`: log completo de ingresos en **Excel** (el formato del botón 📥 Descargar del check-in). Siempre abre con columnas separadas y tildes correctas en cualquier Excel/Sheets (el CSV depende de la configuración regional del equipo: separador de listas y detección del BOM UTF-8). Filas ordenadas por ingreso más reciente primero y **"Fecha Ingreso" en hora Colombia** (UTC-5). Acepta `?jornada_id=` para filtrar por día.
- `GET /api/sync/events/{id}/attendance-log.csv`: misma data en CSV (delimitador `;`, primera línea `sep=;`, BOM UTF-8, hora Colombia) — para scripts/automatizaciones; en Excel no es 100% confiable según el equipo.

### Jornadas / eventos multi-día

Un evento define N **jornadas** (fechas); personal, check-in y nómina son independientes por jornada. Compatibilidad: evento sin `jornadas` = 1 jornada (= `start_date`); los selectores de UI solo aparecen con 2+.

- `POST /api/events/` / `PUT /api/events/{id}`: `jornadas: [{fecha, label, orden}]` (unicidad `(event, fecha)`; el PUT reemplaza el set — no se puede quitar una jornada con asignaciones, 409). Needs/quotas aceptan `jornada_id`; en **create** (y en el PUT, para fechas recién agregadas) aceptan `jornada_fecha` (`YYYY-MM-DD`) que el backend resuelve contra las jornadas del payload (el cliente aún no conoce los IDs). Needs sin jornada → primera jornada. El reemplazo de jornadas corre ANTES del merge de needs para validar referencias contra el set nuevo (400 claro, no FK 500).
- `POST /api/events/{id}/assign`: acepta `jornada_id` (día específico) o `todas_jornadas: true` (una asignación por CADA día; el operador trabaja todo el evento). Dedup `(event, jornada, stage, operator)`. Sin ninguna → primera jornada (compatibilidad).
- Check-in (`/api/sync/events/{id}/checkin` y batch `/api/sync/attendance`): `jornada_id` opcional; sin él → única jornada o la que coincide con la fecha del check-in (hora Colombia; el offline puede sincronizarse días después). Un registro de asistencia POR `(event, jornada, operator)`; repetir el día → reconcile. La asignación que pasa a `checked_in` es la de ESA jornada.
- `GET /api/sync/events/{id}/offline-data`: incluye `jornadas: [{id, fecha, label, orden}]`, `jornada_id` por assignment y por `staff_needs`.
- CSV `attendance-log.csv?jornada_id=`: filtra ingresos por jornada; planilla por jornada vía `jornada_id` (404/400 si no pertenece al evento).

### Ciclo de vida de evento
```
draft → published → in_progress → completed
                   → cancelled
```

---

## 5. Catalogs Router (`/api/catalogs`)

**Archivo:** `app/routers/catalogs.py`

| Método | Ruta | Descripción |
|---|---|---|
| `GET` | `/api/catalogs/eps` | Listar EPS |
| `GET` | `/api/catalogs/arl` | Listar ARL |
| `GET` | `/api/catalogs/roles` | Listar roles de operadores |

Todos son endpoints públicos (sin autenticación).

`/api/catalogs/roles` excluye por defecto los roles exclusivos de eventos (`is_event_only=true`: Coordinadores, roles Avanzada, "Operador Activaciones", etc.), pensados para staffing de eventos e importación de personal — los flujos de evento los consultan con `?include_event_only=true`.

---

## 6. WhatsApp Router (`/api/whatsapp`)

**Archivo:** `app/routers/whatsapp.py`

| Método | Ruta | Auth | Descripción |
|---|---|---|---|
| `POST` | `/api/whatsapp/webhook` | No | Recibir mensajes entrantes (Zenvia webhook) |
| `POST` | `/api/whatsapp/events/{id}/invite` | User | Enviar invitaciones a operadores |
| `POST` | `/api/whatsapp/events/{id}/remind` | User | Enviar recordatorio |
| `POST` | `/api/whatsapp/pending` | User | Procesar cola de mensajes pendientes |
| `GET` | `/api/whatsapp/queue` | User | Ver estado de la cola |
| `GET` | `/api/whatsapp/config` | User | Ver configuración Zenvia |
| `PUT` | `/api/whatsapp/assignments/{id}` | User | Actualizar estado de asignación |

### Webhook
El webhook recibe mensajes de WhatsApp y procesa palabras clave:
- "CONFIRMAR" → `assignment.status = "confirmed"`
- "RECHAZAR" → `assignment.status = "rejected"`

---

## 7. Sync Router (`/api/sync`)

**Archivo:** `app/routers/sync.py`

| Método | Ruta | Auth | Descripción |
|---|---|---|---|
| `GET` | `/api/sync/events/{id}/offline` | User | Descargar datos offline para un evento |
| `POST` | `/api/sync/events/{id}/attendance` | User | Sincronizar registros de asistencia |
| `GET` | `/api/sync/events/{id}/status` | User | Estado de sincronización |
| `GET` | `/api/sync/events/{id}/attendance` | User | Obtener registros de asistencia |
| `POST` | `/api/sync/events/{id}/checkin` | User | Check-in manual o QR (con `stage` opcional) |
| `PATCH` | `/api/sync/assignments/{id}/stage` | User | Cambiar etapa de una asignación (pre/post check-in) |
| `GET` | `/api/sync/events/{id}/attendance-log.xlsx` | User | Log de ingresos en Excel (incluye etapa; botón del check-in) |
| `GET` | `/api/sync/events/{id}/attendance-log.csv` | User | Log de ingresos en CSV (incluye etapa; para scripts) |

### Flujo Offline
1. Antes del evento: `GET /sync/events/{id}/offline` → IndexedDB
2. Durante el evento: Check-in local, se marca `is_offline=true`
3. Al recuperar conexión: `POST /sync/events/{id}/attendance` con registros pendientes

### Atribucion de cupos por referido (F11)
Operadores registrados con codigo de referido asignados a un evento SIN coordinador explicito quedan atribuidos a su referente (programmed_by/admitted_by + FKs), tanto en asignacion manual (assign_operators) como en import Excel. Por eso suman en las tarjetas de cupos del check-in del referente al hacer POST .../checkin y en GET .../coordinator-quotas. El coordinador explicito siempre gana (R1) y las asignaciones existentes no se modifican (R3). Ver docs/REFERIDOS.md seccion Atribucion de cupos (F11).

---

## 8. Payroll Router (`/api/payroll`)

**Archivo:** `app/routers/payroll.py`

| Método | Ruta | Auth | Descripción |
|---|---|---|---|
| `POST` | `/api/payroll/events/{id}/evaluations` | User | Crear evaluación post-evento |
| `GET` | `/api/payroll/events/{id}/evaluations` | User | Ver evaluaciones del evento |
| `POST` | `/api/payroll/events/{id}/calculate` | User | Calcular nómina del evento |
| `GET` | `/api/payroll/events/{id}` | User | Ver nómina del evento |
| `PUT` | `/api/payroll/{id}/status` | User | Actualizar estado de pago |
| `POST` | `/api/payroll/{id}/sign` | User | Firmar nómina (firma digital) |

### Cálculo de nómina
- Calcula `hours_worked × rate_per_hour = total_amount`
- Aplica deducciones
- `net_amount = total_amount - deductions`

---


### Planillas por etapa (FASE 5)

`GET /api/payroll/events/{id}/planilla-coordinador` acepta:

- `stage=previa|avanzada|evento|desmontaje`: limita la planilla a una sola etapa (el nombre de archivo incluye la etapa).
- `group_by=stage`: Excel con una hoja por etapa en orden cronologico (PREVIA -> AVANZADA -> EVENTO -> DESMONTAJE); tambien en PDF.
- Operador multi-etapa aparece en cada planilla de sus etapas con la fila marcada DOBLE TURNO (relleno amarillo + etiqueta; cobra la tarifa de cada etapa).

### Planillas por jornada

- La **FECHA del encabezado** de la planilla es la del DÍA que se descarga (el pago/liquidación es por jornada), no la de inicio del evento: con `jornada_id` muestra la fecha de esa jornada; con `group_by=jornada` cada hoja lleva la fecha de su día; sin filtro ni agrupado por día → fecha de inicio del evento.
- `jornada_id={id}`: limita la planilla a una sola jornada (el nombre de archivo incluye `_soloDiaN`).
- `group_by=jornada`: una hoja por día en orden cronológico (DIA 1, DIA 2, ...); aplica igual a Excel y PDF (el PDF se genera desde el Excel).

---

## 9. Reports Router (`/api/reports`)

**Archivo:** `app/routers/reports.py`

| Método | Ruta | Auth | Descripción |
|---|---|---|---|
| `GET` | `/api/reports/events/{id}/attendance.csv` | User | Exportar asistencia a CSV |
| `GET` | `/api/reports/events/{id}/payroll.csv` | User | Exportar nómina a CSV |
| `GET` | `/api/reports/events/{id}/evaluations.csv` | User | Exportar evaluaciones a CSV |
| `GET` | `/api/reports/operators.csv` | User | Exportar lista de operadores a CSV |

Todos generan archivos CSV con `StreamingResponse`.

---

## 10. Referrals Router (`/api/referrals`)

**Archivo:** `app/routers/referrals.py` — gestión de códigos de referido (SuperAdmin).
Documentación completa: [REFERIDOS.md](REFERIDOS.md)

| Método | Ruta | Auth | Descripción |
|---|---|---|---|
| `GET` | `/api/referrals/stats` | SuperAdmin | Métricas globales del módulo |
| `GET` | `/api/referrals/codes` | SuperAdmin | Lista de códigos con métricas del referente |
| `POST` | `/api/referrals/codes` | SuperAdmin | Generar código para un operador (`{"operator_id": "..."}`) |
| `PATCH` | `/api/referrals/codes/{code_id}` | SuperAdmin | Habilitar/deshabilitar código (`{"is_active": bool}`) |
| `GET` | `/api/referrals/export` | SuperAdmin | Exportar referidos a Excel (.xlsx) |
| `GET` | `/api/referrals/{operator_id}` | SuperAdmin | Detalle del referente (métricas + referidos) |

**Servicio:** `services/referrals.py` — códigos `AC-NOMBRE-XXXX`, validación,
registro de referidos (relación inmutable), métricas derivadas
(incluye referidos con `checked_in`), auditoría en
`referral_audit_logs`.

**Registro público:** `POST /api/auth/register` acepta `referral_code`
opcional; se valida fail-fast antes de crear el usuario (400 si inválido).

**Tests:** `tests/test_referrals.py` (25 casos).

---

## 11. Schemas Pydantic

**Archivos:** `app/schemas/`

### `schemas/auth.py`

| Schema | Uso | Campos principales |
|---|---|---|
| `LoginRequest` | Login | `document_number`, `password` |
| `LoginResponse` | Response login | `access_token`, `refresh_token`, `token_type`, `expires_in`, `user` |
| `UserBrief` | Info usuario | `id`, `email`, `first_name`, `last_name`, `user_type`, `role_name` |
| `RegisterRequest` | Registro base | Email, nombres, documento, password |
| `OperatorRegisterRequest` | Registro operador | Hereda + EPS, ARL, tallas, experiencia |
| `RegisterResponse` | Response registro | `id`, `email`, `message` |
| `RefreshTokenRequest` | Refresh | `refresh_token` |
| `ChangePasswordRequest` | Cambio password | `current_password`, `new_password`, `confirm_new_password` |

### `schemas/operators.py`
- Esquemas para CRUD de operadores con validación de campos

### `schemas/events.py`
- Esquemas para creación/actualización de eventos y asignaciones

---

## 12. Services (Lógica de Negocio)

### `services/auth.py`
- `hash_password(password)` → Hash con bcrypt
- `verify_password(plain, hash)` → Verificar hash
- `authenticate_user(db, document, password)` → Buscar usuario y verificar
- `create_access_token(user_id, email, user_type, role_name)` → JWT access (15 min)
- `create_refresh_token(user_id, email)` → JWT refresh (7 días)
- `decode_token(token)` → Decodificar JWT
- `revoke_token(db, jti, user_id, reason)` → Revocar token
- `is_token_revoked(db, jti)` → Verificar si está revocado

### `services/operators.py`
- Gestión de operadores, fotos, thumbnails

### `services/events.py`
- Gestión de eventos, asignaciones, transiciones de estado

### `services/whatsapp.py`
- Integración con Zenvia API
- Envío de plantillas, procesamiento de webhook
- Cola de mensajes con reintentos

---

## 13. Dependencies

### `dependencies/auth.py`
- `get_current_user` — Decodifica Bearer token, carga usuario de BD
- `get_current_active_user` — Extiende anterior, verifica `is_active=True`
- `require_superadmin` — Extiende anterior, verifica `user_type="superadmin"`

### `dependencies/rate_limit.py`
- Instancia de `Limiter` de slowapi
- Se aplica a endpoints específicos via decorador `@limiter.limit()`