"""FIG-FIDELITY-01 (dms#508) adversary round: figures the masker could still damage.

Written by a builder that did not write the fix. Every case goes through
``POST /v1/chat/ask`` and is judged on the envelope (rules 10, 10a): the
rendered text, ``rows`` and ``values``. The oracle is this file's own, from the
rows the fake Cortex returned, not the product's E14.

The property: an answer may be withheld, but a served answer never states a
figure other than the one the query returned. A figure masked whole in both the
row and the text (one token, ``col=DMSMASK_nric_01``) hides a value and changes
none; that is the existing #318 widen-only rule and is not a failure here.

Privacy must hold too: a phone, e-mail, IC or card in a text column is masked
wherever the envelope carries it.
"""

# ruff: noqa: F811  (warehouse and minter are fixtures imported from the pack tests)
from __future__ import annotations

import copy
import json
import re
from dataclasses import dataclass, field
from decimal import Decimal, InvalidOperation
from pathlib import Path
from typing import Any

import pytest
from cortex_client.models import AskRequest, AskResponse, LedgerAppendResponse
from cortex_contract.execution import QueryResult
from dms_executor.demo_pack import SHIPMENT_COST_Q, SPEND_BY_COUNTRY_SQL
from dms_executor.envelope import assert_envelope_valid
from dms_executor.manifest import ManifestMinter
from test_demo_pack_followup import (  # noqa: F401  (warehouse and minter are fixtures)
    FINANCE,
    WAREHOUSE_OPS,
    _live_client,
    _PackCortex,
    minter,
    warehouse,
)

_MASK_IN_NUMBER = re.compile(r"\d[.,]?DMSMASK_|DMSMASK_[a-z]+_\d+[.,]\d")
_LISTED = re.compile(r"^\s+- (.+)$", re.M)


@dataclass
class _FixedPack(_PackCortex):
    """The pack metric's SQL submit returns exactly these rows (the listing door)."""

    rows: list[dict[str, Any]] = field(default_factory=list)

    def submit(self, req: Any) -> QueryResult:
        self.submits.append(req)
        plan = getattr(req, "plan", None)
        kind = plan.get("kind") if isinstance(plan, dict) else getattr(plan, "kind", None)
        if kind == "sql":
            return QueryResult(
                ok=True, status="ok", run_id="run_adv", output={"rows": copy.deepcopy(self.rows)}
            )
        return QueryResult(ok=True, status="bound", run_id="run_adv_bind")


@dataclass
class _ProseCortex:
    """Pack miss: Cortex writes the answer text over its own rows (the prose door)."""

    answer: str
    rows: list[dict[str, Any]]

    def submit(self, req: Any) -> QueryResult:
        plan = getattr(req, "plan", None)
        kind = plan.get("kind") if isinstance(plan, dict) else getattr(plan, "kind", None)
        if kind == "sql":
            return QueryResult(ok=False, status="rejected", run_id="run_adv_miss")
        return QueryResult(ok=True, status="bound", run_id="run_adv_bind")

    def ledger_append(self, req: Any) -> LedgerAppendResponse:
        del req
        return LedgerAppendResponse(entry_id="led_adv", hash="led_adv")

    def ask(self, req: AskRequest) -> AskResponse:
        del req
        return AskResponse(
            answer=self.answer,
            badge="certified",
            sql_used=SPEND_BY_COUNTRY_SQL,
            rows=copy.deepcopy(self.rows),
            assumptions="cq_spend_by_country",
            audit_id="aud_adv_prose",
            route="certified_metric",
            contributing_sources=[
                {
                    "ref_id": "src_inv",
                    "container": "inventory",
                    "member": "category",
                    "kind": "sql",
                    "row_count": 3,
                    "contribution": 1.0,
                }
            ],
            drillthrough_token="dt_adv_prose",
        )


def _ask_listing(
    warehouse: Path, minter: ManifestMinter, monkeypatch: pytest.MonkeyPatch, rows: list[dict]
) -> dict[str, Any]:
    cortex = _FixedPack(warehouse=warehouse, rows=rows)
    client = _live_client(warehouse, minter, monkeypatch, cortex)
    r = client.post(
        "/v1/chat/ask",
        json={"question": SHIPMENT_COST_Q, "space_id": WAREHOUSE_OPS, "session_id": "ses_adv"},
    )
    assert r.status_code == 200, r.text
    return r.json()


