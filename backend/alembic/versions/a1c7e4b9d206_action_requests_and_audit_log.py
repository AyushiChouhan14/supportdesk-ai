"""action requests: customer-confirmed returns and exchanges, audit log, message proposals

Revision ID: a1c7e4b9d206
Revises: f3a8c1d2e905
Create Date: 2026-12-28 16:00:00.000000

"""
from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa
from sqlalchemy.dialects import postgresql


# revision identifiers, used by Alembic.
revision: str = 'a1c7e4b9d206'
down_revision: Union[str, None] = 'f3a8c1d2e905'
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def _refuse_if_rows(*tables: str) -> None:
    # The old tables were placeholders that nothing wrote to. If one has rows anyway,
    # stop rather than drop data nobody has looked at.
    for table in tables:
        op.execute(
            f"DO $$ BEGIN IF EXISTS (SELECT 1 FROM {table}) THEN "
            f"RAISE EXCEPTION '{table} has rows; move them out before migrating'; "
            "END IF; END $$"
        )


def upgrade() -> None:
    _refuse_if_rows('audit_logs', 'action_requests')
    op.drop_index(op.f('ix_audit_logs_tenant_id'), table_name='audit_logs')
    op.drop_table('audit_logs')
    op.drop_index(op.f('ix_action_requests_tenant_id'), table_name='action_requests')
    op.drop_table('action_requests')

    op.create_unique_constraint('uq_order_items_tenant_id_id', 'order_items', ['tenant_id', 'id'])

    op.add_column('messages', sa.Column('proposal', postgresql.JSONB(astext_type=sa.Text()), nullable=True))
    op.create_check_constraint(
        'ck_messages_proposal', 'messages',
        "proposal IS NULL OR (sender = 'assistant' AND status = 'complete')",
    )

    op.create_table(
        'action_requests',
        sa.Column('id', sa.UUID(), nullable=False),
        sa.Column('tenant_id', sa.UUID(), nullable=False),
        sa.Column('order_item_id', sa.UUID(), nullable=False),
        sa.Column('requested_by', sa.UUID(), nullable=False),
        sa.Column('conversation_id', sa.UUID(), nullable=True),
        sa.Column('message_id', sa.UUID(), nullable=True),
        sa.Column('type', sa.String(length=16), nullable=False),
        sa.Column('status', sa.String(length=16), nullable=False),
        sa.Column('quantity', sa.Integer(), nullable=False),
        sa.Column('new_variant_id', sa.UUID(), nullable=True),
        sa.Column('refund_paise', sa.Integer(), nullable=True),
        sa.Column('idempotency_key', sa.String(length=128), nullable=False),
        sa.Column('requested_at', sa.DateTime(timezone=True), server_default=sa.text('now()'), nullable=False),
        sa.Column('decided_by', sa.UUID(), nullable=True),
        sa.Column('decided_at', sa.DateTime(timezone=True), nullable=True),
        sa.Column('decision_note', sa.Text(), nullable=True),
        sa.Column('updated_at', sa.DateTime(timezone=True), server_default=sa.text('now()'), nullable=False),
        sa.ForeignKeyConstraint(['tenant_id'], ['tenants.id'], ondelete='CASCADE'),
        sa.ForeignKeyConstraint(
            ['tenant_id', 'order_item_id'], ['order_items.tenant_id', 'order_items.id'],
            ondelete='CASCADE', name='fk_action_requests_tenant_order_item',
        ),
        sa.ForeignKeyConstraint(
            ['tenant_id', 'requested_by'], ['users.tenant_id', 'users.id'],
            ondelete='CASCADE', name='fk_action_requests_tenant_requester',
        ),
        sa.ForeignKeyConstraint(
            ['tenant_id', 'decided_by'], ['users.tenant_id', 'users.id'],
            ondelete='SET NULL (decided_by)', name='fk_action_requests_tenant_decider',
        ),
        sa.ForeignKeyConstraint(
            ['tenant_id', 'new_variant_id'], ['product_variants.tenant_id', 'product_variants.id'],
            ondelete='RESTRICT', name='fk_action_requests_tenant_new_variant',
        ),
        sa.ForeignKeyConstraint(
            ['tenant_id', 'conversation_id'], ['conversations.tenant_id', 'conversations.id'],
            ondelete='SET NULL (conversation_id)', name='fk_action_requests_tenant_conversation',
        ),
        sa.ForeignKeyConstraint(
            ['tenant_id', 'message_id'], ['messages.tenant_id', 'messages.id'],
            ondelete='SET NULL (message_id)', name='fk_action_requests_tenant_message',
        ),
        sa.CheckConstraint("type IN ('return', 'exchange')", name='ck_action_requests_type'),
        sa.CheckConstraint(
            "status IN ('pending', 'approved', 'rejected')", name='ck_action_requests_status'
        ),
        sa.CheckConstraint('quantity > 0', name='ck_action_requests_quantity_positive'),
        sa.CheckConstraint(
            "(type = 'exchange') = (new_variant_id IS NOT NULL)",
            name='ck_action_requests_exchange_size',
        ),
        sa.CheckConstraint(
            "(type = 'return') = (refund_paise IS NOT NULL) "
            "AND (refund_paise IS NULL OR refund_paise >= 0)",
            name='ck_action_requests_refund',
        ),
        sa.CheckConstraint(
            "(status = 'pending') = (decided_at IS NULL)", name='ck_action_requests_decided_at'
        ),
        sa.CheckConstraint(
            "decision_note IS NULL OR status = 'rejected'", name='ck_action_requests_note'
        ),
        sa.PrimaryKeyConstraint('id'),
        sa.UniqueConstraint('tenant_id', 'id', name='uq_action_requests_tenant_id_id'),
        sa.UniqueConstraint(
            'tenant_id', 'requested_by', 'idempotency_key', name='uq_action_requests_idempotency'
        ),
    )
    op.create_index(op.f('ix_action_requests_tenant_id'), 'action_requests', ['tenant_id'], unique=False)
    op.create_index(
        'uq_action_requests_one_active_per_item', 'action_requests', ['tenant_id', 'order_item_id'],
        unique=True, postgresql_where=sa.text("status IN ('pending', 'approved')"),
    )
    op.create_index(
        'ix_action_requests_tenant_status_requested', 'action_requests',
        ['tenant_id', 'status', 'requested_at'], unique=False,
    )
    op.create_index(
        'ix_action_requests_tenant_conversation', 'action_requests',
        ['tenant_id', 'conversation_id'], unique=False,
    )
    op.create_index(
        'ix_action_requests_tenant_message', 'action_requests', ['tenant_id', 'message_id'], unique=False
    )

    op.create_table(
        'audit_logs',
        sa.Column('id', sa.UUID(), nullable=False),
        sa.Column('tenant_id', sa.UUID(), nullable=False),
        sa.Column('actor_id', sa.UUID(), nullable=True),
        sa.Column('actor_role', sa.String(length=16), nullable=False),
        sa.Column('action', sa.String(length=64), nullable=False),
        sa.Column('action_request_id', sa.UUID(), nullable=True),
        sa.Column(
            'details', postgresql.JSONB(astext_type=sa.Text()),
            server_default=sa.text("'{}'::jsonb"), nullable=False,
        ),
        sa.Column('created_at', sa.DateTime(timezone=True), server_default=sa.text('clock_timestamp()'), nullable=False),
        sa.ForeignKeyConstraint(['tenant_id'], ['tenants.id'], ondelete='CASCADE'),
        sa.ForeignKeyConstraint(
            ['tenant_id', 'actor_id'], ['users.tenant_id', 'users.id'],
            ondelete='SET NULL (actor_id)', name='fk_audit_logs_tenant_actor',
        ),
        sa.ForeignKeyConstraint(
            ['tenant_id', 'action_request_id'], ['action_requests.tenant_id', 'action_requests.id'],
            ondelete='SET NULL (action_request_id)', name='fk_audit_logs_tenant_action_request',
        ),
        sa.CheckConstraint(
            "action IN ('action_request.created', 'action_request.approved', "
            "'action_request.rejected')",
            name='ck_audit_logs_action',
        ),
        sa.CheckConstraint(
            "actor_role IN ('customer', 'agent', 'admin')", name='ck_audit_logs_actor_role'
        ),
        sa.PrimaryKeyConstraint('id'),
    )
    op.create_index(op.f('ix_audit_logs_tenant_id'), 'audit_logs', ['tenant_id'], unique=False)
    op.create_index(
        'ix_audit_logs_tenant_action_request', 'audit_logs', ['tenant_id', 'action_request_id'], unique=False
    )
    op.create_index('ix_audit_logs_tenant_created', 'audit_logs', ['tenant_id', 'created_at'], unique=False)


