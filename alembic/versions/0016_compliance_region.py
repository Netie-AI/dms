"""Alembic revision: tenant compliance region (NL61).

``compliance_region`` is a two-letter code or empty. ``SG`` is not singled
out in the schema. Consent rows are append-only at the application. No
secret column. No industry column. No cross-schema foreign key.

Chain: ``0016_compliance_region`` on ``0015_cubes``.
"""

from __future__ import annotations

from collections.abc import Sequence

from alembic import op

revision: str = "0016_compliance_region"
down_revision: str | None = "0015_cubes"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

_ROLES = ("dms_viewer", "dms_steward", "dms_admin")
_WRITERS = ("dms_steward", "dms_admin")
_TENANT = "tenant_id::text = current_setting('dms.tenant_id', true)"
_TABLES = ("tenant_compliance", "compliance_consent_log", "compliance_pii_tag")


def _rls(table: str) -> None:
    op.execute(f"REVOKE ALL ON dms.{table} FROM PUBLIC")
    op.execute(f"GRANT SELECT ON dms.{table} TO {', '.join(_ROLES)}")
    op.execute(f"GRANT INSERT, UPDATE ON dms.{table} TO {', '.join(_WRITERS)}")
    op.execute(f"GRANT DELETE ON dms.{table} TO dms_admin")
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
        CREATE POLICY {table}_delete_dms_admin ON dms.{table}
          FOR DELETE TO dms_admin
          USING ({_TENANT});
        """
    )


def upgrade() -> None:
    op.execute(
        """
        CREATE TABLE dms.tenant_compliance (
          tenant_id UUID PRIMARY KEY REFERENCES dms.tenants(id) ON DELETE CASCADE,
          compliance_region TEXT NOT NULL DEFAULT ''
            CHECK (compliance_region = '' OR compliance_region ~ '^[A-Z]{2}$'),
          data_residency TEXT NOT NULL DEFAULT '',
          updated_at TIMESTAMPTZ NOT NULL DEFAULT now(),
          updated_by TEXT NOT NULL DEFAULT ''
        );
        """
    )
    op.execute(
        """
        CREATE TABLE dms.compliance_consent_log (
          id UUID PRIMARY KEY DEFAULT gen_random_uuid(),
          tenant_id UUID NOT NULL REFERENCES dms.tenants(id) ON DELETE CASCADE,
          actor TEXT NOT NULL,
          purpose TEXT NOT NULL,
          consent BOOLEAN NOT NULL,
          region TEXT NOT NULL DEFAULT '',
          residency TEXT NOT NULL DEFAULT '',
          ts TIMESTAMPTZ NOT NULL DEFAULT now()
        );
        CREATE INDEX compliance_consent_log_by_tenant
          ON dms.compliance_consent_log (tenant_id, ts);
        """
    )
    op.execute(
        """
        CREATE TABLE dms.compliance_pii_tag (
          tenant_id UUID NOT NULL REFERENCES dms.tenants(id) ON DELETE CASCADE,
          table_name TEXT NOT NULL,
          column_name TEXT NOT NULL,
          kind TEXT NOT NULL,
          tagged_by TEXT NOT NULL DEFAULT '',
          ts TIMESTAMPTZ NOT NULL DEFAULT now(),
          PRIMARY KEY (tenant_id, table_name, column_name)
        );
        """
    )
    for table in _TABLES:
        _rls(table)


def downgrade() -> None:
    for table in reversed(_TABLES):
        op.execute(f"DROP TABLE IF EXISTS dms.{table} CASCADE")
