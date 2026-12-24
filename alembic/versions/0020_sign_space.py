"""SPACE-ACCESS-02 (dms#268): the Space a signed document belongs to, and its maker.

Two text columns, empty for documents made before this. A document with no Space on
record stays closed to signed-in people.

Revision ID: 0020_sign_space
Revises: 0019_onto_things
"""

from __future__ import annotations

from alembic import op

revision = "0020_sign_space"
down_revision = "0019_onto_things"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.execute(
        "ALTER TABLE dms.sign_documents "
        "ADD COLUMN space_id TEXT NOT NULL DEFAULT '', "
        "ADD COLUMN maker TEXT NOT NULL DEFAULT ''"
    )


def downgrade() -> None:
    op.execute("ALTER TABLE dms.sign_documents DROP COLUMN maker, DROP COLUMN space_id")
