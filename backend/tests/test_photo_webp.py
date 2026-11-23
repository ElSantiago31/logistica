"""[FOTOS-WEBP] Subida de fotos de operador guarda WebP + sufijo único.

Regresión del cambio de formato (antes JPEG q88 determinista):
1. Entrada JPEG → salida .webp válida (PIL format WEBP, dims 1024/256).
2. PNG con transparencia → se aplana a RGB sin error.
3. Re-subida → nombre distinto (cache-busting) y el archivo anterior se borra.

Tests a nivel de servicio (sin BD): aíslan PHOTOS_DIR/PHOTOS_THUMBNAIL_DIR en
tmp_path para no ensuciar data/photos de dev.
"""
import io
import os
import uuid

import pytest
from PIL import Image

from app.config import settings
from app.services.photos import delete_operator_photos, save_operator_photo_bytes


@pytest.fixture
def photo_dirs(tmp_path, monkeypatch):
    """Aísla los directorios de fotos en tmp_path (no toca data/ de dev)."""
    photos = tmp_path / "photos"
    thumbs = photos / "thumbnails"
    monkeypatch.setattr(settings, "PHOTOS_DIR", str(photos))
    monkeypatch.setattr(settings, "PHOTOS_THUMBNAIL_DIR", str(thumbs))
    return photos, thumbs


def _jpeg_bytes(size=(1200, 900), color=(200, 30, 30)) -> bytes:
    buf = io.BytesIO()
    Image.new("RGB", size, color=color).save(buf, format="JPEG", quality=95)
    return buf.getvalue()


def _png_alpha_bytes(size=(800, 600)) -> bytes:
    buf = io.BytesIO()
    Image.new("RGBA", size, color=(10, 10, 200, 128)).save(buf, format="PNG")
    return buf.getvalue()


def _assert_webp_file(path: str, max_dim: int, square: bool) -> None:
    assert path.endswith(".webp")
    with Image.open(path) as im:
        assert im.format == "WEBP"
        if square:
            assert im.size == (max_dim, max_dim)
        else:
            assert max(im.size) <= max_dim


def test_upload_saves_webp_full_and_thumb(photo_dirs):
    photos, thumbs = photo_dirs
    photo_url, thumb_url = save_operator_photo_bytes(_jpeg_bytes(), uuid.uuid4())

    assert photo_url.startswith("/static/photos/")
    assert photo_url.endswith(".webp")
    assert thumb_url.startswith("/static/photos/thumbnails/")
    assert thumb_url.endswith("_thumb.webp")

    _assert_webp_file(os.path.join(photos, photo_url.split("/")[-1]), 1024, square=False)
    _assert_webp_file(os.path.join(thumbs, thumb_url.split("/")[-1]), 256, square=True)

    delete_operator_photos(photo_url, thumb_url)


def test_png_with_alpha_flattens_to_webp(photo_dirs):
    photos, thumbs = photo_dirs
    photo_url, thumb_url = save_operator_photo_bytes(_png_alpha_bytes(), uuid.uuid4())

    with Image.open(os.path.join(photos, photo_url.split("/")[-1])) as im:
        assert im.format == "WEBP"
        assert im.mode in ("RGB", "RGBX")  # alfa aplanada
    _assert_webp_file(os.path.join(thumbs, thumb_url.split("/")[-1]), 256, square=True)

    delete_operator_photos(photo_url, thumb_url)


def test_reupload_new_filename_and_old_deleted(photo_dirs):
    photos, _ = photo_dirs
    user_id = uuid.uuid4()

    url1, thumb1 = save_operator_photo_bytes(_jpeg_bytes(color=(255, 0, 0)), user_id)
    old_full = os.path.join(photos, url1.split("/")[-1])
    assert os.path.exists(old_full)

    # Re-subida: el endpoint borra los viejos y guarda los nuevos
    delete_operator_photos(url1, thumb1)
    url2, thumb2 = save_operator_photo_bytes(_jpeg_bytes(color=(0, 255, 0)), user_id)

    assert url2 != url1 and thumb2 != thumb1  # sufijo único → URL/caché nueva
    assert not os.path.exists(old_full)       # el archivo original fue borrado
    assert os.path.exists(os.path.join(photos, url2.split("/")[-1]))

    delete_operator_photos(url2, thumb2)
