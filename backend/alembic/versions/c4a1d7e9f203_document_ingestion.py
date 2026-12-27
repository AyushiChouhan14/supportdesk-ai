"""document ingestion: upload metadata, chunk positions, 384-d embeddings

Revision ID: c4a1d7e9f203
Revises: 6ba5d65bbbbb
Create Date: 2026-12-27 20:40:00.000000

"""
from typing import Sequence, Union

from alembic import op
import pgvector.sqlalchemy
import sqlalchemy as sa


# revision identifiers, used by Alembic.
revision: str = 'c4a1d7e9f203'
down_revision: Union[str, None] = '6ba5d65bbbbb'
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None

MAX_UPLOAD_BYTES = 5 * 1024 * 1024


def upgrade() -> None:
    # Documents created before this revision were placeholders with no stored file, so
    # they can never be processed. The seed recreates the demo policies with real files.
    op.execute("DELETE FROM documents")

    op.add_column('documents', sa.Column('filename', sa.String(length=255), nullable=False))
    op.add_column('documents', sa.Column('kind', sa.String(length=16), nullable=False))
    op.add_column('documents', sa.Column('size_bytes', sa.Integer(), nullable=False))
    op.add_column('documents', sa.Column('storage_key', sa.String(length=255), nullable=False))
    op.add_column('documents', sa.Column('error', sa.Text(), nullable=True))
    op.add_column('documents', sa.Column('attempts', sa.Integer(), server_default='0', nullable=False))
    op.add_column('documents', sa.Column('chunk_count', sa.Integer(), server_default='0', nullable=False))
    op.add_column('documents', sa.Column('updated_at', sa.DateTime(timezone=True), server_default=sa.text('now()'), nullable=False))
    op.add_column('documents', sa.Column('processed_at', sa.DateTime(timezone=True), nullable=True))
    op.create_unique_constraint('uq_documents_tenant_id_id', 'documents', ['tenant_id', 'id'])
    op.create_unique_constraint('uq_documents_tenant_content_hash', 'documents', ['tenant_id', 'content_hash'])
    op.create_check_constraint(
        'ck_documents_status', 'documents', "status IN ('queued', 'processing', 'ready', 'failed')"
    )
    op.create_check_constraint('ck_documents_kind', 'documents', "kind IN ('pdf', 'markdown', 'text')")
    op.create_check_constraint(
        'ck_documents_size', 'documents', f'size_bytes > 0 AND size_bytes <= {MAX_UPLOAD_BYTES}'
    )
    op.create_check_constraint('ck_documents_counters', 'documents', 'attempts >= 0 AND chunk_count >= 0')
    op.create_index('ix_documents_tenant_created', 'documents', ['tenant_id', 'created_at'], unique=False)

    op.add_column('chunks', sa.Column('position', sa.Integer(), nullable=False))
    op.add_column('chunks', sa.Column('heading', sa.Text(), nullable=True))
    op.add_column('chunks', sa.Column('page', sa.Integer(), nullable=True))
    op.add_column('chunks', sa.Column('token_count', sa.Integer(), nullable=False))
    op.alter_column(
        'chunks', 'embedding',
        type_=pgvector.sqlalchemy.Vector(dim=384),
        existing_type=pgvector.sqlalchemy.Vector(dim=1536),
        nullable=False,
        postgresql_using='embedding::vector(384)',
    )
    op.drop_constraint('chunks_document_id_fkey', 'chunks', type_='foreignkey')
    op.create_foreign_key(
        'fk_chunks_tenant_document', 'chunks', 'documents',
        ['tenant_id', 'document_id'], ['tenant_id', 'id'], ondelete='CASCADE',
    )
    op.create_unique_constraint('uq_chunks_document_position', 'chunks', ['document_id', 'position'])
    op.create_check_constraint('ck_chunks_token_count_positive', 'chunks', 'token_count > 0')


def downgrade() -> None:
    op.execute("DELETE FROM documents")

    op.drop_constraint('ck_chunks_token_count_positive', 'chunks', type_='check')
    op.drop_constraint('uq_chunks_document_position', 'chunks', type_='unique')
    op.drop_constraint('fk_chunks_tenant_document', 'chunks', type_='foreignkey')
    op.create_foreign_key(
        'chunks_document_id_fkey', 'chunks', 'documents', ['document_id'], ['id'], ondelete='CASCADE'
    )
    op.alter_column(
        'chunks', 'embedding',
        type_=pgvector.sqlalchemy.Vector(dim=1536),
        existing_type=pgvector.sqlalchemy.Vector(dim=384),
        nullable=True,
        postgresql_using='NULL::vector(1536)',
    )
    op.drop_column('chunks', 'token_count')
    op.drop_column('chunks', 'page')
    op.drop_column('chunks', 'heading')
    op.drop_column('chunks', 'position')

    op.drop_index('ix_documents_tenant_created', table_name='documents')
    op.drop_constraint('ck_documents_counters', 'documents', type_='check')
    op.drop_constraint('ck_documents_size', 'documents', type_='check')
    op.drop_constraint('ck_documents_kind', 'documents', type_='check')
    op.drop_constraint('ck_documents_status', 'documents', type_='check')
    op.drop_constraint('uq_documents_tenant_content_hash', 'documents', type_='unique')
    op.drop_constraint('uq_documents_tenant_id_id', 'documents', type_='unique')
    op.drop_column('documents', 'processed_at')
    op.drop_column('documents', 'updated_at')
    op.drop_column('documents', 'chunk_count')
    op.drop_column('documents', 'attempts')
    op.drop_column('documents', 'error')
    op.drop_column('documents', 'storage_key')
    op.drop_column('documents', 'size_bytes')
    op.drop_column('documents', 'kind')
    op.drop_column('documents', 'filename')
