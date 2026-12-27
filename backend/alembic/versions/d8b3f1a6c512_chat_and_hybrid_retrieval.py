"""chat: composite tenant keys for conversations, messages, feedback and llm_usage; chunk full-text search

Revision ID: d8b3f1a6c512
Revises: c4a1d7e9f203
Create Date: 2026-12-27 21:40:00.000000

"""
from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa
from sqlalchemy.dialects import postgresql


# revision identifiers, used by Alembic.
revision: str = 'd8b3f1a6c512'
down_revision: Union[str, None] = 'c4a1d7e9f203'
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    # Chunks: full-text search with the 'simple' configuration.
    op.add_column(
        'chunks',
        sa.Column(
            'search_vector',
            postgresql.TSVECTOR(),
            sa.Computed("to_tsvector('simple'::regconfig, content)", persisted=True),
            nullable=True,
        ),
    )
    op.create_index('ix_chunks_search_vector', 'chunks', ['search_vector'], unique=False, postgresql_using='gin')

    # Conversations
    op.add_column('conversations', sa.Column('title', sa.String(length=120), nullable=True))
    op.add_column('conversations', sa.Column('status', sa.String(length=32), server_default='open', nullable=False))
    op.add_column('conversations', sa.Column('handoff_requested_at', sa.DateTime(timezone=True), nullable=True))
    op.add_column('conversations', sa.Column('updated_at', sa.DateTime(timezone=True), server_default=sa.text('now()'), nullable=False))
    op.create_unique_constraint('uq_conversations_tenant_id_id', 'conversations', ['tenant_id', 'id'])
    op.drop_constraint('conversations_customer_id_fkey', 'conversations', type_='foreignkey')
    op.create_foreign_key(
        'fk_conversations_tenant_customer', 'conversations', 'users',
        ['tenant_id', 'customer_id'], ['tenant_id', 'id'], ondelete='CASCADE',
    )
    op.create_check_constraint(
        'ck_conversations_status', 'conversations', "status IN ('open', 'handoff_requested')"
    )
    op.create_check_constraint(
        'ck_conversations_handoff_requested_at', 'conversations',
        "status <> 'handoff_requested' OR handoff_requested_at IS NOT NULL",
    )
    op.create_index(
        'ix_conversations_tenant_customer_updated', 'conversations',
        ['tenant_id', 'customer_id', 'updated_at'], unique=False,
    )

    # Messages
    op.add_column('messages', sa.Column('status', sa.String(length=16), server_default='complete', nullable=False))
    op.add_column('messages', sa.Column('evidence', sa.String(length=16), nullable=True))
    op.add_column('messages', sa.Column('language', sa.String(length=16), nullable=True))
    op.alter_column('messages', 'created_at', server_default=sa.text('clock_timestamp()'))
    op.create_unique_constraint('uq_messages_tenant_id_id', 'messages', ['tenant_id', 'id'])
    op.drop_constraint('messages_conversation_id_fkey', 'messages', type_='foreignkey')
    op.create_foreign_key(
        'fk_messages_tenant_conversation', 'messages', 'conversations',
        ['tenant_id', 'conversation_id'], ['tenant_id', 'id'], ondelete='CASCADE',
    )
    op.create_check_constraint('ck_messages_sender', 'messages', "sender IN ('customer', 'assistant')")
    op.create_check_constraint(
        'ck_messages_status', 'messages', "status IN ('complete', 'stopped', 'failed')"
    )
    op.create_check_constraint(
        'ck_messages_evidence', 'messages',
        "evidence IS NULL OR evidence IN ('strong', 'weak', 'none')",
    )
    op.create_check_constraint(
        'ck_messages_language', 'messages',
        "language IS NULL OR language IN ('en', 'hi', 'hinglish')",
    )
    op.create_check_constraint(
        'ck_messages_customer_fields', 'messages',
        "sender = 'assistant' OR (status = 'complete' AND evidence IS NULL AND sources IS NULL)",
    )
    op.create_index(
        'ix_messages_tenant_conversation_created', 'messages',
        ['tenant_id', 'conversation_id', 'created_at'], unique=False,
    )

    # Feedback
    op.add_column('feedback', sa.Column('created_at', sa.DateTime(timezone=True), server_default=sa.text('now()'), nullable=False))
    op.add_column('feedback', sa.Column('updated_at', sa.DateTime(timezone=True), server_default=sa.text('now()'), nullable=False))
    op.drop_constraint('feedback_message_id_fkey', 'feedback', type_='foreignkey')
    op.create_foreign_key(
        'fk_feedback_tenant_message', 'feedback', 'messages',
        ['tenant_id', 'message_id'], ['tenant_id', 'id'], ondelete='CASCADE',
    )
    op.create_unique_constraint('uq_feedback_tenant_message', 'feedback', ['tenant_id', 'message_id'])
    op.create_check_constraint('ck_feedback_rating', 'feedback', 'rating IN (-1, 1)')

    # LLM usage. Server defaults only fill rows that already exist, then are dropped.
    op.add_column('llm_usage', sa.Column('message_id', sa.UUID(), nullable=True))
    op.add_column('llm_usage', sa.Column('provider', sa.String(length=32), server_default='unknown', nullable=False))
    op.add_column('llm_usage', sa.Column('model', sa.String(length=128), server_default='unknown', nullable=False))
    op.add_column('llm_usage', sa.Column('prompt_tokens', sa.Integer(), server_default='0', nullable=False))
    op.add_column('llm_usage', sa.Column('completion_tokens', sa.Integer(), server_default='0', nullable=False))
    op.add_column('llm_usage', sa.Column('usage_reported', sa.Boolean(), server_default=sa.false(), nullable=False))
    op.add_column('llm_usage', sa.Column('first_token_ms', sa.Integer(), nullable=True))
    op.add_column('llm_usage', sa.Column('attempts', sa.Integer(), server_default='1', nullable=False))
    op.add_column('llm_usage', sa.Column('used_fallback', sa.Boolean(), server_default=sa.false(), nullable=False))
    op.add_column('llm_usage', sa.Column('status', sa.String(length=16), server_default='ok', nullable=False))
    for column in (
        'provider', 'model', 'prompt_tokens', 'completion_tokens', 'usage_reported',
        'attempts', 'used_fallback', 'status',
    ):
        op.alter_column('llm_usage', column, server_default=None)
    op.drop_constraint('llm_usage_conversation_id_fkey', 'llm_usage', type_='foreignkey')
    op.create_foreign_key(
        'fk_llm_usage_tenant_conversation', 'llm_usage', 'conversations',
        ['tenant_id', 'conversation_id'], ['tenant_id', 'id'],
        ondelete='SET NULL (conversation_id)',
    )
    op.create_foreign_key(
        'fk_llm_usage_tenant_message', 'llm_usage', 'messages',
        ['tenant_id', 'message_id'], ['tenant_id', 'id'],
        ondelete='SET NULL (message_id)',
    )
    op.create_check_constraint(
        'ck_llm_usage_counters', 'llm_usage',
        'prompt_tokens >= 0 AND completion_tokens >= 0 AND tokens >= 0 '
        'AND latency_ms >= 0 AND attempts >= 1',
    )
    op.create_check_constraint(
        'ck_llm_usage_status', 'llm_usage', "status IN ('ok', 'stopped', 'failed')"
    )
    op.create_index('ix_llm_usage_tenant_created', 'llm_usage', ['tenant_id', 'created_at'], unique=False)


