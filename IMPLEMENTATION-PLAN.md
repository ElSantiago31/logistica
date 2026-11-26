## SEGURIDAD — CVEs nginx HTTP/2 (2026-11-24)

**CVE-2026-123007** y **CVE-2026-123633** (F5, publicados 2026-11-18): fallas en
`ngx_http_v2_module` (heap buffer overflow por flow control window / use-after-free
con HTTP/2 + proxy al backend y worker_connections bajo). DoS y posible ejecución
de código si ASLR está desactivado. **Nos afectaba**: nginx.conf usa `http2 on;`
en 443 y `proxy_pass` al backend, y la imagen era `nginx:alpine` flotante
(pre-parche, nunca re-descargada). Fix: pin `nginx:1.30.7-alpine`
(docker-compose.prod.yml) + `docker compose pull nginx && up -d nginx` en VPS.
Verificar con `exec nginx nginx -v` → 1.30.7. Referencias: registro CVE de MITRE
(cveawg.mitre.org/api/cve/CVE-2026-123007 y /CVE-2026-123633).

> **VERIFICADO EN PRODUCCIÓN (2026-11-24):** `nginx version: nginx/1.30.7` tras
> `pull` + `up -d nginx`; `/health` responde OK. CVEs remediados. Higiene
> pendiente (opcional): pinear `certbot/certbot:latest` igual que nginx.

---

# IMPLEMENTATION PLAN — Auditoría legal (datos personales / T&C / cookies)

> **Encargo:** auditoría legal y técnica completa (Ley 1581/2012 y conexas) con sistema
> de cumplimiento documental, técnico y probatorio demostrable ante la SIC.
> **Informe completo:** `docs/AUDITORIA_LEGAL.md` (fuente de verdad; 11 secciones,
> 13 hallazgos H1-H13, matriz con severidad y remediación).
> *(Plan anterior — fotos WebP — COMPLETADO y verificado en producción: 3266d26.)*

## ESTADO (estructura de fases del encargo)

| Fase | Estado |
|---|---|
| 1. Auditoría legal y documental | COMPLETADA |
| 2. Auditoría técnica | COMPLETADA |
| 3. Diagnóstico y propuesta | COMPLETADA — **APROBADA por el usuario (GA4 OFF + Fases 4-7)** |
| 4. Corrección de documentos | **COMPLETADA**: T&C v1.0 (`/terminos`), Aviso de Privacidad v1.0 (`/aviso-privacidad`), Política v1.3 (encargados reales, plazos 10/15 días, reclasificación foto, evidencia) |
| 5. Implementación técnica | **Bloque 5.1 ✓** (tablas `legal_documents`+`consent_records` migración `add_legal_consent`; registro valida consentimientos en backend → 400 sin ellos, graba evidencia con versión/hash/IP/UA/UTC+Bogotá; export CSV con hash por fila; seeder `sync_legal_documents.py` + entrypoint). **Login devuelve `legal_pending`** y ambos logins redirigen a `/requisitos-legales` (re-aceptación, Fase 6). **PENDIENTE**: Bloque 5.4 (validación edad 15+, TTL autosave, autorización representante menores) y botón UI de export en superadmin (endpoint listo: `GET /api/legal/consents/export`) |
| 6. Revisión de usuarios existentes | **COMPLETADA (mecanismo)**: pantalla de re-aceptación con casillas desmarcadas + "No acepto — cerrar sesión"; **sin marcar nada retroactivamente**; evidencias históricas (AuditLog) intactas |
| 7. Validación final | Pendiente (checklist tras deploy en VPS) |

**Tests:** test_legal_consents 4/4 + regresión 60/60 (referrals, auth_services, operators, approvals).
**Datos reales aplicados (2026-11-25):** razón social exacta *A&C Logística & Producción de
Eventos Ltda.*, NIT **900.227.354-2**, canal **info@ayceventos.com.co** (no existe
protecciondatos@). Versiones: política v1.4, T&C v1.1, aviso v1.1 (seeder verificado).
**Pendiente de usuario en VPS:** GA4 OFF (`sed` .env + `up -d backend` + curl=0). **Pendientes externos:** activos totales (RNBD), abogado.

