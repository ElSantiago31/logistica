"""Migración controlada de fotos de operador JPEG/PNG → WebP.

- Genera el hermano .webp de cada foto completa y miniatura (misma base de nombre).
- Verifica cada archivo generado (PIL verify) ANTES de tocar la BD.
- Actualiza operators.photo_path / photo_thumbnail_path **por fila con commit**
  → interrumpible y reanudable (las filas ya en .webp se saltan).
- NUNCA borra los .jpg/.jpeg/.png originales (quedan como respaldo en disco).
- Si falta la miniatura en disco, se regenera desde la foto completa (heal).
- Report CSV: backend/scripts/_webp_migration_report.csv (bytes antes→después).

Uso (desde backend/, con el venv activo):
    python scripts/optimize_photos_webp.py --dry-run   # solo estimar ahorro
    python scripts/optimize_photos_webp.py             # migrar todo
    python scripts/optimize_photos_webp.py --limit 5   # probar con 5 operadores

No bloquea la app: solo lee los originales y escribe archivos nuevos.
"""
import argparse
import asyncio
import csv
import io
import os
import sys
from datetime import datetime, timezone

from PIL import Image, ImageOps
from sqlalchemy import select

# Importar app/ cuando se ejecuta como script
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from app.config import settings  # noqa: E402
from app.database import AsyncSessionLocal  # noqa: E402
from app.models.operators import Operator  # noqa: E402

_RASTER_EXTS = (".jpg", ".jpeg", ".png")
REPORT_PATH = os.path.join(os.path.dirname(os.path.abspath(__file__)), "_webp_migration_report.csv")


def _to_webp_bytes(src_path: str, max_dim: int, quality: int, square: bool) -> tuple[bytes, tuple]:
    """Lee una imagen, la normaliza (EXIF/RGB/resize) y devuelve (webp_bytes, size)."""
    img = Image.open(src_path)
    img = ImageOps.exif_transpose(img) or img
    if img.mode not in ("RGB", "L"):
        img = img.convert("RGB")
    if square:
        img = ImageOps.fit(img, (max_dim, max_dim), method=Image.Resampling.LANCZOS,
                           bleed=0.0, centering=(0.5, 0.4))
    else:
        img.thumbnail((max_dim, max_dim), Image.Resampling.LANCZOS)
    buf = io.BytesIO()
    img.save(buf, format="WEBP", quality=quality, method=6)
    data = buf.getvalue()
    Image.open(io.BytesIO(data)).verify()  # validación antes de persistir
    return data, img.size


def _write_atomic(dst_path: str, data: bytes) -> None:
    tmp = dst_path + ".tmp"
    with open(tmp, "wb") as f:
        f.write(data)
    os.replace(tmp, dst_path)


def _convert_or_reuse(src_path: str, dst_path: str, max_dim: int, quality: int,
                      square: bool, dry_run: bool) -> tuple[str, int, int]:
    """Convierte src→dst.webp si hace falta. Retorna (estado, bytes_antes, bytes_despues).

    Estados: new (generado), kept (el .webp ya existía y es más nuevo que el original).
    """
    before = os.path.getsize(src_path)
    if os.path.isfile(dst_path) and os.path.getmtime(dst_path) >= os.path.getmtime(src_path):
        return "kept", before, os.path.getsize(dst_path)

    data, _size = _to_webp_bytes(src_path, max_dim, quality, square)
    if not dry_run:
        _write_atomic(dst_path, data)
    return "new", before, len(data)

