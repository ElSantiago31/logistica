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
| 2. Diseno de la solucion | COMPLETADA (aprobada) |
| 3. Modelo de datos y backend | COMPLETADA (3a migracion+modelos+CRUD; 3b sync/quick-add/coordinator/planilla) |
| 4. Frontend check-in/asistencia | COMPLETADA (checkin.html selector de jornada) |
| 5. Nomina por jornada | COMPLETADA (planilla/payroll por jornada) |
| 6. Resto del frontend (create/edit/detail) | COMPLETADA |
| 7. Compatibilidad y transicion | COMPLETADA (backfill 1 jornada/evento; UIs solo con >1) |
| 8. Pruebas y validacion (21 escenarios) | COMPLETADA (21/21 en test_event_jornadas.py) |

> **FEATURE COMPLETO** — ver "CIERRE FASE 8" al final para resumen y pasos de deploy.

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

### AVANCE FASE 3b (COMPLETADO): ASIGNACION + CHECK-IN POR JORNADA
- `schemas/events.py`: `jornada_id` en AssignOperatorsRequest + QuickAddRequest + AssignmentResponse.
- `services/events.py assign_operators`: param jornada_id (validada contra el evento; ValueError →
  400); None = primera jornada. Dedup (event,jornada,stage,operator). Tarifa: prioriza need
  (event,role,stage,jornada) > (event,role,stage) > (event,role).
- `routers/events.py` assign + `routers/coordinator.py` admit: pasan jornada_id (kw, retrocompatible).
- `services/quick_add.py`: jornada payload (validada) o primera del evento; dedup +jornada; need
  preferido de la jornada; asignacion lleva jornada_id.
- `routers/sync.py`:
  - helper `_resolve_checkin_jornada(payload > unica > fecha=hoy Colombia > error 400)`;
    batch usa `at=check_in_time` (records de dias atras no caen en "hoy").
  - check-in online: un AttendanceLog POR JORNADA (dup check por (event,jornada,operator));
    auto-vinculo: sin assignment_id busca la asignacion de ESA jornada; log lleva jornada_id.
  - batch offline: resolucion por record (jornada_id payload o fecha del check_in_time).
  - offline-data: array `jornadas` + `jornada_id` en cada assignment (PWA stale sigue funcionando).
  - attendance-log.csv: query param `jornada_id` (filtro opcional).
- `get_assignments`: expone jornada_id (lo usara el selector de jornadas de Fase 4).
- Tests `test_event_jornadas.py`: **10/10** (assign por jornada, dedup+multijornada, jornada ajena
  400, check-in autovinculo, un-registro-por-jornada + reconcile, invalida 400, batch offline con
  dup en lote, offline-data jornadas, CSV filtro, legacy sin jornadas NULL ok).
- Regresion: checkin_stage+overquota+multi_event+stages+delete+role_validation 41 OK; quick_add
  10/10 aislado; referral_quota+referrals+status_change_500+operator_import 58 OK.
- Nota: POST crear evento exige trailing slash (`/api/events/`) — 307 sin el.

### AVANCE FASE 3c (COMPLETADO): NOMINA POR JORNADA — FASE 3 (backend) CERRADA
- `routers/payroll.py`:
  - helper `_load_jornada_map`: {jornada_id: (label_hoja "DIA 1 — dd/mm/aaaa", orden)}.
  - `GET /events/{id}/payable?jornada_id=`: filtra asignaciones al dia; cada fila lleva
    `jornada_id` + `jornada_label`; totales recalculados sobre el filtro. 400 si jornada ajena.
  - `GET /events/{id}/planilla-coordinador`: `group_by=jornada` (nueva opcion) + filtro
    `jornada_id`; filenames `_porJornada` / `_soloDiaN`.
- `services/planilla_excel.py`: rama group_by="jornada" — una hoja por dia en orden
  cronologico (jornada_orden); el PDF hereda (convierte el mismo xlsx).
- Tests: test_event_jornadas.py ahora 12/12 (payable por jornada cuadra 100k/150k/total
  250k; planilla por jornada: 2 hojas ordenadas, op en ambas, filtro 1 hoja, 400 ajena).
- Regresion payroll: test_payroll + payroll_checkin_role + consulta_role = 28 OK.

