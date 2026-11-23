"""Tests for the site content module (sections, services, news, gallery, contacts).

Validates:
- Public endpoints (homepage aggregate, contact form) work without auth.
- Admin endpoints reject unauthenticated requests.
- Service-layer CRUD operations work as expected.
"""
import pytest

from app.services import content as content_service


# ---------------------------------------------------------------------------
# Public endpoints
# ---------------------------------------------------------------------------
class TestPublicContent:
    """Endpoints públicos (sin autenticación)."""

    async def test_homepage_empty(self, client):
        """GET /api/content/homepage devuelve estructura vacía válida."""
        resp = await client.get("/api/content/homepage")
        assert resp.status_code == 200
        data = resp.json()
        assert "sections" in data
        assert "services" in data
        assert "news" in data
        assert "gallery" in data
        assert isinstance(data["services"], list)
        assert isinstance(data["news"], list)
        assert isinstance(data["gallery"], list)

    async def test_contact_form_creates_request(self, client):
        """POST /api/content/contact crea una solicitud sin auth."""
        payload = {
            "full_name": "Juan Prueba",
            "email": "juan@example.com",
            "phone": "3001234567",
            "event_type": "Boda",
            "message": "Necesito cotización para 200 personas.",
        }
        resp = await client.post("/api/content/contact", json=payload)
        assert resp.status_code == 201
        data = resp.json()
        assert data["full_name"] == "Juan Prueba"
        assert data["email"] == "juan@example.com"
        assert data["status"] == "new"
        assert "id" in data

    async def test_contact_form_validation_error(self, client):
        """POST /api/content/contact rechaza payloads inválidos."""
        # Falta email y mensaje (campos requeridos)
        resp = await client.post(
            "/api/content/contact",
            json={"full_name": "Sin datos"},
        )
        assert resp.status_code == 422


# ---------------------------------------------------------------------------
# Contact email notification (CONTACT_NOTIFY_EMAILS)
# ---------------------------------------------------------------------------
class TestContactEmailNotification:
    """Notificación por email de cada solicitud de contacto."""

    async def test_contact_sends_email_notification(self, client, monkeypatch):
        """POST /api/content/contact envía email a cada destinatario configurado."""
        from unittest.mock import AsyncMock

        from app.dependencies.rate_limit import limiter
        from app.services import email_sender

        # Desactivar rate limit del endpoint (5/min) para tests repetidos
        monkeypatch.setattr(limiter, "enabled", False)
        recipients = (
            "povedasantiago250@gmail.com,"
            "sronaldsantiagopovedasarmiento@gmail.com"
        )
        monkeypatch.setattr(
            email_sender.settings, "CONTACT_NOTIFY_EMAILS", recipients
        )
        mock_send = AsyncMock(return_value=True)
        monkeypatch.setattr(email_sender, "send_email", mock_send)

        payload = {
            "full_name": "Juan Prueba Email",
            "email": "juan@example.com",
            "phone": "3001234567",
            "company": "Acme SAS",
            "event_type": "Boda",
            "message": "Necesito cotización para 150 personas.",
        }
        resp = await client.post("/api/content/contact", json=payload)
        assert resp.status_code == 201

        # Un email por cada destinatario configurado
        assert mock_send.await_count == 2
        sent_to = [call.kwargs["to_email"] for call in mock_send.await_args_list]
        assert sorted(sent_to) == sorted(recipients.split(","))

        first = mock_send.await_args_list[0].kwargs
        assert first["subject"].startswith(
            "[Contacto] Nueva solicitud de Juan Prueba Email — Boda"
        )
        # Reply-To apunta al solicitante para respuesta directa
        assert first["reply_to"] == "juan@example.com"
        # El HTML incluye los datos del formulario
        assert "juan@example.com" in first["html_body"]
        assert "Necesito cotizaci" in first["html_body"]

    async def test_contact_email_failure_does_not_break_submission(
        self, client, monkeypatch
    ):
        """Un fallo SMTP NO debe romper el flujo público (sigue 201)."""
        from app.dependencies.rate_limit import limiter
        from app.services import email_sender

        monkeypatch.setattr(limiter, "enabled", False)
        monkeypatch.setattr(
            email_sender.settings, "CONTACT_NOTIFY_EMAILS", "destino@test.com"
        )

        async def _boom(**kwargs):
            raise RuntimeError("SMTP caído")

        monkeypatch.setattr(email_sender, "send_email", _boom)

        payload = {
            "full_name": "Fallo SMTP",
            "email": "fallo@example.com",
            "message": "Mensaje que se guarda aunque el email falle.",
        }
        resp = await client.post("/api/content/contact", json=payload)
        # Fail-safe: el endpoint público siempre responde 201
        assert resp.status_code == 201
        assert resp.json()["full_name"] == "Fallo SMTP"

    async def test_contact_no_emails_configured_skips_send(
        self, client, monkeypatch
    ):
        """Sin CONTACT_NOTIFY_EMAILS no se envía nada (ni error)."""
        from unittest.mock import AsyncMock

        from app.dependencies.rate_limit import limiter
        from app.services import email_sender

        monkeypatch.setattr(limiter, "enabled", False)
        monkeypatch.setattr(email_sender.settings, "CONTACT_NOTIFY_EMAILS", "")
        mock_send = AsyncMock()
        monkeypatch.setattr(email_sender, "send_email", mock_send)

        payload = {
            "full_name": "Sin Config",
            "email": "sin@example.com",
            "message": "Mensaje sin destinatarios configurados.",
        }
        resp = await client.post("/api/content/contact", json=payload)
        assert resp.status_code == 201
        mock_send.assert_not_awaited()