async def migrate(dry_run: bool = False, limit: int | None = None) -> dict:
    """Ejecuta la migración. Retorna resumen {rows, new, kept, missing, error, bytes, pending}."""
    summary = {"rows": 0, "new": 0, "kept": 0, "missing": 0, "error": 0,
               "bytes_before": 0, "bytes_after": 0, "pending": 0}
    report_rows = []

    async with AsyncSessionLocal() as db:
        result = await db.execute(
            select(Operator).where(Operator.photo_path.isnot(None)).order_by(Operator.created_at)
        )
        operators = result.scalars().all()

        for op in operators:
            if limit is not None and summary["rows"] >= limit:
                break
            pp = (op.photo_path or "").lower()
            if not (op.photo_path or "").startswith("/static/photos/"):
                continue  # fuera del mount: no tocar
            if pp.endswith(".webp"):
                continue  # ya migrada (idempotencia)
            if not pp.endswith(_RASTER_EXTS):
                continue

            summary["rows"] += 1
            base = os.path.basename(op.photo_path)
            full_name = os.path.splitext(base)[0]
            src_full = os.path.join(settings.PHOTOS_DIR, base)
            dst_full = os.path.join(settings.PHOTOS_DIR, full_name + ".webp")
            dst_thumb = os.path.join(settings.PHOTOS_THUMBNAIL_DIR, full_name + "_thumb.webp")
            row = {"operator_id": str(op.id), "file": base, "before": 0, "after": 0, "status": ""}

            try:
                if not os.path.isfile(src_full):
                    row["status"] = "missing_full"
                    summary["missing"] += 1
                    report_rows.append(row)
                    continue

                st, b0, b1 = _convert_or_reuse(
                    src_full, dst_full, 1024, settings.PHOTO_WEBP_QUALITY, square=False, dry_run=dry_run)
                summary[st] += 1
                summary["bytes_before"] += b0
                summary["bytes_after"] += b1
                row["before"] += b0
                row["after"] += b1

                # --- Miniatura: convertir la existente o regenerarla desde la full ---
                tu = op.photo_thumbnail_path or ""
                thumb_base = os.path.basename(tu) if tu.startswith("/static/photos/thumbnails/") else ""
                src_thumb = os.path.join(settings.PHOTOS_THUMBNAIL_DIR, thumb_base) if thumb_base else ""
                t0 = t1 = 0
                if src_thumb and os.path.isfile(src_thumb):
                    stt, t0, t1 = _convert_or_reuse(
                        src_thumb, dst_thumb, 256, settings.PHOTO_THUMB_WEBP_QUALITY, square=True, dry_run=dry_run)
                    summary[stt] += 1
                else:
                    # heal: miniatura ausente → generar desde la foto completa
                    data, _sz = _to_webp_bytes(src_full, 256, settings.PHOTO_THUMB_WEBP_QUALITY, square=True)
                    if not dry_run:
                        _write_atomic(dst_thumb, data)
                    summary["new"] += 1
                    t1 = len(data)
                summary["bytes_before"] += t0
                summary["bytes_after"] += t1
                row["before"] += t0
                row["after"] += t1

                if not dry_run:
                    op.photo_path = f"/static/photos/{full_name}.webp"
                    op.photo_thumbnail_path = f"/static/photos/thumbnails/{full_name}_thumb.webp"
                    await db.commit()  # por fila → reanudable
                row["status"] = "migrated"
            except Exception as exc:  # fila problemática: registrar y continuar
                row["status"] = f"error: {exc}"
                summary["error"] += 1
                if not dry_run:
                    await db.rollback()
            report_rows.append(row)

        summary["pending"] = sum(
            1 for o in operators
            if (o.photo_path or "").startswith("/static/photos/")
            and (o.photo_path or "").lower().endswith(_RASTER_EXTS)
        )

    if not dry_run and report_rows:  # report CSV (append)
        new_file = not os.path.exists(REPORT_PATH)
        with open(REPORT_PATH, "a", newline="", encoding="utf-8") as f:
            w = csv.DictWriter(f, fieldnames=["ts", "operator_id", "file", "before", "after", "status"])
            if new_file:
                w.writeheader()
            ts = datetime.now(timezone.utc).isoformat(timespec="seconds")
            for r in report_rows:
                w.writerow({"ts": ts, **r})
    return summary


def main() -> None:
    ap = argparse.ArgumentParser(description="Migra fotos de operador JPEG/PNG a WebP")
    ap.add_argument("--dry-run", action="store_true", help="Solo estimar ahorro (no escribe nada)")
    ap.add_argument("--limit", type=int, default=None, help="Procesar máximo N operadores")
    args = ap.parse_args()

    s = asyncio.run(migrate(dry_run=args.dry_run, limit=args.limit))
    mode = "DRY-RUN" if args.dry_run else "MIGRACIÓN"
    print(f"[{mode}] filas: {s['rows']} | webp nuevos: {s['new']} | reutilizados: {s['kept']} | "
          f"sin archivo: {s['missing']} | errores: {s['error']} | pendientes BD: {s['pending']}")
    if s["bytes_before"]:
        pct = 100 - (s["bytes_after"] * 100 // s["bytes_before"])
        print(f"  peso: {s['bytes_before']/1024:.0f}KB → {s['bytes_after']/1024:.0f}KB (−{pct}%)")


if __name__ == "__main__":
    main()