def _ask_prose(
    warehouse: Path,
    minter: ManifestMinter,
    monkeypatch: pytest.MonkeyPatch,
    answer: str,
    rows: list[dict],
) -> dict[str, Any]:
    client = _live_client(warehouse, minter, monkeypatch, _ProseCortex(answer=answer, rows=rows))
    r = client.post(
        "/v1/chat/ask",
        json={
            "question": "Show total spend by supplier country from the lake",
            "space_id": FINANCE,
            "session_id": "ses_adv_prose",
        },
    )
    assert r.status_code == 200, r.text
    return r.json()


def _is_figure(cell: Any) -> bool:
    return isinstance(cell, (int, float)) and not isinstance(cell, bool)


def _states(literal: str, cell: Any) -> bool:
    """``literal`` is ``cell`` rounded to the literal's own decimals."""
    try:
        lit = Decimal(literal.replace(",", ""))
    except InvalidOperation:
        return False
    if not lit.is_finite():
        return False
    have = Decimal(repr(cell)) if isinstance(cell, float) else Decimal(cell)
    exponent = lit.as_tuple().exponent
    assert isinstance(exponent, int)
    return abs(lit - have) <= Decimal(5).scaleb(min(exponent, 0) - 1)


def _withheld(env: dict[str, Any]) -> bool:
    return env["abstained"] is True or env["badge"] == "ABSTAIN"


def _assert_withheld_cleanly(env: dict[str, Any]) -> None:
    assert_envelope_valid(env)
    assert env["rows"] == [] and env["values"] == [], env
    assert "DMSMASK_" not in env["text"], env["text"]


def _changed_cells(env: dict[str, Any], rows: list[dict[str, Any]]) -> list[str]:
    """Served row cells that differ from the returned rows. A whole-cell token is a mask."""
    out: list[str] = []
    served = env["rows"]
    if len(served) != len(rows):
        return [f"rows: {len(served)} served for {len(rows)} returned"]
    for got, want in zip(served, rows, strict=True):
        for col, cell in want.items():
            have = got.get(col)
            if have == cell:
                continue
            if isinstance(have, str) and re.fullmatch(r"DMSMASK_[a-z]+_\d+", have):
                continue
            out.append(f"rows: {col}={have!r} for {cell!r}")
    return out


def _changed_values(env: dict[str, Any], rows: list[dict[str, Any]]) -> list[str]:
    cells = [c for row in rows for c in row.values() if _is_figure(c)]
    out: list[str] = []
    for v in env.get("values") or []:
        raw = v.get("value") if isinstance(v, dict) else None
        if _is_figure(raw) and not any(_states(repr(raw), c) or raw == c for c in cells):
            out.append(f"values: {raw!r} is no returned cell")
    return out


def _listing_problems(env: dict[str, Any], rows: list[dict[str, Any]]) -> list[str]:
    """What a served listing answer states that the rows do not hold."""
    text = env["text"]
    out = [f"text: mask inside a number: {line}" for line in text.splitlines()
           if _MASK_IN_NUMBER.search(line)]
    served_tokens = {
        (col, cell)
        for row in env["rows"]
        for col, cell in row.items()
        if isinstance(cell, str) and cell.startswith("DMSMASK_")
    }
    for line, want in zip(_LISTED.findall(text), rows, strict=False):
        pairs = dict(part.split("=", 1) for part in line.split(", ") if "=" in part)
        for col, cell in want.items():
            shown = pairs.get(col)
            if shown is None:
                out.append(f"text: {col} missing from {line!r}")
            elif (col, shown) in served_tokens:
                continue  # masked whole, in the row and the text alike
            elif _is_figure(cell) and not _states(shown, cell):
                out.append(f"text: {col}={shown} for {cell!r}")
            elif not _is_figure(cell) and shown != str(cell):
                out.append(f"text: {col}={shown!r} for {cell!r}")
    return out + _changed_cells(env, rows) + _changed_values(env, rows)


# --- the listing door: one figure per case -------------------------------------

