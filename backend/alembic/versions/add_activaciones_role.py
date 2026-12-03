"""add activaciones event-only role

Revision ID: add_activaciones_role
Revises: fix_staff_need_unique_jornada
Create Date: 2026-12-03

Cambio:
  Insertar el rol exclusivo de eventos "Operador Activaciones"
  (is_event_only=true, area Logistica).

  Este rol NO aparece en el registro publico ni en la edicion de perfil
  del operador (esos flujos filtran is_event_only), pero SI puede
  asignarse en el staffing de eventos, check-in e importacion de
  personal desde Excel (el importador carga todos los roles activos).
"""
from alembic import op
import sqlalchemy as sa


# revision identifiers, used by Alembic.
revision = 'add_activaciones_role'
down_revision = 'fix_staff_need_unique_jornada'
branch_labels = None
depends_on = None


# Rol nuevo exclusivo de eventos (name, slug, description, hierarchy_level, area)
ACTIVACIONES_ROLE = (
    'Operador Activaciones', 'operador_activaciones',
    'Operador de activaciones (rol exclusivo de eventos e importación de personal)',
    3, 'Logística',
)


def upgrade() -> None:
    name, slug, desc, level, area = ACTIVACIONES_ROLE
    op.execute(
        sa.text("""
            INSERT INTO roles (id, name, slug, description, hierarchy_level, area, is_event_only, is_active)
            VALUES (gen_random_uuid(), :name, :slug, :desc, :level, :area, true, true)
            ON CONFLICT (slug) DO UPDATE SET
                name = :name, description = :desc,
                hierarchy_level = :level, area = :area, is_event_only = true
        """).bindparams(name=name, slug=slug, desc=desc, level=level, area=area)
    )


def downgrade() -> None:
    _, slug, _, _, _ = ACTIVACIONES_ROLE
    op.execute(
        sa.text("DELETE FROM roles WHERE slug = :slug").bindparams(slug=slug)
    )
