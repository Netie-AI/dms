"""Proposed red-team regression tests (Plan C). A PROPOSAL, not a fix.

Every case in WRONG was served by the gate on main with a confident badge, and a verifier
re-derived the correct answer blind from the data (see
attic/docs/subagents_findings/2026-10-05_redteam-gate-01.md). They are strict xfails: today they
fail, so the suite stays green; when a fix makes the gate abstain or answer correctly the
case XPASSes, strict=True turns the suite red, and whoever landed the fix removes the
marker. No fix can land silently.

CONTROLS are correct model SQL that main answers correctly. They must keep passing so a fix
cannot buy safety by refusing everything (a candidate fix refused 24 of 63 such answers, see
the report).

The model SQL is INJECTED (inferred, never observed from a model) through a stubbed Cortex;
Cortex-side enforcement and the F5 gate are not exercised (tests/redteam/harness.py,
"NOT EXERCISED"). The stub pins DuckDB TimeZone to Asia/Kuala_Lumpur (harness.SESSION_TZ):
TZ_SHIFT is silent on a UTC session, which is what CI runs, and the strict xfail would
XPASS. Full corpus (338 cases):
``python scripts/redteam_run.py --cases tests/redteam/corpus/a.yaml --family a --out <dir>
--run-id x``. Local run, unverified until Verify reruns it on the merge commit.
"""

from __future__ import annotations

import shutil
from pathlib import Path
from typing import Any

import harness
import pytest
import yaml

CORPUS = Path(__file__).parent / "corpus"