### AVANCE FASE 4 (COMPLETADO): FRONTEND CHECK-IN POR JORNADA
- `templates/admin/checkin.html`:
  - Barra de selector de jornadas (`#jornada-bar` + botones dinamicos, estilo indigo) SOLO en
    eventos multi-dia; default = jornada de HOY (hora Colombia) o primera. Al cambiar jornada:
    lista/contadores/roles/cupos refrescan y el panel de operador se cierra.
  - `_visibleAssignments()` filtra por jornada activa (etapas siguen sin filtrar; asignaciones
    sin jornada_id legadas permanecen visibles).
  - Check-in online, check-in offline (db.attendance) y quick-add envian `jornada_id` activa.
  - Buscador: filtra por jornada + badge 📅 en resultados; panel de operador muestra
    "📅 Jornada: ..." (`#op-jornada`).
  - `updateStats`: contador "x/y en esta jornada" junto a los botones.
  - Cache Dexie: `events.jornadas` + `operators.jornada_id` (selector funciona offline con
    bundle nuevo; bundle stale → sin selector, check-in sigue funcionando).
  - Sync pendientes: envia `jornada_id` del record; CSV de ingresos filtrado a la jornada activa.
- `frontend/js/sync.js` (PWA operador): records incluyen `jornada_id` futuro-proof (null =
  backend resuelve por fecha del check_in_time; cola vieja intacta).
- Tailwind: clases indigo del selector al safelist (ensambladas en runtime) + recompilado
  (`frontend/public/tailwind.css` = `backend/frontend/public/tailwind.css`), base.html v=20261116.
- Validacion: JS del template `node --check` OK; sync.js OK; test render pagina checkin OK;
  suite jornadas 13/13.

### AVANCE FASE 5 (COMPLETADO): NOMINA UI POR JORNADA
- `templates/admin/payroll.html`:
  - Tabs de jornada bajo el header (`#jornada-tabs`, solo multi-día): "Todas" (consolidado,
    default) + una por día. Al cambiar tab → `payable?jornada_id=` (tabla + KPIs recalculan).
  - Dropdown Planilla: nueva seccion "Por jornada" (Apellido/Cedula × Excel/PDF →
    group_by=jornada). La tab activa anade `jornada_id` a TODAS las descargas (coordinador/
    rol/etapa/jornada/lista unica).
  - Tabla: badge "📅 DIA n" junto al de etapa (visible en consolidado "Todas").
  - Init: `loadJornadas()` (GET /api/events/{id} → bloque jornadas) antes de loadPayroll.
- Firmas/pagos: sin cambios (ya son por assignment = por jornada).
- Validacion: node --check OK; test render payroll (tabs + opcion planilla jornada); suite
  jornadas 14/14 + regresion payroll 19/19 OK.

### AVANCE FASE 6 (COMPLETADO): EDITOR DE JORNADAS EN EVENTOS
- `event_create.html`: seccion "📅 Jornadas" — filas dinamicas (input date + quitar), renumera
  "Día N" automaticamente; VACIO = 1 jornada (= start_date, UX previa). Validacion front de
  fechas repetidas; submit envia `jornadas: [{fecha ISO -05:00, label "Día N", orden N}]`.
- `event_edit.html`: igual + precarga las jornadas existentes del GET /api/events/{id} (solo
  si >1); PUT envia el array completo — el backend reemplaza con proteccion 409 si una
  jornada eliminada tiene asignaciones (error mostrado tal cual en el toast).
- `event_detail.html`: bloque "📅 Jornadas (N días)" en el resumen del evento (labels+fechas)
  solo en multi-dia.
- Validacion: node --check OK en los 3 templates; tests render create/edit + suite 16/16.

### AVANCE FASE 7 (COMPLETADO): COMPATIBILIDAD EVENTOS 1 FECHA
- Backfill (3a) garantiza 1 jornada por evento; todas las UIs nuevas muestran sus
  selectores SOLO si >1 jornada (hidden por defecto).
- Test dedicado: evento creado SIN jornadas → 1 jornada automatica; paginas
  checkin/payroll/edit/detail renderizan 200 igual que antes. Suite 16/16.

### CIERRE FASE 8 (COMPLETADO): SUITE E2E 21 ESCENARIOS
`tests/test_event_jornadas.py` con **21/21 en verde** (63s). Los 5 faltantes anadidos:
1. `test_quick_add_por_jornada` — quick-add con `jornada_id` explicita → assignment
   `confirmed` en ESA jornada.
