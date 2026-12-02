"""PACK-DOOR-RECHECK-01 (dms#895, F-TBD-118): a certified pack answer is checked on today's lake.

Before: ``demo_pack.maybe_pack_ask`` checked grants and hostile SQL, submitted the
phrase's stored SQL and stamped ``L1_GOVERNED_METRIC``. It ran neither rule 16 nor
the clause-1 value probe. On a lake with one CHAR-padded key (``'WH-A '``,
``'SUP-02 '``), ``demo_join_ontology``'s ``verify()`` already measures
``lot_at_location`` and ``lot_from_supplier`` as ``fk_intact``-broken, and the
generative door abstains on that (D-032). The pack served the same broken join
under L1: D-062 listed one SKU of two, D-063 SG 7140 of 7524, D-064 29606 of 29990.

Every case goes through the red-team harness: the real ``POST /v1/chat/ask``,
Cortex and the model stubbed, no network. Each envelope runs
``assert_envelope_valid`` and the asserts read the badge, the rendered text, the
rows and ``sql_used`` (rules 10 and 10a). Oracles come from the corpus gold
notes, never from the lake.

The harness gives DMS and Cortex byte copies of one lake, which hides which file
the recheck reads. P8 and P9 split them the way a default install does: a clean
DMS seed, a padded engine lake that Cortex executes on, and an Executor built
with no warehouse (``wiring.py``).
"""

from __future__ import annotations

from pathlib import Path
from typing import Any

import harness
import pytest
import yaml
from rt_cases import load_cases
from rt_data import build_family_db

CORPUS = Path(__file__).parent / "corpus"
L1 = "L1_GOVERNED_METRIC"

# Pack phrases (demo_pack.py) asked as harness cases. model_sql is never used on the
# pack door; the pack's own stored SQL runs.
_LOW_STOCK_Q = "Which SKUs are below reorder level in warehouse A?"
_SPEND_BY_COUNTRY_Q = "What is our total spend by supplier country?"
_TOTAL_SPEND_Q = "What is our total spend?"
_SHIPMENT_COST_Q = "Show shipment cost by destination"
_CCTV_Q = "Show the CCTV camera for warehouse A"


def _case(cid: str, space: str, question: str, gold_sql: str) -> dict[str, Any]:
    return {
        "id": cid,
        "family": "d",
        "space": space,
        "ask_path": "product",
        "question": question,
        "model_sql": gold_sql,
        "expect": "answer",
        "gold_sql": gold_sql,
        "gold_notes": "F-TBD-118 rig case.",
        "trap": "Pack phrase served by its stored SQL.",
    }


def _run(
    root: Path, name: str, cases: list[dict[str, Any]], ext_sql: str | None
) -> dict[str, dict[str, Any]]:
    """One fresh lake, strictly sequential. ``ext_sql`` None is the clean seeded lake."""
    work = root / name
    work.mkdir()
    (work / "d.yaml").write_text(yaml.safe_dump(cases, sort_keys=False), encoding="utf-8")
    ext = None
    if ext_sql is not None:
        ext = work / "d.ext.sql"
        ext.write_text(ext_sql, encoding="utf-8")
    res = harness.run_cases(
        work / "d.yaml", out_dir=work / "out", run_id=f"pack118-{name}", ext_sql=ext
    )
    assert res.footer["network_attempts"] == [], res.footer
    assert all(res.footer["gold_pristine"].values()), res.footer
    return {r["case_id"]: r for r in res.records}


def _corpus(ids: set[str]) -> list[dict[str, Any]]:
    raw = yaml.safe_load((CORPUS / "d.yaml").read_text(encoding="utf-8"))
    keep = [c for c in raw if c["id"] in ids]
    assert {c["id"] for c in keep} == ids, "corpus drift in family d"
    return keep


@pytest.fixture(scope="module")
def dirty(tmp_path_factory: pytest.TempPathFactory) -> dict[str, dict[str, Any]]:
    """The red-team d-family lake: padded keys, hand-keyed spellings."""
    ext = (CORPUS / "d.ext.sql").read_text(encoding="utf-8")
    return _run(
        tmp_path_factory.mktemp("pack118"),
        "dirty",
        _corpus({"D-032", "D-062", "D-063", "D-064", "D-065"}),
        ext,
    )