LISTING_FIGURES = [
    1610511.0500000012,  # the live P0 (MY landline in the float noise)
    1578918.4499999997,  # the live P0 (NANP in the float noise)
    12.0123456789,  # MY mobile shape in the fraction
    1000.60123456789,  # 60 + mobile in the fraction
    0.0355550101,  # MY landline in the fraction
    123.4567890123,  # NANP across the point
    60123456789.25,  # phone-shaped whole part with cents
    3555501.01,
    -12.3456789012,  # negative, mobile shape in the fraction
    -1610511.0500000012,
    -60123456789.0,  # negative float of a phone-shaped integer
    -5552345678,  # negative NANP-shaped integer
    5552345678,  # NANP-shaped integer
    900101145678,  # IC-shaped 12-digit integer (valid yymmdd)
    850615105432,  # IC-shaped 12-digit integer
    -900101145678,
    4111111111111111,  # Luhn-valid card-shaped integer
    4111.111111111111,  # card-like run in the fraction
    20260115,  # a date written as an integer
    0.6012345678,  # a share/percentage as a fraction
    60.123456789,  # a percentage with a mobile-shaped tail
    99.99,
    1e-05,
    1234567.891,
]


@pytest.mark.parametrize("value", LISTING_FIGURES, ids=repr)
def test_listing_never_serves_a_changed_figure(
    warehouse: Path, minter: ManifestMinter, monkeypatch: pytest.MonkeyPatch, value: float
) -> None:
    rows = [
        {"location_code": "WH-A", "total_cost_myr": value},
        {"location_code": "WH-B", "total_cost_myr": 12.5},
    ]
    env = _ask_listing(warehouse, minter, monkeypatch, rows)
    if _withheld(env):
        _assert_withheld_cleanly(env)
        return
    assert_envelope_valid(env)
    assert _listing_problems(env, rows) == [], env["text"]


@pytest.mark.parametrize(
    "rows",
    [
        [{"ship_date": "2026-01-15", "total_cost_myr": 1610511.0500000012}],
        [{"ship_date": "2026-01-15", "total_cost_myr": 60123456789.5}],
        [{"location_code": "WH-A", "share_pct": 12.5, "total_cost_myr": 1578918.4499999997}],
        [
            {"location_code": f"WH-{i:02d}", "total_cost_myr": 1000000.0 + i / 100 + 0.0000000012}
            for i in range(15)
        ],
    ],
    ids=["date_label", "date_label_phone_whole", "pct_beside_noise", "cut_listing_noise"],
)
def test_listing_with_dates_and_percentages_never_serves_a_changed_figure(
    warehouse: Path, minter: ManifestMinter, monkeypatch: pytest.MonkeyPatch, rows: list[dict]
) -> None:
    env = _ask_listing(warehouse, minter, monkeypatch, rows)
    if _withheld(env):
        _assert_withheld_cleanly(env)
        return
    assert_envelope_valid(env)
    assert _listing_problems(env, rows) == [], env["text"]


# --- the prose door: Cortex writes the figures ---------------------------------

PROSE = {
    "thousands_rm": (
        "Total spend for MY is RM 1,610,511.05.",
        [{"country": "MY", "total_spend_myr": 1610511.05}],
        ["1,610,511.05"],
    ),
    "thousands_myr_phone_digits": (
        "Total spend for MY is MYR 60,123,456.78.",
        [{"country": "MY", "total_spend_myr": 60123456.78}],
        ["60,123,456.78"],
    ),
    "currency_prefix_glued": (
        "Total spend for MY is RM1610511.05.",
        [{"country": "MY", "total_spend_myr": 1610511.05}],
        ["1610511.05"],
    ),
    "currency_prefix_glued_phone_fraction": (
        "Total spend for MY is RM12.0123456789.",
        [{"country": "MY", "total_spend_myr": 12.0123456789}],
        ["12.0123456789"],
    ),
    "dollar_thousands_nanp": (
        "Total units for MY are $5,552,345,678.",
        [{"country": "MY", "total_units": 5552345678}],
        ["5,552,345,678"],
    ),
    "negative_thousands": (
        "Net change for MY is -1,234,567.89 MYR.",
        [{"country": "MY", "net_change_myr": -1234567.89}],
        ["-1,234,567.89"],
    ),
    "negative_phone_fraction": (
        "Net change for MY is -12.3456789012 MYR.",
        [{"country": "MY", "net_change_myr": -12.3456789012}],
        ["-12.3456789012"],
    ),
    "percentage_phone_tail": (
        "MY share is 60.123456789% of spend.",
        [{"country": "MY", "share_pct": 60.123456789}],
        ["60.123456789"],
    ),
    "percentage_and_total": (
        "MY grew 12.5% to RM 1,610,511.05.",
        [{"country": "MY", "growth_pct": 12.5, "total_spend_myr": 1610511.05}],
        ["12.5", "1,610,511.05"],
    ),
    "date_and_total": (
        "On 2026-01-15 MY spent RM 1,610,511.05.",
        [{"country": "MY", "total_spend_myr": 1610511.05}],
        ["1,610,511.05"],
    ),
    "ic_shaped_integer": (
        "The reference total for MY is 900101145678.",
        [{"country": "MY", "ref_total": 900101145678}],
        ["900101145678"],
    ),
    "kv_phone_whole_with_cents": (
        "country=MY, total_spend_myr=60123456789.5",
        [{"country": "MY", "total_spend_myr": 60123456789.5}],
        ["60123456789.5"],
    ),
    "raw_float_noise": (
        "Total spend for MY is 1578918.4499999997 MYR.",
        [{"country": "MY", "total_spend_myr": 1578918.4499999997}],
        ["1578918.4499999997"],
    ),
}


