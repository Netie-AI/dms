"""FDE shared answer checks. Every table, row and figure here is invented."""

from __future__ import annotations

from datetime import date
from decimal import Decimal

import pytest
from dms_core.fde_kit.answer_checks import (
    CheckFinding,
    check_all_parts_answered,
    check_as_of_date_handling,
    check_no_unverified_joins,
    check_numbers_backed_by_rows,
    run_answer_checks,
)

ROWS: list[dict[str, object]] = [
    {"shop": "Alder", "sku": "SKU-01", "sales": 1234567.89, "orders": 42, "share": 0.1234},
    {"shop": "Shop 24", "sku": "SKU-02", "sales": Decimal("980.50"), "orders": 7, "share": -0.05},
]

EDGES = {("orders", "customers"), ("customers", "regions")}


def codes(findings: list[CheckFinding]) -> list[tuple[str, str]]:
    return [(item.code, item.severity) for item in findings]


# 1. Numbers backed by rows


@pytest.mark.parametrize(
    "text",
    [
        "Alder sold 1,234,567.89.",
        "Alder sold 1234568.",
        "Alder sold $1,234,567.9 over 42 orders.",
        "Alder sold RM1.23 million.",
        "Alder sold US$1.2M.",
        "Alder sold 1,235k.",
        "Alder sold 1.2e6.",
        "Alder holds 12.34% of sales.",
        "Alder holds 12 percent of sales.",
        "Alder holds 0.12 of sales.",
        "The change was -5%.",
        "The change was \N{MINUS SIGN}5%.",
        "Shop 24 sold 980.5.",
        "- 42 orders\n- 7 orders",
        "Between 7-42 orders.",
        "In 2026 RM980.50 came from Shop 24, and in 2026 $980.50 stayed.",
    ],
)
def test_figures_that_trace_to_a_row_pass(text: str) -> None:
    assert check_numbers_backed_by_rows(text, ROWS) == []


@pytest.mark.parametrize(
    "text",
    [
        "In 2025 and 2026, growth held.",
        "The 1990s and FY2026 were calm.",
        "From 2024-2025 to 2026-03-31.",
        "SKU-01, INV-2024-001, Q1, H2, v1.2 and 2026Q1 are labels.",
        "No figures at all.",
        "",
    ],
)
def test_years_dates_and_identifiers_are_not_figures(text: str) -> None:
    assert check_numbers_backed_by_rows(text, []) == []


@pytest.mark.parametrize(
    ("text", "figure"),
    [
        ("Alder sold 1,234,999.", "1,234,999"),
        ("Alder sold 1,200,000.", "1,200,000"),  # not the written precision
        ("Alder sold 42 million.", "42 million"),
        ("Alder sold 1.3M.", "1.3M"),
        ("Alder holds 13% of sales.", "13%"),
        ("Alder holds 12.3 of sales.", "12.3"),  # a ratio times 100 needs a percent sign
        ("Orders grew 4200%.", "4200%"),  # 42 orders is a count, not a ratio
        ("Alder sold RM999.", "999"),
        ("Alder sold USD 2024.", "2024"),
        ("Alder sold 2024 USD.", "2024"),
        ("Alder sold $2024.", "2024"),
        ("Alder grew 2024%.", "2024%"),
        ("Alder sold 2,024.", "2,024"),
        ("Revenue-5000 this year.", "5000"),
        ("The change was .5 points.", ".5"),
        ("Shop 245 is new.", "245"),
        ("Total\N{EM DASH}5000.", "5000"),
        ("\N{CJK UNIFIED IDEOGRAPH-6536}\N{CJK UNIFIED IDEOGRAPH-5165}500.", "500"),
    ],
)
def test_guard_blocks_an_unbacked_figure(text: str, figure: str) -> None:
    findings = check_numbers_backed_by_rows(text, ROWS)
    assert codes(findings) == [("unbacked_figure", "block")]
    assert f"the figure {figure} does not" in findings[0].detail


def test_sign_must_match_and_the_detail_says_so() -> None:
    findings = check_numbers_backed_by_rows("The change was 5%.", ROWS)
    assert codes(findings) == [("unbacked_figure", "block")]
    assert "opposite sign" in findings[0].detail
    assert check_numbers_backed_by_rows("The change was -42.", ROWS) != []


MINUS_ROWS: list[dict[str, object]] = [{"net": -500}, {"net": Decimal("-9999.50")}]