2. `test_coordinator_admit_por_jornada` — coordinador con cupo (EventCoordinatorQuota)
   admite via POST /api/coordinator/events/{id}/admit con `jornada_id` → asignacion
   en la jornada pedida.
3. `test_batch_stale_resuelve_por_fecha` — bundle STALE (records SIN jornada_id) en
   evento multi-jornada: resolucion por FECHA del check_in_time (ayer→J1, manana→J3),
   nunca "hoy" por sincronizar tarde.
4. `test_csv_jornada_inexistente_vacio` — attendance-log.csv?jornada_id=<uuid ajeno> →
   200 con solo encabezado (el filtro no genera filas huerfanas).
5. `test_offline_data_needs_por_jornada` — offline-data expone `staff_needs.jornada_id`
   (gap real detectado y corregido en `_get_event_staff_needs`, routers/sync.py).

Fix de infra de tests incluido: fixture autouse `_reset_rate_limiter` en conftest.py —
la suite hacia ~17 logins en 40s y golpeaba el limite 20/minute de /api/auth/login
(429 en el setup del fixture). slowapi es en-memoria por proceso; `limiter.reset()`
entre tests deja contadores a cero sin tocar produccion.
Regresion: auth_services/operators/checkin_stage/owner_role 46/46 OK.

### Pasos restantes (operacion, fuera de codigo)
- Deploy VPS: git pull + `docker compose -f docker-compose.prod.yml up -d --build`
  (la migracion add_event_jornadas hace el backfill 1-jornada-por-evento sola).
- Prueba humo manual en produccion: crear evento 2 jornadas → asignar → check-in
  dia 1 → planilla por jornada.

### ITERACION POST-FASE 8 (feedback usuario): roles POR FECHA + check-in multi-dia
Reporte: "no hay manera de asignar que roles necesito para cada fecha" y "solo me
deja hacerle checkin a un operador en una sola fecha". Causa raiz: el backend ya
soportaba jornada en needs/assign/attendance, pero la UI nunca enviaba jornada en
needs y el flujo "Asignar" creaba la asignacion solo en la 1ª jornada (sin
asignacion en el dia 2, el operador no aparecia en el check-in de ese dia).

Fixes (commit aparte):
1. **Needs por dia (UI+API)**: `StaffNeedCreate.jornada_fecha` (fecha YYYY-MM-DD;
   resuelta contra las jornadas del mismo payload en create y contra el set nuevo
   en PUT — sirve tambien para fechas recien agregadas). Selectores de jornada en
   cada fila de "Personal Requerido" de event_create/event_edit (visibles solo
   con 2+ jornadas, sincronizados con el editor de jornadas). event_detail
   muestra chip 📅 por need/assignment y en los chips inteligentes.
2. **Asignacion por dia**: `POST /assign` acepta `todas_jornadas: true` (una
   asignacion por CADA dia) o `jornada_id` especifico. Modal "Asignar" del
   event_detail con selector (default "Todas las jornadas").
3. **Reorden del PUT**: el reemplazo de jornadas corre ANTES del merge de
   needs/quotas → referencias a jornadas eliminadas dan 400 claro (no FK 500).
4. Tests E2E 22-25 (suite ahora 25): needs por fecha en create, assign todas las
   jornadas (idempotente), **check-in un registro POR DIA sin 409** (el caso
   reportado), PUT need por fecha + jornada eliminada → 400.
   Regresion: assign/import/quick_add/referral/rut/stages/checkin 74/74;
   payroll/auth 27/27.

### ITERACION 2 (feedback UI): APARTADOS POR JORNADA
"Se ve muy desorganizado, crea apartados distintos para cada jornada":
- **event_detail**: barra de pestañas "📅 Por jornada" (Todas + un tab por día con
  conteo de asignaciones) que FILTRA el Personal Requerido y las Asignaciones.
  Solo visible en multi-jornada.
- **event_create/event_edit**: el "Personal Requerido" pasa de lista plana con
  select de día por fila a SECCIONES por jornada ("📋 General (1ª jornada)" +
  "📅 Día N · fecha"), cada una con su botón "+ Rol en este día". El día de una
  fila ES su apartado (dataset.jornada); eliminar una jornada del editor mueve
  sus filas a General. Selectores internos actualizados (.need-row anidadas en
  .need-jgroup) para filtro de etapa, conteo de tabs y collect del submit.
