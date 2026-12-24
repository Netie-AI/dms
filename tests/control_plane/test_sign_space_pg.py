"""SPACE-ACCESS-02 (dms#268): a signed document's Space and maker, kept in Postgres."""

from __future__ import annotations

import uuid
from typing import Any

import psycopg
import pytest
from dms_core.control_plane.session import set_tenant_context
from dms_core.signing.service import Actor, SignService
from dms_core.signing.store import PostgresSignStore, document_owner

pytestmark = pytest.mark.usefixtures("migrated_db")


def _no_key(_tenant: str) -> Any:
    raise AssertionError("nothing is signed here")


def test_every_id_leads_to_the_space_and_maker_from_a_new_connection(
    migrated_db: str,
    conn: psycopg.Connection,
    two_tenants: dict,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("DMS_SIGN", "1")
    conn.commit()
    tenant = str(two_tenants["alpha"])
    service = SignService(
        PostgresSignStore(migrated_db, tenant), tenant_id=tenant, keys=_no_key
    )
    maya = Actor(identity="maya@example.com", ip="", user_agent="")
    made = service.create_envelope(
        title="Pay", body="x", fields={}, order="parallel", actor=maya, space_id="space-1"
    )
    signer = service.add_signer(
        made["envelope_id"],
        email="x@example.com",
        auth_method="email_otp",
        identity="",
        position=1,
        ttl_s=60,
        actor=maya,
    )
    shared = service.disclose(
        made["document_id"], mode="view", watermark=True, redact_fields=[], ttl_s=60, actor=maya
    )
    ids = {
        "document_id": made["document_id"],
        "envelope_id": made["envelope_id"],
        "signer_id": signer["signer_id"],
        "disclosure_id": shared["disclosure_id"],
        "share_token": shared["token"],
    }
    again = PostgresSignStore(migrated_db, tenant)
    for name, value in ids.items():
        assert document_owner(again, tenant, **{name: value}) == ("space-1", "maya@example.com")
        if name != "share_token":
            assert document_owner(again, tenant, **{name: str(uuid.uuid4())}) is None
            assert document_owner(again, tenant, **{name: "not-a-uuid"}) is None
    assert document_owner(again, tenant, share_token="nobody") is None

    # A row from before the columns were filled is a document with no Space.
    set_tenant_context(conn, two_tenants["alpha"], role="steward")
    conn.execute(
        "UPDATE dms.sign_documents SET space_id = DEFAULT, maker = DEFAULT WHERE id = %s",
        (made["document_id"],),
    )
    conn.commit()
    assert document_owner(again, tenant, document_id=made["document_id"]) == ("", "")