@pytest.mark.parametrize(
    "text",
    [
        "Net was RM-500.",
        "Net was USD-500.",
        "Net was Rp-500.",
        "Net was RM\N{MINUS SIGN}500.",
        "Net was RM\N{NON-BREAKING HYPHEN}500.",
        "Net was RM-500.00.",
        "Net was RM-9999.50.",
        "Net was RM-9,999.50.",
        "Net was RM-0.5K.",
        "Net was (RM-500).",
        "NET-RM-500 this year.",
        "Net was -RM500, or RM -500, or $-500.",
    ],
)
def test_a_backed_negative_currency_figure_passes(text: str) -> None:
    assert run_answer_checks(text, MINUS_ROWS, None).findings == []


@pytest.mark.parametrize(
    ("text", "figure"),
    [
        ("Net was RM-999.", "-999"),
        ("Net was USD-250000.", "-250000"),
        ("Net was RM-999.50.", "-999.50"),
        ("Net was RM-9,998.", "-9,998"),
        ("Net was USD-250K.", "-250K"),
        ("Net was USD-1.2M.", "-1.2M"),
        ("Net was USD-2024.", "-2024"),
        ("Net was RM\N{NON-BREAKING HYPHEN}999.", "-999"),
        ("NET-RM-999 this year.", "-999"),
        ("NET-RM999 this year.", "999"),
        ("Net was -RM999.", "-999"),
        ("Net was RM -999.", "-999"),
        ("Net was $-999.", "-999"),
    ],
)
def test_guard_blocks_an_unbacked_negative_currency_figure(text: str, figure: str) -> None:
    report = run_answer_checks(text, MINUS_ROWS, None)
    assert report.passed is False
    assert codes(report.findings) == [("unbacked_figure", "block")]
    assert f"the figure {figure} does not" in report.findings[0].detail


def test_a_minus_after_a_currency_code_does_not_match_a_positive_value() -> None:
    findings = check_numbers_backed_by_rows("Net was RM-500.", [{"net": 500}])
    assert codes(findings) == [("unbacked_figure", "block")]
    assert "opposite sign" in findings[0].detail


def test_a_hyphen_near_a_currency_code_that_is_not_a_minus() -> None:
    rows: list[dict[str, object]] = [{"low": 10, "high": 20, "rate": 4.47, "item": "RM-01"}]
    for text in ("From RM10-RM20.", "From RM10-20.", "From 10RM-20RM.", "USD-MYR 4.47.", "RM-01."):
        assert check_numbers_backed_by_rows(text, rows) == [], text


def test_an_all_caps_label_with_a_number_is_a_documented_limit() -> None:
    assert check_numbers_backed_by_rows("TOTAL-5000 this year.", ROWS) == []


def test_only_numeric_cells_back_a_figure() -> None:
    rows: list[dict[str, object]] = [
        {"flag": True, "code": "007", "gone": None, "bad": float("nan"), "big": float("inf")}
    ]
    assert len(check_numbers_backed_by_rows("There were 1 and 7.", rows)) == 2
    assert check_numbers_backed_by_rows("There were 12.5.", [{"n": "12.50"}]) == []


def test_every_unbacked_figure_is_listed_once() -> None:
    findings = check_numbers_backed_by_rows("We saw 11, 42, 13 and 11.", ROWS)
    assert [item.detail.split()[2] for item in findings] == ["11", "13"]


# 2. All parts answered


def test_all_parts_answered_passes() -> None:
    assert check_all_parts_answered(["Sales", "Returns"], ["returns ", "sales"]) == []
    assert check_all_parts_answered(["sales"], ["sales"], ["sales"]) == []
    assert check_all_parts_answered([], []) == []


def test_guard_blocks_a_silently_missing_part() -> None:
    findings = check_all_parts_answered(["sales", "returns"], ["sales"])
    assert codes(findings) == [("missing_part", "block")]
    assert "returns" in findings[0].detail


def test_a_disclosed_omission_only_warns() -> None:
    findings = check_all_parts_answered(["sales", "returns", "stock"], ["sales"], ["returns"])
    assert codes(findings) == [("disclosed_omission", "warn"), ("missing_part", "block")]


def test_a_part_label_is_not_split_or_matched_in_part() -> None:
    findings = check_all_parts_answered(["sales and returns"], ["sales", "returns"])
    assert codes(findings) == [("missing_part", "block")]


# 3. No unverified joins


