"""Alembic revision: persisted Space people-aware data map and data requests.

Stores per-Space people directory, owned data sources and query permissions,
credential-free / cred_ref in-place database configs, and data requests so the
distributed company map survives ``dms-api`` restarts.

No raw passwords are stored. Tenant isolation is enforced with ``FORCE ROW LEVEL
SECURITY`` matching ``0010_connections`` and ``0015_cubes``.

Chain: ``0017_space_people_map`` on ``0016_onto_tag``.
"""

from __future__ import annotations

from collections.abc import Sequence

from alembic import op

revision: str = "0017_space_people_map"
down_revision: str | None = "0016_onto_tag"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

_ROLES = ("dms_viewer", "dms_steward", "dms_admin")
_WRITERS = ("dms_steward", "dms_admin")
_TENANT = "tenant_id::text = current_setting('dms.tenant_id', true)"
_TABLES = (
    "space_people",
    "space_data_sources",
    "space_inplace_sources",
    "space_data_requests",
)


def _apply_rls(table: str) -> None:
    op.execute(f"REVOKE ALL ON dms.{table} FROM PUBLIC")
    op.execute(f"GRANT SELECT ON dms.{table} TO {', '.join(_ROLES)}")
    op.execute(f"GRANT INSERT, UPDATE, DELETE ON dms.{table} TO {', '.join(_WRITERS)}")
    op.execute(f"ALTER TABLE dms.{table} ENABLE ROW LEVEL SECURITY")
    op.execute(f"ALTER TABLE dms.{table} FORCE ROW LEVEL SECURITY")
    for role in _ROLES:
        op.execute(
            f"""
            CREATE POLICY {table}_select_{role} ON dms.{table}
              FOR SELECT TO {role}
              USING ({_TENANT});
            """
        )
    for role in _WRITERS:
        op.execute(
            f"""
            CREATE POLICY {table}_insert_{role} ON dms.{table}
              FOR INSERT TO {role}
              WITH CHECK ({_TENANT});
            """
        )
        op.execute(
            f"""
            CREATE POLICY {table}_update_{role} ON dms.{table}
              FOR UPDATE TO {role}
              USING ({_TENANT})
              WITH CHECK ({_TENANT});
            """
        )
        op.execute(
            f"""
            CREATE POLICY {table}_delete_{role} ON dms.{table}
              FOR DELETE TO {role}
              USING ({_TENANT});
            """
        )


def upgrade() -> None:
    op.execute(
        """
        CREATE TABLE dms.space_people (
          tenant_id UUID NOT NULL REFERENCES dms.tenants(id) ON DELETE CASCADE,
          space_id TEXT NOT NULL,
          person_id TEXT NOT NULL,
          name TEXT NOT NULL,
          job_role TEXT NOT NULL,
          team TEXT NOT NULL,
          location TEXT NOT NULL,
          chat_channel TEXT NOT NULL DEFAULT '',
          can_gather BOOLEAN NOT NULL DEFAULT false,
          gather_scope JSONB NOT NULL DEFAULT '[]'::jsonb,
          updated_at TIMESTAMPTZ NOT NULL DEFAULT now(),
          PRIMARY KEY (tenant_id, space_id, person_id)
        );

        CREATE INDEX space_people_by_space
          ON dms.space_people (tenant_id, space_id);

        CREATE TABLE dms.space_data_sources (
          tenant_id UUID NOT NULL REFERENCES dms.tenants(id) ON DELETE CASCADE,
          space_id TEXT NOT NULL,
          source_id TEXT NOT NULL,
          name TEXT NOT NULL,
          kind TEXT NOT NULL,
          owner_person_id TEXT NOT NULL,
          location TEXT NOT NULL,
          tables_json JSONB NOT NULL DEFAULT '[]'::jsonb,
          query_person_ids JSONB NOT NULL DEFAULT '["*"]'::jsonb,
          origin_uri TEXT NOT NULL DEFAULT '',
          description TEXT NOT NULL DEFAULT '',
          in_place BOOLEAN NOT NULL DEFAULT false,
          updated_at TIMESTAMPTZ NOT NULL DEFAULT now(),
          PRIMARY KEY (tenant_id, space_id, source_id)
        );

        CREATE INDEX space_data_sources_by_space
          ON dms.space_data_sources (tenant_id, space_id);

        CREATE TABLE dms.space_inplace_sources (
          tenant_id UUID NOT NULL REFERENCES dms.tenants(id) ON DELETE CASCADE,
          space_id TEXT NOT NULL,
          source_id TEXT NOT NULL,
          alias TEXT NOT NULL,
          name TEXT NOT NULL,
          kind TEXT NOT NULL,
          host TEXT NOT NULL DEFAULT '' CHECK (
            position('@' in host) = 0 AND position('://' in host) = 0
          ),
          port INTEGER NOT NULL DEFAULT 0 CHECK (port >= 0 AND port <= 65535),
          database_name TEXT NOT NULL DEFAULT '',
          db_user TEXT NOT NULL DEFAULT '',
          cred_ref TEXT NOT NULL DEFAULT '',
          tls BOOLEAN NOT NULL DEFAULT false,
          tables_json JSONB NOT NULL DEFAULT '[]'::jsonb,
          updated_at TIMESTAMPTZ NOT NULL DEFAULT now(),
          PRIMARY KEY (tenant_id, space_id, source_id),
          UNIQUE (tenant_id, space_id, alias)
        );

        CREATE INDEX space_inplace_sources_by_space
          ON dms.space_inplace_sources (tenant_id, space_id);

        CREATE TABLE dms.space_data_requests (
          tenant_id UUID NOT NULL REFERENCES dms.tenants(id) ON DELETE CASCADE,
          space_id TEXT NOT NULL,
          request_id TEXT NOT NULL,
          title TEXT NOT NULL,
          description TEXT NOT NULL DEFAULT '',
          requested_by_person_id TEXT NOT NULL,
          target_person_id TEXT NOT NULL,
          source_id TEXT,
          status TEXT NOT NULL CHECK (status IN ('requested', 'received', 'overdue')),
          due_date TEXT,
          requested_at TEXT NOT NULL,
          received_at TEXT,
          updated_at TIMESTAMPTZ NOT NULL DEFAULT now(),
          PRIMARY KEY (tenant_id, space_id, request_id)
        );

        CREATE INDEX space_data_requests_by_space
          ON dms.space_data_requests (tenant_id, space_id, status);
        """
    )
    for table in _TABLES:
        _apply_rls(table)


def downgrade() -> None:
    op.execute("DROP TABLE IF EXISTS dms.space_data_requests CASCADE")
    op.execute("DROP TABLE IF EXISTS dms.space_inplace_sources CASCADE")
    op.execute("DROP TABLE IF EXISTS dms.space_data_sources CASCADE")
    op.execute("DROP TABLE IF EXISTS dms.space_people CASCADE")
