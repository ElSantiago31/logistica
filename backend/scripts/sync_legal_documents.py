"""Siembra/sincroniza versiones de documentos legales en `legal_documents`.

Lee los 3 templates legales, extrae el marcador `<!-- legal-doc: tipo|version: X.Y -->`
y publica cada versión con su hash SHA-256 y copia archivada del contenido.

Idempotente por hash: si el archivo no cambió, no hace nada. Si cambió,
archiva (is_active=False) las versiones previas del tipo y publica la nueva.

Ejecución (desde backend/): python scripts/sync_legal_documents.py
El entrypoint del contenedor lo llama tras `alembic upgrade head`.
"""
import asyncio
import hashlib
import os
import re
import sys

from sqlalchemy import select

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from app.database import AsyncSessionLocal  # noqa: E402
from app.models.legal import LegalDocument  # noqa: E402
from app.services.consents import PUBLIC_URLS  # noqa: E402

TEMPLATES = {
    "terms": ("terminos.html", "Términos y Condiciones de Uso"),
    "privacy": ("politica_datos.html", "Política de Tratamiento de Datos Personales"),
    "notice": ("aviso_privacidad.html", "Aviso de Privacidad"),
}
TPL_DIR = os.path.join(
    os.path.dirname(os.path.dirname(os.path.abspath(__file__))),
    "app", "templates", "landing",
)
MARKER = re.compile(r"<!--\s*legal-doc:\s*(\w+)\|version:\s*([\d.]+)\s*-->")


async def sync() -> None:
    async with AsyncSessionLocal() as db:
        for doc_type, (fname, title) in TEMPLATES.items():
            path = os.path.join(TPL_DIR, fname)
            if not os.path.isfile(path):
                print(f"  ✗ {fname}: archivo no encontrado")
                continue
            content = open(path, encoding="utf-8").read()
            m = MARKER.search(content)
            if not m or m.group(1) != doc_type:
                print(f"  ✗ {fname}: falta marcador '<!-- legal-doc: {doc_type}|version: X.Y -->'")
                continue
            version = f"v{m.group(2)}"
            digest = hashlib.sha256(content.encode("utf-8")).hexdigest()

            exists = (await db.execute(
                select(LegalDocument).where(LegalDocument.hash_sha256 == digest)
            )).scalar_one_or_none()
            if exists:
                print(f"  = {doc_type} {version}: sin cambios (hash {digest[:12]}…)")
                continue

            prev = (await db.execute(
                select(LegalDocument).where(
                    LegalDocument.doc_type == doc_type,
                    LegalDocument.is_active == True,  # noqa: E712
                )
            )).scalars().all()
            for p in prev:
                p.is_active = False

            db.add(LegalDocument(
                doc_type=doc_type, version=version, title=title,
                hash_sha256=digest, body_html=content,
                public_url=PUBLIC_URLS.get(doc_type),
            ))
            await db.commit()
            print(f"  + {doc_type} {version} publicado (hash {digest[:12]}…, "
                  f"{len(prev)} versión(es) previa(s) archivada(s))")


if __name__ == "__main__":
    print("=== Sincronización de documentos legales ===")
    asyncio.run(sync())
