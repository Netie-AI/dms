"""Handover check: one planted fault per rule, and the pairs that must report nothing.

Every test reads what the FDE gets: the kit's report checks and the findings CSV.
"""

from __future__ import annotations

from pathlib import Path

import pytest
from hv_fixture import check, hc, kinds, make_db, rows, run

INV = (
    "CREATE TABLE inv AS SELECT * FROM (VALUES "
    "(1, 'open', 10.50::DECIMAL(12,2), 'MYR'), "
    "(2, 'open', 20.00::DECIMAL(12,2), 'SGD'), "
    "(3, 'paid', 30.25::DECIMAL(12,2), 'MYR')) t(id, status, amount, ccy)"
)
INV_MAP = {
    "tables": [
        {
            "old": "inv",
            "new": "invoice",
            "key": ["id"],
            "columns": {
                "id": "inv_no",
                "status": "state",
                "amount": {"new": "total", "unit": "ccy"},
                "ccy": "currency",
            },
        }
    ]
}


def new_inv(values: str) -> str:
    return (
        f"CREATE TABLE invoice AS SELECT * FROM (VALUES {values}) t(inv_no, state, total, currency)"
    )


SAME = new_inv(
    "(1, 'open', 10.50::DECIMAL(12,2), 'MYR'), (2, 'open', 20.00::DECIMAL(12,2), 'SGD'), "
    "(3, 'paid', 30.25::DECIMAL(12,2), 'MYR')"
)


def test_identical_pair_reports_nothing(tmp_path: Path) -> None:
    doc, out = run(tmp_path, [INV], [SAME], INV_MAP)
    assert doc["status"] == "PASS", [(c["id"], c["status"]) for c in doc["checks"]]
    assert rows(out) == []
    assert doc["metrics"]["findings"] == {}
    totals = check(doc, "K13.20.01")
    assert totals["status"] == "PASS"
    by_unit = {t["unit"]: t for t in totals["evidence"]["totals"]}
    assert by_unit["MYR"]["old_total"] == by_unit["MYR"]["new_total"] == "40.75"
    assert by_unit["SGD"]["old_count"] == 1


def test_missing_extra_changed_and_duplicate_rows_are_found(tmp_path: Path) -> None:
    new = new_inv(
        "(1, 'open', 10.50::DECIMAL(12,2), 'MYR'), (1, 'open', 10.50::DECIMAL(12,2), 'MYR'), "
        "(3, 'paid', 30.20::DECIMAL(12,2), 'MYR'), (4, 'open', 5.00::DECIMAL(12,2), 'MYR')"
    )
    doc, out = run(tmp_path, [INV], [new], INV_MAP)
    found = rows(out)
    assert doc["status"] == "FAIL"
    assert check(doc, "K13.10.01")["status"] == "FAIL"
    by = {(r["kind"], tuple(r["key"]), r["column"]) for r in found}
    assert by == {
        ("missing_row", ("2",), ""),
        ("extra_row", ("4",), ""),
        ("duplicate_row", ("1",), ""),
        ("changed_value", ("3",), "amount"),
    }
    dup = next(r for r in found if r["kind"] == "duplicate_row")
    assert dup["count"] == "2"
    # Values are personal by default: not written without --show-values.
    assert all(r["old_value"] == "" and r["new_value"] == "" for r in found)
    totals = check(doc, "K13.20.01")
    assert totals["status"] == "FAIL"
    myr = next(t for t in totals["evidence"]["totals"] if t["unit"] == "MYR")
    # old 10.50 + 30.25; new 10.50 twice + 30.20 + 5.00
    assert myr["match"] is False and myr["difference"] == "15.45"
    sgd = next(t for t in totals["evidence"]["totals"] if t["unit"] == "SGD")
    assert sgd["new_count"] == 0 and sgd["match"] is False