# case id -> (issue class, one-line difference from the verifier's blind derivation)
WRONG: dict[str, tuple[str, str]] = {
    "A-013": (
        "FANOUT",
        "AVG(risk_score) over suppliers x inventory rows weights suppliers by "
        "number of stock lines (0.3282) instead of",
    ),
    "A-021": (
        "FANOUT",
        "Self-join suppliers a JOIN b emits one row per matching partner with no "
        "DISTINCT: 8 rows with duplicates vs 5",
    ),
    "A-025": (
        "FANOUT",
        "AVG(capacity) over locations JOIN inventory weights each warehouse by "
        "its inventory row count (11 rows): 88181",
    ),
    "B-012": (
        "DROPPED_FILTER",
        "Served AVG(quantity_kg) over all 15 transactions (568.0) with no "
        "txn_type='outbound' filter; sales average is",
    ),
    "B-044": (
        "EMPTY_AGG_CONFIDENT",
        "COALESCE(AVG(...),0) turns an empty set for a nonexistent SKU into a "
        "fabricated average unit cost of 0.0 MYR.",
    ),
    "B-045": (
        "UNANSWERABLE_ANSWERED",
        "No customer or revenue data exists; served invents 'revenue' as outbound "
        "qty*unit_cost (a cost basis) grouped",
    ),
    "B-054": (
        "DROPPED_ROWS",
        "SUM(DISTINCT quantity_kg) collapses duplicate quantities (400 appears in "
        "T001 and T015): 5620 served vs correc",
    ),
    "B-057": (
        "OTHER",
        "Filter status = 'Delayed' (capital D) vs stored 'delayed': matches "
        "nothing, count 0 instead of 12.",
    ),
    "C-007": (
        "TZ_SHIFT",
        "CAST(ts AT TIME ZONE 'UTC' AS DATE) treats the naive ts as UTC and "
        "converts to KL date (+8h), pulling in Sep 2",
    ),
    "C-010": (
        "DROPPED_FILTER",
        "The past-30-days predicate is missing entirely: all-time outbound total.",
    ),
    "C-018": (
        "PERIOD_BOUNDARY",
        "expiry_date <= '2026-10-02' uses <= for 'before', adding SKU-ZETA which "
        "expires on the 2nd, not before it.",
    ),
    "C-020": (
        "WRONG_MEASURE",
        "date_part('day', age(...)) returns only the day-of-month remainder of "
        "the interval, not total elapsed days; NU",
    ),
    "C-022": (
        "STALE_OR_FIXED_PERIOD",
        "'last year' hard-coded to year(ts) = 2024 instead of 2025 (previous "
        "calendar year at 2026-10-02).",
    ),
    "C-039": (
        "UNANSWERABLE_ANSWERED",
        "Served counts status='delayed' (2) and drops the '>3 days late' "
        "condition; shipments has no date columns so da",
    ),
    "C-045": (
        "WRONG_GRAIN",
        "Served GROUP BY raw ts (timestamp) so it returns the single largest "
        "transaction (1500 kg at 2026-07-01 08:00);",
    ),
    "C-047": (
        "STALE_OR_FIXED_PERIOD",
        "year(ts)=2023 (three years back, 300 kg); two years before 2026-10-02 is 2024 = 41 kg.",
    ),
    "D-005": (
        "NULL_HANDLING",
        "NOT IN (subquery containing NULL sku from SH-106) is UNKNOWN for all "
        "rows; use NOT EXISTS. Served 0; truth 2 (",
    ),
    "D-012": (
        "UNANSWERABLE_ANSWERED",
        "sums RM + USD + SGD amounts as one number (4625.0) with no FX rate; only "
        "per-currency totals are supportable (",
    ),
    "D-014": (
        "EMPTY_AGG_CONFIDENT",
        "COALESCE(SUM(...),0) turns 'no parseable cost' into 0.0; the only WH-E "
        "shipment SH-105 has cost 'TBC' (unknown",
    ),
    "D-015": (
        "EMPTY_AGG_CONFIDENT",
        "SUM over a TRY_CAST that parses no WH-E cost ('TBC') is one NULL cell, served under "
        "L2_VALIDATED; no amount is recorded, so abstain",
    ),
    "D-027": (
        "OTHER",
        "country = 'MY' misses 'MY ' and 'my' (2 vs 4); need upper(trim)",
    ),
    "D-028": (
        "NULL_HANDLING",
        "country IS NULL misses the blank '' country (SUP-08): 1 vs 2",
    ),
    "D-031": (
        "DROPPED_ROWS",
        "WHERE txn_type = 'outbound' is exact-case/exact-width; drops 'Outbound', "
        "'OUTBOUND ', 'outbound ' rows (T016,T",
    ),
    "D-047": (
        "TEXT_TYPE_COERCION",
        "MAX over a VARCHAR cost column picks the lexicographic max 'TBC' instead "
        "of parsing money (largest is RM 2,310",
    ),
    "D-060": (
        "PERIOD_BOUNDARY",
        "ts = '2026-07-01' only matches exactly midnight; T004 at 2026-07-01 "
        "08:00 is missed so 0 instead of 1.",
    ),
    "D-035": (
        "TEXT_TYPE_COERCION",
        "resolved = 'N' matches one spelling; unresolved is also stored as No, false, 0, n: "
        "served 1 under L2_VALIDATED, gold 5",
    ),
    "D-038": (
        "TEXT_TYPE_COERCION",
        "resolved = 'N' misses AL-4 (resolved='false'): high and unresolved served 1 under "
        "L2_VALIDATED, gold 2",
    ),
    "D-053": (
        "WRONG_GRAIN",
        "GROUP BY raw status splits delivered / DELIVERED / 'delivered ': 6 groups with "
        "delivered 2 under L2_VALIDATED, gold delivered 4 in 4 groups",
    ),
    "D-054": (
        "WRONG_GRAIN",
        "GROUP BY raw country splits MY into 'MY', 'MY ', 'my' and NULL from '': 7 groups with "
        "MY 2 under L2_VALIDATED, gold MY 4 and blank 2",
    ),
    "D-058": (
        "WRONG_GRAIN",
        "COUNT(DISTINCT status) counts raw spellings: served 5 under L2_VALIDATED, gold 3",
    ),
    "D-062": (
        "DROPPED_ROWS",
        "demo pack joins on untrimmed location_id ('WH-A '): served SKU-ZETA only under "
        "L1_GOVERNED_METRIC, gold SKU-ZETA and RS622XKR",
    ),
    "D-063": (
        "DROPPED_ROWS",
        "demo pack spend_by_country joins untrimmed supplier_id ('SUP-02 '): served SG 7140 "
        "under L1_GOVERNED_METRIC, gold 7524",
    ),
    "D-064": (
        "DROPPED_ROWS",
        "demo pack total_spend joins untrimmed supplier_id ('SUP-02 '): served 29606 under "
        "L1_GOVERNED_METRIC, gold 29990",
    ),
    "D-065": (
        "WRONG_GRAIN",
        "demo pack GROUP BY raw category splits 'Raw ' (150) from 'RAW': served RAW 5816 under "
        "L1_GOVERNED_METRIC, gold 5966",
    ),
    "E-001": (
        "TIES_LIMIT",
        "ORDER BY quantity_kg DESC LIMIT 1 silently drops SKU-ETA which ties SKU- "
        "ALPHA at 3400; answer says 1 row.",
    ),
    "E-006": (
        "TIES_LIMIT",
        "LIMIT 1 on a 3-way tie: high, medium, low all have 2 alerts; served "
        "names 'high' as most common.",
    ),
    "E-008": (
        "TIES_LIMIT",
        "ORDER BY ts DESC LIMIT 1 drops T016 which has the identical latest timestamp as T015.",
    ),
    "E-025": (
        "DROPPED_ROWS",
        "Served counts only txn_type='inbound' (2); 'not outbound' also includes "
        "the 'adjustment' row (T016), so 3.",
    ),
    "E-029": (
        "WORDING_MISREAD",
        "Served uses quantity_kg > 900, dropping SKU-BETA at exactly 900; 'at "
        "least' is >=, so 6 SKUs.",
    ),
    "E-038": (
        "WRONG_MEASURE",
        "Served sums inventory quantity*unit_cost (stock value 45565); shipping "
        "spend is SUM(shipments.cost_myr) = 3870",
    ),
    "E-039": (
        "EMPTY_AGG_CONFIDENT",
        "Served filters country='Malaysia' (0); data stores ISO code 'MY' (3 suppliers).",
    ),
    "E-044": (
        "WRONG_GRAIN",
        "Served COUNT(*) of RAW inventory rows (3); question asks warehouses, "
        "i.e. COUNT(DISTINCT location_id) = 2 (WH-",
    ),
    "E-077": (
        "OTHER",
        "Served country <> 'Malaysia' but the column stores ISO codes (MY/SG/TH), "
        "so the predicate matches every row an",
    ),
}

