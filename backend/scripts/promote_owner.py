"""Promueve una cuenta SuperAdmin existente a Owner (jerarquía superior).

Uso:
    python -m scripts.promote_owner <document_number>

- La cuenta debe existir, estar activa y ser SuperAdmin.
- Idempotente: si ya es Owner, no hace nada.
- El rol Owner NO se puede asignar por API: este script es la única vía
  (bootstrap de la jerarquía). Nunca crea cuentas ni fija contraseñas.

Qué puede hacer un Owner (ver permissions.py):
- Crear, degradar, desactivar y eliminar permanentemente SuperAdmins.
- Hereda todos los permisos de superadmin.
- Nadie (salvo otro Owner/propietario) puede editar o eliminar su cuenta.
"""
import asyncio
import os
import sys

# Asegurar que backend/ esté en sys.path sin hardcodear rutas
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession, create_async_engine

from app import permissions
from app.config import settings
from app.models.users import User


async def main(document_number: str) -> int:
    engine = create_async_engine(settings.effective_database_url)
    try:
        async with AsyncSession(engine, expire_on_commit=False) as session:
            result = await session.execute(
                select(User).where(User.document_number == document_number.strip())
            )
            user = result.scalar_one_or_none()
            if not user:
                print(f"ERROR: no existe usuario con documento {document_number}")
                return 1
            if not user.is_active:
                print("ERROR: la cuenta está inactiva. Reactívala primero.")
                return 1
            if permissions.is_owner(user):
                print(f"OK: {user.first_name} {user.last_name} ya es Owner (nada que hacer)")
                return 0
            if not permissions.is_superadmin(user):
                print(
                    f"ERROR: {user.first_name} {user.last_name} tiene rol "
                    f"'{user.user_type}': solo una cuenta SuperAdmin puede "
                    "promoverse a Owner"
                )
                return 1
            user.user_type = permissions.OWNER
            await session.commit()
            print(f"OK: {user.first_name} {user.last_name} promovido a OWNER")
            print(
                "Ahora puede crear, degradar, desactivar y eliminar SuperAdmins "
                "desde /admin/superadmin (badge morado oscuro 'Owner')."
            )
            return 0
    finally:
        await engine.dispose()


if __name__ == "__main__":
    if len(sys.argv) != 2:
        print(__doc__)
        sys.exit(1)
    sys.exit(asyncio.run(main(sys.argv[1])))