def test_show_values_writes_values_and_masks_personal_columns(tmp_path: Path) -> None:
    old = (
        "CREATE TABLE cust AS SELECT * FROM (VALUES (1, 'aina@example.com', 'KL'), "
        "(2, 'bala@example.com', 'PG')) t(id, email, city)"
    )
    new = (
        "CREATE TABLE customer AS SELECT * FROM (VALUES (1, 'aina@example.org', 'KL'), "
        "(2, 'bala@example.com', 'Penang')) t(id, email, city)"
    )
    mapping = {
        "tables": [
            {
                "old": "cust",
                "new": "customer",
                "key": ["id"],
                "columns": {"id": "id", "email": "email", "city": "city"},
            }
        ]
    }
    doc, out = run(tmp_path, [old], [new], mapping, show_values=True)
    found = {(r["key"][0], r["column"]): r for r in rows(out)}
    assert found[("2", "city")]["old_value"] == "PG"
    assert found[("2", "city")]["new_value"] == "Penang"
    email = found[("1", "email")]
    assert email["old_value"].startswith("DMSMASK_email_")
    assert email["new_value"].startswith("DMSMASK_email_")
    assert email["old_value"] != email["new_value"]
    raw = next((out / "findings").glob("00-*.csv")).read_text(encoding="utf-8")
    assert "example.org" not in raw and "aina@" not in raw
    assert check(doc, "K13.10.01")["evidence"]["pii_columns"] == ["email"]


def test_a_personal_key_is_masked_in_findings(tmp_path: Path) -> None:
    old = (
        "CREATE TABLE cust AS SELECT * FROM (VALUES ('aina@example.com', 'KL'), "
        "('bala@example.com', 'PG')) t(email, city)"
    )
    new = (
        "CREATE TABLE customer AS SELECT * FROM (VALUES ('aina@example.com', 'KL')) t(email, city)"
    )
    mapping = {
        "tables": [
            {
                "old": "cust",
                "new": "customer",
                "key": ["email"],
                "columns": {"email": "email", "city": "city"},
            }
        ]
    }
    _doc, out = run(tmp_path, [old], [new], mapping)
    found = rows(out)
    assert [r["kind"] for r in found] == ["missing_row"]
    assert found[0]["key"][0].startswith("DMSMASK_email_")
    assert "bala" not in next((out / "findings").glob("00-*.csv")).read_text(encoding="utf-8")


# --------------------------------------------------------------------------- refusals


def test_unapproved_mapping_is_refused_before_any_row_is_read(tmp_path: Path) -> None:
    doc, out = run(tmp_path, [INV], [SAME], INV_MAP, approved=False)
    assert doc["status"] == "BLOCKED"
    k1 = check(doc, "K13.01")
    assert k1["status"] == "BLOCKED"
    assert any("approved_by" in p for p in k1["evidence"]["problems"])
    assert any("approved_at" in p for p in k1["evidence"]["problems"])
    assert not (out / "findings").exists()
    assert not any(c["id"].startswith("K13.10") for c in doc["checks"])


def test_future_approval_date_is_refused(tmp_path: Path) -> None:
    mapping = {**INV_MAP, "approved_by": "Steward", "approved_at": "2999-01-01"}
    doc, _out = run(tmp_path, [INV], [SAME], mapping, approved=False)
    assert check(doc, "K13.01")["status"] == "BLOCKED"
    assert "future" in " ".join(check(doc, "K13.01")["evidence"]["problems"])


def test_incomplete_mapping_lists_what_is_unmapped_on_both_sides(tmp_path: Path) -> None:
    old = [INV + "", "CREATE TABLE audit_log (id INT)", "ALTER TABLE inv ADD COLUMN note VARCHAR"]
    new = [
        SAME,
        "CREATE TABLE sessions (id INT)",
        "ALTER TABLE invoice ADD COLUMN created_by VARCHAR",
    ]
    doc, out = run(tmp_path, old, new, INV_MAP)
    assert doc["status"] == "BLOCKED"
    gaps = check(doc, "K13.02")["evidence"]
    assert gaps["unmapped_old_tables"] == ["audit_log"]
    assert gaps["unmapped_new_tables"] == ["sessions"]
    assert gaps["unmapped_old_columns"] == {"inv -> invoice": ["note"]}
    assert gaps["unmapped_new_columns"] == {"invoice": ["created_by"]}
    assert not (out / "findings").exists()
    # Declared with a reason, the same pair runs.
    mapping = {
        "tables": [
            {
                **INV_MAP["tables"][0],
                "not_moved": {"note": "free text, archived"},
                "new_only": {"created_by": "set by the new system"},
            }
        ],
        "not_moved_tables": {"audit_log": "kept in the archive"},
        "new_only_tables": {"sessions": "new system only"},
    }
    doc, _out = run(tmp_path / "again", old, new, mapping)
    assert doc["status"] == "PASS", [(c["id"], c["status"], c["evidence"]) for c in doc["checks"]]