def downgrade() -> None:
    op.drop_index('ix_llm_usage_tenant_created', table_name='llm_usage')
    op.drop_constraint('ck_llm_usage_status', 'llm_usage', type_='check')
    op.drop_constraint('ck_llm_usage_counters', 'llm_usage', type_='check')
    op.drop_constraint('fk_llm_usage_tenant_message', 'llm_usage', type_='foreignkey')
    op.drop_constraint('fk_llm_usage_tenant_conversation', 'llm_usage', type_='foreignkey')
    op.create_foreign_key(
        'llm_usage_conversation_id_fkey', 'llm_usage', 'conversations',
        ['conversation_id'], ['id'], ondelete='SET NULL',
    )
    for column in (
        'status', 'used_fallback', 'attempts', 'first_token_ms', 'usage_reported',
        'completion_tokens', 'prompt_tokens', 'model', 'provider', 'message_id',
    ):
        op.drop_column('llm_usage', column)

    op.drop_constraint('ck_feedback_rating', 'feedback', type_='check')
    op.drop_constraint('uq_feedback_tenant_message', 'feedback', type_='unique')
    op.drop_constraint('fk_feedback_tenant_message', 'feedback', type_='foreignkey')
    op.create_foreign_key(
        'feedback_message_id_fkey', 'feedback', 'messages', ['message_id'], ['id'], ondelete='CASCADE'
    )
    op.drop_column('feedback', 'updated_at')
    op.drop_column('feedback', 'created_at')

    op.drop_index('ix_messages_tenant_conversation_created', table_name='messages')
    for name in (
        'ck_messages_customer_fields', 'ck_messages_language', 'ck_messages_evidence',
        'ck_messages_status', 'ck_messages_sender',
    ):
        op.drop_constraint(name, 'messages', type_='check')
    op.drop_constraint('fk_messages_tenant_conversation', 'messages', type_='foreignkey')
    op.create_foreign_key(
        'messages_conversation_id_fkey', 'messages', 'conversations',
        ['conversation_id'], ['id'], ondelete='CASCADE',
    )
    op.drop_constraint('uq_messages_tenant_id_id', 'messages', type_='unique')
    op.alter_column('messages', 'created_at', server_default=sa.text('now()'))
    op.drop_column('messages', 'language')
    op.drop_column('messages', 'evidence')
    op.drop_column('messages', 'status')

    op.drop_index('ix_conversations_tenant_customer_updated', table_name='conversations')
    op.drop_constraint('ck_conversations_handoff_requested_at', 'conversations', type_='check')
    op.drop_constraint('ck_conversations_status', 'conversations', type_='check')
    op.drop_constraint('fk_conversations_tenant_customer', 'conversations', type_='foreignkey')
    op.create_foreign_key(
        'conversations_customer_id_fkey', 'conversations', 'users',
        ['customer_id'], ['id'], ondelete='CASCADE',
    )
    op.drop_constraint('uq_conversations_tenant_id_id', 'conversations', type_='unique')
    op.drop_column('conversations', 'updated_at')
    op.drop_column('conversations', 'handoff_requested_at')
    op.drop_column('conversations', 'status')
    op.drop_column('conversations', 'title')

    op.drop_index('ix_chunks_search_vector', table_name='chunks', postgresql_using='gin')
    op.drop_column('chunks', 'search_vector')