def downgrade() -> None:
    # The old placeholder tables can't hold these rows (no requester, no proposal), so
    # refuse rather than silently lose requests and their audit trail.
    _refuse_if_rows('audit_logs', 'action_requests')
    op.drop_table('audit_logs')
    op.drop_table('action_requests')

    op.drop_constraint('ck_messages_proposal', 'messages', type_='check')
    op.drop_column('messages', 'proposal')
    op.drop_constraint('uq_order_items_tenant_id_id', 'order_items', type_='unique')

    # Restore the shapes from the initial schema.
    op.create_table(
        'action_requests',
        sa.Column('id', sa.UUID(), nullable=False),
        sa.Column('tenant_id', sa.UUID(), nullable=False),
        sa.Column('order_item_id', sa.UUID(), nullable=False),
        sa.Column('type', sa.String(length=32), nullable=False),
        sa.Column('status', sa.String(length=32), nullable=False),
        sa.Column('approved_by', sa.UUID(), nullable=True),
        sa.Column('idempotency_key', sa.String(length=128), nullable=False),
        sa.Column('created_at', sa.DateTime(timezone=True), server_default=sa.text('now()'), nullable=False),
        sa.ForeignKeyConstraint(['approved_by'], ['users.id'], ondelete='SET NULL'),
        sa.ForeignKeyConstraint(['order_item_id'], ['order_items.id'], ondelete='CASCADE'),
        sa.ForeignKeyConstraint(['tenant_id'], ['tenants.id'], ondelete='CASCADE'),
        sa.PrimaryKeyConstraint('id'),
        sa.UniqueConstraint('tenant_id', 'idempotency_key', name='uq_action_tenant_idempotency'),
    )
    op.create_index(op.f('ix_action_requests_tenant_id'), 'action_requests', ['tenant_id'], unique=False)
    op.create_table(
        'audit_logs',
        sa.Column('id', sa.UUID(), nullable=False),
        sa.Column('tenant_id', sa.UUID(), nullable=False),
        sa.Column('actor_id', sa.UUID(), nullable=True),
        sa.Column('action', sa.String(length=64), nullable=False),
        sa.Column('details', postgresql.JSONB(astext_type=sa.Text()), nullable=True),
        sa.Column('created_at', sa.DateTime(timezone=True), server_default=sa.text('now()'), nullable=False),
        sa.ForeignKeyConstraint(['actor_id'], ['users.id'], ondelete='SET NULL'),
        sa.ForeignKeyConstraint(['tenant_id'], ['tenants.id'], ondelete='CASCADE'),
        sa.PrimaryKeyConstraint('id'),
    )
    op.create_index(op.f('ix_audit_logs_tenant_id'), 'audit_logs', ['tenant_id'], unique=False)
