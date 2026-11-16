# IMPLEMENTATION PLAN - Eventos multi-jornada (fechas multiples por evento)

> Un evento con N jornadas (fechas): personal, check-in/asistencia y nomina independientes
> por jornada, con consolidado por evento y compatibilidad total con eventos existentes.
> Metodologia por fases (8); este archivo es la fuente de verdad entre sesiones.
> *(Plan anterior - sesion unica - cerrado y disponible en git: 24e7701.)*

---

## ESTADO GLOBAL

| Fase | Estado |
|------|--------|
| 1. Auditoria y analisis | COMPLETADA (aprobada) |
| 2. Diseno de la solucion | PRESENTADA - espera aprobacion |
| 3. Modelo de datos y backend | EN CURSO - 3a COMPLETADA (migracion+modelos+CRUD jornadas) |
| 4. Frontend check-in/asistencia | pendiente |
| 5. Nomina por jornada | pendiente |
| 6. Resto del frontend (create/edit/detail) | pendiente |
| 7. Compatibilidad y transicion | pendiente (absorbida en migracion + validacion) |
| 8. Pruebas y validacion (21 escenarios) | pendiente |

---

## FASE 1 - Auditoria (COMPLETADA; todo verificado en codigo)

### Eventos
- `events`: rango UNICO start_date/end_date + setup_date/status/ciudad/cliente.
  Schemas EventCreate/Update (`schemas/events.py:81-117`) con staff_needs/coordinator_quotas anidados.
- NO existe concepto de jornada/sesion/fecha repetida.

### Precedente clave: ETAPAS (patron a espejar)
`previa|avanzada|evento|desmontaje` en needs/assignments/quotas: unidades de trabajo dentro
de un evento, personal distinto por unidad, mismo operador en varias (doble turno pagado por
unidad), planilla group_by=stage, notas cambio_etapa. Etiquetas FIJAS sin fecha propia ->
no representan "16 de marzo", pero el patron es reutilizable al 100% para jornadas.

### Asignaciones / cuotas / needs
- `event_assignments`: FK event/operator/role, status (invited->confirmed->checked_in), stage,
  rate_applied, admitted_by, uniformes. Dedup servicio por (event, stage, operator).
- `event_coordinator_quotas` (`models/events.py:244+`): uniques parciales por
  (event, coordinator, stage) - legacy por nombre y nuevo flujo por FK operador.
- `event_staff_needs`: (event, role, stage) + quantity_confirmed recalculado.

### Check-in / asistencia - BLOQUEO CENTRAL
- Doble mecanismo: `assignment.status=checked_in` + `attendance_log`.
- **`attendance_log` UNIQUE(event_id, operator_id)** (`models/sync.py:46-50`): un operador
  solo puede tener UN registro de asistencia por evento. Segundo dia -> flujo reconcile
  (sync.py:856-881 "ya registrado") en vez de registro nuevo.
- Check-in online (sync.py:780+): resuelve assignment, cupos, uniformes, crea log y marca
  assignment. Batch offline (`sync.py:536+`): valida records[0], mismo camino reconcile.

### Nomina
- `payroll_records` (`models/payroll.py:40+`): cuelga de **assignment_id** + event/operator;
  payment_amount, firma, pending->signed->paid, FAC-{ano}-{contador}, offline flags.
- Payable = assignments; planilla ya filtra/agrupa por `stage` -> **nomina por jornada casi
  gratis si cada jornada tiene su propia assignment** (mecanica doble turno).

### Offline
- Bundle offline-data por evento: operators (con stage de su assignment, sync.py:217),
  needs con stage (320), quotas. Batch envia stage por registro (627). checkin.html tiene
  botones de etapa (destino del check-in). IndexedDB ayc_events + SW.

### Dependencias de fechas (superficie de impacto)
events.py (19 usos start_date), payroll.py (8, encabezados planillas), coordinator.py (6),
whatsapp.py (4, recordatorios), operators.py (4), monitoring.py (3), sync.py (1).
Import Excel: columna ETAPA (`operator_import.py:72`) - precedente para columna JORNADA.

### Riesgos y mitigacion
1. UNIQUE asistencia bloquea multi-dia -> migrar constraint a (event, jornada, operator).
2. NULLs no colisionan en UNIQUE PG -> backfill SIEMPRE asigna jornada; servicio resuelve
   jornada por defecto cuando el payload no la trae.
3. Regla fundamental (historico intacto) -> jornadas nuevas = filas nuevas; nunca update.
4. Nomina -> sigue colgando de assignment (1 assignment = 1 jornada = 1 registro de pago).
5. Offline desactualizado -> bundle versionado; jornada_id ausente = jornada por defecto.
6. Planillas/reportes -> parametrizar jornada igual que stage (patron existente).
7. Eje etapa x jornada -> la jornada CONTIENE etapas (modelo aditivo).
8. Calendarios/listados -> start/end del evento siguen siendo el rango global (sin cambios).


---

## FASE 2 - Diseno: "JORNADAS espejo del patron etapas" (PRESENTADA, espera aprobacion)

### Modelo de datos (1 migracion `add_event_jornadas`)
- Tabla nueva `event_jornadas`: id, event_id FK CASCADE, fecha DATE NOT NULL, label
  (ej: "Dia 1") NULL, orden INT default 0. Unique (event_id, fecha).
- Columna `jornada_id` FK->event_jornadas (CASCADE) **nullable** en:
  `event_staff_needs`, `event_assignments`, `event_coordinator_quotas`, `attendance_log`.
