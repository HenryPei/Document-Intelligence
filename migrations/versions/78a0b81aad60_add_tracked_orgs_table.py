"""add tracked_orgs table

Revision ID: 78a0b81aad60
Revises: 46019afd245b
Create Date: 2026-12-03 10:25:00.923688

"""
from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa


# revision identifiers, used by Alembic.
revision: str = '78a0b81aad60'
down_revision: Union[str, Sequence[str], None] = '46019afd245b'
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.execute("""
        CREATE TABLE tracked_orgs (
            id SERIAL PRIMARY KEY,
            project_id INTEGER REFERENCES projects(id) ON DELETE CASCADE,
            name TEXT NOT NULL,
            aliases TEXT[] DEFAULT '{}',
            UNIQUE(project_id, name)
        );
    """)


def downgrade() -> None:
    op.execute("DROP TABLE tracked_orgs;")