- Validacion: suite 25/25 + JS parse OK en las 3 plantillas.

### ITERACION 3 (feedback UI): PESTANAS POR FECHA (patron etapas)
"Genera botones por cada fecha creada, como las de etapa; al elegir uno aparece
la seccion de agregar personal y se agrega solo a esa fecha":
- create/edit: barra `#jornadaTabsBar` con UN BOTON POR FECHA ("📅 Día N · fecha (n)"),
  identico al patron de las pestañas de etapa. La activa (_activeJfecha) filtra
  las filas visibles y recibe las filas nuevas del "+ Agregar rol". Agregar o
  quitar fechas en el editor de jornadas regenera los botones (filas de un día
  borrado vuelven a la 1ª fecha). Sin pestañas con <2 fechas.
- Se eliminan las cabeceras de seccion apiladas de la iteracion 2 (la pestana
  ES el apartado); contenedores .need-jgroup sin cabecera siguen ordenando las
  filas por dia para el collect (jornada_fecha por fila).

### ITERACION 4: audit de jornadas sin falsos positivos
"Guardar la edicion sin cambiar nada y aparece 'jornadas: 13:00+00:00 →
08:00-05:00' en el historial":
- update_event: changed_fields['jornadas'] se registraba SIEMPRE y comparaba
  str(datetime) BD (UTC) vs payload (tz Colombia) = mismo instante, distinta
  representacion. Ahora se compara la LISTA DE FECHAS (YYYY-MM-DD, en orden)
  antes de mutar y solo se audita si difiere; el historial muestra fechas
  legibles sin zonas horarias.
- Extra: PUT con jornadas:[] (evento de 1 dia: el editor oculta su unica
  jornada) ya NO borra la jornada backfill → se asume 1 = start_date (misma
  semantica que create).
- Tests: test_put_sin_cambios_no_audita_jornadas + test_put_jornadas_vacias_
  conserva_unica. Suite 27/27 (+ checkin_stage 8/8).

### ITERACION 5: registrado pendiente aparecia en Activos
"Cuando un operador se registra aparece de una vez en el listado de activos,
aun sin estar aprobado":
- Raiz: la pestana Activos llamaba GET /api/operators/?is_active=true sin
  is_approved, y get_operators solo filtraba is_active + veto → un recien
  registrado (is_approved=False, is_active=True) caia en Activos.
- Fix en get_operators (service): rama is_active=True exige tambien
  is_approved=True cuando no viene filtro explicito → arregla pestana
  Activos, buscador de asignacion y cualquier consumidor del listado.
- list_coordinators (selector de cupos) tambien filtra is_approved.
- operators.html pide &is_approved=true explicito en Activos (defensa).
- No afecta: importador (crea aprobados), ghosts quick-add (is_active=False),
  pendientes (/api/operators/pending), rechazados (→ Inactivos).
- Tests: TestPendingApprovalHidden (4 casos). Suites: directory+approvals
  18/18; operators+quick_add+overinvite 20/20.

### ITERACION 6: perfil completo del pendiente al aprobar
"El admin solo ve nombre y documentos del pendiente; no puede revisar el
resto del formulario de registro antes de aprobar":
- Backend GET /api/operators/pending: join Operator+User (+selectinload
  EPS/pension) devuelve TODOS los campos del registro —nacimiento (edad
  calculada en frontend), género, RH, dirección/ciudad/localidad,
  WhatsApp, contacto de emergencia, eps_name/pension_fund_name,
  education_level, experience_role_names (IDs→nombres vía Role),
  has_protocol_experience, event_size_experience, tallas, rutas de
  documentos y referido (Referral join → referral_code + referrer_name).
- Frontend operators.html (pestana Pendientes): boton "🔍 Detalle" por
  tarjeta + linea resumen (ciudad · EPS · educación · referido); modal
  agrupado por secciones (datos personales, ubicación, contacto,
  seguridad social, perfil profesional, tallas, referido, documentos con
  chips descargables y estado del plazo del RUT, solicitud) con botones
  Aprobar/Rechazar; cierra con Escape/clic en fondo/al actuar.
- Tests: test_pending_returns_full_registration_profile (perfil+referido).
  Suites: approvals 7/7 + directory 12/12 = 19/19.

