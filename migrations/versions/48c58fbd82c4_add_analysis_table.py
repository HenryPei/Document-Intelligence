"""add analysis table

Revision ID: 48c58fbd82c4
Revises: 78a0b81aad60
Create Date: 2026-12-03 11:27:18.315017

"""
from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa


# revision identifiers, used by Alembic.
revision: str = '48c58fbd82c4'
down_revision: Union[str, Sequence[str], None] = '78a0b81aad60'
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.execute("""
        CREATE TABLE analysis (
            id SERIAL PRIMARY KEY,
            document_id INTEGER REFERENCES documents(id) ON DELETE CASCADE,
            analysis_type VARCHAR(20),
            content JSONB,
            created_at TIMESTAMP DEFAULT NOW()
        );
        CREATE INDEX idx_analysis_doc ON analysis(document_id);
        CREATE INDEX idx_analysis_type ON analysis(analysis_type);
    """)


def downgrade() -> None:
    op.execute("DROP TABLE analysis;")