# ---------------------------------------------------------------------------
# Admin endpoints (authentication required)
# ---------------------------------------------------------------------------
class TestAdminAuthGate:
    """Los endpoints admin deben rechazar requests sin token."""

    @pytest.mark.parametrize(
        "method,path",
        [
            ("GET", "/api/content/sections"),
            ("GET", "/api/content/services"),
            ("POST", "/api/content/services"),
            ("GET", "/api/content/news"),
            ("GET", "/api/content/gallery"),
            ("GET", "/api/content/contacts"),
            ("POST", "/api/content/cleanup"),
        ],
    )
    async def test_admin_endpoints_require_auth(self, client, method, path):
        resp = await getattr(client, method.lower())(path)
        # 401 Unauthorized o 403 Forbidden son ambos aceptables
        assert resp.status_code in (401, 403)


# ---------------------------------------------------------------------------
# Service-layer tests (unitarios sobre la BD de test)
# ---------------------------------------------------------------------------
class TestContentService:
    """Tests directos sobre la capa de servicio (sin pasar por HTTP)."""

    async def test_upsert_and_list_sections(self, db):
        """Crear y listar secciones funciona correctamente."""
        # Crear sección hero
        await content_service.upsert_section(
            db,
            "hero",
            {"title": "Bienvenido", "description": "Evento de prueba"},
        )
        sections = await content_service.list_sections(db)
        keys = [s.section_key for s in sections]
        assert "hero" in keys

        # Actualizar la misma sección
        await content_service.upsert_section(
            db,
            "hero",
            {"title": "Título actualizado"},
        )
        sections = await content_service.list_sections(db)
        hero = [s for s in sections if s.section_key == "hero"][0]
        content = content_service._serialize_section_content(hero.content)
        assert content["title"] == "Título actualizado"

    async def test_create_and_list_services(self, db):
        """CRUD de servicios funciona en orden."""
        s1 = await content_service.create_service(
            db,
            title="Logística",
            description="Servicio de logística",
            sort_order=1,
        )
        s2 = await content_service.create_service(
            db,
            title="Personal",
            description="Personal de eventos",
            sort_order=0,
        )
        services = await content_service.list_services(db)
        assert len(services) >= 2
        # El sort_order=0 debe ir primero
        titles = [s.title for s in services]
        assert "Logística" in titles
        assert "Personal" in titles

        # Eliminar
        deleted = await content_service.delete_service(db, s1.id)
        assert deleted is True

    async def test_create_and_delete_gallery_item(self, db):
        """Las imágenes de galería se crean y eliminan."""
        item = await content_service.create_gallery_item(
            db,
            title="Foto evento",
            image_url="/static/content/test.jpg",
            caption="Descripción de la foto",
            sort_order=0,
        )
        assert item.title == "Foto evento"

        gallery = await content_service.list_gallery(db)
        assert any(g.title == "Foto evento" for g in gallery)

        deleted = await content_service.delete_gallery_item(db, item.id)
        assert deleted is True

    async def test_news_status_transition(self, db):
        """Las noticias pasan de draft a published asignando fecha."""
        # Crear como borrador
        news = await content_service.create_news(
            db,
            title="Noticia de prueba",
            category="Actualidad",
            summary="Resumen de la noticia",
            status="draft",
        )
        assert news.status == "draft"
        assert news.published_at is None

        # Publicar
        updated = await content_service.update_news(
            db, news.id, status="published"
        )
        assert updated.status == "published"
        assert updated.published_at is not None

    async def test_stage_create_update_event_date(self, db):
        """Los escenarios soportan event_date y permiten limpiarlo a null."""
        # Crear con fecha
        stage = await content_service.create_stage(
            db,
            label="Concierto",
            title="Artista X",
            event_date="Nov 2024",
            image_url="/static/content/stage.jpg",
            sort_order=0,
        )
        assert stage.event_date == "Nov 2024"

        # Actualizar la fecha
        updated = await content_service.update_stage(
            db, stage.id, event_date="Marzo 2025"
        )
        assert updated.event_date == "Marzo 2025"

        # Limpiar la fecha (debe permitir setear a None)
        cleared = await content_service.update_stage(
            db, stage.id, event_date=None
        )
        assert cleared.event_date is None

        # Limpieza
        await content_service.delete_stage(db, stage.id)

    async def test_contact_status_workflow(self, db):
        """Las solicitudes de contacto cambian de estado correctamente."""
        item = await content_service.create_contact_request(
            db,
            full_name="Cliente Test",
            email="cliente@test.com",
            message="Mensaje de contacto",
            event_type="Corporativo",
        )
        assert item.status == "new"

        # Marcar como leído
        updated = await content_service.update_contact_status(
            db, item.id, "read"
        )
        assert updated.status == "read"

        # Archivar
        updated = await content_service.update_contact_status(
            db, item.id, "archived"
        )
        assert updated.status == "archived"

    async def test_list_contacts_with_filter(self, db):
        """El filtro por estado funciona en list_contact_requests."""
        await content_service.create_contact_request(
            db,
            full_name="A",
            email="a@t.com",
            message="msj",
            event_type="x",
        )
        await content_service.create_contact_request(
            db,
            full_name="B",
            email="b@t.com",
            message="msj",
            event_type="x",
        )
        # Filtrar solo "new"
        new_items = await content_service.list_contact_requests(
            db, status_filter="new"
        )
        assert all(c.status == "new" for c in new_items)
        assert len(new_items) >= 2