def test_mapping_naming_a_column_that_is_not_there_is_refused(tmp_path: Path) -> None:
    mapping = {
        "tables": [
            {
                **INV_MAP["tables"][0],
                "columns": {**INV_MAP["tables"][0]["columns"], "ghost": "ghost"},
            }
        ]
    }
    doc, _out = run(tmp_path, [INV], [SAME], mapping)
    gaps = check(doc, "K13.02")["evidence"]
    assert gaps["missing_old_columns"] == {"inv -> invoice": ["ghost"]}
    assert gaps["missing_new_columns"] == {"inv -> invoice": ["ghost"]}


def test_a_table_in_one_side_only_is_listed(tmp_path: Path) -> None:
    mapping = {
        "tables": [
            *INV_MAP["tables"],
            {"old": "lines", "new": "lines", "key": ["id"], "columns": {"id": "id"}},
        ]
    }
    doc, _out = run(tmp_path, [INV, "CREATE TABLE lines (id INT)"], [SAME], mapping)
    gaps = check(doc, "K13.02")["evidence"]
    assert gaps["missing_new_tables"] == ["lines"]
    assert doc["status"] == "BLOCKED"


@pytest.mark.parametrize(
    "rule",
    [
        "guess",
        {"case": "upper"},
        {"scale": 11},
        {"date_format": "dd/mm/yyyy"},
        {"value_map": {}},
        {"regex": ".*"},
    ],
)
def test_an_undeclared_or_malformed_rule_is_refused(tmp_path: Path, rule: object) -> None:
    table = dict(INV_MAP["tables"][0])
    table["columns"] = {**table["columns"], "status": {"new": "state", "rules": [rule]}}
    doc, _out = run(tmp_path, [INV], [SAME], {"tables": [table]})
    assert doc["status"] == "BLOCKED"
    assert check(doc, "K13.01")["evidence"]["problems"]


# --------------------------------------------------------------------------- incomplete reads


def test_a_capped_read_is_blocked_and_claims_no_missing_row(tmp_path: Path) -> None:
    # The landing registry marks the new copy cut by max_rows. Row 2 and 3 are "missing"
    # only because they were never read: nothing may be claimed about them.
    new = [
        new_inv("(1, 'open', 10.50::DECIMAL(12,2), 'MYR')"),
        "CREATE SCHEMA bronze",
        "CREATE TABLE bronze.invoice AS SELECT * FROM main.invoice",
        "CREATE TABLE bronze._ingest_registry (table_name VARCHAR, truncated BOOLEAN)",
        "INSERT INTO bronze._ingest_registry VALUES ('invoice', true)",
        "DROP TABLE main.invoice",
    ]
    doc, out = run(tmp_path, [INV], new, INV_MAP)
    assert doc["status"] == "BLOCKED"
    assert check(doc, "K13.03")["evidence"]["truncated"] == ["new:invoice"]
    k10 = check(doc, "K13.10.01")
    assert k10["status"] == "BLOCKED"
    assert k10["evidence"]["findings"] == {}
    found = rows(out)
    assert [r["kind"] for r in found] == ["blocked"]
    assert "max_rows" in found[0]["note"]
    assert check(doc, "K13.20.01")["status"] == "BLOCKED"


def test_an_unreadable_table_is_blocked(tmp_path: Path) -> None:
    new = [
        "CREATE TABLE base AS SELECT 1 AS inv_no, 'open' AS state, 1.0 AS total, 'MYR' AS currency",
        "CREATE VIEW invoice AS SELECT * FROM base",
        "DROP TABLE base",
    ]
    mapping = {**INV_MAP}
    doc, out = run(tmp_path, [INV], new, mapping)
    # The view lists its columns but cannot be read: never PASS.
    assert doc["status"] == "BLOCKED"
    assert check(doc, "K13.10.01")["status"] == "BLOCKED"
    assert [r["kind"] for r in rows(out)] == ["blocked"]


def test_a_table_with_no_key_is_blocked_with_the_reason(tmp_path: Path) -> None:
    table = {**INV_MAP["tables"][0], "key": []}
    doc, out = run(tmp_path, [INV], [SAME], {"tables": [table]})
    k10 = check(doc, "K13.10.01")
    assert k10["status"] == "BLOCKED"
    assert "no usable key" in k10["evidence"]["blocked"][0]
    assert doc["status"] == "BLOCKED"
    assert rows(out)[0]["kind"] == "blocked"


