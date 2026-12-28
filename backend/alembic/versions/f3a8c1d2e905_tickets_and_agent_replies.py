"""tickets: composite tenant keys, one open ticket per conversation, agent replies, usage kind

Revision ID: f3a8c1d2e905
Revises: e5c2a9d4b710
Create Date: 2026-12-28 10:30:00.000000

"""
from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa


# revision identifiers, used by Alembic.
revision: str = 'f3a8c1d2e905'
down_revision: Union[str, None] = 'e5c2a9d4b710'
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    # LLM usage: tell chat replies and ticket suggestions apart.
    op.add_column(
        'llm_usage',
        sa.Column('kind', sa.String(length=32), server_default='chat_reply', nullable=False),
    )
    op.create_check_constraint(
        'ck_llm_usage_kind', 'llm_usage', "kind IN ('chat_reply', 'ticket_suggestion')"
    )

    # Messages: agent replies and who wrote them.
    op.add_column('messages', sa.Column('author_id', sa.UUID(), nullable=True))
    op.create_foreign_key(
        'fk_messages_tenant_author', 'messages', 'users',
        ['tenant_id', 'author_id'], ['tenant_id', 'id'], ondelete='SET NULL (author_id)',
    )
    op.drop_constraint('ck_messages_sender', 'messages', type_='check')
    op.create_check_constraint(
        'ck_messages_sender', 'messages', "sender IN ('customer', 'assistant', 'agent')"
    )
    op.create_check_constraint(
        'ck_messages_author', 'messages', "sender = 'agent' OR author_id IS NULL"
    )

    # Tickets. Nothing wrote tickets before this phase, but clean up anything that
    # wouldn't satisfy the new rules rather than fail half-way.
    op.drop_constraint('tickets_conversation_id_fkey', 'tickets', type_='foreignkey')
    op.drop_constraint('tickets_assigned_to_fkey', 'tickets', type_='foreignkey')
    op.execute(
        "DELETE FROM tickets t WHERE NOT EXISTS (SELECT 1 FROM conversations c "
        "WHERE c.tenant_id = t.tenant_id AND c.id = t.conversation_id)"
    )
    op.execute(
        "UPDATE tickets t SET assigned_to = NULL WHERE assigned_to IS NOT NULL AND NOT EXISTS "
        "(SELECT 1 FROM users u WHERE u.tenant_id = t.tenant_id AND u.id = t.assigned_to)"
    )

    op.add_column(
        'tickets',
        sa.Column('reason', sa.String(length=32), server_default='customer_request', nullable=False),
    )
    op.add_column(
        'tickets',
        sa.Column('suggestion_status', sa.String(length=16), server_default='none', nullable=False),
    )
    op.alter_column('tickets', 'reason', server_default=None)
    op.alter_column('tickets', 'suggestion_status', server_default=None)
    op.add_column('tickets', sa.Column('suggestion_requested_at', sa.DateTime(timezone=True), nullable=True))
    op.add_column(
        'tickets',
        sa.Column('updated_at', sa.DateTime(timezone=True), server_default=sa.text('now()'), nullable=False),
    )
    op.add_column('tickets', sa.Column('replied_at', sa.DateTime(timezone=True), nullable=True))
    op.add_column('tickets', sa.Column('resolved_at', sa.DateTime(timezone=True), nullable=True))
    op.add_column('tickets', sa.Column('resolved_by', sa.UUID(), nullable=True))

    op.execute("UPDATE tickets SET status = 'resolved' WHERE status <> 'open'")
    op.execute("UPDATE tickets SET resolved_at = created_at WHERE status = 'resolved'")
    op.execute(
        "UPDATE tickets SET priority = 'normal' "
        "WHERE priority NOT IN ('low', 'normal', 'high', 'urgent')"
    )
    op.execute(
        "UPDATE tickets SET category = 'other' WHERE category NOT IN "
        "('refund', 'return_exchange', 'delivery', 'payment', 'order_status', 'sizing', 'other')"
    )
    op.execute("UPDATE tickets SET version = 1 WHERE version < 1")
    # Keep the newest open ticket per conversation; resolve the rest.
    op.execute(
        "UPDATE tickets SET status = 'resolved', resolved_at = now() "
        "WHERE status = 'open' AND id NOT IN ("
        "SELECT DISTINCT ON (tenant_id, conversation_id) id FROM tickets WHERE status = 'open' "
        "ORDER BY tenant_id, conversation_id, created_at DESC)"
    )

    op.create_foreign_key(
        'fk_tickets_tenant_conversation', 'tickets', 'conversations',
        ['tenant_id', 'conversation_id'], ['tenant_id', 'id'], ondelete='CASCADE',
    )
    op.create_foreign_key(
        'fk_tickets_tenant_assignee', 'tickets', 'users',
        ['tenant_id', 'assigned_to'], ['tenant_id', 'id'], ondelete='SET NULL (assigned_to)',
    )
    op.create_foreign_key(
        'fk_tickets_tenant_resolver', 'tickets', 'users',
        ['tenant_id', 'resolved_by'], ['tenant_id', 'id'], ondelete='SET NULL (resolved_by)',
    )
    op.create_check_constraint('ck_tickets_status', 'tickets', "status IN ('open', 'resolved')")
    op.create_check_constraint(
        'ck_tickets_priority', 'tickets', "priority IN ('low', 'normal', 'high', 'urgent')"
    )
    op.create_check_constraint(
        'ck_tickets_category', 'tickets',
        "category IN ('refund', 'return_exchange', 'delivery', 'payment', 'order_status', "
        "'sizing', 'other')",
    )
    op.create_check_constraint(
        'ck_tickets_reason', 'tickets',
        "reason IN ('customer_request', 'weak_evidence', 'tool_failure')",
    )
    op.create_check_constraint(
        'ck_tickets_suggestion_status', 'tickets',
        "suggestion_status IN ('none', 'pending', 'ready', 'failed')",
    )
    op.create_check_constraint(
        'ck_tickets_resolved_at', 'tickets', "(status = 'resolved') = (resolved_at IS NOT NULL)"
    )
    op.create_check_constraint('ck_tickets_version_positive', 'tickets', 'version >= 1')
    op.create_index(
        'uq_tickets_one_open_per_conversation', 'tickets', ['tenant_id', 'conversation_id'],
        unique=True, postgresql_where=sa.text("status = 'open'"),
    )
    op.create_index(
        'ix_tickets_tenant_status_created', 'tickets', ['tenant_id', 'status', 'created_at'],
        unique=False,
    )
    op.create_index(
        'ix_tickets_tenant_conversation', 'tickets', ['tenant_id', 'conversation_id'], unique=False
    )

    # Customers who asked for a person before tickets existed get one now. Category and
    # priority are left at other/normal (triage runs in code); agents can change them and
    # ask for a suggested reply from the ticket.
    op.execute(
        "INSERT INTO tickets (id, tenant_id, conversation_id, status, priority, category, "
        "reason, suggestion_status, version, created_at, updated_at) "
        "SELECT gen_random_uuid(), c.tenant_id, c.id, 'open', 'normal', 'other', "
        "'customer_request', 'none', 1, c.handoff_requested_at, now() "
        "FROM conversations c WHERE c.status = 'handoff_requested' AND NOT EXISTS ("
        "SELECT 1 FROM tickets t WHERE t.tenant_id = c.tenant_id "
        "AND t.conversation_id = c.id AND t.status = 'open')"
    )


