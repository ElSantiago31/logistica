# AUDITORÍA LEGAL Y TÉCNICA — Protección de Datos Personales, T&C y Cookies

> **Fecha:** 2026-11-24 · **Alcance:** plataforma A&C Logística y Producción de Eventos
> (ayceventos.com.co) — frontend (templates/JS), backend (FastAPI), base de datos
> (PostgreSQL), infraestructura (Docker/nginx/Cloudflare) y documentos legales publicados.
> **Metodología:** verificación directa en código y en producción (curl a la URL pública),
> contrastada con fuentes oficiales (Secretaría del Senado — texto oficial Ley 1581/2012
> y Ley 2300/2023; registro CVE no aplica aquí). Elaborado por el asistente técnico; las
> conclusiones jurídicas finales requieren validación de abogado.
> **Nota:** el pedido original llegó truncado en la sección 6 (cookies); se completó con
> los estándares SIC aplicables (inventario + consentimiento).

---

## RESUMEN EJECUTIVO

| Área | Estado | Severidad |
|---|---|---|
| Política de tratamiento de datos | EXISTE (v1.2, publicada, enlazada) con brechas | 🟡 Media |
| Términos y condiciones | **NO EXISTE** (documento, casilla ni aceptación) | 🔴 Alta |
| Consentimiento de datos en registro | Casilla única, validada SOLO en el navegador | 🔴 Alta |
| Evidencia probatoria de aceptaciones | **NO EXISTE** (nada almacenado, ni versión/IP/UA) | 🔴 Alta |
| Cookies/tracking | GA4 **ACTIVO** sin consentimiento ni política de cookies | 🔴 Alta |
| Datos sensibles | Se tratan (tipo de sangre, foto, firma) con consentimiento genérico | 🟡 Media |
| Menores de edad | Política promete controles (15+/representante) **no implementados** | 🟡 Media |
| Transferencias internacionales | Cloudflare/AWS declaradas; **Zenvia, Google y Gmail NO** | 🟡 Media |

**Conclusión:** la plataforma tiene una base documental razonable (política v1.2 con
responsable identificado, finalidades, derechos, SIC, sección de adolescentes) pero
**no puede demostrar probatoriamente ningún consentimiento ante la SIC**, carece de
T&C, activa analítica de terceros sin autorización y la validación del consentimiento
ocurre solo en el cliente (bypass trivial vía API).

---

## 1. MARCO NORMATIVO APLICABLE (verificado en fuentes oficiales)

| Norma | Aplicabilidad | Fundamento | Reflejo en el software |
|---|---|---|---|
| **Ley Estatutaria 1581/2012** | **APLICA** — A&C es Responsable del Tratamiento de datos de operadores, coordinadores, gerencia y contactos | Arts. 3, 5, 9, 10, 15, 17, 26 | Parcial (ver secciones 3-6) |
| **Decreto 1377/2013** (comp. Decreto 1074/2015) | **APLICA** | Arts. 13 (contenido política), 14 (aviso), 10 (encargados), RNBD | Política existe; RNBD no verificable desde código |
| **Ley 1266/2008** | **NO APLICA** — no hay información financiera/crediticia/comercial de terceros ni reporte a centrales de riesgo; la nómina interna de pagos a colaboradores no está en su ámbito | Art. 2 y 3 Ley 1266 | — |
| **Ley 1480/2011** (Estatuto del Consumidor) | **PARCIAL** — la landing oferta servicios de producción de eventos a clientes (contacto/PQRSF); no hay e-commerce con pago en línea a consumidores | Arts. 23-24 (info del proveedor), 51-56 (comercio electrónico), 56-59 (garantías) | Landing publica NIT/contacto en la política; faltan T&C de contratación del servicio |
| **Ley 527/1999** | **APLICA** — los consentimientos y registros electrónicos deben conservarse con integridad y valor probatorio | Arts. 7-12 (mensajes de datos; conservación) | AuditLog existe pero sin hash/inmutabilidad (ver sección 5) |
| **Ley 2300/2023** (verificada en texto oficial: *"por medio de la cual se establecen medidas que protejan el derecho a la intimidad de los consumidores"*) | **BAJA** — regula canales/horarios de cobranzas (art. 1-4) y **extiende a mensajes comerciales/publicitarios SMS/app/email/llamadas entre productores y consumidores** (art. 5) | Arts. 2, 3, 5, 9 (sanción SIC vía marco Ley 1266) | A&C no hace cobranzas; WhatsApp por Zenvia es operativo-informativo a colaboradores (no consumidores ni publicidad). Recomendación: mantener carácter NO publicitario y respetar horarios/opt-out |
| **Ley 1098/2006** (infancia) | **APLICA CONDICIONAL** — la política habilita adolescentes trabajadores (15+) | Art. 113 + CST 114-138 (jornadas/horario nocturno) | El software NO valida edad ni recoge autorización del representante (brecha) |
| Circulares/guías SIC | Aplicables como criterio de interpretación (cookies, RNBD, prueba del consentimiento) | — | Secciones 5-6 |