## Hallazgos críticos (resumen; detalle y fuentes en AUDITORIA_LEGAL.md)
- H1: NO existen Términos y Condiciones.
- H2: consentimiento de datos validado SOLO en el cliente; la API registra sin autorización.
- H3: NO existe evidencia probatoria de aceptaciones (sin versión/fecha/IP/UA).
- H4: GA4 ACTIVO en producción sin consentimiento ni política de cookies.
- Medios: encargados no declarados (Zenvia/Google/SMTP), RH sensible con aviso genérico,
  menores (15+/representante) sin implementación, autosave con sensibles sin TTL,
  RNBD pendiente (sic.gov.co caído durante la auditoría; confirmar activos).

## Decisiones pendientes del usuario
1. **GA4: DECIDIDO (2026-11-24) DESACTIVAR** — no se usan las estadísticas. Pendiente:
   ejecutar en VPS (`sed -i 's/^GA_MEASUREMENT_ID=.*/GA_MEASUREMENT_ID=/' .env` +
   `docker compose -f docker-compose.prod.yml up -d backend`) y verificar
   `curl -s https://ayceventos.com.co | grep -c googletagmanager` = 0. Con esto H4
   queda cerrado y el banner/política de cookies dejan de ser necesarios.
2. Aprobar el plan de Fases 4-7 para comenzar corrección de documentos e implementación.
3. Externo: NIT completo, activos totales (RNBD), abogado para validar textos finales.

## Normativa analizada (fuentes)
Ley 1581/2012 y Ley 2300/2023 (texto oficial Secretaría del Senado — verificadas),
Decreto 1377/2013 / Decreto 1074/2015, Ley 527/1999, Ley 1480/2011, Ley 1098/2006,
Ley 1266/2008 (no aplicable). SIC: 2 intentos de consulta fallidos (documentado).

---

# IMPLEMENTATION PLAN (ANTERIOR) — Optimización de carga de fotografías de operadores

> **Decisión del usuario (Fase 2):** las fotos de perfil deben guardarse en **WebP**
> (como ya se hace con las cédulas en `documents.py`), además de optimizar la
> entrega general (caché, service worker, lazy loading) y verificar el logo del navbar.
> *(Plan anterior — jornadas multi-fecha — COMPLETADO y disponible en git: e9d2e8e.)*

## ESTADO GLOBAL

| Fase | Estado |
|------|--------|
| 1. Auditoría | COMPLETADA (hallazgos abajo, todo verificado en código/disco) |
| 2. Propuesta técnica | COMPLETADA — **aprobada por el usuario** |
| 3. Backend: WebP en subidas + migración | COMPLETADA (3a subidas + 3b script, diag OK) |
| 4. Entrega: nginx + frontend | COMPLETADA (4a cache/Vary + 4b lazy/dims/avatar) |
| 5. Offline: SW + prefetch | COMPLETADA (ayc-v3 SWR + precarga miniaturas) |
| 6. Medición antes/después | Script listo — **pendiente baseline VPS + migración VPS + medición post** (ver CIERRE) |

---

## FASE 1 — AUDITORÍA (hallazgos verificados)

### Almacenamiento y procesamiento (actual)
- Directorios: `backend/data/photos/` (dev) / `/app/data/photos/` (Docker, confirmado
  por `alias` en nginx). Subcarpeta `thumbnails/`.
- Pipeline centralizado en `app/services/photos.py` — TODAS las subidas pasan por ahí:
  registro público (`save_operator_photo`, base64), perfil autenticado
  (`save_operator_photo_bytes`, UploadFile en `routers/operators.py:888`) y registro
  ghost (`auth.py:242`). EXIF-transpose → RGB → máx **1024×1024 LANCZOS** →
  **JPEG q88** (completa) + **miniatura 256×256 recorte cuadrado JPEG q80**.
- Nombres: `op_<hex16>.jpg` + `op_<hex16>_thumb.jpg` — **deterministas por usuario:
  al re-subir se SOBRESCRIBE el mismo nombre** (riesgo de caché rancia). Existen ~12
  archivos legacy con nombre UUID de un pipeline anterior; también pequeños.
- BD: `operators.photo_path` / `photo_thumbnail_path` guardan **URLs completas**
  `/static/photos/...`.