def downgrade() -> None:
    op.drop_index('ix_tickets_tenant_conversation', table_name='tickets')
    op.drop_index('ix_tickets_tenant_status_created', table_name='tickets')
    op.drop_index(
        'uq_tickets_one_open_per_conversation', table_name='tickets',
        postgresql_where=sa.text("status = 'open'"),
    )
    for name in (
        'ck_tickets_version_positive', 'ck_tickets_resolved_at', 'ck_tickets_suggestion_status',
        'ck_tickets_reason', 'ck_tickets_category', 'ck_tickets_priority', 'ck_tickets_status',
    ):
        op.drop_constraint(name, 'tickets', type_='check')
    for name in (
        'fk_tickets_tenant_resolver', 'fk_tickets_tenant_assignee', 'fk_tickets_tenant_conversation',
    ):
        op.drop_constraint(name, 'tickets', type_='foreignkey')
    for column in (
        'resolved_by', 'resolved_at', 'replied_at', 'updated_at', 'suggestion_requested_at',
        'suggestion_status', 'reason',
    ):
        op.drop_column('tickets', column)
    op.create_foreign_key(
        'tickets_assigned_to_fkey', 'tickets', 'users', ['assigned_to'], ['id'], ondelete='SET NULL'
    )
    op.create_foreign_key(
        'tickets_conversation_id_fkey', 'tickets', 'conversations',
        ['conversation_id'], ['id'], ondelete='CASCADE',
    )

    # The old schema has no agent sender, so agent replies can't be kept.
    op.execute("DELETE FROM messages WHERE sender = 'agent'")
    op.drop_constraint('ck_messages_author', 'messages', type_='check')
    op.drop_constraint('ck_messages_sender', 'messages', type_='check')
    op.create_check_constraint(
        'ck_messages_sender', 'messages', "sender IN ('customer', 'assistant')"
    )
    op.drop_constraint('fk_messages_tenant_author', 'messages', type_='foreignkey')
    op.drop_column('messages', 'author_id')

    op.drop_constraint('ck_llm_usage_kind', 'llm_usage', type_='check')
    op.drop_column('llm_usage', 'kind')
