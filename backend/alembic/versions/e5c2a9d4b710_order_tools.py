"""order tools: messages.tool_calls and the 'tools' evidence value

Revision ID: e5c2a9d4b710
Revises: d8b3f1a6c512
Create Date: 2026-12-27 23:30:00.000000

"""
from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa
from sqlalchemy.dialects import postgresql


# revision identifiers, used by Alembic.
revision: str = 'e5c2a9d4b710'
down_revision: Union[str, None] = 'd8b3f1a6c512'
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.add_column(
        'messages', sa.Column('tool_calls', postgresql.JSONB(astext_type=sa.Text()), nullable=True)
    )
    op.drop_constraint('ck_messages_evidence', 'messages', type_='check')
    op.create_check_constraint(
        'ck_messages_evidence', 'messages',
        "evidence IS NULL OR evidence IN ('strong', 'weak', 'none', 'tools')",
    )
    op.drop_constraint('ck_messages_customer_fields', 'messages', type_='check')
    op.create_check_constraint(
        'ck_messages_customer_fields', 'messages',
        "sender = 'assistant' OR (status = 'complete' AND evidence IS NULL "
        "AND sources IS NULL AND tool_calls IS NULL)",
    )


def downgrade() -> None:
    op.drop_constraint('ck_messages_customer_fields', 'messages', type_='check')
    op.create_check_constraint(
        'ck_messages_customer_fields', 'messages',
        "sender = 'assistant' OR (status = 'complete' AND evidence IS NULL AND sources IS NULL)",
    )
    # Replies answered by tools keep their text; only the label goes.
    op.execute("UPDATE messages SET evidence = NULL WHERE evidence = 'tools'")
    op.drop_constraint('ck_messages_evidence', 'messages', type_='check')
    op.create_check_constraint(
        'ck_messages_evidence', 'messages',
        "evidence IS NULL OR evidence IN ('strong', 'weak', 'none')",
    )
    op.drop_column('messages', 'tool_calls')