- **Medido en dev**: 55 completas = 648 KB (prom. 12 KB, máx 48 KB); 55 miniaturas =
  291 KB (prom. 5,4 KB). **Los bytes YA son ligeros** — el problema es la ENTREGA.

### Entrega (backend/infra) — AQUÍ ESTÁN LOS PROBLEMAS GRAVES
1. **nginx tiene una regla MUERTA**: `location /data/photos/` (nginx.conf:174) con
   caché 30d inmutable… pero las URLs reales son `/static/photos/...`, que NO tienen
   location propio → caen al `location /` genérico → se proxyan a FastAPI **SIN
   cabeceras de caché**. Cédulas (`/static/id_docs/`), RUT y contenido sí tienen sus
   locations correctas — la de fotos se escribió con el path interno.
2. **El service worker (`frontend/public/sw.js`, cache `ayc-v2`) usa network-first
   para TODA petición GET no-`/api/`** — incluye `/static/photos/` → **cada miniatura
   hace un round-trip de red en cada visita aunque ya esté cacheada**. Junto con (1):
   el listado de 20 operadores revalida 20 imágenes siempre. **Causa principal de la
   lentitud percibida.**
3. Cloudflare delante — cachea .jpg/.webp por URL, pero el origen nunca emitió
   Cache-Control para fotos.
4. `/static/js` es `no-cache` deliberado (bugs de JS cacheado) — no tocar.

### Visualización (frontend)
- `operators.html` (listado, 20/pág): usa `photo_thumbnail_path` ✓, sin `loading="lazy"`
  ni `width/height`. Tab "Pendientes": igual ✓.
- `operator_detail.html`: el **avatar del header (64px) usa `photo_path` (completa de
  1024px)** — desperdicio; el lightbox `openPhotoViewer` carga la completa solo al
  abrir (src on-demand, línea 666) ✓.
- `checkin.html`: dropdown (máx 8) y tarjeta post-checkin usan `photo_url` =
  **miniatura** (sync.py:260) ✓. `index.html` dashboard ✓. Pickers de eventos
  (24px, ≤10 resultados): miniaturas ✓.
- Sin `srcset/sizes` (innecesario: avatares de tamaño fijo por CSS → sin CLS real).

### Offline (check-in PWA) — obligatorio no romper
- `offline-data` devuelve `photo_url` (miniatura, URL string); `_cacheEventData`
  guarda **solo URLs** en IndexedDB — las imágenes viven en la CacheStorage del SW
  solo si se cargaron online alguna vez.
- **Brecha existente**: `downloadForOffline()` NO precarga los archivos de foto → una
  descarga offline fresca muestra 👤 para operadores no vistos antes online.

### WebP en el proyecto (precedentes — no es tecnología nueva)
- Pillow 11.3.0 del venv **codifica WebP** (verificado: `features.check('webp')==True`).
- `documents.py:284` guarda cédulas como **WebP q70** → el sistema YA acepta WebP-only
  en producción (Safari 14+ / ~97% navegadores).
- `WebPStaticFiles` negocia contenido para `/static/frontend`; `frontend/webp.js`
  (vía `build.js:201` + Dockerfile) genera los .webp de la landing en build.
  **Logo navbar**: `logo.jpeg` 387×387 41KB → `logo.webp` 19KB (−54%) ya se sirve por
  negociación ✓ — solo falta `Vary: Accept` (corrección CDN).

### ¿La lentitud es de las fotos?
En dev los bytes son mínimos; el cuello es **latencia por petición** (SW
network-first + sin Cache-Control + FastAPI sirviendo cada archivo). En producción
puede sumarse peso legacy (a medir). El plan ataca ambas: entrega + formato.

---

## FASE 2 — PROPUESTA TÉCNICA (dirección WebP aprobada por el usuario)

**Estrategia**: (1) nuevas subidas se guardan **directamente en WebP** (como cédulas)
con sufijo único anti-caché-rancia; (2) **migración controlada** de fotos existentes a
.webp actualizando referencias en BD, **sin borrar originales** y reanudable;
(3) corregir la regla muerta de nginx + caché de navegador para `/static/photos/`;
(4) SW stale-while-revalidate para fotos; (5) lazy loading + dimensiones en listados y
avatar de detalle con miniatura; (6) precarga de miniaturas en la descarga offline;
(7) medición antes/después en producción.

