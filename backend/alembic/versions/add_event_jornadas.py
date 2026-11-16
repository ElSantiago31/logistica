"""Add event_jornadas: eventos multi-jornada (fechas múltiples por evento).

- Tabla nueva ``event_jornadas`` (event_id, fecha, label, orden) — unique (event_id, fecha).
- Columna ``jornada_id`` FK nullable en ``event_staff_needs``, ``event_assignments``,
  ``event_coordinator_quotas`` y ``attendance_log``.
- Backfill de compatibilidad: cada evento existente recibe EXACTAMENTE 1 jornada
  (fecha = start_date) y se asigna a TODAS sus filas existentes (needs, assignments,
  quotas, attendance). Los eventos de una sola fecha quedan funcionando igual
  (jornada única transparente) y NO se combinan eventos entre sí.
- Attendance: el UNIQUE(event_id, operator_id) pasa a
  UNIQUE(event_id, operator_id, jornada_id) → un operador puede tener UN registro
  de asistencia POR DÍA del mismo evento, independientes entre sí.
"""
from alembic import op
import sqlalchemy as sa


# revision identifiers, used by Alembic.
revision = 'add_event_jornadas'
down_revision = 'add_session_epoch'
branch_labels = None
depends_on = None


def upgrade() -> None:
    # 1) Tabla de jornadas
    op.create_table(
        'event_jornadas',
        sa.Column('id', sa.UUID(), nullable=False),
        sa.Column('event_id', sa.UUID(), nullable=False),
        sa.Column('fecha', sa.DateTime(timezone=True), nullable=False),
        sa.Column('label', sa.String(50), nullable=True),
        sa.Column('orden', sa.Integer(), nullable=False, server_default='0'),
        sa.Column('created_at', sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False),
        sa.Column('updated_at', sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False),
        sa.Column('is_active', sa.Boolean(), nullable=False, server_default=sa.true()),
        sa.ForeignKeyConstraint(['event_id'], ['events.id'], ondelete='CASCADE'),
        sa.PrimaryKeyConstraint('id'),
    )
    op.create_index('ix_event_jornadas_event_id', 'event_jornadas', ['event_id'])
    op.create_index('uq_event_jornada_fecha', 'event_jornadas', ['event_id', 'fecha'], unique=True)

    # 2) FK jornada_id en las 4 tablas
    for table in ('event_staff_needs', 'event_assignments', 'event_coordinator_quotas', 'attendance_log'):
        op.add_column(table, sa.Column('jornada_id', sa.UUID(), nullable=True))
        op.create_index(f'ix_{table}_jornada_id', table, ['jornada_id'])
        op.create_foreign_key(
            f'fk_{table}_jornada', table, 'event_jornadas', ['jornada_id'], ['id'], ondelete='CASCADE',
        )

    # 3) Backfill: 1 jornada por evento existente (= start_date) y asignación
    #    de TODAS sus filas a esa jornada. gen_random_uuid() ya se usa en el seed.
    op.execute("""
        INSERT INTO event_jornadas (id, event_id, fecha, label, orden, is_active)
        SELECT gen_random_uuid(), e.id, e.start_date, NULL, 0, true
        FROM events e
    """)
    for table in ('event_staff_needs', 'event_assignments', 'event_coordinator_quotas', 'attendance_log'):
        op.execute(f"""
            UPDATE {table} t
            SET jornada_id = j.id
            FROM event_jornadas j
            WHERE j.event_id = t.event_id
        """)

    # 4) Attendance: unique por (evento, jornada, operador)
    op.drop_constraint('uq_attendance_event_operator', 'attendance_log', type_='unique')
    op.create_unique_constraint(
        'uq_attendance_event_jornada_operator',
        'attendance_log',
        ['event_id', 'operator_id', 'jornada_id'],
    )


def downgrade() -> None:
    # Nota: el downgrade elimina las jornadas (CASCADE borra jornada_id de las
    # filas). La asistencia multi-día se perdería; solo usar en dev.
    op.drop_constraint('uq_attendance_event_jornada_operator', 'attendance_log', type_='unique')
    op.create_unique_constraint(
        'uq_attendance_event_operator', 'attendance_log', ['event_id', 'operator_id'],
    )
    for table in ('event_staff_needs', 'event_assignments', 'event_coordinator_quotas', 'attendance_log'):
        op.drop_constraint(f'fk_{table}_jornada', table, type_='foreignkey')
        op.drop_index(f'ix_{table}_jornada_id', table)
        op.drop_column(table, 'jornada_id')
    op.drop_index('uq_event_jornada_fecha', 'event_jornadas')
    op.drop_index('ix_event_jornadas_event_id', 'event_jornadas')
    op.drop_table('event_jornadas')
