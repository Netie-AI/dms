"""SESSION-KEEP-01: sign-in sessions in PostgreSQL, so an API restart keeps people in.

Only the token's SHA-256 is stored. The row has no tenant row security because it is
read before a tenant is known; the key is the hash of a 32-byte random token.
"""

from __future__ import annotations

import time

import psycopg

Kept = tuple[str, str, str, float]  # email, tenant id, password mark, expires


class PgSessionStore:
    def __init__(self, url: str) -> None:
        self._url = url

    def _connect(self) -> psycopg.Connection:
        return psycopg.connect(self._url, connect_timeout=3)

    def put(self, digest: str, email: str, tenant_id: str, mark: str, expires: float) -> None:
        with self._connect() as conn:
            conn.execute("DELETE FROM dms.sso_sessions WHERE expires <= %s", (time.time(),))
            conn.execute(
                "INSERT INTO dms.sso_sessions (token_digest, email, tenant_id, mark, expires) "
                "VALUES (%s, %s, %s, %s, %s)",
                (digest, email, tenant_id, mark, expires),
            )

    def get(self, digest: str) -> Kept | None:
        with self._connect() as conn:
            row = conn.execute(
                "SELECT email, tenant_id, mark, expires FROM dms.sso_sessions "
                "WHERE token_digest = %s",
                (digest,),
            ).fetchone()
        return None if row is None else (row[0], row[1], row[2], float(row[3]))

    def drop(self, digest: str) -> None:
        with self._connect() as conn:
            conn.execute("DELETE FROM dms.sso_sessions WHERE token_digest = %s", (digest,))
