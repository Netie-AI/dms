"""Handover check: inputs chosen to break it.

Each test pins what the kit does today. Where no declared rule covers a real
difference (time zones, Unicode normalisation, NULL against empty text), the
kit must report the difference, never match it in silence.
"""

from __future__ import annotations

from pathlib import Path

import pytest
from hv_fixture import check, hc, kinds, rows, run


def _pair(
    old_cols: str, old_rows: str, new_cols: str, new_rows: str
) -> tuple[list[str], list[str]]:
    return (
        [f"CREATE TABLE t ({old_cols})", f"INSERT INTO t VALUES {old_rows}"],
        [f"CREATE TABLE t2 ({new_cols})", f"INSERT INTO t2 VALUES {new_rows}"],
    )


def _map(columns: dict, key: list[str] | None = None) -> dict:
    return {"tables": [{"old": "t", "new": "t2", "key": key or ["id"], "columns": columns}]}


def test_int_key_against_text_key_matches_as_written(tmp_path: Path) -> None:
    old, new = _pair(
        "id INT, v INT",
        "(1, 1), (7, 2), (10, 3)",
        "id VARCHAR, v INT",
        "('1', 1), ('07', 2), ('10 ', 3)",
    )
    doc, out = run(tmp_path, old, new, _map({"id": "id", "v": "v"}))
    # '07' is not 7 and '10 ' is not 10 unless a rule says so.
    assert kinds(rows(out)) == {"missing_row": 2, "extra_row": 2}
    assert doc["status"] == "FAIL"


def test_decimal_key_against_double_key_matches_by_value(tmp_path: Path) -> None:
    old, new = _pair(
        "id DECIMAL(10,2), v INT", "(1.50, 1), (2.00, 2)", "id DOUBLE, v INT", "(1.5, 1), (2.0, 2)"
    )
    doc, out = run(tmp_path, old, new, _map({"id": "id", "v": "v"}))
    assert rows(out) == [] and doc["status"] == "PASS"


def test_trailing_spaces_in_a_key_are_a_different_key_without_trim(tmp_path: Path) -> None:
    old, new = _pair(
        "id VARCHAR, v INT", "('A1 ', 1), ('B2', 2)", "id VARCHAR, v INT", "('A1', 1), ('B2', 2)"
    )
    _doc, out = run(tmp_path / "plain", old, new, _map({"id": "id", "v": "v"}))
    assert kinds(rows(out)) == {"missing_row": 1, "extra_row": 1}
    doc, out = run(
        tmp_path / "trim", old, new, _map({"id": {"new": "id", "rules": ["trim"]}, "v": "v"})
    )
    assert rows(out) == []
    assert check(doc, "K13.10.01")["evidence"]["matched_by_rule"] == {"(key)": 1}


def test_trailing_tab_and_no_break_space_are_trimmed(tmp_path: Path) -> None:
    old, new = _pair(
        "id INT, v VARCHAR",
        "(1, 'a' || chr(9)), (2, 'b' || chr(160))",
        "id INT, v VARCHAR",
        "(1, 'a'), (2, 'b')",
    )
    doc, out = run(tmp_path, old, new, _map({"id": "id", "v": {"new": "v", "rules": ["trim"]}}))
    assert rows(out) == [] and doc["status"] == "PASS"


def test_a_naive_local_time_against_utc_is_reported(tmp_path: Path) -> None:
    # The old system kept 08:00 Kuala Lumpur time with no zone; the new one stores the same
    # instant in UTC. No rule declares the zone, so every row is reported. Still fails:
    # there is no timezone rule yet.
    old, new = _pair(
        "id INT, seen TIMESTAMP",
        "(1, TIMESTAMP '2025-01-01 08:00:00')",
        "id INT, seen TIMESTAMPTZ",
        "(1, TIMESTAMPTZ '2025-01-01 00:00:00+00')",
    )
    _doc, out = run(tmp_path, old, new, _map({"id": "id", "seen": "seen"}))
    assert [(r["kind"], r["column"]) for r in rows(out)] == [("changed_value", "seen")]


def test_the_same_instant_in_two_zones_matches(tmp_path: Path) -> None:
    old, new = _pair(
        "id INT, seen TIMESTAMPTZ",
        "(1, TIMESTAMPTZ '2025-01-01 08:00:00+08')",
        "id INT, seen TIMESTAMPTZ",
        "(1, TIMESTAMPTZ '2025-01-01 00:00:00+00')",
    )
    doc, out = run(tmp_path, old, new, _map({"id": "id", "seen": "seen"}))
    assert rows(out) == [] and doc["status"] == "PASS"


