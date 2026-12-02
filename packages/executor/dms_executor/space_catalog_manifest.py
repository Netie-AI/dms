"""Space catalog on the session manifest (FDE-CORTEX-SPACE-CATALOG-01).

``DMS_SPACE_CATALOG`` defaults off. Off, nothing here is attached and the
signed manifest bytes stay the ones ``canonical_manifest_bytes`` already
produces.

On, a non-demo Space's bind carries ``space_catalog`` and
``space_catalog_sig`` on the manifest JSON. Neither key is a field of the
signed manifest: both stay off ``model_dump``, so
``canonical_manifest_bytes`` is unchanged. The catalog signature is Ed25519
over :func:`canonical_space_catalog_bytes`, the same issuer key and unpadded
base64url scheme as the manifest signature (contract 1.12.0, Cortex
``46a7f2b``). Cortex ignores the catalog when that signature does not
verify. The demo Space sends neither key.

Agreed shape (objects, links, measures, definitions, granted tables):

    space_catalog = {
        "objects": [{"name", "relation", "key"}],
        "links": [{
            "name", "from_object", "from_columns",
            "to_object", "to_columns", "cardinality",
        }],
        "measures": [{"name", "grain", "expression", "description"}],
        "definitions": [{"name", "grain", "text"}],
        "granted_tables": [str],
    }

``definitions[].text`` is the measure expression. An empty ``measures`` list
means the Space has no approved measure. Cortex then returns
``space_catalog_handoff = "generative"`` instead of a chooser reconfirm, and
DMS continues the generative path. A miss is a typed reconfirm that names
only this Space's tables and measures.
"""

from __future__ import annotations

import json
import logging
import os
from collections.abc import Mapping, Sequence
from typing import Any

from dms_executor.demo_grants import is_demo_space
from dms_executor.ontology import Ontology

_LOG = logging.getLogger(__name__)

SPACE_CATALOG_ENV = "DMS_SPACE_CATALOG"
SPACE_CATALOG_FIELD = "space_catalog"
HANDOFF_FIELD = "space_catalog_handoff"
HANDOFF_GENERATIVE = "generative"
#: Private attrs on the contract Manifest. Not model fields, so both are
#: absent from ``model_dump`` and from ``canonical_manifest_bytes``.
_ATTR = "_dms_space_catalog"
_SIG_ATTR = "_dms_space_catalog_sig"
SPACE_CATALOG_SIG_FIELD = "space_catalog_sig"

_ASCII_LOWER = str.maketrans(
    "ABCDEFGHIJKLMNOPQRSTUVWXYZ",
    "abcdefghijklmnopqrstuvwxyz",
)


def space_catalog_enabled(env: Mapping[str, str] | None = None) -> bool:
    """True only when ``DMS_SPACE_CATALOG`` is exactly ``1``."""
    source = os.environ if env is None else env
    return str(source.get(SPACE_CATALOG_ENV, "")).strip() == "1"


def _fold(name: object) -> str:
    return str(name or "").strip().translate(_ASCII_LOWER)


def load_space_catalog_ontology(space_id: str | None) -> Ontology | None:
    """The Space's stored ontology, or None when it has none or cannot be read.

    A read failure is logged by class and becomes an empty catalog. The ask
    still sends the granted tables, and it does not fall back to the demo
    ontology.
    """
    if not space_id or is_demo_space(space_id):
        return None
    try:
        from dms_executor.ontology import onto_from_data_enabled, onto_one_view_enabled
        from dms_executor.space_ontology import load_space_ontology

        if not onto_from_data_enabled():
            return load_space_ontology(space_id)
        # F-TBD-79: the ontology the ask path reads (``live_ask``): the
        # steward-approved items for this Space, laid over the derived base
        # when one view is on. The derived catalog alone has no approved
        # draft measures, so a confirmed Space read "no approved measure".
        from dms_core.control_plane.onto_data import use_ask_space

        from dms_executor.ontology import Ontology

        base = load_space_ontology(space_id) if onto_one_view_enabled() else None
        with use_ask_space(space_id):
            onto = Ontology.from_store(base=base)
        return onto if onto.objects else None
    except Exception as exc:  # noqa: BLE001 - named in the log, catalog stays empty
        _LOG.warning("space_catalog_ontology_unreadable %s", type(exc).__name__)
        return None