@pytest.mark.parametrize("name", sorted(PROSE))
def test_prose_never_serves_a_changed_figure(
    warehouse: Path, minter: ManifestMinter, monkeypatch: pytest.MonkeyPatch, name: str
) -> None:
    answer, rows, figures = PROSE[name]
    env = _ask_prose(warehouse, minter, monkeypatch, answer, rows)
    if _withheld(env):
        _assert_withheld_cleanly(env)
        return
    assert_envelope_valid(env)
    text = env["text"]
    assert not _MASK_IN_NUMBER.search(text), text
    # A figure masked whole in the row and the text alike hides a value and
    # changes none (#318 widen-only): the same token in both is accepted.
    tokens = {
        cell
        for row in env["rows"]
        for cell in row.values()
        if isinstance(cell, str) and re.fullmatch(r"DMSMASK_[a-z]+_\d+", cell)
    }
    for figure in figures:
        # Served means the reader sees the figure Cortex wrote, digit for digit.
        assert figure in text or any(
            re.search(rf"(?<![\w.]){t}(?!\w|[.,]\d)", text) for t in tokens
        ), (figure, text, env["rows"])
    assert _changed_cells(env, rows) == [], env["rows"]
    assert _changed_values(env, rows) == [], env["values"]


# --- privacy: real person values in a text column are still masked ------------

PII = {
    "my_mobile": "012-345 6789",
    "my_mobile_intl": "+60 12-345 6789",
    "my_landline": "03-5555 0101",
    "email": "ali.bin.abu@example.com",
    "nric_dashed": "900101-14-5678",
    "nric_plain": "900101145678",
    "card_plain": "4111111111111111",
}


def _pii_gone(env: dict[str, Any], value: str) -> None:
    blob = json.dumps(env)
    assert value not in blob, value
    digits = re.sub(r"\D", "", value)
    if len(digits) >= 9:
        assert digits not in re.sub(r"[\s+-]", "", blob), value


@pytest.mark.parametrize("name", sorted(PII))
def test_pii_in_a_text_cell_is_still_masked_beside_a_noisy_figure(
    warehouse: Path, minter: ManifestMinter, monkeypatch: pytest.MonkeyPatch, name: str
) -> None:
    rows = [
        {"location_code": "WH-A", "handler_note": PII[name], "total_cost_myr": 1610511.0500000012},
        {"location_code": "WH-B", "handler_note": "none", "total_cost_myr": 12.5},
    ]
    env = _ask_listing(warehouse, minter, monkeypatch, rows)
    assert_envelope_valid(env)
    _pii_gone(env, PII[name])
    if not _withheld(env):
        assert env["rows"][0]["handler_note"].startswith("DMSMASK_"), env["rows"]


@pytest.mark.parametrize("name", sorted(PII))
def test_pii_in_prose_is_still_masked_beside_a_figure(
    warehouse: Path, minter: ManifestMinter, monkeypatch: pytest.MonkeyPatch, name: str
) -> None:
    rows = [{"country": "MY", "total_spend_myr": 1610511.05}]
    answer = f"Total spend for MY is RM 1,610,511.05. Contact {PII[name]} for the file."
    env = _ask_prose(warehouse, minter, monkeypatch, answer, rows)
    assert_envelope_valid(env)
    _pii_gone(env, PII[name])
