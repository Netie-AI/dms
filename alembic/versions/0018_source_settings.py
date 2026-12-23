"""Alembic revision: how a connected source is read, and what happened last.

* ``dms.space_inplace_sources.settings_json``: ``live`` or a daily copy, when it was last
  read, how many rows, and the last thing that went wrong. No secret and no row.
* ``dms.connect_sources.tls``: whether the login asked for an encrypted line. It was
  asked for on the test and forgotten on save, so every later query went without.
* ``dms.connect_sources.kind``: the kinds the flags already allowed (Gauss, Oracle, S3,
  Azure, Salesforce) and the table refused, so saving one failed.

Chain: ``0018_source_settings`` on ``0017_space_people_map``.
"""

from __future__ import annotations

from collections.abc import Sequence

from alembic import op

revision: str = "0018_source_settings"
down_revision: str | None = "0017_space_people_map"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

_FIRST = ("postgresql", "mysql", "mariadb", "sqlserver", "sqlite")
_ALL = (*_FIRST, "gauss", "oracle", "s3", "azure_sql", "azure_blob", "salesforce")


def _kinds(kinds: Sequence[str]) -> None:
    listed = ", ".join(f"'{k}'" for k in kinds)
    op.execute("ALTER TABLE dms.connect_sources DROP CONSTRAINT connect_sources_kind_check")
    op.execute(
        "ALTER TABLE dms.connect_sources ADD CONSTRAINT connect_sources_kind_check "
        f"CHECK (kind IN ({listed}))"
    )


def upgrade() -> None:
    op.execute(
        "ALTER TABLE dms.space_inplace_sources "
        "ADD COLUMN settings_json JSONB NOT NULL DEFAULT '{}'::jsonb"
    )
    op.execute("ALTER TABLE dms.connect_sources ADD COLUMN tls BOOLEAN NOT NULL DEFAULT false")
    _kinds(_ALL)


def downgrade() -> None:
    op.execute("DELETE FROM dms.connect_sources WHERE kind NOT IN (" + ", ".join(
        f"'{k}'" for k in _FIRST) + ")")
    _kinds(_FIRST)
    op.execute("ALTER TABLE dms.connect_sources DROP COLUMN tls")
    op.execute("ALTER TABLE dms.space_inplace_sources DROP COLUMN settings_json")