Por qué WebP-como-formato (opción B) y no solo negociación (opción A): petición
explícita del usuario ("que no solo las cédulas se guarden en webp"); evita mantener
dobles archivos para siempre; las URLs nuevas son entradas frescas en Cloudflare.
Los .jpg originales se conservan en disco (no destructivo).

# [Overview] — Detalle de implementación

Optimizar la carga de las fotos de operadores guardándolas y sirviéndolas en WebP,
con caché HTTP correcta (nginx + navegador + service worker), lazy loading y
precarga offline, sin cambiar contratos de API ni romper el modo offline.

## [Types]

Sin cambios de esquema de BD ni migraciones Alembic (`photo_path`/
`photo_thumbnail_path` ya guardan URLs arbitrarias).

- `app/config.py`: + `PHOTO_WEBP_QUALITY: int = 82`, `PHOTO_THUMB_WEBP_QUALITY: int = 80`
  (espejo del patrón `ID_DOC_WEBP_QUALITY`).
- Contratos de red: SIN cambios — las API siguen devolviendo `photo_path` /
  `photo_thumbnail_path` / `photo` / `photo_url`; solo la extensión pasa de `.jpg` a
  `.webp`. Offline viejo con URLs .jpg guardadas sigue funcionando (no se borran).
- `sw.js`: `CACHE_NAME` sube a `'ayc-v3'` (purga caches viejos al activar).

## [Files]

- **Modificar `backend/app/services/photos.py`** (núcleo): salida WebP + sufijo único.
- **Modificar `backend/app/config.py`**: 2 settings nuevos.
- **Crear `backend/scripts/optimize_photos_webp.py`**: migración de fotos existentes.
- **Modificar `backend/app/core/webp_static.py`**: `Vary: Accept` (corrige caché CDN
  de `/static/frontend` — logo negociado).
- **Modificar `nginx/nginx.conf`**: `location /data/photos/` → `location /static/photos/`
  con `expires 7d` + `Cache-Control "public, max-age=604800"` (ETag de nginx sigue
  activo → revalidación tras expiración; NO `immutable`: los nombres migrados siguen
  siendo deterministas hasta que el operador re-suba su foto).
- **Modificar `frontend/public/sw.js`**: stale-while-revalidate para
  `/static/photos/` + bump CACHE_NAME.
- **Modificar `backend/app/templates/admin/operators.html`**: avatares listado +
  pendientes con `loading="lazy" decoding="async" width height`.
- **Modificar `backend/app/templates/admin/operator_detail.html`**: avatar del header
  pasa de `photo_path` a `photo_thumbnail_path` (64px); lightbox sigue abriendo la
  completa (`openPhotoViewer(o.photo_path)` sin cambios).
- **Modificar `backend/app/templates/admin/index.html`**: team avatars lazy + dims.
- **Modificar `backend/app/templates/admin/checkin.html`**: `downloadForOffline()`
  precarga miniaturas tras guardar datos (lotes de 5, progreso, no bloquea UI).
- **Crear `backend/scripts/measure_photos.py`**: medición baseline/post.
- **Tests**: modificar `backend/tests/test_operators.py` (asserts .webp); crear
  `backend/tests/test_photo_webp.py`.
- **NO tocar**: `documents.py`, mounts de `main.py` (StaticFiles sirve .webp con
  Content-Type correcto), modelos, schemas, `db.js`, dropdown/post-checkin de
  `checkin.html` (contenido visible, eager a propósito).

## [Functions]

- **Modificada `_process_image(raw) -> tuple[bytes, bytes]`** (`photos.py`): full/thumb
  con `format="WEBP", quality=settings.PHOTO_WEBP_QUALITY|PHOTO_THUMB_WEBP_QUALITY,
  method=6` (misma compresión máxima que cédulas). EXIF/RGB/resize sin cambios.