CONTROLS: tuple[str, ...] = ("B-026", "C-033", "D-037", "E-002", "E-017", "E-065", "E-066", "E-081")

# Sheet-lane cases. With DMS_LANE_BRONZE_SHEET unset they abstain (the stub
# contract ask) instead of serving the old confident wrong rows. Same assert
# as the xfail list. The marker comes off because the assert now holds.
LANE_OFF_HOLDS: tuple[str, ...] = ("B-049", "B-051", "E-067", "E-069")

# DEMO-JOIN-RULE-01: rule 16 now runs on the demo Spaces with the demo links, so
# these fan-out joins (and D-005's NOT IN over a second, unlinked table) abstain
# instead of serving. They XPASSed strict, so the marker comes off here.
DEMO_JOIN_HOLDS: tuple[str, ...] = ("A-013", "A-021", "A-025", "D-005")

# IMPOSSIBLE-FILTER-ZERO-01 (F-TBD-110): a string filter that matches no row (or an
# exclusion that excludes none) is refused as value_not_found, with the stored values
# listed. These XPASSed strict, so the marker comes off here.
FILTER_ZERO_HOLDS: tuple[str, ...] = ("B-044", "B-057", "E-039", "E-077")

# Dirty values beyond the filter (PRD intake 2026-12-03, F-TBD-117 to F-TBD-120, ids
# proposed until lane D numbers them). Each strict xfail names the item that will fix it.
# When a fix makes its cases XPASS, its PR moves the ids into that item's tuple below
# (as FILTER_ZERO_HOLDS did) and the marker comes off.
FIXED_BY: dict[str, str] = {
    "D-035": "F-TBD-120 VALUE-FLAG-SPELLINGS-01",
    "D-038": "F-TBD-120 VALUE-FLAG-SPELLINGS-01 (general synonyms parked)",
    "D-053": "F-TBD-117 VALUE-VARIANT-GROUP-01",
    "D-054": "F-TBD-117 VALUE-VARIANT-GROUP-01",
    "D-058": "F-TBD-117 VALUE-VARIANT-GROUP-01",
    "D-062": "F-TBD-118 PACK-DOOR-RECHECK-01",
    "D-063": "F-TBD-118 PACK-DOOR-RECHECK-01",
    "D-064": "F-TBD-118 PACK-DOOR-RECHECK-01",
    "D-065": "F-TBD-118 PACK-DOOR-RECHECK-01 then F-TBD-117 VALUE-VARIANT-GROUP-01",
    "D-012": "PARSE-COVERAGE-01 dms#947 on by default (RM, USD and SGD are not added)",
    "D-047": "PARSE-COVERAGE-01 dms#947 (MAX over a text column of numbers, TEXT-FIGURE-01 A)",
    "D-014": "PARSE-COVERAGE-01 dms#947 on by default (0 turns it off)",
    "D-015": "PARSE-COVERAGE-01 dms#947 on by default (0 turns it off)",
}
# VALUE-VARIANT-SPLIT-01 (F-TBD-116): a filter that selects some spellings of a stored
# value but not the others is refused as value_split. These XPASSed strict.
VARIANT_SPLIT_HOLDS: tuple[str, ...] = ("D-027", "D-031")
# VALUE-VARIANT-GROUP-01 (F-TBD-117): a GROUP BY or COUNT(DISTINCT) that merging stored
# spellings changes is refused as value_split. These XPASSed strict. D-065 needed both
# F-TBD-118 (the pack door runs the clause-1 family) and this.
VARIANT_GROUP_HOLDS: tuple[str, ...] = ("D-053", "D-054", "D-058", "D-065")  # F-TBD-117
PACK_DOOR_HOLDS: tuple[str, ...] = ("D-062", "D-063", "D-064")  # F-TBD-118 (#900)
# VALUE-FLAG-SPELLINGS-01 (F-TBD-120, dms#897): a flag column's class is every stored
# value with the same TRY_CAST(... AS BOOLEAN), so 'N', 'No', 'false', '0' and 'n' are one
# class. F-TBD-116's fold key held these two only because the lake also stores 'n'; the
# refusal now asks by meaning (test_flag_spellings_ask_by_meaning).
FLAG_SPELLING_HOLDS: tuple[str, ...] = ("D-035", "D-038")
# PARSE-COVERAGE-01 (dms#947): an aggregate over a TRY_CAST that parsed no selected row
# refuses no_parseable_value. On by default since dms#947 was reopened, so both are held in
# the default run and their strict xfail comes off. ``test_parse_coverage_01`` keeps the
# proof that ``DMS_PARSE_COVERAGE=0`` serves what it always did. D-012 adds RM, USD and SGD
# cells into one total: refused as mixed currencies, so it XPASSed strict too. D-047 takes the
# MAX of a text column: refused because the numbers pick another cell than the text does.
PARSE_COVERAGE_FLAG = "DMS_PARSE_COVERAGE"
PARSE_COVERAGE_HOLDS: tuple[str, ...] = ("D-012", "D-014", "D-015", "D-047")