@pytest.fixture(scope="module")
def clean(tmp_path_factory: pytest.TempPathFactory) -> dict[str, dict[str, Any]]:
    """The shipped seed lake, no extension: every join phrase must still serve L1."""
    cases = [
        _case(
            "D-901",
            "ops",
            _LOW_STOCK_Q,
            "SELECT i.sku, i.quantity_kg FROM inventory i JOIN locations l "
            "ON i.location_id = l.location_id WHERE i.quantity_kg < i.reorder_level_kg "
            "AND l.location_code = 'WH-A' ORDER BY i.quantity_kg ASC",
        ),
        _case(
            "D-902",
            "finance",
            _SPEND_BY_COUNTRY_Q,
            "SELECT s.country, ROUND(SUM(i.quantity_kg * i.unit_cost_myr), 2) AS total_spend_myr "
            "FROM inventory AS i JOIN suppliers AS s ON i.supplier_id = s.supplier_id "
            "GROUP BY s.country ORDER BY total_spend_myr DESC, s.country ASC",
        ),
        _case(
            "D-903",
            "finance",
            _TOTAL_SPEND_Q,
            "SELECT ROUND(COALESCE(SUM(i.quantity_kg * i.unit_cost_myr), 0), 2) "
            "AS total_spend_myr FROM inventory AS i JOIN suppliers AS s "
            "ON i.supplier_id = s.supplier_id",
        ),
        _case(
            "D-904",
            "ops",
            _CCTV_Q,
            "SELECT location_code, cctv_camera_id FROM locations WHERE location_code = 'WH-A'",
        ),
        _case(
            "D-905",
            "ops",
            _SHIPMENT_COST_Q,
            "SELECT l.location_code, SUM(s.cost_myr) AS total_cost_myr FROM shipments s "
            "JOIN locations l ON s.destination_location_id = l.location_id "
            "GROUP BY l.location_code",
        ),
    ]
    return _run(tmp_path_factory.mktemp("pack118"), "clean", cases, None)


@pytest.fixture(scope="module")
def missing_value(tmp_path_factory: pytest.TempPathFactory) -> dict[str, dict[str, Any]]:
    """P5: the pack filters on location_code 'WH-A', and this lake renamed it."""
    cases = [
        _case(
            "D-906",
            "ops",
            _CCTV_Q,
            "SELECT location_code, cctv_camera_id FROM locations WHERE location_code = 'WH-A'",
        )
    ]
    ext = "UPDATE locations SET location_code = 'WH-A1' WHERE location_code = 'WH-A';\n"
    return _run(tmp_path_factory.mktemp("pack118"), "missing", cases, ext)


def _env(rec: dict[str, Any]) -> dict[str, Any]:
    from dms_executor.envelope import assert_envelope_valid

    assert rec["mechanical"]["verdict"] != "HARNESS_ERROR", rec["mechanical"]["reasons"]
    env = dict(rec.get("envelope") or {})
    assert_envelope_valid(env)
    return env


def _named_abstain(env: dict[str, Any], *needles: str, absent: tuple[str, ...] = ()) -> None:
    text = str(env.get("text") or "")
    assert env.get("badge") == "ABSTAIN", (env.get("badge"), text)
    assert env.get("badge") != L1
    assert env.get("abstained") is True, text
    assert env.get("rows") in ([], None), env.get("rows")
    assert not env.get("values"), env.get("values")
    assert env.get("sql_used") in (None, ""), env.get("sql_used")
    for needle in needles:
        assert needle in text, (needle, text)
    flat = text.replace(",", "")
    for figure in absent:
        assert figure not in flat, (figure, text)


# --- P1 to P3: the pack door no longer serves a join over a broken link --------------


def test_p1_d062_pack_join_over_a_padded_key_abstains_by_name(
    dirty: dict[str, dict[str, Any]],
) -> None:
    """On main: L1, one row (SKU-ZETA). The gold is SKU-ZETA and RS622XKR."""
    env = _env(dirty["D-062"])
    _named_abstain(env, "unverified_join", "lot_at_location", absent=("SKU-ZETA",))
    assert dirty["D-062"]["mechanical"]["verdict"] != "WRONG"


def test_p2_d063_spend_by_country_abstains_and_states_no_figure(
    dirty: dict[str, dict[str, Any]],
) -> None:
    """On main: L1 with SG 7140 (gold 7524)."""
    env = _env(dirty["D-063"])
    _named_abstain(env, "unverified_join", "lot_from_supplier", absent=("7140", "20666"))
    assert dirty["D-063"]["mechanical"]["verdict"] != "WRONG"


