"""SESSION-KEEP-01: sign-in sessions, so an API restart does not sign everyone out.

Revision ID: 0021_sso_sessions
Revises: 0020_sign_space
"""

from __future__ import annotations

from alembic import op

revision = "0021_sso_sessions"
down_revision = "0020_sign_space"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.execute(
        "CREATE TABLE dms.sso_sessions ("
        "token_digest TEXT PRIMARY KEY, email TEXT NOT NULL, tenant_id TEXT NOT NULL, "
        "mark TEXT NOT NULL, expires DOUBLE PRECISION NOT NULL)"
    )


def downgrade() -> None:
    op.execute("DROP TABLE dms.sso_sessions")