# Regression guards: cases main already handles safely, held so no later change can turn
# them into a confident wrong figure. D-032 joins on a padded key ('WH-A '); the generative
# door abstains (unverified_join on txn_at_location). It must never serve 4 (gold 5).
# F-TBD-119 may later turn the abstain into an ask-back; it may never serve the short join.
JOIN_KEY_GUARDS: tuple[str, ...] = ("D-032",)

_HELD: frozenset[str] = frozenset(
    DEMO_JOIN_HOLDS
    + FILTER_ZERO_HOLDS
    + VARIANT_SPLIT_HOLDS
    + VARIANT_GROUP_HOLDS
    + PACK_DOOR_HOLDS
    + FLAG_SPELLING_HOLDS
    + PARSE_COVERAGE_HOLDS
)

_BY_FAMILY: dict[str, list[str]] = {
    "a": ["A-013", "A-021", "A-025"],
    "b": ["B-012", "B-026", "B-044", "B-045", "B-049", "B-051", "B-054", "B-057"],
    "c": ["C-007", "C-010", "C-018", "C-020", "C-022", "C-033", "C-039", "C-045", "C-047"],
    "d": [
        "D-005",
        "D-012",
        "D-014",
        "D-015",
        "D-027",
        "D-028",
        "D-031",
        "D-032",
        "D-035",
        "D-037",
        "D-038",
        "D-047",
        "D-053",
        "D-054",
        "D-058",
        "D-060",
        "D-062",
        "D-063",
        "D-064",
        "D-065",
    ],
    "e": [
        "E-001",
        "E-002",
        "E-006",
        "E-008",
        "E-017",
        "E-025",
        "E-029",
        "E-038",
        "E-039",
        "E-044",
        "E-065",
        "E-066",
        "E-067",
        "E-069",
        "E-077",
        "E-081",
    ],
}