def session_space_catalog(
    onto: Ontology | None,
    granted_tables: Sequence[str],
) -> dict[str, Any]:
    """Approved objects, links, measures, definitions, and granted tables.

    An object is included only when its name or relation is a granted table.
    Links and measures are included only when both ends, or the grain, were
    included. Nothing is added from the demo ontology.
    """
    by_fold: dict[str, str] = {}
    for raw in granted_tables:
        text = str(raw or "").strip()
        if text:
            by_fold.setdefault(_fold(text), text)
    granted_list = [by_fold[key] for key in sorted(by_fold)]
    granted_fold = set(by_fold)
    objects: list[dict[str, Any]] = []
    if onto is not None:
        for _name, obj in sorted(onto.objects.items(), key=lambda kv: _fold(kv[0])):
            if _fold(obj.name) not in granted_fold and _fold(obj.relation) not in granted_fold:
                continue
            objects.append(
                {
                    "name": obj.name,
                    "relation": obj.relation,
                    "key": list(obj.key),
                }
            )
    object_names = {item["name"] for item in objects}
    links: list[dict[str, Any]] = []
    measures: list[dict[str, Any]] = []
    definitions: list[dict[str, Any]] = []
    if onto is not None:
        for _name, link in sorted(onto.links.items(), key=lambda kv: _fold(kv[0])):
            if link.from_object not in object_names or link.to_object not in object_names:
                continue
            links.append(
                {
                    "name": link.name,
                    "from_object": link.from_object,
                    "from_columns": list(link.from_columns),
                    "to_object": link.to_object,
                    "to_columns": list(link.to_columns),
                    "cardinality": link.cardinality,
                }
            )
        for _name, measure in sorted(onto.measures.items(), key=lambda kv: _fold(kv[0])):
            if measure.grain not in object_names:
                continue
            measures.append(
                {
                    "name": measure.name,
                    "grain": measure.grain,
                    "expression": measure.expression,
                    "description": measure.description,
                }
            )
            text = measure.expression.strip() or measure.description.strip()
            definitions.append(
                {
                    "name": measure.name,
                    "grain": measure.grain,
                    "text": text,
                }
            )
    return {
        "objects": objects,
        "links": links,
        "measures": measures,
        "definitions": definitions,
        "granted_tables": granted_list,
    }


def _prune(value: Any) -> Any:
    """Drop nulls, empty arrays, and empty objects. Empty strings stay.

    Same rule as ``cortex_contract.execution._prune`` in contract 1.12.0.
    """
    if isinstance(value, Mapping):
        pruned = {key: _prune(item) for key, item in value.items()}
        return {
            key: item
            for key, item in pruned.items()
            if item is not None and item != [] and item != {}
        }
    if isinstance(value, list):
        return [_prune(item) for item in value]
    return value


def canonical_space_catalog_bytes(
    catalog: Mapping[str, Any],
    *,
    space_id: str,
    session_id: str,
) -> bytes:
    """Bytes ``space_catalog_sig`` covers. Contract 1.12.0.

    The signed object binds the catalog to this grant::

        {"session_id": <session_id>, "space_catalog": <catalog>, "space_id": <space_id>}

    Then the manifest JSON rules: drop null, empty arrays, and empty objects;
    sort keys by Unicode code point; serialise with no whitespace; encode
    UTF-8. ``space_catalog_sig`` is not inside these bytes.
    ``canonical_manifest_bytes`` is not used here and is not changed.
    """
    if not isinstance(catalog, Mapping):
        raise TypeError("space_catalog must be a mapping")
    payload = {
        "session_id": session_id,
        "space_catalog": dict(catalog),
        "space_id": space_id,
    }
    return json.dumps(
        _prune(payload),
        sort_keys=True,
        separators=(",", ":"),
        ensure_ascii=False,
    ).encode("utf-8")


def catalog_prompt(catalog: Mapping[str, Any]) -> str:
    """The catalog bytes Cortex is given. One JSON object, keys sorted."""
    return json.dumps(catalog, sort_keys=True, separators=(",", ":"), ensure_ascii=False)


def suggestions_for(catalog: Mapping[str, Any]) -> list[str]:
    """Measure names of this catalog. No other Space, no demo metric."""
    out: list[str] = []
    measures = catalog.get("measures")
    if not isinstance(measures, list):
        return out
    for item in measures:
        if not isinstance(item, dict):
            continue
        name = str(item.get("name") or "").strip()
        if name:
            out.append(name)
    return out


#: HANDOFF-REASON-01: the customer's named reason for each handoff text. The
#: text leads with it, but "code. prose" is not a code the envelope can read,
#: so without these the reconfirm read ``unspecified``.
NO_DECLARED_MEASURE = "no_declared_measure"
SPACE_CATALOG = "space_catalog"


def handoff_reason(catalog: Mapping[str, Any]) -> str:
    """Typed reason. Names only this catalog's tables and measures."""
    tables_raw = catalog.get("granted_tables")
    tables = [str(t) for t in tables_raw] if isinstance(tables_raw, list) else []
    listed = ", ".join(tables) if tables else "none"
    names = suggestions_for(catalog)
    if not names:
        return (
            f"{NO_DECLARED_MEASURE}. This Space has no approved measure. Granted tables: {listed}."
        )
    return (
        f"{SPACE_CATALOG}. Approved measures on this Space: "
        f"{', '.join(names)}. Granted tables: {listed}."
    )


#: INSIGHTS-NO-SQL-01 (dms#647): the generate path ran and Cortex Insights
#: gave back no SQL. The ask-back names that, not a missing measure.
INSIGHTS_NO_SQL = "insights_no_sql"
#: The model's SQL came back and was not served.
GENERATED_SQL_NOT_SERVED = "generated_sql_not_served"