### HOTFIX: picker de operadores roto en Incidencias y Vetos
"No permite agregar novedades" + consola: `Uncaught SyntaxError: Invalid
or unexpected token` (JSEventHandlerForContentAttribute) al abrir el
dropdown:
- Raiz: incidents.html renderOperatorOptions interpolaba op.id (UUID)
  SIN comillas en el onclick inline → tokens como `41d4` (digito+letras)
  son invalidos en JS y rompian la compilacion del handler durante el
  innerHTML → dropdown muerto, imposible elegir operador.
- Fix: entrecomillar (mismo patron que referrals.html):
  `pickOperator(\'' + scope + '\', \'' + String(op.id) + '\')`.
- Validacion: node reproduce el error con la version vieja y compila OK
  con la fixeada; 2 bloques script del template sintacticamente OK.

### HOTFIX: detalle de operador mostraba "Activo" estando vetado
"Al vetar un operador y verlo con el boton Ver, aparece en estado
activo":
- Raiz: operator_detail.html calculaba el badge solo con is_active +
  is_approved; el veto NO toca is_active (solo Operator.is_banned=True)
  → vetado con is_active=True mostraba "✅ Activo". El directorio
  (operators.html) si usa el estado combinado (is_active && !is_banned).
- El API ya exponia is_banned (OperatorResponse + flatten), solo faltaba
  consumirlo en la vista.
- Fix en render()/renderViewMode(): is_banned tiene prioridad → badge
  "🚫 Vetado" (bg-red-600) y header de gradiente rojo; pendiente solo si
  no esta vetado. Criterio identico al directorio.
- Validacion: node syntax check del template OK (1 bloque).

### HOTFIX: no se podia reactivar un operador tras bloquearlo
"Despues de bloquear a un operador no puedo reactivarlo":
- Raiz 1 (backend, la critica): block_operator libera el documento
  (document_number=None, para impedir re-registro) pero unblock_operator
  NO lo restauraba → el operador "habilitado" quedaba SIN cedula y el
  login es por document_number → no podia volver a entrar ni figuraba su
  documento en directorios/nomimas. Fix: restaurar document_number (y
  document_type si falta) desde el ultimo BlockedDocument, verificando
  que ningun otro usuario haya reclamado esa cedula mientras tanto.
- Raiz 2 (UX): para un operador VETADO no existia accion alguna en el
  detalle (el un-veto solo vivia en Incidencias y Vetos), y un vetado
  bloqueado necesitaba dos pasos en paginas distintas. Fix:
  - OperatorResponse ahora expone operator_id (PK de Operator, no el
    user id) para poder llamar /api/incidents/bans/reactivate.
  - operator_detail: boton "✅ Quitar Veto" cuando is_banned
    (unvetoOp) → rehabilitacion completa desde una sola pagina.
- Tests nuevos (test_block_unblock.py, 2 casos): block→unblock restaura
  is_active+email+documento y el login vuelve a funcionar (401 antes,
  200 despues); cadena veto→detalle(operator_id)→reactivate deja
  is_banned=False. Regresion: incidents+approvals+directory 24/24.

### HOTFIX: historial de quien quito el veto y su motivo
"Pero no queda historial de quien le quito el veto, ni comentario":
- La tabla operator_bans SI guardaba unbanned_by/unbanned_at/
  unban_reason, pero: BanResponse no exponia unbanner_name (solo
  banner_name) → la UI no podia mostrar QUIEN; y el boton Quitar Veto
  del detalle enviaba un motivo fijo sin preguntar.
- Fix backend: BanResponse.unbanner_name resuelto via _resolve_user_name
  en list_bans y en la respuesta de /api/incidents/bans/reactivate.
- Fix frontend: pestaña Vetos (renderBans) muestra "Reactivado por
  <nombre> · <fecha> — <motivo>" (con esc()); unvetoOp() del detalle
  ahora pide motivo opcional (prompt) que queda en el historial.
- Tests: test_ban_then_unveto_from_detail_chain extendido (respuesta
  trae unbanned_by/unbanner_name/unban_reason y el listado
  is_active=false tambien). Suites: block_unblock+incidents 7/7.