def test_very_long_text_is_compared_in_full(tmp_path: Path) -> None:
    long_a = "repeat('x', 200000) || 'a'"
    long_b = "repeat('x', 200000) || 'b'"
    old, new = _pair(
        "id INT, v VARCHAR",
        f"(1, {long_a}), (2, {long_a})",
        "id INT, v VARCHAR",
        f"(1, {long_a}), (2, {long_b})",
    )
    doc, out = run(tmp_path, old, new, _map({"id": "id", "v": "v"}), show_values=True)
    found = rows(out)
    assert [(r["key"], r["column"]) for r in found] == [(["2"], "v")]
    assert len(found[0]["new_value"]) == 200001  # never cut


def test_unicode_names_and_values(tmp_path: Path) -> None:
    old, new = _pair(
        '"编号" INT, "名前" VARCHAR',
        "(1, '陈美玲'), (2, 'Zoë')",
        '"id" INT, "nama" VARCHAR',
        "(1, '陈美玲'), (2, 'ZOË')",
    )
    mapping = {
        "tables": [
            {
                "old": "t",
                "new": "t2",
                "key": ["编号"],
                "columns": {"编号": "id", "名前": {"new": "nama", "rules": [{"case": "ignore"}]}},
            }
        ]
    }
    doc, out = run(tmp_path, old, new, mapping)
    assert rows(out) == [] and doc["status"] == "PASS"
    assert check(doc, "K13.10.01")["evidence"]["matched_by_rule"] == {"名前": 1}


def test_unicode_composed_against_decomposed_is_reported(tmp_path: Path) -> None:
    # 'é' as one code point against 'e' + combining accent. Looks the same, is not the same
    # bytes. No rule normalises it, so it is reported. Still fails: no NFC rule yet.
    old, new = _pair(
        "id INT, v VARCHAR",
        "(1, 'caf' || chr(233))",
        "id INT, v VARCHAR",
        "(1, 'cafe' || chr(769))",
    )
    _doc, out = run(tmp_path, old, new, _map({"id": "id", "v": "v"}))
    assert [(r["kind"], r["column"]) for r in rows(out)] == [("changed_value", "v")]


def test_null_against_empty_text_is_reported(tmp_path: Path) -> None:
    old, new = _pair(
        "id INT, v VARCHAR", "(1, NULL), (2, '')", "id INT, v VARCHAR", "(1, ''), (2, NULL)"
    )
    _doc, out = run(tmp_path, old, new, _map({"id": "id", "v": {"new": "v", "rules": ["trim"]}}))
    assert kinds(rows(out)) == {"changed_value": 2}


def test_null_against_null_is_the_same(tmp_path: Path) -> None:
    old, new = _pair("id INT, v VARCHAR", "(1, NULL)", "id INT, v VARCHAR", "(1, NULL)")
    doc, out = run(tmp_path, old, new, _map({"id": "id", "v": "v"}))
    assert rows(out) == [] and doc["status"] == "PASS"


def test_a_null_part_of_a_composite_key(tmp_path: Path) -> None:
    old, new = _pair(
        "a INT, b INT, v INT",
        "(1, NULL, 1), (1, 2, 2)",
        "a INT, b INT, v INT",
        "(1, NULL, 9), (1, 2, 2)",
    )
    _doc, out = run(tmp_path, old, new, _map({"a": "a", "b": "b", "v": "v"}, key=["a", "b"]))
    assert kinds(rows(out)) == {
        "old_null_key": 1,
        "new_null_key": 1,
        "null_key_row_missing": 1,
        "null_key_row_extra": 1,
    }


def test_nan_matches_nan(tmp_path: Path) -> None:
    old, new = _pair(
        "id INT, v DOUBLE", "(1, 'nan'::DOUBLE)", "id INT, v DOUBLE", "(1, 'nan'::DOUBLE)"
    )
    doc, out = run(tmp_path, old, new, _map({"id": "id", "v": "v"}))
    assert rows(out) == []


def test_a_table_on_the_old_side_only_is_refused(tmp_path: Path) -> None:
    old = ["CREATE TABLE t (id INT)", "CREATE TABLE gone (id INT)"]
    new = ["CREATE TABLE t2 (id INT)"]
    doc, _out = run(tmp_path, old, new, _map({"id": "id"}))
    assert check(doc, "K13.02")["evidence"]["unmapped_old_tables"] == ["gone"]
    assert doc["status"] == "BLOCKED"


