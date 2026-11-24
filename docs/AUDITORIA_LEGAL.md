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
| Responsable (razón social, NIT, dirección, contacto) | ✓ | NIT parcial "900.227.354-*"; dirección KR 59 D # 131-72 Bogotá |
| Delegado de protección de datos + canal | ✓ | protecciondatos@ayceventos.com.co, tel. (601) 6438375 |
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

---

## 7. PLAN DE REMEDIACIÓN PROPUESTO (por fases, pendiente de aprobación)

**Fase 1 — Consentimiento verificable y evidencia probatoria (CRÍTICO)**
1. Migración: tablas `legal_documents` + `consent_records` (estructura de sección 5).
2. Seed: política v1.2 (hash SHA-256 del HTML publicado) como primer documento.
3. `POST /api/auth/register`: rechaza (400) sin `consent: true` + registra
   `consent_records` con IP, user-agent, documento/versión, hora servidor (America/
   Bogotá) y UTC.
4. Login de usuarios existentes sin `consent_records`: pantalla de re-aceptación
   (política vigente) antes de continuar — resuelve el stock histórico.
5. Panel superadmin: consulta y export CSV (con hash de fila) de evidencias.

**Fase 2 — Términos y Condiciones + documentos**
6. Redacción de T&C (uso de plataforma, cuentas, responsabilidades, vetos/sanciones,
   propiedad, modificaciones con aviso) + ruta pública + versión en `legal_documents`.
7. Segunda casilla en el registro (`accept_terms`) con enlace; validación
   frontend + backend (junto a la de datos).
8. Aviso de privacidad separado (texto corto en el momento de captura: finalidad,
   datos sensibles — tipo de sangre/foto/firma —, derechos y canal SIC).
9. Política v1.3: encargados reales (Zenvia/Google/SMTP/unpkg/Cloudflare), plazos
   art. 15 (10/15 días), transferencias por mecanismo, reclasificación de la foto
   (no biométrica) o ajuste de texto, NIT completo.

**Fase 3 — Cookies y terceros**
10. Decisión de negocio: GA4 OFF o banner de cookies (aceptar/rechazar + política de
    cookies en documento versionado; no cargar gtag sin consentimiento).
11. Self-hosting de htmx/Dexie/signature_pad y Google Fonts (elimina unpkg/Google
    como terceros de carga) — ya existe el pipeline de build para assets propios.

**Fase 4 — Técnicos de datos**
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

## 8. MATRIZ CONSOLIDADA DE HALLAZGOS

| # | Hallazgo | Norma incumplida/riesgo | Severidad | Remediación |
|---|---|---|---|---|
| H1 | No existe documento de Términos y Condiciones | Ley 1480 (aplic. condicional), buenas prácticas contractuales | 🔴 | Fase 2.6-2.7 |
| H2 | Consentimiento de datos validado solo en el cliente; API acepta registros sin autorización | Ley 1581 art. 9-10 (autorización previa, expresa, informada) | 🔴 | Fase 1.3 |
| H3 | No existe registro probatorio de aceptaciones (ni versión, ni fecha, ni IP/UA) | Ley 1581 art. 26-d Decreto 1377 (prueba); Ley 527 (valor probatorio) | 🔴 | Fase 1 completa |
| H4 | GA4 activo sin consentimiento y sin política de cookies | Ley 1581 art. 9-10 + criterio SIC cookies; art. 26 (transferencia) | 🔴 | Fase 3.10 (o GA4 OFF ya) |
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
- Responsable plenamente identificado (razón social, NIT, dirección, delegado, SIC).
- Cero cookies propias; sin píxeles publicitarios; sin monitoreo externo.
- Contraseñas con bcrypt; tokens JWT con revocación; HTTPS (Let's Encrypt + Cloudflare);
  CSP estricta; X-Content-Type-Options; rate limiting; auditoría de acciones.

---

*Informe generado por auditoría técnica automatizada + verificación manual de código
(2026-11-24). Fuentes: texto oficial Ley 1581/2012 y Ley 2300/2023 (Secretaría del
Senado), Decreto 1377/2013 (comp. D. 1074/2015), producción (curl). Debe ser validado
por profesional del derecho antes de presentarse a la SIC.*




