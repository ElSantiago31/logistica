"""add legal_documents + consent_records (evidencia Ley 1581)

Revision ID: add_legal_consent
Revises: add_event_jornadas
Create Date: 2026-11-24

Sistema de cumplimiento probatorio ante la SIC:
- legal_documents: versiones archivadas (hash SHA-256) de T&C / política / aviso.
- consent_records: evidencia append-only de aceptaciones con IP/UA y hora
  servidor (America/Bogota) + UTC. Los documentos se siembran con
  scripts/sync_legal_documents.py (lo llama el entrypoint tras la migración).
"""
from alembic import op
import sqlalchemy as sa
from sqlalchemy.dialects import postgresql
import uuid


revision = 'add_legal_consent'
down_revision = 'add_event_jornadas'
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        'legal_documents',
        sa.Column('id', postgresql.UUID(as_uuid=True), primary_key=True, default=uuid.uuid4),
        sa.Column('doc_type', sa.String(20), nullable=False, index=True),
        sa.Column('version', sa.String(20), nullable=False),
        sa.Column('title', sa.String(200), nullable=False),
        sa.Column('hash_sha256', sa.String(64), nullable=False, index=True),
        sa.Column('body_html', sa.Text(), nullable=True),
        sa.Column('public_url', sa.String(200), nullable=True),
        sa.Column('published_at', sa.DateTime(timezone=True), nullable=False, server_default=sa.text('now()')),
        sa.Column('created_at', sa.DateTime(timezone=True), nullable=False, server_default=sa.text('now()')),
        sa.Column('updated_at', sa.DateTime(timezone=True), nullable=False, server_default=sa.text('now()')),
        sa.Column('is_active', sa.Boolean(), nullable=False, server_default=sa.text('true')),
        sa.UniqueConstraint('doc_type', 'version', name='uq_legal_doc_type_version'),
    )
    op.create_table(
        'consent_records',
        sa.Column('id', postgresql.UUID(as_uuid=True), primary_key=True, default=uuid.uuid4),
        sa.Column('user_id', postgresql.UUID(as_uuid=True),
                  sa.ForeignKey('users.id', ondelete='SET NULL'), nullable=True, index=True),
        sa.Column('user_email', sa.String(255), nullable=True),
        sa.Column('user_document', sa.String(20), nullable=True),
        sa.Column('document_id', postgresql.UUID(as_uuid=True),
                  sa.ForeignKey('legal_documents.id', ondelete='SET NULL'), nullable=True),
        sa.Column('doc_type', sa.String(20), nullable=False, index=True),
        sa.Column('doc_version', sa.String(20), nullable=False),
        sa.Column('doc_hash', sa.String(64), nullable=False),
        sa.Column('consent_type', sa.String(30), nullable=False, index=True),
        sa.Column('origin', sa.String(30), nullable=False, index=True),
        sa.Column('method', sa.String(30), nullable=False, server_default='checkbox_web'),
        sa.Column('accepted_at', sa.DateTime(timezone=True), nullable=False),
        sa.Column('accepted_at_local', sa.DateTime(), nullable=False),
        sa.Column('ip_address', sa.String(45), nullable=True),
        sa.Column('user_agent', sa.String(500), nullable=True),
        sa.Column('status', sa.String(10), nullable=False, server_default='granted', index=True),
        sa.Column('revoked_at', sa.DateTime(timezone=True), nullable=True),
        sa.Column('revoked_origin', sa.String(30), nullable=True),
        sa.Column('payload', sa.Text(), nullable=True),
        sa.Column('created_at', sa.DateTime(timezone=True), nullable=False, server_default=sa.text('now()')),
        sa.Column('updated_at', sa.DateTime(timezone=True), nullable=False, server_default=sa.text('now()')),
        sa.Column('is_active', sa.Boolean(), nullable=False, server_default=sa.text('true')),
    )


def downgrade() -> None:
    op.drop_table('consent_records')
    op.drop_table('legal_documents')