@pytest.mark.parametrize(
    "sql",
    [
        "SELECT SUM(amount) FROM orders",
        "SELECT * FROM orders a JOIN orders b ON a.id = b.parent_id",
        "SELECT * FROM Orders o JOIN CUSTOMERS c ON O.customer_id = C.id",
        "SELECT * FROM customers c JOIN orders o USING (customer_id)",
        "SELECT * FROM orders o, customers c WHERE o.customer_id = c.id",
        "SELECT * FROM sales.orders o JOIN sales.customers c ON o.customer_id = c.id",
        "SELECT * FROM orders o JOIN customers c ON o.customer_id = c.id "
        "JOIN regions r ON c.region_id = r.id WHERE o.amount > r.target",
        "SELECT * FROM orders WHERE customer_id IN (SELECT id FROM customers)",
        "SELECT * FROM customers c WHERE EXISTS "
        "(SELECT 1 FROM orders o WHERE o.customer_id = c.id)",
        "SELECT c.id, (SELECT SUM(o.amount) FROM orders o WHERE o.customer_id = c.id) "
        "FROM customers c",
        "SELECT * FROM customers c CROSS JOIN LATERAL "
        "(SELECT o.id FROM orders o WHERE o.customer_id = c.id) x",
        "SELECT id FROM orders UNION ALL SELECT id FROM suppliers",
        # Traced through a CTE that itself joins three tables.
        "WITH t AS (SELECT r.id AS region_id, SUM(o.amount) AS total FROM orders o "
        "JOIN customers c ON o.customer_id = c.id JOIN regions r ON c.region_id = r.id "
        "GROUP BY r.id) SELECT * FROM t JOIN customers c ON c.region_id = t.region_id",
        # A one-row total may be cross joined for a share.
        "WITH t AS (SELECT SUM(amount) AS total FROM orders) "
        "SELECT c.name, SUM(o.amount) / MAX(t.total) FROM orders o "
        "JOIN customers c ON o.customer_id = c.id CROSS JOIN t GROUP BY c.name",
    ],
)
def test_verified_joins_pass(sql: str) -> None:
    assert check_no_unverified_joins(sql, EDGES, verified_badge=True) == []


UNVERIFIED = [
    "SELECT * FROM orders o JOIN suppliers s ON o.supplier_id = s.id",
    "SELECT * FROM orders o JOIN regions r ON o.region_id = r.id",  # both ends known, edge not
    "SELECT * FROM orders o, suppliers s WHERE o.supplier_id = s.id",
    "SELECT * FROM orders o, suppliers s WHERE o.day BETWEEN s.start_day AND s.end_day",
    "SELECT * FROM orders JOIN suppliers USING (supplier_id)",
    "SELECT * FROM orders NATURAL JOIN suppliers",
    "SELECT * FROM orders JOIN suppliers ON supplier_id = supplier_code",
    "SELECT * FROM orders WHERE supplier_id IN (SELECT id FROM suppliers)",
    "SELECT * FROM orders WHERE supplier_id = ANY (SELECT id FROM suppliers)",
    "SELECT * FROM orders WHERE supplier_id = (SELECT id FROM suppliers WHERE name = 'Birch')",
    "SELECT * FROM orders o WHERE EXISTS (SELECT 1 FROM suppliers s WHERE s.id = o.supplier_id)",
    "SELECT * FROM orders WHERE EXISTS (SELECT 1 FROM suppliers)",
    "SELECT (SELECT MAX(CASE WHEN s.id = o.supplier_id THEN s.name END) FROM suppliers s) "
    "FROM orders o",
    "SELECT * FROM orders o CROSS JOIN LATERAL "
    "(SELECT s.id FROM suppliers s WHERE s.id = o.supplier_id) x",
    "WITH s AS (SELECT id FROM suppliers) SELECT * FROM orders o JOIN s ON o.supplier_id = s.id",
    "WITH customers AS (SELECT id FROM suppliers) "
    "SELECT * FROM orders o JOIN customers c ON o.customer_id = c.id",
    "SELECT * FROM orders o JOIN (SELECT id FROM suppliers UNION SELECT id FROM suppliers) s "
    "ON o.supplier_id = s.id",
]


@pytest.mark.parametrize("sql", UNVERIFIED)
def test_guard_blocks_an_unverified_join_under_a_verified_badge(sql: str) -> None:
    findings = check_no_unverified_joins(sql, EDGES, verified_badge=True)
    assert codes(findings) == [("unverified_join_in_verified_answer", "block")]