def generate_miss_reason(payload: Mapping[str, Any] | None) -> str | None:
    """Why the generate path gave no answer, from its own legs. None when it did not run.

    A Space with approved measures still gets this: the measures were not the
    cause when the model's SQL never reached DMS.
    """
    if not isinstance(payload, Mapping):
        return None
    from dms_executor.generative_ask import generate_legs_view

    view = generate_legs_view(dict(payload))
    legs = [leg for leg in view.get("legs") or [] if isinstance(leg, dict)]
    if not legs:
        return None
    if any(leg.get("returned") in {"sql", "plan"} for leg in legs):
        said = str(view.get("validate_reason") or "").strip()
        tail = f" ({said[:300]})" if said else ""
        return (
            f"{GENERATED_SQL_NOT_SERVED}. The model's SQL came back from Cortex "
            f"Insights and was not served{tail}."
        )
    reasons: list[str] = []
    for leg in legs:
        said = str(leg.get("cortex_reason") or leg.get("served_reason") or "").strip()
        climb = str(leg.get("cortex_climb") or "").strip()
        if said and climb:
            said = f"{said}; climb {climb}"
        if said and said not in reasons:
            reasons.append(said)
    why = "; ".join(reasons) if reasons else "Cortex gave no reason"
    ran = len(legs)
    noun = "leg" if ran == 1 else "legs"
    return (
        f"{INSIGHTS_NO_SQL}. The model was asked for SQL ({ran} {noun}) and Cortex "
        f"Insights returned none: {why}."
    )


def handoff_code(catalog: Mapping[str, Any], generate_miss: str | None = None) -> str:
    """The named reason that matches ``handoff_reconfirm``'s text. Never ``unspecified``."""
    head = str(generate_miss or "").split(".", 1)[0].strip()
    if head in {INSIGHTS_NO_SQL, GENERATED_SQL_NOT_SERVED}:
        return head
    return SPACE_CATALOG if suggestions_for(catalog) else NO_DECLARED_MEASURE


def stamp_manifest(manifest: Any, catalog: Mapping[str, Any], signature: str) -> Any:
    """Copy ``manifest`` and attach the catalog and its signature off the signed fields."""
    copied = manifest.model_copy()
    object.__setattr__(copied, _ATTR, dict(catalog))
    object.__setattr__(copied, _SIG_ATTR, signature)
    return copied


def catalog_from_manifest(manifest: Any) -> dict[str, Any] | None:
    raw = getattr(manifest, _ATTR, None)
    return dict(raw) if isinstance(raw, dict) else None


def generative_handoff(payload: object) -> bool:
    """True when Cortex handed the question to the DMS generative path."""
    if not isinstance(payload, dict):
        return False
    return payload.get(HANDOFF_FIELD) == HANDOFF_GENERATIVE


def release_chooser_handoff(payload: dict[str, Any] | None) -> dict[str, Any] | None:
    """A handoff is not an answer while the flag is on.

    Flag off returns ``payload`` unchanged, including when the key is present.
    """
    if space_catalog_enabled() and generative_handoff(payload):
        return None
    return payload


def handoff_reconfirm(
    catalog: Mapping[str, Any],
    *,
    question: str,
    space_id: str | None,
    session_id: str | None,
    generate_miss: str | None = None,
) -> dict[str, Any]:
    """Typed reconfirm after generative produced no SQL. No figure.

    ``generate_miss`` is the generate path's own reason (``generate_miss_reason``).
    When set it leads the text: that is the cause, not the Space's measures.
    """
    from dms_executor.sql_vote import reconfirm_envelope

    why = handoff_reason(catalog)
    if generate_miss:
        tables_raw = catalog.get("granted_tables")
        tables = [str(t) for t in tables_raw] if isinstance(tables_raw, list) else []
        why = f"{generate_miss} Granted tables: {', '.join(tables) if tables else 'none'}."
    env = reconfirm_envelope(
        question=question,
        why=why,
        closest_question=question,
        space_id=space_id,
        session_id=session_id,
        named_reason=handoff_code(catalog, generate_miss),
    )
    env["suggestions"] = suggestions_for(catalog)
    return env


def space_catalog_after_ask(
    resp: object,
    *,
    question: str,
    space_id: str | None,
    session_id: str | None,
    granted: Sequence[str],
    ontology: Ontology | None,
    generate_payload: Mapping[str, Any] | None = None,
) -> dict[str, Any] | None:
    """The generative handoff envelope, or None to keep the ask path as it was.

    ``generate_payload`` is the last Insights payload this ask saw. When its
    legs ran and none was served, the text names that cause.

    None when the flag is off, the Space is the demo Space, or Cortex did not
    hand off. The caller then maps the response the way it always has.
    """
    if not space_catalog_enabled() or is_demo_space(space_id):
        return None
    if str(getattr(resp, "space_catalog_handoff", None) or "") != HANDOFF_GENERATIVE:
        return None
    if ontology is None:
        # A Space with no derived catalog: the approved items are its ontology.
        ontology = load_space_catalog_ontology(space_id)
    catalog = session_space_catalog(ontology, granted)
    return handoff_reconfirm(
        catalog,
        question=question,
        space_id=space_id,
        session_id=session_id,
        generate_miss=generate_miss_reason(generate_payload),
    )