## 2. AUDITORÍA DE TÉRMINOS Y CONDICIONES

**Hallazgo principal: NO EXISTE ningún documento de Términos y Condiciones.**

Verificado: búsqueda exhaustiva en todos los templates (pattern `terminos y condiciones|tyc|terms-of`)
→ 0 documentos; no hay ruta (`/terminos...`), no hay template, no hay casilla en el registro
ni en ningún login. La ley de protección de datos NO exige T&C, pero:

- La plataforma **regula relaciones contractuales reales** con operadores (vinculación,
  uniformes, pagos, vetos, evaluaciones) y usuarios internos, y ofrece servicios en la
  landing → sin T&C no hay: condiciones de uso de cuentas, aceptación de cambios de
  condiciones, limitación de responsabilidad, propiedad del contenido, usos prohibidos,
  proceso sancionatorio (vetos), ni mecanismo contractual de notificaciones.
- Si el régimen de comercio electrónico resulta aplicable a la contratación del servicio
  de eventos (Ley 1480 art. 51), se exigen condiciones contractuales **accesibles antes
  y después de contratar** y conservación de su aceptación (Ley 527) — imposible hoy.

**Sub-hallazgos del registro (index.html:569-573, 777-781):**
- Existe UNA casilla: "Autorizo el tratamiento de mis datos personales…" con enlaces
  funcionales a la Ley 1581 (funcionpublica.gov.co) y a `/politica-tratamiento-datos`,
  en ventana nueva (consultables antes de aceptar), desmarcada por defecto ✓.
- La validación ocurre **solo en JavaScript** (línea 778); la API `POST /api/auth/register`
  acepta registros **sin ningún campo de consentimiento** (schema `OperatorRegisterRequest`
  sin campos de aceptación) → cualquier cliente directo registra sin autorizar.
- La aceptación **no se distingue** de la contractual porque la segunda no existe.

## 3. AUDITORÍA DE LA POLÍTICA DE TRATAMIENTO (v1.2, Agosto 2026)

Publicada en `/politica-tratamiento-datos` (ruteada, indexable), enlazada desde el
registro y desde el footer de la home. Estructura de 12 secciones. Matriz de contenido
exigido (Ley 1581 art. 15 + Decreto 1377 art. 13):

| Requisito | Estado | Observación |
|---|---|---|
| Responsable (razón social, NIT, dirección, contacto) | ✓ | **Corregido con datos reales (2026-11-25):** A&C Logística & Producción de Eventos Ltda., NIT 900.227.354-2, KR 59 D # 131-72 Bogotá |
| Canal de atención de datos | ✓ | **info@ayceventos.com.co** (la política original citaba protecciondatos@…, dirección inexistente — corregido en v1.4; el "Delegado" pasa a ser canal de atención) |
| Finalidades del tratamiento | ✓ | Sección 3 (vinculación, gestión de eventos, pagos, seguridad) |
| Tipos de datos | ✓ | Sección 4 (identificación, contacto, seguridad social, laboral, sensibles) |
| Derechos del titular (conocer, actualizar, rectificar, suspender, revocar…) | ✓ | Sección 6 |
| Procedimiento de consultas y reclamos | ⚠️ Parcial | Canales sí; **no se verifican los plazos del art. 15 Ley 1581** (10 días hábiles consultas / 15 reclamos) ni el trámite ante SIC detallado |
| Encargados del tratamiento | ⚠️ Parcial | Declara Cloudflare/AWS (hosting) y "clientes de eventos"; **OMITE: Zenvia (WhatsApp, Brasil), Google Analytics, Google Fonts, Gmail SMTP, unpkg** |
| Transmisiones/transferencias internacionales | ⚠️ Parcial | Cláusula general art. 26; no identifica país/encargado por transferencia real |
| Medidas de seguridad | ✓ | Sección 7 (genérica: cifrado en tránsito, control de acceso) |
| Conservación/vigencia | ✓ | Sección 8 (existencia de criterios declarados) |
| Modificaciones + versión | ✓ | v1.2, vigencia y fecha en encabezado ✓ |
| **Aviso de privacidad** (documento distinto, Decreto 1377 art. 14) | ✗ **No existe como documento** | La casilla del registro hace sus veces parcialmente; debe ser separado y configurable |
| Autoridad de control (SIC) | ✓ | Sección 11 con enlace |

