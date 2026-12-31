"""Table-driven masking: organisation and place names vs personal columns.

#1067 restored masking on a personal column that happens to hold an
organisation name. A supplier or location column with an org name stays visible.
"""

from __future__ import annotations

import pytest
from dms_core.pii import classify_column

# column, values, table, kind. None means not PII. A new case is another row.
_CASES = [
    ("supplier_name", ["Northshore Materials"], None, None),
    ("company_name", ["Apex Manufacturing Sdn Bhd"], "customers", None),
    ("hospital_name", ["General Hospital"], None, None),
    ("name", ["Warehouse A"], "locations", None),
    ("region", ["North", "South"], None, None),
    ("customer_code", ["C1"], None, None),
    ("customer_name", ["Tan Ah Kow"], "customers", "name"),
    ("customer_name", ["Apex Hospital"], "customers", "name"),
    ("email", ["ada@example.com"], None, "email"),
    ("contact_person", ["Bea Miles"], "suppliers", "name"),
]


@pytest.mark.parametrize("column, values, table, kind", _CASES)
def test_masking_row(
    column: str, values: list[str], table: str | None, kind: str | None
) -> None:
    assert classify_column(column, values, table=table) == kind
