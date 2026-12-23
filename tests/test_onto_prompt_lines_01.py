"""ONTO-BUILD: what a steward approved reaches the plain-path prompt.

Each approved item used to render as ``name: description``: a measure lost its
formula and table, a link its join columns, a grain alias the table it means,
and the 24-line cap dropped whatever came after the objects and links.
"""

from __future__ import annotations

from dms_executor.plain_path import _ontology_text, system_prompt

SALES, SHOPS = "bronze.public_sales", "bronze.public_shops"


def _item(kind: str, **payload: object) -> dict[str, object]:
    return {"kind": kind, "payload": payload, "status": "approved"}


def _objects(n: int) -> list[dict[str, object]]:
    return [
        _item("object", name=f"bronze.t{i}", relation=f"bronze.t{i}", key=["id"],
              description=f"Thing {i}: one row per thing")
        for i in range(n)
    ]


MEASURE = _item(
    "measure", name="net_takings", grain=SALES, expression="SUM(gross - tax)",
    unit="MYR", description="Takings after tax",
)
LINK = _item(
    "link", name="ai:x", from_object=SALES, from_columns=["shop_no"],
    to_object=SHOPS, to_columns=["shop_id"], one_to_one=False,
)
ALIAS = _item("grain", name="outlet", object=SHOPS)


def test_a_measure_keeps_its_formula_table_and_unit_past_many_objects() -> None:
    tables = [SALES, SHOPS, *[f"bronze.t{i}" for i in range(30)]]
    text = _ontology_text("s", tables, [*_objects(30), LINK, MEASURE, ALIAS])
    assert "SUM(gross - tax)" in text
    assert SALES in text and "MYR" in text and "Takings after tax" in text
    assert f"{SALES}.shop_no -> {SHOPS}.shop_id" in text
    assert f"outlet: another name for {SHOPS}" in text


def test_an_item_about_a_table_this_space_cannot_read_is_not_shown() -> None:
    text = _ontology_text("s", [SHOPS], [MEASURE, LINK, ALIAS])
    assert "net_takings" not in text and "public_sales" not in text
    assert "outlet" in text


def test_a_link_through_business_names_shows_the_tables() -> None:
    named = [
        _item("object", name="Sale", relation=SALES, key=["id"], description=""),
        _item("object", name="Shop", relation=SHOPS, key=["shop_id"], description=""),
        _item("link", name="fk", from_object="Sale", from_columns=["shop_no"],
              to_object="Shop", to_columns=["shop_id"]),
    ]
    assert f"{SALES}.shop_no -> {SHOPS}.shop_id" in _ontology_text("s", [SALES, SHOPS], named)


def test_what_does_not_fit_is_named_and_measures_stay() -> None:
    tables = [SALES, *[f"bronze.t{i}" for i in range(400)]]
    text = _ontology_text("s", tables, [*_objects(400), MEASURE])
    assert "SUM(gross - tax)" in text
    assert "left out for length" in text
    assert len(text) < 9000


def test_a_measure_whose_unit_is_stored_per_row_says_so() -> None:
    measure = _item(
        "measure", name="stock", grain=SALES, expression="SUM(qty)",
        unit_column=f"{SHOPS}.base_uom", description="Stock held",
    )
    text = _ontology_text("s", [SALES, SHOPS], [measure])
    assert f"unit is stored per row in {SHOPS}.base_uom" in text
    assert "never add across units" in text


def test_the_system_prompt_keeps_units_and_currencies_apart() -> None:
    text = system_prompt()
    assert "Never add different units or currencies into one figure" in text
