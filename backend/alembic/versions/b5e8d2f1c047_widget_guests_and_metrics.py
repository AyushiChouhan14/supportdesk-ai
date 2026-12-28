"""widget guests and metrics: guest conversations, allowed origins, guest usage, sign-in evidence

Revision ID: b5e8d2f1c047
Revises: a1c7e4b9d206
Create Date: 2026-12-28 18:00:00.000000

"""
from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa
from sqlalchemy.dialects import postgresql


# revision identifiers, used by Alembic.
revision: str = 'b5e8d2f1c047'
down_revision: Union[str, None] = 'a1c7e4b9d206'
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None

OLD_EVIDENCE = "'strong', 'weak', 'none', 'tools'"
NEW_EVIDENCE = "'strong', 'weak', 'none', 'tools', 'sign_in'"


def upgrade() -> None:
    op.add_column(
        'tenants',
        sa.Column(
            'widget_allowed_origins', postgresql.ARRAY(sa.Text()),
            server_default='{}', nullable=False,
        ),
    )
    op.create_check_constraint(
        'ck_tenants_widget_allowed_origins', 'tenants',
        'cardinality(widget_allowed_origins) <= 20',
    )

    op.alter_column('conversations', 'customer_id', existing_type=sa.UUID(), nullable=True)
    op.add_column('conversations', sa.Column('guest_id', sa.UUID(), nullable=True))
    op.create_check_constraint(
        'ck_conversations_owner', 'conversations', '(customer_id IS NULL) <> (guest_id IS NULL)'
    )
    op.create_check_constraint(
        'ck_conversations_guest_status', 'conversations', "guest_id IS NULL OR status = 'open'"
    )
    op.create_index(
        'ix_conversations_tenant_guest_updated', 'conversations',
        ['tenant_id', 'guest_id', 'updated_at'],
    )

    op.drop_constraint('ck_messages_evidence', 'messages', type_='check')
    op.create_check_constraint(
        'ck_messages_evidence', 'messages', f'evidence IS NULL OR evidence IN ({NEW_EVIDENCE})'
    )
    op.create_index(
        'ix_messages_tenant_questions_created', 'messages', ['tenant_id', 'created_at'],
        postgresql_where=sa.text("sender = 'customer'"),
    )

    op.add_column(
        'llm_usage',
        sa.Column('guest', sa.Boolean(), server_default=sa.text('false'), nullable=False),
    )
    op.create_check_constraint(
        'ck_llm_usage_guest_chat_reply', 'llm_usage', "NOT guest OR kind = 'chat_reply'"
    )

    op.create_index('ix_feedback_tenant_updated', 'feedback', ['tenant_id', 'updated_at'])


def downgrade() -> None:
    # Guest conversations have no customer, so they can't go back under the old NOT NULL.
    op.execute(
        "DO $$ BEGIN IF EXISTS (SELECT 1 FROM conversations WHERE guest_id IS NOT NULL) THEN "
        "RAISE EXCEPTION 'conversations has guest conversations; delete them before "
        "downgrading'; END IF; END $$"
    )
    op.execute(
        "DO $$ BEGIN IF EXISTS (SELECT 1 FROM messages WHERE evidence = 'sign_in') THEN "
        "RAISE EXCEPTION 'messages has sign_in replies; delete them before downgrading'; "
        "END IF; END $$"
    )
    op.drop_index('ix_feedback_tenant_updated', table_name='feedback')

    op.drop_constraint('ck_llm_usage_guest_chat_reply', 'llm_usage', type_='check')
    op.drop_column('llm_usage', 'guest')

    op.drop_index(
        'ix_messages_tenant_questions_created', table_name='messages',
        postgresql_where=sa.text("sender = 'customer'"),
    )
    op.drop_constraint('ck_messages_evidence', 'messages', type_='check')
    op.create_check_constraint(
        'ck_messages_evidence', 'messages', f'evidence IS NULL OR evidence IN ({OLD_EVIDENCE})'
    )

    op.drop_index('ix_conversations_tenant_guest_updated', table_name='conversations')
    op.drop_constraint('ck_conversations_guest_status', 'conversations', type_='check')
    op.drop_constraint('ck_conversations_owner', 'conversations', type_='check')
    op.drop_column('conversations', 'guest_id')
    op.alter_column('conversations', 'customer_id', existing_type=sa.UUID(), nullable=False)

    op.drop_constraint('ck_tenants_widget_allowed_origins', 'tenants', type_='check')
    op.drop_column('tenants', 'widget_allowed_origins')