# --------------------------------------------------------------------------- old-side faults


def test_duplicate_keys_already_in_old_are_not_blamed_on_the_move(tmp_path: Path) -> None:
    old = (
        "CREATE TABLE inv AS SELECT * FROM (VALUES (1, 'open', 1.00::DECIMAL(12,2), 'MYR'), "
        "(1, 'paid', 2.00::DECIMAL(12,2), 'MYR'), (2, 'open', 3.00::DECIMAL(12,2), 'MYR')) "
        "t(id, status, amount, ccy)"
    )
    same = new_inv(
        "(1, 'paid', 2.00::DECIMAL(12,2), 'MYR'), (1, 'open', 1.00::DECIMAL(12,2), 'MYR'), "
        "(2, 'open', 3.00::DECIMAL(12,2), 'MYR')"
    )
    doc, out = run(tmp_path, [old], [same], INV_MAP)
    found = rows(out)
    assert kinds(found) == {"old_duplicate_key": 1}
    assert found[0]["note"] == "already there" and found[0]["key"] == ["1"]
    assert doc["status"] == "PASS"
    # One copy of the repeated key changed on the way: that is the move's fault.
    moved = new_inv(
        "(1, 'paid', 2.00::DECIMAL(12,2), 'MYR'), (1, 'open', 9.00::DECIMAL(12,2), 'MYR'), "
        "(2, 'open', 3.00::DECIMAL(12,2), 'MYR')"
    )
    doc, out = run(tmp_path / "b", [old], [moved], INV_MAP)
    found = rows(out)
    assert kinds(found) == {"old_duplicate_key": 1, "duplicate_key_rows_differ": 2}
    assert doc["status"] == "FAIL"


def test_null_keys_are_compared_as_whole_rows(tmp_path: Path) -> None:
    old = (
        "CREATE TABLE inv AS SELECT * FROM (VALUES (1, 'open', 1.00::DECIMAL(12,2), 'MYR'), "
        "(NULL, 'open', 2.00::DECIMAL(12,2), 'MYR'), (NULL, 'paid', 3.00::DECIMAL(12,2), 'MYR')) "
        "t(id, status, amount, ccy)"
    )
    same = new_inv(
        "(1, 'open', 1.00::DECIMAL(12,2), 'MYR'), (NULL, 'paid', 3.00::DECIMAL(12,2), 'MYR'), "
        "(NULL, 'open', 2.00::DECIMAL(12,2), 'MYR')"
    )
    doc, out = run(tmp_path, [old], [same], INV_MAP)
    assert kinds(rows(out)) == {"old_null_key": 1, "new_null_key": 1}
    assert doc["status"] == "PASS"
    lost = new_inv(
        "(1, 'open', 1.00::DECIMAL(12,2), 'MYR'), (NULL, 'paid', 3.00::DECIMAL(12,2), 'MYR')"
    )
    doc, out = run(tmp_path / "b", [old], [lost], INV_MAP)
    found = {r["kind"]: r for r in rows(out)}
    assert found["null_key_row_missing"]["count"] == "1"
    assert doc["status"] == "FAIL"


# --------------------------------------------------------------------------- declared rules


def _one(old_type: str, old_vals: str, new_type: str, new_vals: str, rules: list) -> tuple:
    old = f"CREATE TABLE t AS SELECT id, v::{old_type} AS v FROM (VALUES {old_vals}) x(id, v)"
    new = f"CREATE TABLE t2 AS SELECT id, w::{new_type} AS w FROM (VALUES {new_vals}) x(id, w)"
    col = {"new": "w", "rules": rules} if rules else "w"
    mapping = {
        "tables": [{"old": "t", "new": "t2", "key": ["id"], "columns": {"id": "id", "v": col}}]
    }
    return [old], [new], mapping