@pytest.mark.parametrize("sql", UNVERIFIED)
def test_an_unverified_join_without_the_badge_warns(sql: str) -> None:
    findings = check_no_unverified_joins(sql, EDGES, verified_badge=False)
    assert codes(findings) == [("unverified_join_unverified_answer", "warn")]


@pytest.mark.parametrize(
    "sql",
    [
        "SELECT * FROM orders CROSS JOIN customers",
        "SELECT * FROM orders, customers WHERE orders.amount > 5",
        "SELECT * FROM orders o JOIN customers c ON c.id > 0",
    ],
)
def test_a_verified_pair_joined_on_nothing_is_blocked(sql: str) -> None:
    findings = check_no_unverified_joins(sql, EDGES, verified_badge=True)
    assert codes(findings) == [("unverified_join_in_verified_answer", "block")]
    assert "no join condition" in findings[0].detail


def test_a_bare_edge_does_not_cover_two_tables_that_share_the_name() -> None:
    sql = (
        "SELECT * FROM live.orders o JOIN live.customers c ON o.customer_id = c.id "
        "JOIN archive.orders a ON a.customer_id = c.id"
    )
    assert len(check_no_unverified_joins(sql, EDGES, verified_badge=True)) == 2
    full = {("live.orders", "live.customers"), ("archive.orders", "live.customers")}
    assert check_no_unverified_joins(sql, full, verified_badge=True) == []


@pytest.mark.parametrize(
    "sql", ["SELECT FROM WHERE (", "", "not sql", "DROP TABLE orders", "SELECT 1; SELECT 2"]
)
def test_unparseable_sql(sql: str) -> None:
    assert codes(check_no_unverified_joins(sql, EDGES, True)) == [("unparseable_sql", "block")]
    assert codes(check_no_unverified_joins(sql, EDGES, False)) == [("unparseable_sql", "warn")]


# 4. Dates


@pytest.mark.parametrize(
    "where",
    [
        "day >= '2026-01-01' AND day < '2027-01-01'",
        "day BETWEEN DATE '2026-01-01' AND DATE '2026-12-31'",
        "day > '2025-12-31' AND day < '2027-01-01'",
        "EXTRACT(YEAR FROM day) = 2026",
        "DATE_PART('year', day) = 2026",
        "YEAR(day) IN (2025, 2026)",
        "2026 = fiscal_year",
        "day LIKE '2026-%'",
        "day_key >= 20260101",
        "day >= MAKE_DATE(2026, 1, 1)",
        "DATE_TRUNC('year', day) = DATE '2026-01-01'",
        "NOT (day < '2026-01-01')",
    ],
)
def test_a_year_bound_passes(where: str) -> None:
    sql = f"SELECT SUM(amount) FROM orders WHERE {where}"
    assert check_as_of_date_handling(sql, period_year=2026) == []


def test_a_year_bound_inside_an_aggregate_passes() -> None:
    sql = "SELECT SUM(CASE WHEN YEAR(day) = 2026 THEN amount END) FROM orders"
    assert check_as_of_date_handling(sql, period_year=2026) == []


@pytest.mark.parametrize(
    "sql",
    [
        "SELECT SUM(amount) FROM orders",
        "SELECT SUM(amount) FROM orders WHERE YEAR(day) = 2025",
        "SELECT SUM(amount) FROM orders WHERE day < '2026-01-01'",
        "SELECT SUM(amount) FROM orders WHERE day > '2026-12-31'",
        "SELECT SUM(amount) FROM orders WHERE YEAR(day) <> 2026",
        "SELECT SUM(amount) FROM orders WHERE NOT YEAR(day) = 2026",
        "SELECT SUM(amount), '2026' AS period FROM orders",
        "SELECT day >= '2026-01-01' AS is_new FROM orders",
        "SELECT amount FROM orders LIMIT 2026",
        "SELECT SUM(amount) FROM orders -- 2026",
    ],
)
def test_guard_blocks_a_missing_year_bound(sql: str) -> None:
    findings = check_as_of_date_handling(sql, period_year=2026)
    assert codes(findings) == [("missing_period_year_bound", "block")]