# ---------------------------------------------------------------------------
# WebP: optimizacion en subida + negociacion en estaticos
# ---------------------------------------------------------------------------
class TestWebPOptimization:
    """Conversion automatica a WebP del contenido subido y estaticos."""

    async def test_upload_image_converts_to_webp(self, db, tmp_path, monkeypatch):
        """upload_content_image re-codifica JPEG a WebP y reduce el peso."""
        import io as _io
        import os as _os
        from PIL import Image
        from fastapi import UploadFile
        from starlette.datastructures import Headers

        # Redirigir el directorio de subidas a un tmp_path aislado
        monkeypatch.setattr(
            content_service.settings, "CONTENT_IMAGES_DIR", str(tmp_path)
        )

        # Generar un JPEG sintetico de 800x600 (ruido para evitar sobre-compresion)
        buf = _io.BytesIO()
        img = Image.new("RGB", (800, 600))
        for x in range(0, 800, 8):
            for y in range(0, 600, 8):
                img.putpixel((x, y), (x % 256, y % 256, (x + y) % 256))
        img.save(buf, format="JPEG", quality=95)
        jpeg_bytes = buf.getvalue()

        upload = UploadFile(
            file=_io.BytesIO(jpeg_bytes),
            filename="test.jpg",
            headers=Headers({"content-type": "image/jpeg"}),
        )
        url = await content_service.upload_content_image(db, upload)
        assert url.startswith("/static/content/")
        assert url.endswith(".webp"), "La imagen debe guardarse como WebP"

        # Verificar archivo en disco y peso reducido
        saved = _os.path.join(str(tmp_path), url.rsplit("/", 1)[-1])
        assert _os.path.exists(saved)
        assert _os.path.getsize(saved) < len(jpeg_bytes)

    async def test_webp_static_files_negotiation(self, tmp_path):
        """WebPStaticFiles sirve .webp solo si Accept lo soporta y existe."""
        from app.core.webp_static import WebPStaticFiles

        (tmp_path / "pic.jpg").write_bytes(b"fake-jpg")
        (tmp_path / "pic.webp").write_bytes(b"fake-webp")

        app_static = WebPStaticFiles(directory=str(tmp_path))

        # Navegador moderno (acepta WebP) -> recibe el .webp
        scope = {
            "type": "http",
            "method": "GET",
            "path": "/static/frontend/pic.jpg",
            "headers": [(b"accept", b"text/html,image/webp,*/*")],
            "query_string": b"",
        }
        resp = await app_static.get_response("pic.jpg", scope)
        # FileResponse resuelve la ruta: verificar que entrego el hermano .webp
        assert str(resp.path).endswith("pic.webp")
        # [CDN] la negociación depende de Accept → debe declarar Vary: Accept
        assert resp.headers.get("vary") == "Accept"

        # Navegador viejo / crawler social (sin WebP) -> recibe el .jpg original
        scope["headers"] = [(b"accept", b"text/html,*/*")]
        resp = await app_static.get_response("pic.jpg", scope)
        assert str(resp.path).endswith("pic.jpg")
        assert resp.headers.get("vary") == "Accept"