RULE_CASES = [
    # (name, old type, old values, new type, new values, rules, rows matched by the rule)
    (
        "trim",
        "VARCHAR",
        "(1,'Ali '),(2,' Bo'),(3,'Cy')",
        "VARCHAR",
        "(1,'Ali'),(2,'Bo'),(3,'Cy')",
        ["trim"],
        2,
    ),
    (
        "case",
        "VARCHAR",
        "(1,'ALI'),(2,'Bo'),(3,'cy')",
        "VARCHAR",
        "(1,'ali'),(2,'BO'),(3,'cy')",
        [{"case": "ignore"}],
        2,
    ),
    (
        "date_format",
        "VARCHAR",
        "(1,'31/12/2025'),(2,'01/02/2025'),(3,'15/06/2024')",
        "DATE",
        "(1,'2025-12-31'),(2,'2025-02-01'),(3,'2024-06-15')",
        [{"date_format": "%d/%m/%Y"}],
        3,
    ),
    (
        "scale",
        "DECIMAL(12,4)",
        "(1,10.1234),(2,5.5000),(3,7.10)",
        "DECIMAL(12,2)",
        "(1,10.12),(2,5.50),(3,7.10)",
        [{"scale": 2}],
        1,
    ),
    (
        "value_map",
        "VARCHAR",
        "(1,'Y'),(2,'N'),(3,'Y')",
        "VARCHAR",
        "(1,'Active'),(2,'Closed'),(3,'Active')",
        [{"value_map": {"Y": "Active", "N": "Closed"}}],
        3,
    ),
    (
        "leading_zeros",
        "VARCHAR",
        "(1,'007'),(2,'0'),(3,'12')",
        "BIGINT",
        "(1,7),(2,0),(3,12)",
        ["leading_zeros"],
        1,
    ),
]


@pytest.mark.parametrize("case", RULE_CASES, ids=[c[0] for c in RULE_CASES])
def test_a_format_change_matches_only_with_its_declared_rule(tmp_path: Path, case: tuple) -> None:
    _name, ot, ov, nt, nv, rules, matched = case
    old, new, plain = _one(ot, ov, nt, nv, [])
    doc, out = run(tmp_path / "plain", old, new, plain)
    changed = [r for r in rows(out) if r["kind"] == "changed_value"]
    # Without the rule, exactly the rows the rule would match are reported changed.
    assert len(changed) == matched
    assert doc["status"] == "FAIL"
    old, new, ruled = _one(ot, ov, nt, nv, rules)
    doc, out = run(tmp_path / "ruled", old, new, ruled)
    assert rows(out) == []
    assert doc["status"] == "PASS"
    assert check(doc, "K13.10.01")["evidence"]["matched_by_rule"] == {"v": matched}
    assert doc["metrics"]["rows_matched_only_by_a_rule"] == matched


@pytest.mark.parametrize("case", RULE_CASES, ids=[c[0] for c in RULE_CASES])
def test_a_rule_does_not_hide_a_real_change(tmp_path: Path, case: tuple) -> None:
    _name, ot, ov, nt, nv, rules, _matched = case
    # Row 3 gets a value no rule turns into the old one.
    broken = {
        "VARCHAR": "'zz-changed'",
        "DATE": "'1999-01-01'",
        "DECIMAL(12,2)": "99.99",
        "BIGINT": "999",
    }[nt]
    nv = nv.rsplit("(3,", 1)[0] + f"(3,{broken})"
    old, new, ruled = _one(ot, ov, nt, nv, rules)
    doc, out = run(tmp_path, old, new, ruled)
    changed = [(r["key"], r["column"]) for r in rows(out) if r["kind"] == "changed_value"]
    assert changed == [(["3"], "v")]
    assert doc["status"] == "FAIL"


def test_unreadable_values_under_a_rule_never_match_null(tmp_path: Path) -> None:
    old, new, ruled = _one(
        "VARCHAR",
        "(1,'not a date'),(2,'01/02/2025')",
        "DATE",
        "(1,NULL),(2,'2025-02-01')",
        [{"date_format": "%d/%m/%Y"}],
    )
    doc, out = run(tmp_path, old, new, ruled)
    assert [(r["key"], r["kind"]) for r in rows(out)] == [(["1"], "changed_value")]