- **Modificada `save_operator_photo_bytes(raw, operator_user_id)`** (`photos.py`):
  `base_name = f"op_{hex16}_{secrets.token_hex(2)}"` → `op_<hex16>_<4rand>.webp` +
  `op_<hex16>_<4rand>_thumb.webp`. **Sufijo único** = al re-subir, URL nueva → la
  caché (navegador/CF/SW) nunca sirve la foto vieja.
- **Nueva función main del script `optimize_photos_webp.py`** (standalone,
  `asyncio.run`): recorre `operators` con `photo_path LIKE '/static/photos/%'`; por
  fila: genera `.webp` hermano (mismo nombre-base, q82/q80) para foto y miniatura si
  no existe o es más viejo (**reanudable**); `Image.open().verify()` de cada generado;
  UPDATE de la fila a URLs .webp + `commit()` **por fila** (interrumpible sin perder
  progreso); **nunca borra .jpg**; report CSV `scripts/_webp_migration_report.csv`
  (bytes antes→después); flags `--dry-run` y `--limit N`. Extensiones de origen:
  `.jpg/.jpeg/.png` (cubre legacy UUID).
- **Modificada `get_response`** (`webp_static.py`): tras `super().get_response`, si la
  petición era raster negociable → `response.headers.setdefault("Vary", "Accept")`.
  Evita que un CDN sirva a un navegador sin-WebP una respuesta .webp cacheada.
- **Nueva rama en el handler `fetch` de `sw.js`**: si
  `url.pathname.startsWith('/static/photos/')` → stale-while-revalidate:
  hit → responder cache + `fetch().then(put)` en background; miss → fetch → put →
  responder. Resto de rutas: network-first actual intacto.
- **Modificada `downloadForOffline()`** (`checkin.html`): tras `_cacheEventData`,
  recolectar `photo_url` únicos y `fetch()` en lotes de 5 (el SW los cachea al recibir
  200). Progreso en `#last-download` (`📥 fotos N/M`). Errores individuales ignorados
  (console) — nunca aborta la descarga de datos.
- **Modificadas `renderCards`/`renderPendingPage`** (`operators.html`) y render team
  (`index.html`): atributos `loading="lazy" decoding="async" width height` (44/48/28
  px según tamaño Tailwind existente).

## [Classes]

- `WebPStaticFiles` (`app/core/webp_static.py`): única clase tocada (cabecera Vary).
  Sin clases nuevas. `StaticFiles` de Starlette sirve `.webp` con
  `Content-Type: image/webp` + ETag automáticamente — verificado.

## [Dependencies]

**Ninguna nueva.** Pillow 11.3.0 ya codifica WebP (verificado en el venv). Sin
librerías JS — `sw.js` es vanilla.

## [Testing]

- **`backend/tests/test_photo_webp.py`** (nuevo, patrón `test_operators.py`):
  1. Subida JPEG → `photo_path` termina `.webp`; thumb en `thumbnails/….webp`; ambos
     existen, abren con PIL, `format=="WEBP"`, dims ≤1024 / ==256.
  2. Subida PNG con alfa → RGB WebP sin error.
  3. Re-subida → **nombre distinto** (sufijo único) y archivo anterior borrado por
     `delete_operator_photos`.
  4. `Vary: Accept` en respuesta de `WebPStaticFiles` (patrón `test_content.py:405-416`).
- **`test_operators.py`**: actualizar asserts de subida a `.webp`.
- **Migración**: dry-run + run real sobre `data/photos` de dev; report CSV;
  re-ejecución idempotente (0 pendientes); .jpg originales intactos; BD → .webp.
- **Fase 6 — medición en PRODUCCIÓN (sin números no se afirma mejora)**:
  - ANTES de desplegar: en VPS `python scripts/measure_photos.py --base` → JSON con
    nº archivos, peso total, top-20 pesados, latencia HTTP (TTFB/total p50/p95,
    3 rondas) de 20 miniaturas reales por HTTPS. Guardar baseline.
  - Browser (procedimiento documentado): DevTools Network (caché activada), recargar
    `/admin/operators` 2 veces (fría/caliente): nº requests imagen, bytes,
    DOMContentLoaded/LCP; repetir con throttle Slow 4G + móvil. Post-deploy: comparar.
  - `du -sh /app/data/photos` antes/después + suma del report CSV.
  - Offline: tras `downloadForOffline`, DevTools Offline + recargar check-in →
    avatares visibles (cierra brecha conocida) — verificación expresa.
  - Regresión visual: listado, pendientes, detalle (avatar+lightbox), check-in
    online/offline, dashboard, pickers; subir foto nueva funciona.