**Inventario de datos personales REALES del sistema** (verificado en modelos):

| Categoría | Datos | Naturaleza |
|---|---|---|
| Identificación | documento (CC/TI/CE…), nombres, fecha de nacimiento, género | Ordinarios |
| Contacto | email, teléfono, WhatsApp, dirección, ciudad/localidad | Ordinarios |
| Seguridad social | EPS, fondo de pensión | Ordinarios (financieros/administrativos) |
| Salud | **tipo de sangre** (obligatorio en el registro) | **SENSIBLE — art. 5.f Ley 1581** |
| Imagen | fotografía + miniatura (WebP) | Personal; **NO biométrico** (no se usa para identificación automatizada — la política la declara "biométrica": sobre-declaración que exige más requisitos de los necesarios) |
| Documentos | cédula frente/dorso (imagen), RUT (PDF) | Ordinarios (identificación) |
| Biométrico (firma) | firma manuscrita digitalizada (nómina) | La política la declara sensible — consistente mantener consentimiento expreso |
| Laboral/evaluación | roles, experiencia, tallas, **novedades/vetos, evaluaciones, asistencia, pagos** | Ordinarios; los vetos/novedades pueden afectar reputación → requieren garantías (exactitud, conservación) |
| Emergencia | contacto de emergencia (nombre+teléfono) | Ordinarios de terceros |
| Menores | fecha de nacimiento sin validación de edad mínima | La política promete 15+ y representante legal: **NO implementado** |
| Navegación/técnico | IP, user-agent (AuditLog), device_id (localStorage), drafts del formulario (localStorage) | Ordinarios/identificadores |

## 4. AUDITORÍA DEL FORMULARIO DE REGISTRO Y CONSENTIMIENTOS

Respuestas verificadas en `landing/index.html` + `POST /api/auth/register` + schema:

| # | Pregunta | Respuesta verificada |
|---|---|---|
| 1 | ¿Casilla para aceptar T&C? | **NO** (no existe el documento ni la casilla) |
| 2 | ¿Casilla independiente para autorizar tratamiento de datos? | **SÍ** — `accept_data_treatment` (única) |
| 3 | ¿Cada casilla con enlace directo al documento? | PARCIAL — la casilla de datos enlaza Ley 1581 (externa) + política propia; no hay T&C que enlazar |
| 4 | ¿Los enlaces permiten consultar antes de aceptar? | **SÍ** (target=_blank; política completa en `/politica-tratamiento-datos`) |
| 5 | ¿Casillas desmarcadas inicialmente? | **SÍ** (sin `checked`; nada las marca por código) |
| 6 | ¿Se puede registrar sin las aceptaciones? | **SÍ por API** — el bloqueo es solo JavaScript (index.html:778); el schema `OperatorRegisterRequest` no exige consentimiento y el backend no lo verifica ni registra |
| 7 | ¿Se distingue aceptación contractual de autorización de datos? | **NO** (solo existe la de datos) |
| 8 | ¿Autorización separada para fines adicionales (publicidad)? | No aplica (no hay comunicaciones comerciales); si se añaden, deben ser casilla independiente y opcional |
| 9 | ¿Se informa sobre datos sensibles? | PARCIAL — el aviso de la casilla NO menciona expresamente tipo de sangre/foto/firma (sí lo hace la política §4.4); falta aviso reforzado en el momento de la captura |
| 10 | ¿Se informan derechos y canales? | PARCIAL — vía enlace a la política; no en el propio aviso |

**Cumplimiento esperado (art. 9 y 10 Ley 1581 + Decreto 1377):** la manifestación de
voluntad existe en UI pero es (a) no verificable server-side, (b) no evidenciable y
(c) no separada contractualmente. Ver plan de remediación Fase 1.

## 5. EVIDENCIA Y TRAZABILIDAD DE ACEPTACIONES

**Hallazgo: NO EXISTE ningún mecanismo probatorio.**

- `users` no tiene campos de consentimiento (bien: no booleans — pero tampoco registro histórico).
- `AuditLog` registra `action="register"` con solo email en `details`; **sin IP, sin
  user-agent, sin documento ni versión, sin tipo de aceptación** (auth.py:315-320).
- Nada distingue qué política (v1.2) vio el usuario; un cambio de política no es
  trazable por usuario; no hay export para auditoría.

**Propuesta de arquitectura (a implementar tras aprobación):**