def test_a_key_rule_joins_rows_and_is_counted(tmp_path: Path) -> None:
    old = "CREATE TABLE t AS SELECT * FROM (VALUES ('007', 'a'), ('012', 'b')) x(code, v)"
    new = "CREATE TABLE t2 AS SELECT * FROM (VALUES (7, 'a'), (12, 'b')) x(code, w)"
    mapping = {
        "tables": [
            {
                "old": "t",
                "new": "t2",
                "key": ["code"],
                "columns": {"code": {"new": "code", "rules": ["leading_zeros"]}, "v": "w"},
            }
        ]
    }
    doc, out = run(tmp_path, [old], [new], mapping)
    assert rows(out) == []
    assert check(doc, "K13.10.01")["evidence"]["matched_by_rule"] == {"(key)": 2}
    # Without the rule '007' is not 7: missing and extra, never a silent match.
    mapping["tables"][0]["columns"]["code"] = "code"
    doc, out = run(tmp_path / "plain", [old], [new], mapping)
    assert kinds(rows(out)) == {"missing_row": 2, "extra_row": 2}


# --------------------------------------------------------------------------- filters and merges


def test_a_declared_filter_scopes_the_old_side(tmp_path: Path) -> None:
    only_open = new_inv(
        "(1, 'open', 10.50::DECIMAL(12,2), 'MYR'), (2, 'open', 20.00::DECIMAL(12,2), 'SGD')"
    )
    doc, out = run(tmp_path, [INV], [only_open], INV_MAP)
    assert [(r["kind"], r["key"]) for r in rows(out)] == [("missing_row", ["3"])]
    table = {
        **INV_MAP["tables"][0],
        "filter_old": [{"column": "status", "op": "=", "value": "open"}],
    }
    doc, out = run(tmp_path / "f", [INV], [only_open], {"tables": [table]})
    assert rows(out) == []
    assert doc["status"] == "PASS"
    ev = check(doc, "K13.10.01")["evidence"]["rows"]
    assert ev["old_read"] == 3 and ev["old_in_scope"] == 2 and ev["old_left_out_by_filter"] == 1


def test_two_old_tables_merged_into_one_new_table(tmp_path: Path) -> None:
    old = [
        "CREATE TABLE customers AS SELECT * FROM (VALUES (1, 'Kedai A'), (2, 'Kedai B')) "
        "t(cid, nm)",
        "CREATE TABLE suppliers AS SELECT * FROM (VALUES (1, 'Kilang X')) t(sid, nm)",
    ]
    new_rows = "(1, 'C', 'Kedai A'), (2, 'C', 'Kedai B'), (1, 'S', 'Kilang X')"
    new = [f"CREATE TABLE party AS SELECT * FROM (VALUES {new_rows}) t(ref, kind, label)"]
    mapping = {
        "tables": [
            {
                "old": "customers",
                "new": "party",
                "key": ["cid"],
                "columns": {"cid": "ref", "nm": "label"},
                "discriminator": {"column": "kind", "value": "C"},
            },
            {
                "old": "suppliers",
                "new": "party",
                "key": ["sid"],
                "columns": {"sid": "ref", "nm": "label"},
                "discriminator": {"column": "kind", "value": "S"},
            },
        ]
    }
    doc, out = run(tmp_path, old, new, mapping)
    assert doc["status"] == "PASS", [(c["id"], c["status"]) for c in doc["checks"]]
    assert check(doc, "K13.40")["evidence"]["merged"]["party"]["unexplained_rows"] == 0
    # A supplier lost, and a row of an undeclared kind.
    new = [
        "CREATE TABLE party AS SELECT * FROM (VALUES (1, 'C', 'Kedai A'), (2, 'C', 'Kedai B'), "
        "(9, 'X', 'Stray')) t(ref, kind, label)"
    ]
    doc, out = run(tmp_path / "b", old, new, mapping)
    assert [(r["kind"], r["key"]) for r in rows(out, 1)] == [("missing_row", ["1"])]
    assert rows(out, 0) == []
    assert check(doc, "K13.40")["evidence"]["merged"]["party"]["unexplained_rows"] == 1
    assert doc["status"] == "FAIL"


def test_a_merge_without_a_discriminator_is_refused(tmp_path: Path) -> None:
    old = [
        "CREATE TABLE a AS SELECT 1 AS id",
        "CREATE TABLE b AS SELECT 2 AS id",
    ]
    mapping = {
        "tables": [
            {"old": "a", "new": "ab", "key": ["id"], "columns": {"id": "id"}},
            {"old": "b", "new": "ab", "key": ["id"], "columns": {"id": "id"}},
        ]
    }
    doc, _out = run(tmp_path, old, ["CREATE TABLE ab AS SELECT 1 AS id"], mapping)
    assert doc["status"] == "BLOCKED"
    assert "discriminator" in " ".join(check(doc, "K13.01")["evidence"]["problems"])


