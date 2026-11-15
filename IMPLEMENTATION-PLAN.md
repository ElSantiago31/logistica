# IMPLEMENTATION PLAN — Historial de participación de operadores en eventos

> Funcionalidad: consultar, desde el perfil/detalle de un operador, todos los eventos en los que participó
> (nombre, fecha, rol, estado, link al evento). Metodología por fases con este archivo como fuente de verdad
> entre sesiones. **Regla: una fase a la vez; actualizar este archivo al cerrar cada fase.**

---

## ESTADO GLOBAL

| Fase | Estado |
|------|--------|
| 1. Análisis del sistema | ✅ COMPLETADA (aprobada) |
| 2. Diseño de la solución | ✅ COMPLETADA (aprobada) |
| 3. Backend | ✅ COMPLETADA (commit 7701bba) |
| 4. Frontend | ✅ COMPLETADA (commit 8fdb16a) |
| 5. Pruebas y validación | ✅ COMPLETADA — FUNCIONALIDAD TERMINADA |

> **CIERRE**: endpoint `GET /api/operators/{user_id}/events` + sección "Historial de Eventos"
> en `/admin/operator/{id}`. Sin migraciones. 6 tests nuevos en verde (6/6) + regresión 24/24.
> Bug menor documentado (fuera de alcance): `services/operators.py:261` cuenta el status
> inexistente "completed" en total_events.

---

## FASE 1 — Análisis del sistema (COMPLETADA)

### Hallazgos (verificados en código)
- **Participación = tabla `event_assignments`** (`backend/app/models/events.py:118-214`):
  - `event_id` FK events · `operator_id` FK **operators.id** (ojo: la URL admin usa `user_id`) · `role_id` FK roles
  - `status`: `invited | confirmed | rejected | standby | no_show | checked_in | sin_acreditacion`
  - `stage`: `previa | avanzada | evento | desmontaje` (doble turno = N filas por evento)
  - extras: `rate_applied`, `admitted_by` (coordinador), `invited_at/confirmed_at`, uniformes
  - relationships `.event` / `.role` ya definidas en el modelo
- **NO existe** endpoint de historial por operador (verificado en `routers/operators.py` y `services/operators.py`).
- **Patrón a replicar**: `GET /api/operators/{user_id}/evaluations` (`routers/operators.py:533-618`) —
  resuelve operator_id desde user_id, permisos admin/owner/self, paginación skip/limit + resumen, join con Event.
- **UI patrón**: `operator_detail.html` → `#evaluations-section` + `loadEvaluations()` con "Cargar más"
  y estados carga/vacío (líneas 62, 105-231). Ruta de página: `/admin/operator/{op_id}` (`main.py:244`).
- La sección Estadísticas ya muestra `total_events` (calculado en `services/operators.py:259`).

### Decisiones
1. **Sin migraciones**: la información ya existe completa en la BD.
2. Endpoint nuevo separado (no mezclar con evaluations ni con `GET /events/{id}/assignments`).
3. Permisos del endpoint = permisos del detalle del operador: superadmin/owner/admin/**consulta**/self.
4. Una fila por **asignación** (cada etapa es una fila) → el doble turno se ve naturalmente.

### Problemas encontrados (menores, fuera de alcance)
- `services/operators.py:261`: cuenta `total_events` incluyendo el status `"completed"`, que **no existe**
  en el modelo (invited|confirmed|rejected|standby|no_show|checked_in|sin_acreditacion). Bug preexistente
  documentado; NO se toca en esta funcionalidad.
- Para rol `consulta`, el link al detalle del evento debe ser texto plano (esa página le está restringida por guard).

---

## FASE 3 — Backend (COMPLETADA)

### Cambios
- `backend/app/routers/operators.py`: nuevo endpoint `GET /api/operators/{user_id}/events`
  (`get_operator_event_history`, insertado tras evaluations, líneas ~621-694).
  - Permisos: superadmin/owner/admin/consulta o self (403 si no).
  - Resuelve `operator_id` desde `user_id` (patrón evaluations). Sin perfil → lista vacía.
  - Join EventAssignment+Event+Role, `ORDER BY Event.start_date DESC, EventAssignment.created_at DESC`,
    paginado skip/limit (default 10, máx 50), `total` sobre todas las filas.
  - Campos: assignment_id, event_id, event_name, event_date, event_city, event_status, role_name,
    stage, stage_label, status, rate_applied, admitted_by.

