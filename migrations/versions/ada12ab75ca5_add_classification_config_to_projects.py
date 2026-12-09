"""add classification_config to projects

Revision ID: ada12ab75ca5
Revises: 48c58fbd82c4
Create Date: 2026-12-09 11:21:42.511678

"""
from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa
from sqlalchemy.dialects import postgresql


# revision identifiers, used by Alembic.
revision: str = 'ada12ab75ca5'
down_revision: Union[str, Sequence[str], None] = '48c58fbd82c4'
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.add_column("projects", sa.Column("classification_config", postgresql.JSONB, nullable=True))


def downgrade() -> None:
    op.drop_column("projects", "classification_config")