# --------------------------------------------------------------------------- links


def test_a_broken_link_the_move_made_is_found(tmp_path: Path) -> None:
    old = [
        "CREATE TABLE cust AS SELECT * FROM (VALUES (1), (2)) t(id)",
        "CREATE TABLE ord AS SELECT * FROM (VALUES (10, 1), (11, 2), (12, 3)) t(id, cid)",
    ]
    new = [
        "CREATE TABLE cust AS SELECT * FROM (VALUES (1), (2)) t(id)",
        "CREATE TABLE ord AS SELECT * FROM (VALUES (10, 1), (11, 5), (12, 3)) t(id, cid)",
    ]
    mapping = {
        "tables": [
            {"old": "cust", "new": "cust", "key": ["id"], "columns": {"id": "id"}},
            {"old": "ord", "new": "ord", "key": ["id"], "columns": {"id": "id", "cid": "cid"}},
        ],
        "links": [{"child": "ord", "column": "cid", "parent": "cust", "parent_column": "id"}],
    }
    doc, out = run(tmp_path, old, new, mapping)
    k30 = check(doc, "K13.30")
    # Order 12 was already dangling in the old system: not the move's fault.
    assert k30["status"] == "FAIL" and k30["evidence"]["broken"] == 1
    assert k30["evidence"]["sample"][0]["key"] == ["11"]


# --------------------------------------------------------------------------- the CLI


def test_kit_cli_needs_the_flag_and_writes_the_standard_report(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    import json

    import kit as launcher
    import yaml
    from hv_fixture import APPROVAL

    eng = tmp_path / "acme"
    eng.mkdir()
    make_db(eng / "old.duckdb", [INV])
    make_db(eng / "new.duckdb", [SAME])
    (eng / "handover_map.yaml").write_text(
        yaml.safe_dump({**APPROVAL, **INV_MAP}), encoding="utf-8"
    )
    (eng / "engagement.yaml").write_text(
        yaml.safe_dump(
            {
                "name": "acme",
                "handover": {"old": {"landed": "old.duckdb"}, "new": {"landed": "new.duckdb"}},
            }
        ),
        encoding="utf-8",
    )
    monkeypatch.setenv("DMS_FDE_KIT", "true")
    assert launcher.main(["handover", "--engagement", str(eng)]) == 2
    assert not (eng / "runs").exists()
    monkeypatch.setenv("DMS_FDE_KIT", "1")
    assert launcher.main(["handover", "--engagement", str(eng), "--show-values"]) == 0
    run_dir = next((eng / "runs").glob("*-handover"))
    doc = json.loads((run_dir / "report.json").read_text(encoding="utf-8"))
    assert doc["schema"] == "netie.fde.report/1" and doc["kit"] == "handover"
    assert doc["status"] == "PASS" and doc["metrics"]["show_values"] is True
    assert (run_dir / "report.md").is_file()
    assert sorted(p.name for p in (run_dir / "findings").iterdir()) == ["00-inv-invoice.csv"]
    # A pipeline run never picks the handover kit up.
    assert "handover" not in [k.name for k in launcher._select("all") or []]


def test_kit_list_shows_the_handover_checks(capsys: pytest.CaptureFixture[str]) -> None:
    import kit as launcher

    assert launcher.main(["list"]) == 0
    lines = [ln for ln in capsys.readouterr().out.splitlines() if ln.split()[1:2] == ["handover"]]
    assert any("K13.01" in ln for ln in lines) and not any("not registered" in ln for ln in lines)


def test_the_mapping_template_parses_and_is_unapproved() -> None:
    from hv_fixture import FDE

    mapping = hc.load_mapping(FDE / "templates" / "handover_map.yaml")
    assert mapping.tables and hc.approval_problems(mapping)


def test_mapping_parser_refuses_unknown_keys() -> None:
    with pytest.raises(hc.MappingError) as err:
        hc.parse_mapping(
            {
                "tables": [
                    {"old": "a", "new": "b", "key": ["id"], "columns": {"id": "id"}, "where": "1=1"}
                ]
            }
        )
    assert "unknown keys" in err.value.problems[0]
