# IMPLEMENTATION PLAN — Una sola sesión activa por usuario

> Funcionalidad de seguridad: cada usuario con **una única sesión activa en un solo dispositivo**;
> un nuevo login invalida la sesión anterior (tokens incluidos), con el modo offline 100% intacto.
> Metodología por fases; este archivo es la fuente de verdad entre sesiones.
> *(El plan de la funcionalidad anterior — historial de eventos — está cerrado y disponible en git: `8238bcf`.)*

---

## ESTADO GLOBAL

| Fase | Estado |
|------|--------|
| 1. Auditoría de autenticación y offline | ✅ COMPLETADA (aprobada) |
| 2. Diseño de la solución | ✅ COMPLETADA (aprobada) |
| 3. Implementación del control de sesiones | ✅ COMPLETADA (commit bb810c4) |
| 4. Integración en el frontend | ✅ COMPLETADA (commit 3a2cd32) |
| 5. Pruebas de seguridad y funcionamiento | ✅ COMPLETADA — FUNCIONALIDAD TERMINADA |

> **CIERRE**: una sesión activa por usuario. Login = bump de `session_epoch` → invalida
> access+refresh previos en cualquier dispositivo. Validación en get_current_user/refresh/WS
> con 401 distintivo. Logout real (cerró hallazgo #29 de la auditoría). Offline intacto:
> colas/Dexie nunca se purgan; sesión reemplazada → aviso + re-login + cola conservada.
> Tests: `test_single_session.py` **10/10** + regresión **50/50**. Smoke E2E del ciclo
> completo en verde. Deploy sin disrupción (tokens actuales siguen válidos como epoch 0).
> Migración `add_session_epoch` — **corre `alembic upgrade head` en la VPS al desplegar**
> (el entrypoint de Docker lo hace automáticamente).

---

## FASE 1 — Auditoría (COMPLETADA)

### Cómo funciona hoy (verificado en código)
- **JWT stateless** (PyJWT HS256): access 30 min + refresh 7 días deslizante, ambos con `jti`,
  guardados en localStorage. `services/auth.py:29-68`.
- **Login** (`routers/auth.py:67-113`): emite el par de tokens; NO rastrea sesiones previas →
  hoy existen sesiones simultáneas ilimitadas.
- **Validación por petición** (`dependencies/auth.py:17-68`): decode → check jti revocado →
  **carga el User desde BD** (ya hay query por petición → un chequeo extra cuesta ~0).
- **Refresh** (`routers/auth.py:344-391`): rotación (revoca refresh viejo, emite par nuevo).
  No revoca access viejo ni sesiones de otros dispositivos.
- **Revocación**: tabla `revoked_tokens` + `revoke_token`/`is_token_revoked` (infraestructura reutilizable).
- **Logout**: stub 501 (`auth.py:394-401`); `/logout/{jti}` existe pero nadie lo llama (hallazgo #29 auditoría).
- **Frontend** (`frontend/js/auth.js`): interceptor global de fetch (inyecta Authorization, reintenta
  1 vez tras refresh en 401, excluye auth endpoints); refresh proactivo 25 min; idle logout 15 min.
- **WS** (`websockets/router.py`): token validado SOLO al conectar.

### Modo offline (dependencias críticas)
- Páginas offline (check-in/nómina): Dexie `ayc_events` + Service Worker; nunca idle-logout.
- `sync.js:14-18`: la cola se sincroniza con `Authorization` del token guardado; en fallo
  (401/403/otro) → reintenta cada 30 s y **NUNCA borra la cola** → los datos locales están a salvo.
- **Conflicto clave**: sesión invalidada mientras el dispositivo está offline → al reconectar el
  interceptor intentaría refresh en bucle → se necesita un **401 distinguible**.

### Riesgos identificados
1. Access viejo vive 30 min si solo se revoca refresh → invalidar ambos.
2. Interceptor reintenta → sin señal distintiva habría ciclos de redirect.
3. WS ya conectado sobrevive hasta expirar access (≤30 min) — ventana aceptable, documentada.
4. Tokens actuales sin identificador nuevo → migración suave (ver diseño: cero disrupción).
5. Logout real pendiente (se resuelve aquí de paso).

### Reutilización
- 3 únicos puntos de validación: `get_current_user`, `refresh_token`, `_validate_ws_token`.
- User ya se carga de BD en cada petición. Interceptor de auth.js = gancho para el 401 especial.

---

## FASE 4 — Frontend (COMPLETADA)

### Archivos modificados
1. `frontend/js/auth.js`:
   - `SESSION_REPLACED_DETAIL` + `isSessionReplacedResponse()` + `handleSessionReplaced()`
     (idempotente): limpia SOLO tokens, NUNCA Dexie/colas → redirect con `?reason=otro-dispositivo`.
   - `redirectToLogin(reason)`: acepta motivo (decide admin vs enrolamiento ANTES de limpiar).
   - Interceptor 401: comprueba el detail distintivo ANTES de refresh/reintento (sin bucles).
   - `doRefresh`: detecta el 401 distintivo y maneja de una vez; el catch no limpia si ya se manejó.
   - `shouldIntercept`: excluye `/api/auth/logout`.
   - `logout()`: llama al endpoint real (Authorization + refresh_token en body, skip interceptor)
     antes de limpiar localmente.
2. `frontend/js/sync.js`: flag `sessionReplaced` + detalle distintivo → detiene reintentos
   (`stopAutoSync`), evento `sync-session-replaced`, cola CONSERVADA; se rehabilita al recargar
   tras re-login (`startAutoSync` resetea el flag).
3. `backend/app/templates/admin/login.html` + `landing/operator_login.html`: aviso rojo
   "Tu sesión se cerró porque iniciaste sesión en otro dispositivo" cuando `?reason=otro-dispositivo`.
4. `.min.js` regenerados (`npm run build`: 6 OK — producción sirve min; los min no van a git).

### Verificación
- `node --check` OK en auth.js y sync.js · 2 templates compilan · build completo.

### Modo offline: SIN CAMBIOS de comportamiento
No se toca Dexie/SW/colas. Único delta: 401 distintivo → aviso + re-login con cola intacta.

---

## FASE 3 — Backend (COMPLETADA)

### Archivos modificados
1. `alembic/versions/add_session_epoch.py` (NUEVO): columna `users.session_epoch INT NOT NULL DEFAULT 0`.
   down_revision=`add_rut_deadline`. **Migración ya aplicada en BD local de dev.**
2. `models/users.py`: campo `session_epoch` (+ import Integer).
3. `services/auth.py`: `SESSION_REPLACED_DETAIL`; `create_access_token`/`create_refresh_token`
   aceptan `session_epoch` y lo embeben como claim `epoch`.
4. `routers/auth.py`:
   - `login`: bump `session_epoch += 1` antes de emitir (invalida tokens previos).
   - `_build_login_response` y `refresh`: emiten con epoch vigente; `refresh` rechaza con
     401 `SESSION_REPLACED_DETAIL` si el epoch difiere (import añadido).
   - `POST /logout`: **real** (era stub 501) — bump de epoch + revoca jti del access (header)
     y del refresh (body opcional `{"refresh_token"}`) + AuditLog. Cierra hallazgo #29.
5. `dependencies/auth.py` (`get_current_user`): comparación epoch tras cargar user → 401 distintivo.
6. `websockets/router.py` (`_validate_ws_token`): misma comparación (conexiones nuevas).

### Verificación ejecutada
- `import app.main` OK · `alembic upgrade head` OK (columna confirmada con `\d users`).
- Smoke E2E: login A 200 → login B 200 → token A 401 · token B 200 · refresh A 401 ·
  logout B 200 → token B 401. **Ciclo de sesión única completo funcionando.**

### Siguiente paso (Fase 4 — frontend)
1. `frontend/js/auth.js`: interceptor y refresh detectan 401 con detail
   `"Sesión reemplazada por otro dispositivo"` → NO reintentar → limpiar SOLO tokens
   (access/refresh/user de localStorage, NUNCA Dexie) → redirect `/admin/login?reason=otro-dispositivo`.
   `logout()` debe llamar `POST /api/auth/logout` (con refresh_token en body) antes de limpiar.
2. `backend/app/templates/admin/login.html` + `landing/operator_login.html`(si aplica):
   leer `?reason=otro-dispositivo` → aviso claro.
3. `frontend/js/sync.js`: 401 distintivo → detener reintentos + estado "requiere login", cola intacta.
   OJO: `backend/frontend/js/*.js` es el árbol servido → sincronizar o editarlo también.

---

## FASE 2 — Diseño: "SESSION EPOCH" (COMPLETADA)

### Estrategia
Columna `users.session_epoch INT NOT NULL DEFAULT 0`. Los tokens llevan claim `epoch`.
**Login → epoch += 1** → invalida automáticamente TODOS los access+refresh previos del usuario
(sin rastrearlos). Los 3 puntos de validación comparan `token.epoch == user.session_epoch`;
si difiere → **401 con detail único** `"Sesión reemplazada por otro dispositivo"`.

### Cambios concretos
1. **Migración alembic** (`add_session_epoch`): 1 columna, default 0, sin backfill extra.
2. **`models/users.py`**: campo `session_epoch`.
3. **`services/auth.py`**: `create_access_token`/`create_refresh_token` aceptan `session_epoch`;
   constante `SESSION_REPLACED_DETAIL`.
4. **`routers/auth.py`**:
   - `login`: bump de epoch antes de emitir tokens.
   - `refresh`: chequeo epoch → 401 distintivo; emite par nuevo con epoch vigente.
   - `POST /logout` (el stub 501 se vuelve real): usa el access del header → bump de epoch +
     revoca su jti (+ refresh si viene en body). De paso cierra el hallazgo #29 de la auditoría.
5. **`dependencies/auth.py`** (`get_current_user`) y **`websockets/router.py`** (`_validate_ws_token`):
   comparación epoch tras cargar el user (0 queries extra).
6. **Fase 4 — frontend**:
   - `auth.js`: interceptor y refresh detectan el 401 distintivo → NO reintentan → limpian SOLO
     tokens (nunca Dexie/colas) → redirect a `/admin/login?reason=otro-dispositivo`.
   - `login.html`: mensaje claro si `reason=otro-dispositivo`.
   - `sync.js`: 401 distintivo → detiene reintentos, marca "requiere inicio de sesión", cola intacta.
   - `auth.js logout()`: llamar al endpoint real antes de limpiar.

### Compatibilidad y despliegue (cero disrupción)
Tokens actuales sin claim → `payload.get("epoch", 0) == 0 == user.session_epoch` → **siguen
válidos** tras el deploy. El cambio solo aplica a partir del próximo login de cada usuario.

### Impacto offline: NINGUNO
No se toca Dexie, SW, colas ni endpoints de sync. La única diferencia: una sesión reemplazada
recibe 401 distintivo al reconectar → mensaje + re-login, datos locales preservados.

### Instrucciones para continuar (nueva sesión)
1. Leer este archivo. Si Fase 2 aprobada → Fase 3: aplicar los cambios 1-5 de arriba (backend),
   commit `feat(auth): session epoch - una sesion activa por usuario`.
2. Fase 4: punto 6 (frontend), commit aparte.
3. Fase 5: `tests/test_single_session.py` con los 13 escenarios del requerimiento (los automatizables),
   regresión (test_auth_services, test_operators, test_checkin_overquota), smoke, docs, commit + push.

---

*Actualizado: Fase 1 completada; Fase 2 presentada esperando aprobación. Sin cambios de código aún.*
