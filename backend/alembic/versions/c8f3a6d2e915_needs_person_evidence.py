"""needs_person evidence: replies that offer a person instead of acting

Revision ID: c8f3a6d2e915
Revises: b5e8d2f1c047
Create Date: 2026-12-28 13:00:00.000000

"""
from typing import Sequence, Union

from alembic import op


# revision identifiers, used by Alembic.
revision: str = 'c8f3a6d2e915'
down_revision: Union[str, None] = 'b5e8d2f1c047'
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None

OLD_EVIDENCE = "'strong', 'weak', 'none', 'tools', 'sign_in'"
NEW_EVIDENCE = "'strong', 'weak', 'none', 'tools', 'sign_in', 'needs_person'"


def upgrade() -> None:
    op.drop_constraint('ck_messages_evidence', 'messages', type_='check')
    op.create_check_constraint(
        'ck_messages_evidence', 'messages', f'evidence IS NULL OR evidence IN ({NEW_EVIDENCE})'
    )


def downgrade() -> None:
    op.execute(
        "DO $$ BEGIN IF EXISTS (SELECT 1 FROM messages WHERE evidence = 'needs_person') THEN "
        "RAISE EXCEPTION 'messages has needs_person replies; delete them before downgrading'; "
        "END IF; END $$"
    )
    op.drop_constraint('ck_messages_evidence', 'messages', type_='check')
    op.create_check_constraint(
        'ck_messages_evidence', 'messages', f'evidence IS NULL OR evidence IN ({OLD_EVIDENCE})'
    )