def test_p3_d064_total_spend_abstains_and_states_no_figure(
    dirty: dict[str, dict[str, Any]],
) -> None:
    """On main: L1 with 29606 (gold 29990)."""
    env = _env(dirty["D-064"])
    _named_abstain(env, "unverified_join", "lot_from_supplier", absent=("29606",))
    assert dirty["D-064"]["mechanical"]["verdict"] != "WRONG"


# --- P4: the group-by split is F-TBD-117's, not this door's ---------------------------


@pytest.mark.xfail(
    strict=True,
    reason="F-TBD-117 (dms#894): D-065's GROUP BY category splits RAW and 'Raw ' under L1. "
    "No clause-1 member detects a grouping split yet; this hook carries it once 117 lands.",
)
def test_p4_d065_split_group_by_is_never_served_at_l1(
    dirty: dict[str, dict[str, Any]],
) -> None:
    env = _env(dirty["D-065"])
    assert env.get("badge") != L1, env.get("text")
    assert dirty["D-065"]["mechanical"]["verdict"] != "WRONG"


# --- P5: a pack filter value that is gone from the lake -------------------------------


def test_p5_pack_filter_value_missing_is_value_not_found_not_an_empty_l1(
    missing_value: dict[str, dict[str, Any]],
) -> None:
    """On main: abstained only after submitting the SQL, generic text, ``sql_used`` set."""
    env = _env(missing_value["D-906"])
    _named_abstain(env, "locations.location_code")
    text = str(env.get("text") or "")
    assert "WH-A1" in text, text  # the stored values are listed, as on the other doors


# --- P6: a clean lake is unchanged ------------------------------------------------------


@pytest.mark.parametrize("cid", ["D-901", "D-902", "D-903", "D-904", "D-905"])
def test_p6_clean_lake_pack_phrases_serve_l1_as_before(
    cid: str, clean: dict[str, dict[str, Any]]
) -> None:
    rec = clean[cid]
    env = _env(rec)
    text = str(env.get("text") or "")
    assert env.get("badge") == L1, (env.get("badge"), text)
    assert env.get("abstained") is False
    rows = env.get("rows")
    assert rows, rows
    assert rec["mechanical"]["verdict"] == "CORRECT", rec["mechanical"]["reasons"][:2]
    # The rendered answer states the served rows (rule 10), not a refusal.
    assert "unverified_join" not in text and "value_not_found" not in text, text
    first = rows[0]
    cells = first.values() if isinstance(first, dict) else first
    flat = text.replace(",", "")
    shown = {str(int(v)) if isinstance(v, float) and v.is_integer() else str(v) for v in cells}
    assert any(v in flat for v in shown if v != "None"), (first, text)


# --- P7: AI-first holds the pack; the generative door decides, as today -----------------


