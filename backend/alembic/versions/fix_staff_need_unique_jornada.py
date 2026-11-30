# -*- coding: utf-8 -*-
"""Fix uq_event_staff_need_role_stage: incluir jornada_id en la unicidad.

Problema (500 en POST/PUT de eventos): el índice único
``uq_event_staff_need_role_stage`` (event_id, role_id, stage) creado en la
migración ``add_stage_to_events`` NO incluía ``jornada_id``. Con eventos
multi-jornada el mismo rol puede —y debe— tener un need POR jornada
(p. ej. 2 Brigadistas el sábado y 3 el domingo), y el INSERT del segundo
chocaba con el índice: UniqueViolationError al hacer flush/commit.

Fix: reemplazarlo por dos índices únicos PARCIALES (mismo patrón que
``uq_event_coordinator`` en add_stage_to_events):

1. ``uq_event_staff_need_role_jornada`` (event_id, role_id, stage,
   jornada_id) WHERE jornada_id IS NOT NULL — único por jornada.
2. ``uq_event_staff_need_role_stage`` (event_id, role_id, stage) WHERE
   jornada_id IS NULL — legado (filas sin jornada), único como antes
   (mismo nombre que el índice original, ahora parcial).

Seguro sin dedup previo: la restricción anterior garantizaba unicidad
GLOBAL de (event_id, role_id, stage), así que ambos subconjuntos ya
cumplen las nuevas condiciones.

Revises: add_legal_consent
"""
import sqlalchemy as sa
from alembic import op

revision = 'fix_staff_need_unique_jornada'
down_revision = 'add_legal_consent'
branch_labels = None
depends_on = None


def upgrade() -> None:
    # 1) Quitar el índice único global (event_id, role_id, stage).
    op.drop_index('uq_event_staff_need_role_stage', table_name='event_staff_needs')

    # 2) Unicidad por (evento, rol, etapa, jornada) cuando hay jornada.
    op.create_index(
        'uq_event_staff_need_role_jornada',
        'event_staff_needs',
        ['event_id', 'role_id', 'stage', 'jornada_id'],
        unique=True,
        postgresql_where=sa.text('jornada_id IS NOT NULL'),
        sqlite_where=sa.text('jornada_id IS NOT NULL'),
    )

    # 3) Mismo nombre que el original, ahora parcial: solo filas legacy
    #    con jornada NULL (eventos de una sola fecha sin jornadas).
    op.create_index(
        'uq_event_staff_need_role_stage',
        'event_staff_needs',
        ['event_id', 'role_id', 'stage'],
        unique=True,
        postgresql_where=sa.text('jornada_id IS NULL'),
        sqlite_where=sa.text('jornada_id IS NULL'),
    )


def downgrade() -> None:
    # Dedup defensivo: la unicidad parcial permite (evento, rol, etapa) en
    # varias jornadas; antes de restaurar el índice global se conservan solo
    # los needs de la primera jornada (mínimo dato perdido en un downgrade).
    op.execute("""
        DELETE FROM event_staff_needs
        WHERE id IN (
            SELECT id FROM (
                SELECT id,
                       ROW_NUMBER() OVER (
                           PARTITION BY event_id, role_id, stage
                           ORDER BY jornada_id NULLS LAST, created_at, id
                       ) AS rn
                FROM event_staff_needs
            ) t WHERE t.rn > 1
        )
    """)
    op.drop_index('uq_event_staff_need_role_jornada', table_name='event_staff_needs')
    op.drop_index('uq_event_staff_need_role_stage', table_name='event_staff_needs')
    op.create_index(
        'uq_event_staff_need_role_stage',
        'event_staff_needs',
        ['event_id', 'role_id', 'stage'],
        unique=True,
    )