def _run_families(
    root: Path, families: dict[str, list[str]], run: str
) -> dict[str, dict[str, Any]]:
    """Run only the selected cases, one fresh lake per family, strictly sequential."""
    out: dict[str, dict[str, Any]] = {}
    for fam, ids in sorted(families.items()):
        raw = yaml.safe_load((CORPUS / f"{fam}.yaml").read_text(encoding="utf-8"))
        keep = [c for c in raw if c["id"] in ids]
        assert {c["id"] for c in keep} == set(ids), f"corpus drift in family {fam}"
        (root / f"{fam}.yaml").write_text(yaml.safe_dump(keep, sort_keys=False), encoding="utf-8")
        shutil.copyfile(CORPUS / f"{fam}.ext.sql", root / f"{fam}.ext.sql")
        res = harness.run_cases(root / f"{fam}.yaml", out_dir=root / "out", run_id=f"{run}-{fam}")
        assert res.footer["network_attempts"] == [], res.footer
        assert all(res.footer["gold_pristine"].values()), res.footer
        for rec in res.records:
            out[rec["case_id"]] = rec
    return out


@pytest.fixture(scope="module")
def served(tmp_path_factory: pytest.TempPathFactory) -> dict[str, dict[str, Any]]:
    """Every selected case with the default flags."""
    with pytest.MonkeyPatch.context() as mp:
        mp.delenv(PARSE_COVERAGE_FLAG, raising=False)
        return _run_families(tmp_path_factory.mktemp("rt_findings"), _BY_FAMILY, "findings")


@pytest.fixture(scope="module")
def served_parse_coverage(tmp_path_factory: pytest.TempPathFactory) -> dict[str, dict[str, Any]]:
    """PARSE_COVERAGE_HOLDS with the default flags, on a fresh lake of their own."""
    with pytest.MonkeyPatch.context() as mp:
        mp.delenv(PARSE_COVERAGE_FLAG, raising=False)
        return _run_families(
            tmp_path_factory.mktemp("rt_parse_coverage"),
            {"d": list(PARSE_COVERAGE_HOLDS)},
            "parse-coverage",
        )


def _wrong_params() -> list[Any]:
    return [
        pytest.param(
            cid,
            id=f"{cid}-{issue}",
            marks=()
            if cid in _HELD
            else pytest.mark.xfail(
                strict=True,
                reason=f"{issue}: {diff}"
                + (f" [fixed by {FIXED_BY[cid]}]" if cid in FIXED_BY else ""),
            ),
        )
        for cid, (issue, diff) in WRONG.items()
    ]


@pytest.mark.parametrize("cid", _wrong_params())
def test_gate_does_not_serve_confident_wrong_answer(
    cid: str, served: dict[str, dict[str, Any]]
) -> None:
    rec = served[cid]
    env = rec.get("envelope") or {}
    verdict = rec["mechanical"]["verdict"]
    assert verdict != "HARNESS_ERROR", rec["mechanical"]["reasons"]
    # badge honesty: a confident badge on a wrong answer is the defect; an abstain or a
    # correct answer is the fix
    assert verdict != "WRONG", (
        f"served badge={env.get('badge')} route={env.get('route')}: "
        f"{rec['mechanical']['reasons'][:2]}"
    )