def test_the_same_file_on_both_sides_reports_nothing(tmp_path: Path) -> None:
    import yaml
    from hv_fixture import APPROVAL, kit, make_db

    eng = tmp_path / "eng"
    eng.mkdir()
    make_db(eng / "one.duckdb", ["CREATE TABLE t AS SELECT 1 AS id"])
    same = {"tables": [{"old": "t", "new": "t", "key": ["id"], "columns": {"id": "id"}}]}
    (eng / "handover_map.yaml").write_text(yaml.safe_dump({**APPROVAL, **same}))
    doc = kit.run(
        eng,
        {"handover": {"old": {"landed": "one.duckdb"}, "new": {"landed": "one.duckdb"}}},
        eng / "r",
    )
    assert doc["status"] == "PASS"


def test_a_formula_in_a_value_cannot_run_in_a_spreadsheet(tmp_path: Path) -> None:
    old, new = _pair(
        "id INT, v VARCHAR", "(1, 'safe')", "id INT, v VARCHAR", "(1, '=HYPERLINK(\"x\")')"
    )
    _doc, out = run(tmp_path, old, new, _map({"id": "id", "v": "v"}), show_values=True)
    assert rows(out)[0]["new_value"].startswith("'=")


def test_a_value_map_two_keys_of_which_case_folds_together_is_refused(tmp_path: Path) -> None:
    rule = {"value_map": {"Y": "Active", "y": "Closed"}}
    old, new = _pair("id INT, v VARCHAR", "(1, 'Y')", "id INT, v VARCHAR", "(1, 'active')")
    doc, _out = run(
        tmp_path,
        old,
        new,
        _map({"id": "id", "v": {"new": "v", "rules": [{"case": "ignore"}, rule]}}),
    )
    assert doc["status"] == "BLOCKED"
    assert "two keys" in " ".join(check(doc, "K13.01")["evidence"]["problems"])


def test_a_missing_landed_file_is_a_config_block(tmp_path: Path) -> None:
    import yaml
    from hv_fixture import APPROVAL, kit

    eng = tmp_path / "eng"
    eng.mkdir()
    (eng / "handover_map.yaml").write_text(yaml.safe_dump({**APPROVAL, **_map({"id": "id"})}))
    doc = kit.run(
        eng,
        {"handover": {"old": {"landed": "nope.duckdb"}, "new": {"landed": "nope.duckdb"}}},
        eng / "r",
    )
    assert doc["status"] == "BLOCKED"
    assert "not found" in check(doc, "K13.03")["evidence"]["reason"]


@pytest.mark.parametrize(
    "when,ok",
    [("2026-12-20", True), ("2026-12-20T10:00:00Z", True), ("yesterday", False), ("", False)],
)
def test_approval_dates(when: str, ok: bool) -> None:
    mapping = hc.parse_mapping({"approved_by": "S", "approved_at": when, **_map({"id": "id"})})
    assert (not hc.approval_problems(mapping)) is ok


def test_a_filter_that_keeps_no_row_is_blocked(tmp_path: Path) -> None:
    old, new = _pair(
        "id INT, st VARCHAR", "(1, 'open'), (2, 'paid')", "id INT, st VARCHAR", "(1, 'open')"
    )
    table = {
        "old": "t",
        "new": "t2",
        "key": ["id"],
        "columns": {"id": "id", "st": "st"},
        "filter_old": [{"column": "st", "op": "=", "value": "OPEN"}],
    }
    doc, out = run(tmp_path, old, new, {"tables": [table]})
    k10 = check(doc, "K13.10.01")
    assert k10["status"] == "BLOCKED"
    assert "keeps no row" in k10["evidence"]["blocked"][0]
    assert [r["kind"] for r in rows(out)] == ["blocked"]


@pytest.mark.parametrize("bad", [{"value_map": {"yes": True}}, {"value_map": {1: "Active"}}])
def test_value_map_entries_must_be_quoted_text(bad: dict) -> None:
    with pytest.raises(hc.MappingError) as err:
        hc.parse_mapping(_map({"id": "id", "v": {"new": "v", "rules": [bad]}}))
    assert "quote" in err.value.problems[0]


def test_a_yaml_boolean_filter_value_is_refused() -> None:
    table = {**_map({"id": "id"})["tables"][0], "filter_old": [{"column": "id", "value": True}]}
    with pytest.raises(hc.MappingError):
        hc.parse_mapping({"tables": [table]})