### ITERACION 7: historial de eventos solo con Check-in + UI compacta
"En el historial de eventos de cada operador solo deben aparecer los que
tuvieron estado Check-in; ademas no debe aparecer todo regado y la pagina
debe cargar rapido":
- Backend GET /api/operators/{id}/events: filtro status == 'checked_in'
  en COUNT y SELECT → fuera invitaciones, confirmaciones sin asistencia,
  no_show y standby. (La columna status ya tenia indice.)
- Frontend operator_detail: cards regadas → tabla compacta (Fecha |
  Evento | Etapa | Rol | Tarifa) con hover y overflow-x para movil;
  titulo "Historial de Eventos · Check-in (N)"; el badge de estado deja
  de existir (todo es check-in) y se eliminaron las constantes muertas
  EVENT_STATUS_*. EVENTS_PAGE_SIZE 5→20 (menos rondas de "Cargar mas").
- Tests: fixture con 2 checked_in + ruido (confirmed/no_show/invited);
  test_only_checked_in_included nuevo; fields/order/pagination
  ajustados; test_rare_statuses_included eliminado (exigia lo contrario).
  Suites: history+directory+approvals 25/25.

---

# EXPORTACIÓN EXCEL DE OPERADORES (.xlsx) — plan por fases

## FASE 1 — Auditoría (COMPLETA, sin cambios de código)

Hallazgos clave:
- **openpyxl ya instalada** y en uso (planilla_excel, novedades_excel,
  operator_import, routers/referrals.py). No hay pandas/xlsxwriter.
- **Precedentes de descarga .xlsx**: GET /api/referrals/export y
  payroll (/novedades-excel, planilla) — Workbook → BytesIO →
  StreamingResponse + Content-Disposition. Frontend payroll.html:
  fetch con auth → blob → descarga.
- **Verificación de contraseña**: services/auth.verify_password
  (passlib/bcrypt). Precedente EXACTO en routers/events.py:104-106
  (eliminar evento exige {password} en body, 403 si falla). Reusable.
- **Rate limit**: slowapi limiter compartido (get_client_ip anti-spoof
  via Nginx); login usa @limiter.limit("20/minute").
- **Permisos**: require_superadmin_or_admin = roles
  ("superadmin","admin","owner") → exactamente "Administrador o
  superior". operators.html oculta acciones a IS_CONSULTA_ROLE.
- **Auditoría**: AuditLog (user_id, action, resource_type, details,
  ip, user_agent) — patrón ya usado en approve/reject del módulo.
- **Modelos**: User (personales/contacto/estado; EXCLUIR password_hash,
  session_epoch), Operator (perfil completo + eps/pension joins +
  experience_roles IDs), EventAssignment (evento/etapa/jornada/estado/
  rol/tarifa/coordinadores/uniformes), OperatorIncident, OperatorBan,
  Evaluation (4 scores+overall), PayrollRecord (EXCLUIR signature_data),
  Referral/ReferralCode. Estados derivados: combinado (activo =
  is_active && !is_banned, criterio del directorio) y RUT (property
  rut_days_remaining).
- **Cancelación**: viable con generación por lotes (500-1000 filas) +
  await request.is_disconnected() entre lotes (aborta TODO: consultas,
  escritura, y NO ejecuta wb.save) + AbortController en frontend (corta
  espera/transferencia). BytesIO en memoria → sin temporales en disco.
  El volcado final wb.save (<1s) no es interrumpible (documentado).

## FASE 2 — Diseño (APROBADA PARA IMPLEMENTAR)

### Endpoints (nuevos, en routers/operators.py)
- `POST /api/operators/export/full`  body {"password": "..."} → xlsx completo
- `POST /api/operators/export/basic` body {"password": "..."} → xlsx básico
- Ambos: Depends(require_superadmin_or_admin) + @limiter.limit("10/minute")
  + verify_password(body.password, current_user.password_hash) → 403
  "Contraseña incorrecta. Exportación cancelada." + AuditLog
  (action=export_operators_full|basic, details=total+estado, sin datos
  personales). POST (password en body, jamás en query). Contraseña no
  se loguea ni persiste.