```
legal_documents            — catálogo versionado de documentos legales
  id, doc_type (terms|privacy|cookies), version, hash_sha256, title,
  published_at, is_active, body_md (copia verificable del contenido)

consent_records            — evidencia inmutable (solo INSERT, nunca UPDATE)
  id, user_id (FK users), document_id (FK legal_documents),
  consent_type (terms_acceptance | data_authorization | cookies_pref |
                commercial_optin), origin (register | re_accept | cookie_banner |
                profile_update), method (checkbox_web),
  accepted_at_server (timestamptz, hora del servidor, ref. America/Bogota),
  accepted_at_utc, ip_address (String 45, opcional y justificado),
  user_agent (String 500), status (granted|revoked),
  revoked_at, revoked_origin
```

Reglas: append-only + backup (Ley 527: integridad del mensaje de datos); consulta y
export restringidos a superadmin/admin (CSV + hash de verificación por fila);
revocatoria registra fila NUEVA (no muta la aceptación original); IP/UA con
conservación ≤ 5 años y acceso restringido (justificación: valor probatorio del
acto — son datos personales y deben tratarse como tales).

Con esta estructura la SIC puede recibir respuesta a: quién, qué documento, qué
versión (hash verificable contra copia archivada), cuándo (hora servidor + UTC),
cómo (checkbox web + IP/UA) y qué sucedió después (estado/revocatoria).

## 6. COOKIES Y TECNOLOGÍAS DE SEGUIMIENTO (inventario verificado en código + producción)

| Mecanismo | Tipo | Proveedor | Finalidad | ¿Consentimiento? |
|---|---|---|---|---|
| Cookies HTTP propias | — | A&C | **NINGUNA** (`document.cookie` no se usa en el repo; el servidor no emite Set-Cookie en páginas HTML — verificado con curl) | N/A |
| **GA4 gtag.js + cookies `_ga*`** | Tercero | Google LLC (EE. UU.) | Analítica de la landing (eventos en CTAs) | **NO — ACTIVO en producción sin autorización previa, expresa e informada ni política de cookies** (verificado: script gtag renderizado en la home) |
| localStorage `access_token`/`refresh_token`/`user` | Propio (equivalente técnico) | A&C | Sesión autenticada | Exento (estrictamente necesario) — documentar |
| localStorage `enroll_autosave` | Propio | A&C | Borrador del registro: **contiene datos personales, incl. tipo de sangre y contacto de emergencia, sin TTL ni aviso** | ⚠️ Brecha de minimización |
| localStorage `checkin_device_id` | Propio | A&C | Identificador persistente de dispositivo (PWA offline) | Documentar |
| localStorage `admin-theme`, mute alertas | Propio | A&C | Preferencias funcionales | Exentas |
| Service Worker + CacheStorage | Propio | A&C | Offline (datos de eventos + miniaturas de operadores) | Exento funcional |
| Script htmx 1.9.12 | Tercero (CDN) | unpkg.com (EE. UU.) | Librería UI — **en TODAS las páginas** (base.html:23) | Sin control — recomendado self-hosting |
| Script Dexie 3.2.7 | Tercero (CDN) | unpkg.com | IndexedDB offline (checkin) | Ídem |
| Script signature_pad 4.1.7 | Tercero (CDN) | unpkg.com | Firma de nómina | Ídem |
| Google Fonts (Cinzel/Manrope) | Tercero | Google | Tipografía de la landing | Sin consentimiento (autohospedables) |
| Cloudflare (proxy/TLS/WAF) | Infraestructura tercero | Cloudflare (EE. UU.) | CDN/protección — procesa IPs y logs | Transferencia no declarada específicamente en la política |
| Zenvia API | Encargado técnico | Zenvia (Brasil) | WhatsApp a operadores (teléfono + nombre/evento) | **No declarado como encargado** |
| SMTP Gmail | Encargado técnico | Google | PQRSF/notificaciones | No declarado |
| Pixels publicitarios (Meta u otras) | — | — | **NINGUNO presente** | N/A |
| Monitoreo externo (Sentry etc.) | — | — | Ninguno | N/A |

**Conclusión de cookies:** el sitio NO usa cookies propias; el único mecanismo con
cookies reales es **GA4 (terceros, activo)**. Sin banner de cookies, sin política de
cookies y sin autorización → si GA4 se mantiene, hay tratamiento de datos de
navegación sin autorización previa (Ley 1581 art. 9/10, criterio SIC sobre cookies) y
transferencia internacional (Google LLC, EE. UU.) sin la debida cláusula. Mitigación
inmediata de bajo costo: desactivar GA4 (`GA_MEASUREMENT_ID=`) o condicionar su carga
al consentimiento (banner con aceptar/rechazar, preferencia persistida, respetada
por el tag).

### 6.1 Detalle por mecanismo (campos exigidos)