- **Backfill en la migracion**: 1 jornada por evento existente (fecha=start_date::date,
  label NULL) y se asigna a TODAS sus filas (needs/assignments/quotas/attendance).
  -> compatibilidad total SIN combinar eventos viejos (Fase 7 resuelta aqui).
- Attendance: drop UNIQUE(event,operator) -> new UNIQUE(event, jornada, operator)
  (servicio garantiza jornada_id siempre resuelta; NULL = no ocurre en la practica).
- Dedups de servicio extienden la tupla: (event, jornada, stage, operator) - mismo codigo
  de already_assigned, solo anade la condicion.

### Reglas de negocio
- Payload de evento sin `jornadas` -> 1 jornada por defecto (comportamiento actual).
- Jornada CONTIENE etapas: needs/quotas/assignments siguen teniendo stage DENTRO de la
  jornada (un dia puede tener previa y evento).
- Check-in: payload `jornada_id` opcional. Si falta: si el evento es uni-jornada -> esa;
  si multi -> la jornada cuya fecha = hoy; si ninguna coincide -> 400 pidiendo jornada.
- Reconcile por (event, jornada, operator): check-in dia 2 = registro NUEVO (regla
  fundamental); el del dia 1 queda intacto.
- Cuotas: se cuentan por (coordinador, jornada, stage) - espejo exacto del conteo actual.
- Nomina: payable/planilla/pay por assignment (hereda jornada). Filtro `jornada_id` +
  `group_by=jornada` en planilla (clon del parametro stage). Consolidado = suma
  (endpoint con todas las jornadas, patron by_stage).

### API (aditiva - nada rompe)
| Endpoint | Cambio |
|---|---|
| POST/PUT /api/events | body opcional `jornadas: [{fecha, label?, orden?}]` |
| GET /api/events/{id} | + bloque `jornadas`; needs/quotas/assignments con jornada_id + jornada_fecha |
| POST /{id}/assign, quick-add, import | `jornada_id` opcional (default: unica/hoy) |
| POST /sync/events/{id}/check-in + batch | `jornada_id` opcional con resolucion descrita |
| GET .../attendance-log.csv | filtro `jornada_id` (y consolidado sin filtro) |
| GET /payroll/events/{id}/payable - planilla - pay | filtro `jornada_id`; planilla `group_by=jornada` |
| GET /sync/events/{id}/offline-data | + array `jornadas` + jornada_id en operators/needs |

### Frontend (Fases 4-6)
- checkin.html: selector de jornadas (fechas) junto a botones de etapa; check-in vinculado
  a la jornada activa; historial por jornada. Offline: jornada_id en el registro.
- payroll.html: tabs/filtro por jornada, total por jornada + consolidado del evento.
- event_create/edit: editor de jornadas (lista de fechas; default 1 = UX actual).
- event_detail: seccion por jornada (personal/cupos) + personal total del evento.
- import Excel: columna opcional JORNADA (fecha o Dia N) - clon de la columna ETAPA.

### Instrucciones para continuar (nueva sesion)
1. Leer este archivo. Fase 2 aprobada -> Fase 3: migracion + modelos + servicios/endpoints
   (siguiendo los patrones stage ya identificados). Commit por fase. Regla anti-desync:
   verificar en disco antes de commitear; parches Python UTF-8.

---

### AVANCE FASE 3a (commit pendiente de push): MODELO + CRUD JORNADAS - COMPLETADO
- Migracion `add_event_jornadas` APLICADA en dev: tabla + 4 FKs + backfill (1 jornada por evento
  existente; 0 filas huerfanas) + attendance UNIQUE(event,jornada,operator). Rollback seguro probado.
- Modelos: EventJornada + jornada_id en needs/assignments/quotas/attendance (relationships incl.).
- Schemas: JornadaCreate/Response; EventCreate/Update.jornadas (dedup fechas); needs/quotas jornada_id.
- Services: create (jornadas payload o default=start_date; needs merge key +jornada validada),
  update (reemplazo de jornadas con proteccion 409 si la jornada tiene asignaciones),
  get (bloque jornadas + jornada_id en needs/quotas).
- Smoke: crear evento con 3 jornadas -> 201, GET -> 3 jornadas. Regresion: 32 passed + quick_add 10/10.

### SIGUIENTE PASO exacto (Fase 3b): asignacion + check-in por jornada
1. `routers/events.py` POST /{id}/assign: aceptar jornada_id (validar del evento; dedup
   (event,jornada,stage,operator); rate del need (event,role,stage,jornada)).
2. `services/quick_add.py`: jornada_id opcional (default jornada del evento[0]).
3. `routers/sync.py` check-in online: resolver jornada (payload > unica > fecha=hoy > 400);
   buscar AttendanceLog por (event,jornada,operator); assignment.status por assignment (ya ok);
   AttendanceLog nuevo lleva jornada_id. Batch offline: rec.jornada_id con misma resolucion.
4. attendance-log.csv: filtro jornada_id. offline-data: array jornadas + jornada_id en operators/needs.
5. Tests: test_event_jornadas.py (crear multi, asignar distinto personal por jornada, check-in dia1+dia2
   independientes, historico intacto, unassigned no aparece en jornada).
Luego 3c: payroll jornada filter + planilla group_by=jornada. Luego Fases 4-6 frontend, 7 validada, 8 pruebas.

