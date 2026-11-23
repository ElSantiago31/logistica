"""Validación Fase 3b (migración WebP) sobre datos reales de dev.

Siembra 2 operadores sintéticos apuntando a fotos reales existentes:
  A) un .jpg CON miniatura coincidente (flujo normal)
  B) un legacy .png SIN miniatura (ejercita el "heal" desde la foto completa)
Ejecuta: dry-run → migración real → re-ejecución (idempotencia).
Verifica: .webp generados y válidos (PIL), originales INTACTOS, BD actualizada,
segunda pasada sin filas. Al final limpia todo (filas BD, .webp, report CSV).
"""
import asyncio
import os
import sys
import uuid

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from PIL import Image  # noqa: E402
from sqlalchemy import delete, select  # noqa: E402

from app.config import settings  # noqa: E402
from app.database import AsyncSessionLocal  # noqa: E402
from app.models.operators import Operator  # noqa: E402
from app.models.users import User  # noqa: E402
from scripts.optimize_photos_webp import REPORT_PATH, migrate  # noqa: E402


def _pick_candidates():
    files = sorted(os.listdir(settings.PHOTOS_DIR))
    jpg = next(f for f in files if f.endswith(".jpg")
               and os.path.isfile(os.path.join(settings.PHOTOS_THUMBNAIL_DIR,
                                               os.path.splitext(f)[0] + "_thumb.jpg")))
    png = next((f for f in files if f.endswith(".png")), None)
    return jpg, png


async def main():
    jpg, png = _pick_candidates()
    print(f"candidatos: A={jpg} (con thumb) | B={png} (legacy, sin thumb)")

    async with AsyncSessionLocal() as db:
        ids = []
        for base in [jpg] + ([png] if png else []):
            uid = uuid.uuid4()
            db.add(User(id=uid, email=f"webpdiag{uuid.uuid4().hex[:8]}@test.com",
                        password_hash="x" * 60, first_name="Diag", last_name="WebP",
                        user_type="operator", is_verified=True, is_approved=True,
                        document_type="CC", document_number=uuid.uuid4().hex[:10]))
            await db.flush()
            db.add(Operator(user_id=uid,
                            photo_path=f"/static/photos/{base}",
                            photo_thumbnail_path=f"/static/photos/thumbnails/{os.path.splitext(base)[0]}_thumb.jpg"))
            ids.append(uid)
        await db.commit()

    bases = [jpg] + ([png] if png else [])
    webps = [os.path.join(settings.PHOTOS_DIR, os.path.splitext(b)[0] + ".webp") for b in bases]
    thumbs = [os.path.join(settings.PHOTOS_THUMBNAIL_DIR, os.path.splitext(b)[0] + "_thumb.webp") for b in bases]

    # 1) DRY-RUN: estimación sin escribir nada
    s = asyncio.get_event_loop()
    r = await migrate(dry_run=True)
    assert r["rows"] == len(bases), f"dry-run filas {r['rows']} != {len(bases)}"
    assert not any(os.path.exists(w) for w in webps), "dry-run NO debe escribir archivos"
    print(f"1) DRY-RUN OK: {r['rows']} filas, −{100 - r['bytes_after'] * 100 // r['bytes_before']}% "
          f"({r['bytes_before']/1024:.0f}KB→{r['bytes_after']/1024:.0f}KB)")

    # 2) Migración real
    r = await migrate()
    assert r["rows"] == len(bases) and r["error"] == 0, f"migración falló: {r}"
    for w, t in zip(webps, thumbs):
        assert os.path.isfile(w), f"falta {w}"
        assert os.path.isfile(t), f"falta miniatura {t}"
        with Image.open(w) as im:
            assert im.format == "WEBP", f"{w} no es WebP"
        with Image.open(t) as im:
            assert im.format == "WEBP" and im.size == (256, 256), f"{t} inválida"
    for b in bases:  # originales INTACTOS
        assert os.path.isfile(os.path.join(settings.PHOTOS_DIR, b)), f"original {b} fue borrado!"
    print(f"2) MIGRACIÓN OK: {r['rows']} filas, webp nuevos {r['new']}, "
          f"−{100 - r['bytes_after'] * 100 // r['bytes_before']}% | originales intactos ✓")

    # 3) BD actualizada + idempotencia
    async with AsyncSessionLocal() as db:
        rows = (await db.execute(select(Operator).join(User, User.id == Operator.user_id)
                                 .where(User.id.in_(ids)))).scalars().all()
        assert all(o.photo_path.endswith(".webp") for o in rows), "BD sin actualizar"
    r2 = await migrate()
    assert r2["rows"] == 0, f"idempotencia rota: {r2['rows']} filas re-procesadas"
    print("3) BD → .webp ✓ | re-ejecución: 0 filas (idempotente) ✓")

    # 4) Limpieza total
    async with AsyncSessionLocal() as db:
        await db.execute(delete(Operator).where(Operator.user_id.in_(ids)))
        await db.execute(delete(User).where(User.id.in_(ids)))
        await db.commit()
    for w, t in zip(webps, thumbs):
        for p in (w, t):
            if os.path.exists(p):
                os.remove(p)
    if os.path.exists(REPORT_PATH):
        os.remove(REPORT_PATH)
    print("4) Limpieza OK (filas, .webp y report eliminados)")


if __name__ == "__main__":
    asyncio.run(main())
    print("DIAG WebP-MIGRACIÓN: TODO OK")