## [Implementation Order]

> Commit + push al final de cada paso (contexto compactable entre fases).

1. **Baseline (Fase 6a)**: crear `scripts/measure_photos.py`; el usuario lo ejecuta en
   el VPS ANTES de cualquier cambio y comparte el JSON.
2. **Fase 3a — subidas WebP**: `config.py` + `photos.py` + `test_photo_webp.py` +
   update `test_operators.py`. Suite fotos verde. Commit.
3. **Fase 3b — migración**: `scripts/optimize_photos_webp.py`; dry-run y run en dev;
   idempotencia/report/originales verificados. Commit.
4. **Fase 4a — entrega**: `nginx.conf` (location `/static/photos/`) + `Vary: Accept`
   (+ assert en `test_content.py`). Commit.
5. **Fase 4b — frontend**: operators / operator_detail / index (lazy + dims +
   avatar-detalle→miniatura). Commit.
6. **Fase 5 — offline**: `sw.js` (SWR + `ayc-v3`) + prefetch en
   `downloadForOffline()`. Commit.
7. **Fase 6b — cierre**: suite afectada completa, docs (`docs/BACKEND_APIS.md`,
   README deploy: `git pull` + `docker compose build backend` (regenera logo.webp) +
   restart + Ctrl+F5), medición post en VPS y comparativa final documentada aquí.

### Riesgos y mitigaciones
- **Navegadores sin WebP** (<3%, pre-Safari-14): misma restricción ya aceptada con
  cédulas WebP-only. Los .jpg quedan en disco como respaldo manual.
- **Caché rancia en re-subida**: sufijo único en nombres nuevos; filas migradas
  deterministas → max-age 7d + ETag (no `immutable`) + SW SWR (refresca en background).
- **Cloudflare**: URLs .webp nuevas = caché nueva (sin poisoning); `Vary: Accept`
  protege la negociación de `/static/frontend`.
- **Offline**: `db.js`/offline-data no cambian (solo el valor URL); URLs .jpg viejas
  siguen resolviendo (originales en disco). Prefetch ≈6KB × N (~1,2MB/200) —
  despreciable en CacheStorage.
- **Migración interrumpida**: commit por fila → re-ejecutar continúa; no bloquea la
  app (lee originales, escribe archivos nuevos).

### CIERRE FASES 3-5 (implementado y verificado en dev)

**Cambios** (un commit por fase):
- 3a `photos.py` WebP q82/q80 + sufijo único (`op_<uid>_<rand>.webp`); settings
  `PHOTO_WEBP_QUALITY`/`PHOTO_THUMB_WEBP_QUALITY` en `config.py`.
- 3b `scripts/optimize_photos_webp.py` (migración reanudable/no destructiva/heal
  de miniaturas; report CSV) + `_diag_webp_migration.py` (validación completa).
- 4a `nginx.conf`: `location /static/photos/` cache 7d (fix regla muerta);
  `WebPStaticFiles` ahora emite `Vary: Accept`.
- 4b lazy loading + `width/height` + `decoding=async` en operators (listado/
  tabla/pendientes), index (team) y avatar de detalle → miniatura.
- 5 `sw.js` ayc-v3: stale-while-revalidate para `/static/photos/`;
  `downloadForOffline()` precarga miniaturas (lotes de 5).
- 6a `scripts/measure_photos.py` (disco + latencia HTTP, JSON).

**Verificación dev**: test_photo_webp 3/3 · test_operators 11/11 ·
test_content 40 (con Vary) · test_auth_services 15 · test_referrals +
test_operator_approvals 32 · `node --check sw.js` OK · diag migración TODO OK.

**Mediciones locales (referencia)**: conversión WebP −41/−42% sobre JPEG ya
optimizados (599→355KB completas, 286→167KB thumbs); migración diag −52%.
**Los números oficiales se miden en el VPS (Fase 6)**.