- Response: StreamingResponse(BytesIO, media_type xlsx,
  Content-Disposition attachment; filename="operadores_completos_
  YYYYMMDD_HHMM.xlsx" | "operadores_basicos_YYYYMMDD_HHMM.xlsx").

### Servicio nuevo app/services/operator_export.py
- `generate_basic_export(db, cancel_check) -> bytes`
- `generate_full_export(db, cancel_check) -> bytes`
- `cancel_check()` (async, inyectado por el router =
  request.is_disconnected) → lanza ExportCancelled entre lotes.
- Helpers: `_safe_text` (anti-fórmula: si empieza con =,+,-,@,CR,tab →
  anteponer "'"), `_style_header` (Font/Fill como novedades_excel),
  columnas documento/teléfono con number_format='@' (texto, ceros
  iniciales), fechas como date con formato DD/MM/YYYY, montos float.
- Estructura por hoja: fila 1 = título + "Generado: <fecha>" +
  N registros; fila 2 = encabezados estilizados; freeze_panes fila 3.

### Consultas (evitando N+1, todo por lotes de 1000 con cancel_check)
- Básica (1 hoja "Operadores"): select(User, Operator, EPS, PensionFund)
  outerjoins where user_type='operator' order por documento + prefetch
  dict roles (User.role_id→name). Columnas: Nombre completo, Tipo/No.
  documento, Teléfono, WhatsApp, Email, Ciudad, Estado (Activo/Bloqueado/
  Vetado/Pendiente), Rol, EPS, Fecha registro.
- Completa (7 hojas):
  1. "Operadores" — 1 fila por operador: TODOS los campos del perfil
     (personales, contacto+emergencia, ubicación, RH/género/nacimiento,
     educación, roles con experiencia (IDs→nombres), protocolo, tamaño
     eventos, tallas, EPS/pensión, estado combinado + flags
     (aprobado/activo/vetado/verificado/event_only/background check),
     RUT (Cargado/Pendiente N días, flags foto/cédula Sí-No), rating,
     total eventos, notas admin, fecha registro, último login.
     EXCLUYE: password_hash, session_epoch, rutas de archivos,
     signature_data.
  2. "Participaciones" — EventAssignment join Event + Role + jornada:
     operador (doc), evento, fecha inicio, ciudad, estado evento,
     etapa, jornada(fecha), estado asignación, rol, tarifa,
     programado por, admitido por, uniformes (camisa/chaqueta/gorra),
     invitado/confirmado el.
  3. "Novedades" — OperatorIncident join Event + dict grabador.
  4. "Vetos" — OperatorBan + dicts banner/unbanner (nombres),
     motivo, observaciones, estado, reactivación (quién/cuándo/motivo).
  5. "Evaluaciones" — Evaluation join Event + dict evaluador.
  6. "Pagos" — PayrollRecord join Event (monto, estado, factura,
     firmado/pagado el). SIN firma PNG.
  7. "Referidos" — Referral (código usado, referente, fecha) +
     ReferralCode propios (código, activo).
  Joins prefetch: users dict (nombres), roles dict, jornadas dict —
  mismas técnicas que ya usa /pending (ref_map) y get_operators.

### Frontend (operators.html)
- Card "Search + Tabs": bloque derecho con 2 botones (ocultos si
  IS_CONSULTA_ROLE): "⬇️ Completa" (bg-gray-800) y "⬇️ Básica"
  (bg-blue-600) — mismos estilos de botón de la página.
- Modal exportModal (mismo patrón visual del resto de la app): título
  según modalidad, input type=password, Cancelar / Confirmar descarga.
- Flujo: botón → modal → confirmar → POST fetch con AbortController →
  indicador "Generando Excel…" + botón "❌ Cancelar descarga" (abort())
  → blob → <a download> con filename del Content-Disposition → toast
  éxito. 403 contraseña → toast error y no inicia. abort() → toast
  "Descarga cancelada". Estados sin % (arquitectura no lo permite).
- user_type ya disponible en localStorage (patrón línea 60).

### FASE 3 — Backend (COMPLETA)
- Nuevo `app/services/operator_export.py`: generate_basic_export (1 hoja)
  y generate_full_export (7 hojas) con consultas por lotes (BATCH_SIZE
  1000) + cancel_check entre lotes, prefetch dict (roles/usuarios/
  operadores/jornadas) sin N+1, _safe_text anti-fórmula ('=','+','-','@',
  tab,CR → prefijo apóstrofe), _ensure_text + number_format '@' para
  documentos/teléfonos (ceros iniciales), _naive() para datetimes
  (openpyxl no soporta tzinfo — hallazgo del smoke test), COLOMBIA_TZ =
  UTC-5 fijo (sin ZoneInfo: el venv no tiene tzdata), BytesIO (sin
  temporales). EXCLUIDO: password_hash, session_epoch, rutas de
  archivos (→ flags Sí/No), signature_data.
- routers/operators.py: POST /api/operators/export/basic y /export/full
  con require_superadmin_or_admin + @limiter.limit("10/minute") +
  verify_password (patrón events.py delete) → 403 "Contraseña
  incorrecta. Exportación cancelada." + AuditLog (completada/cancelada/
  password_incorrecta, sin datos personales) + Response xlsx con
  filename operadores_basicos|completos_YYYYMMDD_HHMM.xlsx (hora
  Colombia). ExportCancelled → HTTP 499 (no se serializa el workbook).
- Smoke/suite inicial: tests/test_operator_export.py (3 casos: flujo
  básico con ceros iniciales + estados, flujo completo 7 hojas +
  anti-fórmula, password incorrecta/consulta/sin token). Regresión:
  directory+approvals+block_unblock+export 24/24.

### FASE 4 — Frontend (COMPLETA)
- operators.html: 2 botones ("⬇️ Básica" azul / "⬇️ Completa" gris) en la
  card de búsqueda/tabs, ocultos para IS_CONSULTA_ROLE (mismo patrón de
  la pestaña Pendientes).
- Modal exportModal: título/descripción según modalidad, input password
  (Enter confirma, Escape/clic-fondo cierran), botones Cancelar /
  Confirmar descarga.
- Chip fijo exportProgress (abajo-derecha): spinner + estados "Generando
  Excel…"/"Descargando…" (sin %, la arquitectura no lo permite) + botón
  "Cancelar descarga" → AbortController.abort() (cancelación real: el
  backend detecta desconexión entre lotes y no genera nada).
- Descarga vía blob + <a download> con filename del Content-Disposition;
  toasts de éxito/cancelación/error; 403 muestra el detail del server.

### FASE 5 — Pruebas y validación (COMPLETA)
tests/test_operator_export.py — 10 casos:
1. admin exporta básica (xlsx válido, 1 hoja, estados, ceros iniciales).
2. admin exporta completa (7 hojas, participaciones/novedades, anti-fórmula).
3. contraseña incorrecta → 403 claro; consulta → 403; sin token → 401/403.
4. superadmin (rol superior) → 200.
5. TODOS los operadores sin paginación: 23 ops con BATCH_SIZE=7 (lotes
   internos forzados, sin faltantes/duplicados).
6. documentos como texto (data_type 's', number_format '@').
7. AuditLog registrado (completada) SIN la contraseña en details.
8. cancel_check → ExportCancelled aborta básica y completa (no archivo).
9. página /admin/operators incluye botones + ocultación para consulta.
10. sin secretos en el Excel (hashes $2b$, rutas /static/, contraseña).
Regresión del módulo: export+directory+approvals+block_unblock+
events_history 37/37. JS del template: node ALL OK.

### HOTFIX: descarga completa fallaba con vetos/referidos en BD
"AttributeError: operator_id al generar la descarga completa":
- Raiz: _sheet_vetos / _sheet_referidos usan selects de UNA sola
  entidad (select(OperatorBan), select(Referral), select(ReferralCode));
  _batched entrega Rows y b.operator_id explota en el Row (la clave es
  el nombre de la entidad, no la columna). Los selects multi-entidad
  (unpacking u, op, eps, pf) nunca fallaron.
- Por qué no lo atraparon los tests: el fixture NO tenía filas en
  operator_bans/referrals (loop vacío = código muerto no ejecutado);
  la BD real del usuario sí.
- Fix: desempaquetar el Row de un elemento: async for (b,) in ...
  (vetos, referidos referido y referente).
- Tests: fixture ahora crea OperatorBan + ReferralCode + Referral;
  test_full_export_flow afirma Vetos=1 fila con su motivo y
  Referidos=2 filas. Suite 10/10.

### Cierre de la funcionalidad
- Endpoints: POST /api/operators/export/{basic,full} (password en body,
  require_superadmin_or_admin, 10/min, verify_password, AuditLog).
- Cancelación: AbortController + request.is_disconnected() entre lotes;
  sin temporales en disco (BytesIO). Único tramo no interrumpible:
  wb.save final (<1s).
- Despliegue: git pull + reiniciar backend + Ctrl+F5.

