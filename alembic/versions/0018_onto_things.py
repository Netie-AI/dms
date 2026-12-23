"""Alembic revision: DMS's own objects and the runs that change them (dms#280).

``dms.onto_things`` holds the values DMS keeps for an object, one row per (Space, type,
key). A customer's own columns are never copied here and no customer system is written.
``row_version`` goes up on every write, which is what an apply and an undo compare.
``removed`` keeps the row when a created object is undone, so its version never restarts.

``dms.onto_runs`` holds each request with its before and after: waiting, applied, declined,
or refused by a rule. The one hash chain stays in Cortex (hard rule 3); a run holds the
entry id only. ``0004``'s ``onto_object`` hangs on ``ontology_version`` rows the confirm
page does not write, so it is left as it is.

No cross-schema foreign key. RLS ENABLE + FORCE, tenant policies as in ``0009``.

Chain: ``0018_onto_things`` on ``0017_space_people_map``.
"""

from __future__ import annotations

from collections.abc import Sequence

from alembic import op

revision: str = "0018_onto_things"
down_revision: str | None = "0017_space_people_map"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

_ROLES = ("dms_viewer", "dms_steward", "dms_admin")
_WRITERS = ("dms_steward", "dms_admin")
_TENANT = "tenant_id::text = current_setting('dms.tenant_id', true)"
_TABLES = ("onto_things", "onto_runs")


def upgrade() -> None:
    op.execute(
        """
        CREATE TABLE dms.onto_things (
          tenant_id UUID NOT NULL REFERENCES dms.tenants(id) ON DELETE CASCADE,
          space_id UUID NOT NULL,
          object_type TEXT NOT NULL,
          key_text TEXT NOT NULL,
          key JSONB NOT NULL,
          props JSONB NOT NULL DEFAULT '{}'::jsonb,
          row_version INT NOT NULL CHECK (row_version >= 1),
          removed BOOLEAN NOT NULL DEFAULT false,
          updated_at TIMESTAMPTZ NOT NULL DEFAULT now(),
          PRIMARY KEY (tenant_id, space_id, object_type, key_text)
        );

        CREATE TABLE dms.onto_runs (
          id UUID PRIMARY KEY,
          tenant_id UUID NOT NULL REFERENCES dms.tenants(id) ON DELETE CASCADE,
          space_id UUID NOT NULL,
          status TEXT NOT NULL CHECK (status IN ('waiting', 'applied', 'declined', 'refused')),
          body JSONB NOT NULL,
          created_at TIMESTAMPTZ NOT NULL
        );

        CREATE INDEX onto_runs_by_space ON dms.onto_runs (tenant_id, space_id, created_at);
        """
    )
    for table in _TABLES:
        op.execute(f"REVOKE ALL ON dms.{table} FROM PUBLIC")
        op.execute(f"GRANT SELECT ON dms.{table} TO {', '.join(_ROLES)}")
        op.execute(f"GRANT INSERT, UPDATE ON dms.{table} TO {', '.join(_WRITERS)}")
        op.execute(f"ALTER TABLE dms.{table} ENABLE ROW LEVEL SECURITY")
        op.execute(f"ALTER TABLE dms.{table} FORCE ROW LEVEL SECURITY")
        for role in _ROLES:
            op.execute(
                f"CREATE POLICY {table}_select_{role} ON dms.{table} "
                f"FOR SELECT TO {role} USING ({_TENANT})"
            )
        for role in _WRITERS:
            op.execute(
                f"CREATE POLICY {table}_insert_{role} ON dms.{table} "
                f"FOR INSERT TO {role} WITH CHECK ({_TENANT})"
            )
            op.execute(
                f"CREATE POLICY {table}_update_{role} ON dms.{table} "
                f"FOR UPDATE TO {role} USING ({_TENANT}) WITH CHECK ({_TENANT})"
            )


def downgrade() -> None:
    for table in reversed(_TABLES):
        op.execute(f"DROP TABLE IF EXISTS dms.{table} CASCADE")