### DEPLOY en VPS (orden estricto)
1. **Baseline ANTES de tocar nada**: `cd backend && python scripts/measure_photos.py
   --base-url https://ayceventos.com.co` → guardar el JSON generado.
2. `git pull` + rebuild: `docker compose build backend && docker compose up -d
   backend` (el build regenera logo.webp) + reload de nginx.
3. **Migración**: `docker compose exec backend python scripts/optimize_photos_webp.py
   --dry-run` (revisar ahorro) → ejecutar sin flag → re-ejecutar (esperar
   "0 filas" = idempotente). No borra originales.
4. Usuarios: Ctrl+F5; verificar SW "ayc-v3" activo (DevTools → Application).
5. **Medición post**: repetir paso 1 y comparar JSONs; DevTools Network en
   `/admin/operators` (recarga fría/caliente, nº requests + bytes de imagen;
   throttle Slow 4G para móvil). Offline: descargar evento → DevTools Offline →
   recargar check-in → avatares visibles.

### FASE 6 — Resultados medidos en producción (VPS, 2026-11-24)

**ANTES (baseline 00:01Z)**: disco 99 jpg completas = 9.915KB (prom ~100KB, máx
251KB) + 99 miniaturas = 953KB (prom 9,6KB). HTTP 20 miniaturas = 169KB, p50
33,1ms / p95 46,8ms; cache-control solo el default de Cloudflare (max-age=14400),
origen sin caché (regla nginx muerta confirmada).

**Migración**: 61 operadores con foto → 122 .webp generados, 6.579KB → 3.082KB
(**−54%**), 0 errores, re-ejecución 0 filas, .jpg originales intactos (los 38
restantes son huérfanos sin fila en BD — no se tocan). Miniaturas migradas prom
6,2KB; muestras webp 3,2–8,1KB vs jpg 6,0–12,2KB (−35…−45%).

**DESPUÉS (post 00:14Z)**: HTTP p50 33,1 → 18,4ms; miniaturas .webp prom ~5,4KB
vs 8,6KB jpg de las mismas fotos (−37…−43%). El ahorro dominante esperado está
en visita repetida (SW stale-while-revalidate + caché navegador 7d) que el
script no mide (mide primera descarga): verificar en DevTools Network recarga
caliente → requests de imagen ≈ 0 red.

**Incidente del deploy (resuelto con procedimiento)**: `git pull` cambia el
inode de `nginx/nginx.conf` y el bind-mount de ARCHIVO del contenedor nginx
sigue viendo el inode viejo → `nginx -s reload` recarga la config ANTIGUA y
`/static/photos/` se proxeye al backend, que sirvió .webp como `text/plain`
(python slim no registra el MIME; con nosniff el navegador bloquea la imagen).
Fix aplicado: (a) `docker compose -f docker-compose.prod.yml restart nginx`
(recrea el mount), (b) Purge Everything en Cloudflare ( URLs cacheadas 4h con
cabeceras viejas), (c) `mimetypes.add_type("image/webp", ".webp")` en main.py
(blindaje dev/fallback). Para futuros deploys: **restart nginx, no solo reload**.

### FASE 6 — VERIFICACIÓN FINAL (2026-11-24, tras restart nginx + purge CF)
curl de control: `content-type: image/webp` ✓ · `cache-control: public, max-age=604800` ✓
· `cf-cache-status: MISS→HIT` ✓. nginx sirve /static/photos/ directo del volumen
photo_data con caché 7d; backend queda solo para uploads. **FEATURE COMPLETA.**

Lección de deploy registrada: con bind-mount de ARCHIVO (nginx.conf), tras
`git pull` hay que hacer `restart` del contenedor nginx (el reload lee el inode
viejo). El commit del MIME (f2e3e7f) entra con el próximo rebuild del backend.

### Verificación pendiente en navegador (usuario)
- Ctrl+F5 en /admin/operators: fotos visibles; DevTools → Application → Service
  Workers: "ayc-v3"; recarga caliente → requests de imagen ≈ 0 red.
- Detalle de operador (avatar + lightbox), pendientes, check-in online.
- Check-in: "Descargar datos offline" → DevTools Offline → recargar → avatares.
- Subir foto nueva → queda .webp con sufijo único.