| Mecanismo | Tipo de información | Duración/Expiración | Propio/Tercero | ¿Necesario? | ¿Datos personales? | Clasificación |
|---|---|---|---|---|---|---|
| localStorage `access_token` | JWT (user_id, email, rol) | **30 min** (JWT_ACCESS_TOKEN_EXPIRE_MINUTES), renovación proactiva | Propio | **SÍ** (sesión) | SÍ | **Estrictamente necesaria** |
| localStorage `refresh_token` | JWT rotativo | **7 días** (JWT_REFRESH_TOKEN_EXPIRE_DAYS) | Propio | **SÍ** (sesión) | SÍ | **Estrictamente necesaria** |
| localStorage `user` | Perfil básico (nombre, user_type) | Hasta logout (`localStorage.clear`) | Propio | SÍ (UI) | SÍ | **Estrictamente necesaria** |
| localStorage `enroll_autosave` | Datos del formulario **incl. RH y contacto de emergencia** | **Persistente sin TTL** hasta envío | Propio | No (conveniencia) | SÍ (sensibles) | **Funcional — brecha** |
| localStorage `checkin_device_id` | ID aleatorio `dev_*` | Persistente indefinido | Propio | No (offline PWA) | SÍ (identificador) | **Funcional** |
| localStorage `admin-theme`, mute alertas | Preferencia | Persistente | Propio | No | No | **Funcional** |
| Service Worker + CacheStorage | Datos de eventos + miniaturas | Según versión SW (ayc-v3) | Propio | **SÍ** (modo offline) | SÍ (fotos) | **Estrictamente necesaria** |
| Cookies GA4 `_ga`/`_ga_*` | ID de cliente + interacciones | `_ga` ~2 años; `_ga_*` sesión/90 días (estándar Google) | **Tercero (Google LLC)** | **NO** | SÍ | **Analítica — requiere autorización** |
| Script gtag.js (googletagmanager.com) | Carga + IP de conexión | Por sesión de carga | Tercero | NO | Indirecto (IP) | **Analítica** |
| htmx / Dexie / signature_pad (unpkg) | Solo código; el CDN registra IP/UA en logs | Por sesión de carga | Tercero | No (librería) | Indirecto | Técnica (infraestructura) |
| Google Fonts | IP al cargar fuentes | Caché del navegador | Tercero | No | Indirecto | Funcional |
| Cloudflare (proxy) | IP, headers, logs de seguridad | Según Cloudflare | Tercero (infra) | **SÍ** (TLS/CDN) | SÍ (IP) | **Estrictamente necesaria (seguridad)** |

### 6.2 Clasificación y obligación de autorización

- **Estrictamente necesarias** (tokens de sesión, SW offline, Cloudflare): utilizables sin autorización por ser imprescindibles para seguridad/funcionamiento — deben **informarse**, no exigirse consentimiento.
- **Funcionales** (tema, mute, device_id, autosave): informar; `device_id` y `autosave` tratan datos → inventario + minimización.
- **Analíticas** (GA4): finalidad NO necesaria para el servicio → **requieren autorización previa, expresa e informada** (Ley 1581 arts. 9-10 + criterio SIC sobre cookies/análogos) y cláusula de transferencia (art. 26).
- **Publicitarias/seguimiento**: **NINGUNA presente**.

### 6.3 Política de cookies — determinación

Con 0 cookies propias, el único mecanismo no esencial es GA4 (+ localStorage funcionales). **Si se mantiene GA4 → se requiere política de cookies** (inventario GA + análogos, finalidades, gestión de preferencias) como documento versionado. **Si GA4 se desactiva** (todo lo demás es necesario/funcional) → deja de ser exigible; basta documentar los mecanismos en la política v1.3. **Decisión de negocio pendiente.**

> **DECISIÓN DEL RESPONSABLE (2026-11-24): NO se usan las estadísticas → DESACTIVAR
> GA4** (vaciar `GA_MEASUREMENT_ID` en el `.env` del VPS + `up -d backend`). Con GA4
> OFF: no hay cookies de terceros ni analítica → **la política de cookies y el banner
> NO son exigibles**; los mecanismos restantes (sesión/offline/funcionales) se
> documentan en la política v1.3. Verificación: `curl -s https://ayceventos.com.co |
> grep -c googletagmanager` → debe dar 0.

### 6.4 Banner de cookies — evaluación

Necesario **solo si se mantiene GA4**: Aceptar todas / Rechazar no esenciales / Configurar / enlace a la política; **simetría** (rechazar tan fácil como aceptar); **no cargar gtag antes del consentimiento**; preferencia modificable/revocable (enlace en footer); las necesarias siguen funcionando al rechazar. Sin GA4 → no banner; basta aviso informativo.