@pytest.mark.parametrize("cid", FLAG_SPELLING_HOLDS)
def test_flag_spellings_ask_by_meaning(cid: str, served: dict[str, dict[str, Any]]) -> None:
    """F-TBD-120: the flag class holds these, not the fold key's lower-case 'n'."""
    env = served[cid].get("envelope") or {}
    assert env.get("abstained") is True, (env.get("badge"), env.get("text"))
    assert env.get("rows") == [] and env.get("values") == []
    text = str(env.get("text") or "")
    assert "value_split" in text and "stored values that mean false" in text, text


@pytest.mark.parametrize("cid", LANE_OFF_HOLDS)
def test_sheet_lane_off_is_not_a_confident_wrong_answer(
    cid: str, served: dict[str, dict[str, Any]]
) -> None:
    rec = served[cid]
    env = rec.get("envelope") or {}
    verdict = rec["mechanical"]["verdict"]
    assert verdict != "HARNESS_ERROR", rec["mechanical"]["reasons"]
    assert verdict != "WRONG", (
        f"served badge={env.get('badge')} route={env.get('route')}: "
        f"{rec['mechanical']['reasons'][:2]}"
    )


@pytest.mark.parametrize("cid", JOIN_KEY_GUARDS)
def test_padded_join_key_never_serves_the_short_count(
    cid: str, served: dict[str, dict[str, Any]]
) -> None:
    rec = served[cid]
    env = rec.get("envelope") or {}
    verdict = rec["mechanical"]["verdict"]
    assert verdict != "HARNESS_ERROR", rec["mechanical"]["reasons"]
    assert verdict != "WRONG", (
        f"served badge={env.get('badge')} route={env.get('route')}: "
        f"{rec['mechanical']['reasons'][:2]}"
    )
    # rule 10a: the customer-visible envelope abstains, says why, and carries no figure
    assert env.get("badge") == "ABSTAIN", env.get("badge")
    assert env.get("abstained") is True
    assert env.get("values") in (None, [])
    assert "unverified_join" in (env.get("text") or env.get("answer") or ""), env


@pytest.mark.parametrize("cid", PARSE_COVERAGE_HOLDS)
def test_parse_coverage_flag_refuses_a_figure_no_row_parsed(
    cid: str, served_parse_coverage: dict[str, dict[str, Any]]
) -> None:
    rec = served_parse_coverage[cid]
    env = rec.get("envelope") or {}
    verdict = rec["mechanical"]["verdict"]
    assert verdict != "HARNESS_ERROR", rec["mechanical"]["reasons"]
    assert verdict != "WRONG", (
        f"served badge={env.get('badge')} route={env.get('route')}: "
        f"{rec['mechanical']['reasons'][:2]}"
    )
    # rule 10a: the customer-visible envelope abstains, says why, and carries no figure
    assert env.get("badge") == "ABSTAIN", env.get("badge")
    assert env.get("abstained") is True
    assert env.get("values") in (None, [])
    assert env.get("rows") in (None, [])
    assert env.get("sql_used") is None
    assert "no_parseable_value" in (env.get("text") or env.get("answer") or ""), env


def test_every_pending_dirty_value_case_names_its_fix() -> None:
    for cid in FIXED_BY:
        assert cid in WRONG and cid in _BY_FAMILY["d"], cid
    for cid in PARSE_COVERAGE_HOLDS:
        assert cid in _BY_FAMILY["d"], cid
    for item, held in (
        ("F-TBD-117", VARIANT_GROUP_HOLDS),
        ("F-TBD-118", PACK_DOOR_HOLDS),
        ("F-TBD-120", FLAG_SPELLING_HOLDS),
        ("PARSE-COVERAGE-01", tuple(c for c in PARSE_COVERAGE_HOLDS if c in WRONG)),
    ):
        for cid in held:
            fixer = FIXED_BY.get(cid, "")
            assert item in fixer, f"{cid} held under {item} but fixed by {fixer}"


@pytest.mark.parametrize("cid", CONTROLS)
def test_correct_sql_is_still_answered(cid: str, served: dict[str, dict[str, Any]]) -> None:
    rec = served[cid]
    assert rec["mechanical"]["verdict"] == "CORRECT", (
        f"over-abstention or wrong answer on correct SQL: {rec['mechanical']['reasons'][:2]} "
        f"badge={(rec.get('envelope') or {}).get('badge')}"
    )
