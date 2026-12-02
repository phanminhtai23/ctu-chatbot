"""add knowledge_variants (many phrasings for one answer)

Revision ID: a8c2e5f19d47
Revises: f7a1d4e8b603
Create Date: 2026-12-01 01:00:00.000000

"""
from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa


# revision identifiers, used by Alembic.
revision: str = 'a8c2e5f19d47'
down_revision: Union[str, Sequence[str], None] = 'f7a1d4e8b603'
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    """Upgrade schema."""
    op.create_table(
        'knowledge_variants',
        sa.Column('id', sa.Uuid(), nullable=False),
        sa.Column('entry_id', sa.Uuid(), nullable=False),
        sa.Column('question', sa.Text(), nullable=False),
        sa.Column('question_key', sa.String(length=64), nullable=False),
        sa.Column('position', sa.Integer(), server_default='0', nullable=False),
        sa.ForeignKeyConstraint(['entry_id'], ['knowledge_entries.id'], ondelete='CASCADE'),
        sa.PrimaryKeyConstraint('id'),
    )
    op.create_index(op.f('ix_knowledge_variants_entry_id'), 'knowledge_variants', ['entry_id'], unique=False)
    op.create_index(op.f('ix_knowledge_variants_question_key'), 'knowledge_variants', ['question_key'], unique=True)


def downgrade() -> None:
    """Downgrade schema."""
    op.drop_index(op.f('ix_knowledge_variants_question_key'), table_name='knowledge_variants')
    op.drop_index(op.f('ix_knowledge_variants_entry_id'), table_name='knowledge_variants')
    op.drop_table('knowledge_variants')