@pytest.mark.parametrize(
    "where",
    [
        "day <= '2026-03-31'",
        "day < '2026-04-01'",
        "day < DATE '2026-03-31' + INTERVAL '1 day'",
        "snapshot_day = '2026-03-31'",
        "opened <= '2026-03-31' AND (closed IS NULL OR closed > '2026-03-31')",
        "YEAR(day) = 2026",
        "DATE_PART('year', day) <= 2026",
        "DATE_PART('year', day) < 2027",
        "DATE_PART('day', closed - opened) <= 2050",
        "quantity <= 2050",
        "day < '0001-01-01'",
        "1 = 1",
    ],
)
def test_as_of_cutoffs_on_or_before_the_date_pass(where: str) -> None:
    sql = f"SELECT COUNT(*) FROM accounts WHERE {where}"
    assert check_as_of_date_handling(sql, as_of_date="2026-03-31") == []
    # A snapshot does not need the year bound.
    assert check_as_of_date_handling(sql, as_of_date="2026-03-31", period_year=2024) == []


@pytest.mark.parametrize(
    "where",
    [
        "day <= '2026-04-01'",
        "day < '2026-04-02'",
        "DATE '2026-06-30' >= day",
        "day BETWEEN '2026-01-01' AND '2026-12-31'",
        "snapshot_day = CAST('2026-06-30' AS DATE)",
        "day < TIMESTAMP '2026-04-01 12:00:00'",
        "day <= DATE '2026-03-31' + INTERVAL '1 month'",
        "NOT day > '2026-06-30'",
        "day_key <= 20260630",
        "YEAR(day) <= 2027",
        "EXTRACT(YEAR FROM day) <= 2027",
        "DATE_PART('year', day) <= 2027",
        "date_part('YEAR', day) = 2027",
        "CAST(DATE_PART('year', day) AS INT) < 2028",
        "2027 >= DATE_PART('year', day)",
        "DATEPART(year, day) <= 2027",
    ],
)
def test_guard_blocks_a_cutoff_after_the_as_of_date(where: str) -> None:
    sql = f"SELECT COUNT(*) FROM accounts WHERE {where}"
    findings = check_as_of_date_handling(sql, as_of_date="2026-03-31")
    assert codes(findings) == [("cutoff_after_as_of_date", "block")]


def test_date_inputs_that_cannot_be_checked() -> None:
    assert check_as_of_date_handling("SELECT (") == []
    unread = [("unparseable_sql", "block")]
    assert codes(check_as_of_date_handling("SELECT (", period_year=2026)) == unread
    assert codes(check_as_of_date_handling("SELECT (", as_of_date="2026-03-31")) == unread
    with pytest.raises(ValueError):
        check_as_of_date_handling("SELECT 1", as_of_date="end of March")


# 5. All checks together


def test_a_clean_answer_passes() -> None:
    report = run_answer_checks(
        "Alder made 42 orders in 2026.",
        ROWS,
        "SELECT c.name, COUNT(*) FROM orders o JOIN customers c ON o.customer_id = c.id "
        "WHERE YEAR(o.day) = 2026 GROUP BY c.name",
        required_parts=["orders"],
        answered_parts=["orders"],
        verified_edges=EDGES,
        verified_badge=True,
        period_year=2026,
    )
    assert report.passed is True
    assert report.findings == []


def test_warnings_do_not_fail_the_report() -> None:
    report = run_answer_checks(
        "Alder made 42 orders. Returns are not covered.",
        ROWS,
        UNVERIFIED[0],
        required_parts=["orders", "returns"],
        answered_parts=["orders"],
        disclosed_omissions=["returns"],
    )
    assert report.passed is True
    assert [item.severity for item in report.findings] == ["warn", "warn"]


def test_each_check_can_fail_the_report() -> None:
    report = run_answer_checks(
        "Alder made 43 orders.",
        ROWS,
        UNVERIFIED[0],
        required_parts=["orders", "returns"],
        answered_parts=["orders"],
        verified_edges=EDGES,
        verified_badge=True,
        period_year=2026,
    )
    assert report.passed is False
    assert [item.code for item in report.findings] == [
        "unbacked_figure",
        "missing_part",
        "unverified_join_in_verified_answer",
        "missing_period_year_bound",
    ]


def test_no_sql_skips_only_the_sql_checks() -> None:
    assert run_answer_checks("There were 42.", ROWS, None, period_year=2026).passed is True
    assert run_answer_checks("There were 43.", ROWS, None).passed is False


def test_a_date_cell_is_not_a_number() -> None:
    rows: list[dict[str, object]] = [{"day": date(2026, 3, 31)}]
    assert codes(check_numbers_backed_by_rows("There were 31.", rows)) == [
        ("unbacked_figure", "block")
    ]
