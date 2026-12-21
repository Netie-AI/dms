"""Alembic revision: the steward's ``non_personal`` tag as an ontology item kind.

ONTO-CONFIRM-UX-01, amendment 2026-12-03g of F-TBD-124 (dms#911). The ask path lists
a column's stored values only when the Space's ontology tags that column
``non_personal`` with a source and a field. ``0007`` allows five kinds; this revision
adds ``non_personal``. Only the tag route writes it, approved, after the tag-time PII
check. ``0007`` is not edited.

Downgrade deletes the tags first, because the narrower check cannot hold them. The
table forces row-level security, so the delete runs with it lifted for that statement
(the migration role owns the table); otherwise it would see no tenant's rows.

Chain: ``0016_onto_tag`` on ``0015_cubes``.
"""

from __future__ import annotations

from collections.abc import Sequence

from alembic import op

revision: str = "0016_onto_tag"
down_revision: str | None = "0015_cubes"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.execute(
        """
        ALTER TABLE dms.ontology_items
          DROP CONSTRAINT IF EXISTS ontology_items_kind_check;
        ALTER TABLE dms.ontology_items
          ADD CONSTRAINT ontology_items_kind_check
          CHECK (kind IN ('object', 'link', 'measure', 'grain', 'pii', 'non_personal'));
        """
    )


def downgrade() -> None:
    op.execute(
        """
        ALTER TABLE dms.ontology_items NO FORCE ROW LEVEL SECURITY;
        DELETE FROM dms.ontology_items WHERE kind = 'non_personal';
        ALTER TABLE dms.ontology_items FORCE ROW LEVEL SECURITY;
        ALTER TABLE dms.ontology_items
          DROP CONSTRAINT IF EXISTS ontology_items_kind_check;
        ALTER TABLE dms.ontology_items
          ADD CONSTRAINT ontology_items_kind_check
          CHECK (kind IN ('object', 'link', 'measure', 'grain', 'pii'));
        """
    )