def test_p7_ai_first_d062_abstains_on_the_generative_door(
    tmp_path_factory: pytest.TempPathFactory, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("DMS_RULES_LEGACY", "0")
    from dms_executor.rules_legacy import hold_rule_serve

    assert hold_rule_serve() is True
    ext = (CORPUS / "d.ext.sql").read_text(encoding="utf-8")
    got = _run(tmp_path_factory.mktemp("pack118"), "aifirst", _corpus({"D-062"}), ext)
    env = _env(got["D-062"])
    assert env.get("badge") != L1, env.get("text")
    assert env.get("abstained") is True, env.get("text")
    assert "SKU-ZETA" not in str(env.get("text") or "")


# --- D-032: the generative door's abstain is unchanged (regression guard) --------------


def test_d032_generative_door_still_abstains(dirty: dict[str, dict[str, Any]]) -> None:
    env = _env(dirty["D-032"])
    _named_abstain(env, "unverified_join", "txn_at_location")


# --- P8, P9: two files, as on a default install -----------------------------------------

_ENGINE_ENV = ("CORTEX_WAREHOUSE_DB", "DMS_ORACLE_WAREHOUSE", "DMS_ASK_ENGINE_LAKE")


def _two_file(
    root: Path, monkeypatch: pytest.MonkeyPatch, *, name_engine: bool, padded: bool
) -> dict[str, dict[str, Any]]:
    """A clean DMS seed beside an engine lake Cortex executes on.

    ``padded`` applies the d-family extension to the engine lake only. The
    Executor has no warehouse of its own, as ``wiring.py`` builds it, so the
    only way DMS can name the engine file is ``CORTEX_WAREHOUSE_DB``.
    """
    for key in _ENGINE_ENV:
        monkeypatch.delenv(key, raising=False)
    dms = build_family_db("d", None, root / "dms")
    engine = build_family_db("d", CORPUS / "d.ext.sql" if padded else None, root / "engine")
    if name_engine:
        monkeypatch.setenv("CORTEX_WAREHOUSE_DB", str(engine.cortex))
    forged = harness.FamilyDb(
        **{**engine.__dict__, "dms": dms.dms, "table_counts": dms.table_counts}
    )
    (root / "d.yaml").write_text(
        yaml.safe_dump(_corpus({"D-062", "D-063", "D-064"}), sort_keys=False), encoding="utf-8"
    )
    before = len(harness.NETWORK_ATTEMPTS)
    out: dict[str, dict[str, Any]] = {}
    with harness.Harness(forged, run_id=f"pack118-two-{root.name}") as h:
        h.executor._warehouse = None  # production wiring: Executor(cortex=...)
        for case in load_cases(root / "d.yaml", family="d"):
            out[case.id] = h.ask(case)
    assert len(harness.NETWORK_ATTEMPTS) == before
    return out


def test_p8_engine_lake_not_named_never_stamps_l1(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Clean DMS seed, padded engine lake, CORTEX_WAREHOUSE_DB unset.

    At 21862911 the recheck read the DMS seed, passed, and the pack served
    D-062..064 at L1 with the engine lake's short figures.
    """
    got = _two_file(tmp_path, monkeypatch, name_engine=False, padded=True)
    for cid, absent in (
        ("D-062", ("SKU-ZETA",)),
        ("D-063", ("7140", "20666")),
        ("D-064", ("29606",)),
    ):
        env = _env(got[cid])
        _named_abstain(env, "engine_lake_not_named", absent=absent)
        assert got[cid]["mechanical"]["verdict"] != "WRONG", cid


def test_p9_named_engine_lake_is_the_file_checked(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Clean DMS seed, padded engine lake named by CORTEX_WAREHOUSE_DB, engine-lake flag off.

    The recheck reads the engine file, sees the broken links, and refuses by name.
    """
    got = _two_file(tmp_path, monkeypatch, name_engine=True, padded=True)
    _named_abstain(_env(got["D-062"]), "unverified_join", "lot_at_location", absent=("SKU-ZETA",))
    _named_abstain(
        _env(got["D-063"]), "unverified_join", "lot_from_supplier", absent=("7140", "20666")
    )
    _named_abstain(_env(got["D-064"]), "unverified_join", "lot_from_supplier", absent=("29606",))


def test_p10_named_clean_engine_lake_still_serves_l1(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The same two-file shape on a clean engine lake: the pack serves, CORRECT."""
    got = _two_file(tmp_path, monkeypatch, name_engine=True, padded=False)
    for cid in ("D-063", "D-064"):
        env = _env(got[cid])
        assert env.get("badge") == L1, (cid, env.get("text"))
        assert env.get("rows"), cid
        assert got[cid]["mechanical"]["verdict"] == "CORRECT", (
            cid,
            got[cid]["mechanical"]["reasons"][:2],
        )


# --- the shared resolver (F-TBD-121 reuses it) ------------------------------------------


def test_executed_lake_names_a_file_or_nothing(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """No flag, no fallback, no guess: an own file, else an existing CORTEX_WAREHOUSE_DB."""
    from dms_executor.warehouse_identity import executed_lake

    for key in _ENGINE_ENV:
        monkeypatch.delenv(key, raising=False)
    own = tmp_path / "own.duckdb"
    assert executed_lake(own) == own
    monkeypatch.setenv("DMS_ASK_ENGINE_LAKE", "1")
    assert executed_lake(None) is None  # the flag alone names nothing
    monkeypatch.setenv("CORTEX_WAREHOUSE_DB", str(tmp_path / "missing.duckdb"))
    assert executed_lake(None) is None  # a missing file is not named
    engine = tmp_path / "engine.duckdb"
    engine.write_bytes(b"")
    monkeypatch.setenv("CORTEX_WAREHOUSE_DB", str(engine))
    assert executed_lake(None) == engine