## 7. REGISTRO Y AUDITORÍA DE CONSENTIMIENTOS DE COOKIES

**Estado actual: NO se guarda ninguna decisión de cookies** (no existe banner ni registro). Especificación propuesta (extiende `consent_records` de §5):

- `consent_type='cookies_pref'` con payload JSON `{categories: {analytics: granted|denied}, policy_version}`
- `user_id` cuando autenticado; **visitor_key** (UUID aleatorio no identificativo en localStorage) cuando no exista cuenta
- Fecha/hora (servidor + UTC), IP/UA con el mismo tratamiento probatorio (justificado, restringido, conservación ≤ 5 años)
- Cambios posteriores y revocatorias: **filas nuevas** (append-only, nunca sobrescribir)
- **Respeto real de preferencias**: `base.html` no renderiza gtag sin preferencia concedida. La aceptación de T&C o de datos **NO** sirve como consentimiento de cookies (manifestaciones separadas).
- Minimización: no recopilar más datos que los necesarios para demostrar la decisión.

## 8. OBLIGACIONES ADICIONALES DE PROTECCIÓN DE DATOS

| Obligación | Estado verificado | Riesgo |
|---|---|---|
| Procedimiento consultas/reclamos (plazos art. 15: 10/15 días hábiles) | Canales definidos (delegado, PQRSF, SIC) pero **sin procedimiento interno con plazos/responsable** | 🟡 Medio |
| Canales para ejercer derechos | PQRSF (Ley 1755) + email delegado ✓ parcial | 🟡 Medio |
| Revocatoria y supresión | Sin flujo formal del derecho (existe borrado admin de operador) | 🟡 Medio |
| Gestión de incidentes de seguridad | Sin plan escrito ni protocolo de notificación | 🟡 Medio |
| Control de acceso a información personal | Roles granulares, bcrypt, revocación JWT, rate limiting ✓ | 🟢 Bajo |
| Contratos con encargados (Zenvia, Google, Cloudflare, SMTP) | **Inexistentes** | 🔴 Alto |
| Transmisiones/transferencias internacionales | Declaración genérica; no identifica Cloudflare/Google/Zenvia/unpkg por mecanismo | 🟠 Medio-Alto |
| Conservación y eliminación | Criterios declarados; **sin retención/purga automatizada de logs ni borrado programado** | 🟡 Medio |
| Clasificación de la información | Hecha en el inventario (§3): pública (landing), semiprivada/privada (operativa), sensible (RH/firma) | 🟢 Informativo |
| Protección de datos de menores | Política lo promete; **sin validación técnica de edad ni autorización de representante** | 🟡 Medio |
| **RNBD** | La obligación depende de la **naturaleza jurídica y los activos totales** (reglamento del RNBD: Decreto 886/2014, compilado en Decreto 1074/2015). **sic.gov.co no respondió durante la auditoría (2 intentos)** y los activos no son verificables desde el código → **PENDIENTE EXTERNO**: confirmar activos totales con el contador y consultar el umbral vigente a la SIC. Si no está obligada al registro, las demás obligaciones de la Ley 1581 siguen plenamente aplicables | 🟡 Pendiente |

## 9. ANÁLISIS TÉCNICO DEL SISTEMA (respaldo funcional de lo documental)

| Componente | Verificado | Hallazgo |
|---|---|---|
| Formulario de registro (4 pasos + submit) | ✓ index.html | 1 casilla (datos); validación solo cliente; autosave con sensibles |
| Autenticación | ✓ JWT 30 min + refresh 7 días rotativo + sesión única (session_epoch) | Sólido |
| Gestión de usuarios | ✓ roles base + roles de evento | Sólido |
| Modelo de datos | ✓ | **Sin tablas de consentimiento** (H3) |
| Versionamiento de documentos | ✗ | Política hardcodeada en template, sin versiones |
| Rutas/páginas legales | ✓ | Solo `/politica-tratamiento-datos`; **no existe `/terminos`** |
| Componentes de cookies | ✗ | Sin banner/gestión/preferencias |
| Scripts externos | ✓ | htmx/Dexie/signature_pad (unpkg), Google Fonts, GA4 condicional |
| Sistema de auditoría | ✓ AuditLog | register sin IP/UA; sin inmutabilidad/hash |
| Permisos administrativos | ✓ | Falta panel/permiso de evidencias de consentimiento |
| Eliminación/actualización de datos | ✓ parcial | Update de perfil ✓; delete de operador (archivos + desactivación) ✓; sin flujo de derechos |
| **Validación backend de aceptaciones** | ✗ **confirmado** | Schema sin campos de consentimiento: una petición HTTP directa registra sin autorización (H2) |
| Re-aceptación por cambios de documentos | ✗ | Criterio propuesto: exigir nueva aceptación solo ante versión nueva con cambios sustanciales (hash distinto), no por ediciones menores |

