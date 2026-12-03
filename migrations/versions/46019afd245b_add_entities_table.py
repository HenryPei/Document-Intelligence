"""add entities table

Revision ID: 46019afd245b
Revises: b49f1b3bd9e6
Create Date: 2026-11-25 11:55:25.544324

"""
from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa


# revision identifiers, used by Alembic.
revision: str = '46019afd245b'
down_revision: Union[str, Sequence[str], None] = 'b49f1b3bd9e6'
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.execute("""
        CREATE TABLE entities (
            id SERIAL PRIMARY KEY,
            document_id INTEGER REFERENCES documents(id) ON DELETE CASCADE,
            page_number INTEGER,
            entity_type VARCHAR(20),
            value TEXT,
            start_char INTEGER,
            end_char INTEGER,
            created_at TIMESTAMP DEFAULT NOW()
        );
        CREATE INDEX idx_entities_doc ON entities(document_id);
        CREATE INDEX idx_entities_type ON entities(entity_type);
    """)



def downgrade() -> None:
    op.execute("DROP TABLE entities")