### Verificación
- `import app.main` OK.
- Smoke con servidor real: self sin perfil → `200 {"events":[],"total":0,...}` · UUID inexistente → 200 vacío.
- (Nota de entorno: Docker Desktop estaba caído — se levantó `logistica_postgres` para el smoke.)

### Siguiente paso (Fase 4)
Frontend en `operator_detail.html`: sección `#events-history-section` + `loadEventsHistory(reset)`
clonando el patrón de evaluaciones (líneas 62, 105-231 del template). Ver Fase 2 para el diseño de cards.

---

## FASE 2 — Diseño de la solución (PRESENTADA, espera aprobación)

### Backend — `GET /api/operators/{user_id}/events` (en `routers/operators.py`, tras evaluations)
- Query params: `skip=0`, `limit=10` (máx 50).
- Query: `EventAssignment JOIN Event JOIN Role WHERE EventAssignment.operator_id = (operator por user_id)
  ORDER BY Event.start_date DESC` + count total.
- Permisos: `current_user.user_type in ("superadmin","owner","admin","consulta") or self` (403 si no).
- Respuesta:
  ```json
  {"events": [{"assignment_id", "event_id", "event_name", "event_date", "event_city", "event_status",
               "role_name", "stage", "status", "rate_applied", "admitted_by"}],
   "total": N, "skip": s, "limit": l}
  ```

### Frontend — `operator_detail.html`
- Nuevo `<div id="events-history-section" class="mt-6 hidden">` junto a `#evaluations-section`.
- `loadEventsHistory(reset)` — clona el patrón de `loadEvaluations` (página de 5, botón "Cargar más",
  estados Cargando/Sin eventos/Error). Se invoca junto a `loadEvaluations(true)` tras cargar el perfil.
- Card por asignación: nombre del evento (link `/admin/events/{id}` solo para admin/owner; texto para
  consulta/self), fecha es-CO, badge de rol, etiqueta de etapa, badge de estado con colores ya existentes
  (confirmed=blue, checked_in=green, rejected/no_show=red, invited=amber, standby/sin_acreditacion=gray),
  tarifa y coordinador. Sin emojis ni clases Tailwind nuevas (solo las ya compiladas del archivo).

### Tests — `backend/tests/test_operator_events_history.py` (nuevo)
1. Operador con 2 asignaciones (eventos/roles/estados distintos) → 200, orden por fecha desc, campos correctos.
2. Paginación skip/limit + total.
3. Operador sin eventos → `{"events": [], "total": 0}`.
4. Aislamiento: eventos de OTRO operador no aparecen.
5. Permisos: admin 200, consulta 200, self 200, otro operador 403, sin token 401.
6. Estados raros incluidos (rejected / no_show).

### Archivos a modificar en Fases 3-5
- `backend/app/routers/operators.py` (+1 endpoint ~55 líneas)
- `backend/app/templates/admin/operator_detail.html` (+sección ~85 líneas)
- `backend/tests/test_operator_events_history.py` (nuevo)
- `docs/BACKEND_APIS.md` (+3 líneas al listado de operators)

### Instrucciones para continuar (nueva sesión)
1. Leer este archivo (fuente de verdad).
2. Si Fase 2 aprobada → ejecutar Fase 3 (backend): endpoint según diseño de arriba, patrón evaluations
   (`routers/operators.py:533`). Commit `feat(operators): endpoint historial de eventos por operador`.
3. Fase 4 (frontend): sección en operator_detail.html clonando patrón evaluaciones. Commit.
4. Fase 5: tests + suite de regresión (test_operators.py, test_operator_approvals.py) + docs + commit + push.
5. Regla anti-desync: verificar cada edición en disco antes de commitear; scripts de parche en Python UTF-8.

---

*Actualizado: Fase 1 completada y Fase 2 presentada. Sin cambios de código aún.*