<!-- CONT8 -->



---

## 10. PLAN DE IMPLEMENTACIÓN POR FASES (estructura 1-7)

| Fase | Contenido | Estado |
|---|---|---|
| **1. Auditoría legal y documental** | Documentos vs normativa, sin modificar | **COMPLETADA** (§1-3) |
| **2. Auditoría técnica** | Registro, BD, consentimientos, scripts, cookies reales | **COMPLETADA** (§4-6, §9) |
| **3. Diagnóstico y propuesta** | Matriz requisito/situación/obligación/riesgo/solución (§11) + prioridades | **COMPLETADA — pendiente APROBACIÓN** |
| **4. Corrección de documentos legales** (tras aprobación) | T&C + política v1.3 + aviso de privacidad + política de cookies (si GA4 se mantiene). Datos reales del proyecto (razón social, NIT **parcial → confirmar completo**, dirección, delegado, email, teléfono); cero promesas que el software no cumpla | Pendiente |
| **5. Implementación técnica** | Detalle en bloques 5.1-5.4 abajo (equivale a las F1-F4 del borrador previo) | Pendiente |
| **6. Revisión de usuarios existentes** | **Sin marcar retroactivamente** aceptaciones que nunca ocurrieron: re-aceptación en el próximo login con los documentos vigentes; evidencias históricas (AuditLog) conservadas íntegras | Pendiente |
| **7. Validación final** | Checklist del encargo: documentos accesibles · T&C disponible antes de aceptar · casillas separadas y desmarcadas · **backend valida** · evidencia por aceptación con versión exacta (hash) · sin sobrescribir · revocatorias registradas · cookies respetan preferencias · **sin scripts no esenciales pre-consentimiento** · historial consultable · evidencia exportable ante la autoridad · registro/auth/offline intactos | Pendiente |

### Detalle de la Fase 5 — implementación técnica

**Bloque 5.1 — Consentimiento verificable y evidencia probatoria (CRÍTICO)**
1. Migración: tablas `legal_documents` + `consent_records` (estructura de sección 5).
2. Seed: política v1.2 (hash SHA-256 del HTML publicado) como primer documento.
3. `POST /api/auth/register`: rechaza (400) sin `consent: true` + registra
   `consent_records` con IP, user-agent, documento/versión, hora servidor (America/
   Bogotá) y UTC.
4. Login de usuarios existentes sin `consent_records`: pantalla de re-aceptación
   (política vigente) antes de continuar — resuelve el stock histórico.
5. Panel superadmin: consulta y export CSV (con hash de fila) de evidencias.

**Bloque 5.2 — Términos y Condiciones + documentos**
6. Redacción de T&C (uso de plataforma, cuentas, responsabilidades, vetos/sanciones,
   propiedad, modificaciones con aviso) + ruta pública + versión en `legal_documents`.
7. Segunda casilla en el registro (`accept_terms`) con enlace; validación
   frontend + backend (junto a la de datos).
8. Aviso de privacidad separado (texto corto en el momento de captura: finalidad,
   datos sensibles — tipo de sangre/foto/firma —, derechos y canal SIC).
9. Política v1.3: encargados reales (Zenvia/Google/SMTP/unpkg/Cloudflare), plazos
   art. 15 (10/15 días), transferencias por mecanismo, reclasificación de la foto
   (no biométrica) o ajuste de texto, NIT completo.

**Bloque 5.3 — Cookies y terceros**

> **ACTUALIZADO por decisión del 2026-11-24 (GA4 OFF):** el banner de consentimiento
> y la política de cookies **ya no son necesarios** (no queda ningún mecanismo no
> esencial). Queda como higiene opcional el ítem de self-hosting. Si en el futuro se
> reactiva analítica o publicidad, se debe implementar el mecanismo completo
> (banner simétrico + política versionada + carga condicionada + registro de
> preferencias).

10. ~~Decisión de negocio: GA4 OFF o banner~~ **DECIDIDO: GA4 OFF** (aplicar en VPS;
    el código ya lo soporta: `GA_MEASUREMENT_ID` vacío → el tag no se emite).
11. Self-hosting de htmx/Dexie/signature_pad y Google Fonts (elimina unpkg/Google
    como terceros de carga) — ya existe el pipeline de build para assets propios.

**Bloque 5.4 — Técnicos de datos**
12. Validación de edad ≥ 15 en frontend y backend; flujo de autorización de
    representante legal para menores de 18 (documento + relación).
