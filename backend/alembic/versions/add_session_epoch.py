"""Add session_epoch to users (single active session per user).

Cada login incrementa ``users.session_epoch``; los tokens llevan el epoch
con el que fueron emitidos y se rechazan si no coincide (la sesión fue
reemplazada por un login más reciente en otro dispositivo).

Compatibilidad: tokens anteriores al deploy no llevan claim ``epoch`` y se
tratan como epoch 0 → siguen válidos; la restricción aplica desde el
próximo login de cada usuario.
"""
from alembic import op
import sqlalchemy as sa


# revision identifiers, used by Alembic.
revision = 'add_session_epoch'
down_revision = 'add_rut_deadline'
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column(
        'users',
        sa.Column('session_epoch', sa.Integer(), nullable=False, server_default='0'),
    )


def downgrade() -> None:
    op.drop_column('users', 'session_epoch')