13. `enroll_autosave`: TTL 7 días + no persistir tipo de sangre/contacto de
    emergencia (o aviso explícito) + purga al cerrar sesión.
14. Dar de baja manual: script de supresión/rectificación asistida para atender
    derechos (export de datos del titular + borrado verificado).

**Pendientes EXTERNOS al software (recomendación)**
- Registro de la(s) base(s) en el **RNBD** (Decreto 1377) — no verificable desde código.
- Contratos/cláusulas de encargo con Zenvia, Google y el proveedor SMTP.
- Validación jurídica final del texto de T&C y política v1.3 por abogado.
- Ley 2300/2023: mantener mensajes por WhatsApp en carácter operativo (no publicitario)
  y respetar horarios si se llegan a usar mensajes comerciales.

## 11. MATRIZ CONSOLIDADA DE HALLAZGOS

*(Las referencias de remediación de la matriz usan la numeración de bloques 5.x de la Fase 5.)*

| # | Hallazgo | Norma incumplida/riesgo | Severidad | Remediación |
|---|---|---|---|---|
| H1 | No existe documento de Términos y Condiciones | Ley 1480 (aplic. condicional), buenas prácticas contractuales | 🔴 | Fase 2.6-2.7 |
| H2 | Consentimiento de datos validado solo en el cliente; API acepta registros sin autorización | Ley 1581 art. 9-10 (autorización previa, expresa, informada) | 🔴 | Fase 1.3 |
| H3 | No existe registro probatorio de aceptaciones (ni versión, ni fecha, ni IP/UA) | Ley 1581 art. 26-d Decreto 1377 (prueba); Ley 527 (valor probatorio) | 🔴 | Fase 1 completa |
| H4 | GA4 activo sin consentimiento y sin política de cookies | Ley 1581 art. 9-10 + criterio SIC cookies; art. 26 (transferencia) | 🔴 | **Decisión 2026-11-24: DESACTIVAR GA4** (no se usan las estadísticas) — vaciar `GA_MEASUREMENT_ID` en el VPS + `up -d backend` + verificar curl = 0. Cierra el hallazgo |
| H5 | Encargados no declarados: Zenvia (Brasil), Google Analytics/Fonts, SMTP | Decreto 1377 art. 10-11; Ley 1581 art. 26 | 🟡 | Fase 2.9 |
| H6 | Tratamiento de datos sensibles (tipo de sangre obligatorio) con aviso genérico en la captura | Ley 1581 art. 5-6-9 (autorización expresa para sensibles) | 🟡 | Fase 2.8 |
| H7 | Política promete 15+ y representante legal para menores — no implementado | Ley 1098 art. 113; Ley 1581 art. 7 | 🟡 | Fase 4.12 |
| H8 | Borrador del registro persiste datos personales/sensibles en localStorage sin TTL | Ley 1581 principio de minimización (art. 4) | 🟡 | Fase 4.13 |
| H9 | Sin aviso de privacidad como documento separado del momento de captura | Decreto 1377 art. 14 | 🟡 | Fase 2.8 |
| H10 | Plazos/términos de consultas y reclamos no verificables en la política | Ley 1581 art. 15 (10/15 días hábiles) | 🟢 | Fase 2.9 |
| H11 | Foto clasificada como "biométrica" sin procesamiento biométrico real (sobre-declaración) | Criterio doctrinal SIC | 🟢 | Fase 2.9 (ajuste de texto) |
| H12 | Scripts de terceros cargados desde unpkg en todas las páginas | Buenas prácticas / superficie de riesgo (integridad CDN) | 🟢 | Fase 3.11 |
| H13 | RNBD / registro de bases — pendiente externo | Decreto 1377 | 🟡 | Externo |

**Lo que SÍ está bien implementado (para el expediente de debida diligencia):**
- Política publicada, versionada (v1.2) y enlazada desde registro y footer.
- Casilla desmarcada, con enlaces funcionales a política y a la ley, bloqueante en UI.
- Responsable plenamente identificado (razón social exacta, NIT 900.227.354-2, dirección, canal info@, SIC).
- Cero cookies propias; sin píxeles publicitarios; sin monitoreo externo.
- Contraseñas con bcrypt; tokens JWT con revocación; HTTPS (Let's Encrypt + Cloudflare);
  CSP estricta; X-Content-Type-Options; rate limiting; auditoría de acciones.

---

*Informe generado por auditoría técnica automatizada + verificación manual de código
(2026-11-24). Fuentes: texto oficial Ley 1581/2012 y Ley 2300/2023 (Secretaría del
Senado), Decreto 1377/2013 (comp. D. 1074/2015), producción (curl). Debe ser validado
por profesional del derecho antes de presentarse a la SIC.*




