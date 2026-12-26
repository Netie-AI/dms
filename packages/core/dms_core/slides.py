"""Slides from a chat, drawn while the person watches (SLIDES-STUDIO-01).

``DMS_SLIDES`` is on only when it is exactly the digit 1 and the deck engine is on.

1. ``collect`` runs the SQL of every answer again through the gated reader. Those rows are the
   evidence. Rows that the browser sends are never read, and a sentence of an answer is kept only
   when every figure in it traces to the rows.
2. ``start`` lets the engine lay the evidence out with no model, in a few seconds. That deck is
   complete and can be downloaded.
3. ``design`` asks the model for a better layout of the same evidence, or for the change the person
   typed. A spec ships only when ``deck_design.spec_issues`` and the engine's own check are clean.
   Otherwise the deck that is on the screen stays, and the person is told.
"""

from __future__ import annotations

import logging
import os
import re
import threading
import uuid
from collections.abc import Callable, Iterator, Mapping, Sequence
from typing import Any

from dms_core import deck_design, deck_engine, draft_files
from dms_core.create_generator import GeneratorError, _unsupported, default_transport

logger = logging.getLogger(__name__)
FLAG = "DMS_SLIDES"
KIND = "slides"
RunSql = Callable[..., dict[str, Any]]
Transport = Callable[[dict[str, Any], str], Any]

#: The looks a person can pick. Each is a pack of the deck engine, so a change needs no model.
LOOKS = {
    "clean": "light-executive-insight",
    "consulting": "consult",
    "editorial": "editorial",
    "swiss": "swiss-grid",
    "dark": "netie-dark",
}
FIRST_LOOK = "clean"
MAX_ANSWERS = 12
MAX_ROWS = 40
MAX_PARTS = 10
_TITLE = 110
_HIDDEN = "(hidden)"
_TRIES = 3
_MAX_TOKENS = 16_000
_NO_DATES = (
    "\nWrite no date, year or target that <evidence> does not have, also not on the last slide."
)
#: A count or a year in a question. A sum of money there is a claim, and is not taken from it.
_SMALL = re.compile(r"(?<![\d.,])(?:\d{1,2}|20\d\d)(?![\d%]|[.,]\d)")
#: Headings of the engine's guide that a deck from a chat has no use for.
_NOT_HERE = ("Packed", "House library", "Huawei", "Documents (")
_KEEP = 20
_CAP = 32
_RUNS: dict[str, dict[str, Any]] = {}
_LOCK = threading.Lock()
_SENTENCE = re.compile(r"(?<=[.!?])\s+|(?<=[。！？])|\n+")
_TIME = re.compile(
    r"^(?:\d{4}(?:[-/.]\d{1,2}){0,2}|\d{4}[- ]?Q[1-4]|Q[1-4](?:[- ]?\d{4})?|"
    r"(?:jan|feb|mar|apr|may|jun|jul|aug|sep|oct|nov|dec)[a-z]*(?:[- ]?\d{2,4})?)$",
    re.IGNORECASE,
)


class SlidesError(ValueError):
    """``code`` is the only text a response carries."""

    def __init__(self, code: str) -> None:
        self.code = code
        super().__init__(code)


def enabled() -> bool:
    return os.environ.get(FLAG, "") == "1" and deck_engine.deck_engine_enabled()


# ---------------------------------------------------------------- evidence
def collect(
    answers: Sequence[Mapping[str, Any]], *, space_id: str, run_sql: RunSql
) -> tuple[list[dict[str, Any]], list[str]]:
    """``(sections, left_out)``. A section is one answer whose query ran again and gave rows."""
    sections: list[dict[str, Any]] = []
    left_out: list[str] = []
    seen: set[str] = set()
    for item in list(answers)[:MAX_ANSWERS]:
        sql = str(item.get("sql") or "").strip()
        question = " ".join(str(item.get("question") or "").split())[:200]
        if not sql or sql in seen:
            continue
        seen.add(sql)
        try:
            found = run_sql(space_id=space_id, sql=sql)
        except Exception as exc:  # noqa: BLE001 - one answer that cannot be read again is left out, by name
            logger.warning("slides: not read again: %s", str(exc).split(":")[0][:80] or "error")
            left_out.append(question)
            continue
        rows = [_shown(r) for r in found.get("rows") or [] if isinstance(r, dict)][:MAX_ROWS]
        if all(value == _HIDDEN for row in rows for value in row.values()):
            left_out.append(question)
            continue
        n = len(sections) + 1
        sections.append(_section(n, question, str(item.get("text") or ""), rows, sql))
    return sections, left_out


def _shown(row: Mapping[str, Any]) -> dict[str, Any]:
    """A cell this person may not see says so. The mask's own code is no text for a slide."""
    return {k: _HIDDEN if str(v).startswith("DMSMASK_") else v for k, v in row.items()}


def from_tiles(tiles: Sequence[Mapping[str, Any]], start: int = 1) -> list[dict[str, Any]]:
    """The figures of the Business page that are ready, as sections."""
    out: list[dict[str, Any]] = []
    for tile in tiles:
        rows = [dict(r) for r in tile.get("rows") or [] if isinstance(r, dict)][:MAX_ROWS]
        if tile.get("status") == "ok" and rows:
            out.append(_section(start + len(out), str(tile.get("title") or ""), "", rows))
    return out


def _section(
    n: int, question: str, text: str, rows: list[dict[str, Any]], sql: str = ""
) -> dict[str, Any]:
    # "top 5" and "2026" are figures the person or the query named, so a sentence may say them.
    asked = {"title": question, "body": sql, "rows": rows}
    allowed, ratios, diffs = deck_design._pool({"sections": [asked]})
    said = [
        s.strip()
        for s in _SENTENCE.split(text.replace("**", ""))
        if s and s.strip() and not _unsupported(deck_design._spaced(s), allowed, ratios, diffs)
    ]
    # A title rests on a figure of the rows. "Sales rose all year" has none, so nothing checked it.
    known = deck_design._pool({"sections": [{"title": question, "body": sql}]})
    title = _headline(said, lambda t: _unsupported(deck_design._spaced(t), *known))
    title = title or question or f"Part {n}"
    section: dict[str, Any] = {
        "id": f"part-{n}",
        "title": title.rstrip(".。"),
        "body": " ".join(said)[:700],
        "asked": question,
    }
    chart = _chart(rows, question or title)
    if chart is not None:
        section["charts"] = [chart]
    else:
        section["rows"] = rows
    return section


def _headline(said: list[str], finding: Callable[[str], bool]) -> str:
    """The finding as a slide title: the first sentence with a figure of its own, or its start."""
    for i, text in enumerate(said):
        if not finding(text):
            continue
        if len(text) <= _TITLE:
            return said.pop(i)
        start = ""
        for clause in re.split(r"(?<=[,;]) |(?<=[，；])", text):
            start = f"{start} {clause}".strip()
            if len(start) > _TITLE:
                break
            if len(start) >= 24 and finding(start):
                return start.rstrip(",;，；")
    return ""


def _number(value: Any) -> bool:
    if isinstance(value, bool) or value is None:
        return False
    try:
        float(str(value))
    except ValueError:
        return False
    return True


def _chart(rows: list[dict[str, Any]], label: str) -> dict[str, Any] | None:
    """A chart when one column names the rows and another measures them. Else None: a table."""
    if not 2 <= len(rows) <= 24:
        return None
    columns = list(rows[0])
    numeric = [c for c in columns if all(_number(r.get(c)) for r in rows)]
    names = [c for c in columns if c not in numeric]
    if len(names) != 1 or not numeric or len(numeric) > 3:
        years = [c for c in numeric if all(_TIME.match(str(r.get(c))) for r in rows)]
        if names or len(years) != 1 or len(numeric) < 2:
            return None
        names, numeric = years, [c for c in numeric if c != years[0]][:3]
    x = names[0]
    over_time = all(_TIME.match(str(r.get(x) or "")) for r in rows)
    clean = [{x: r.get(x), **{c: float(str(r[c])) for c in numeric}} for r in rows]
    return {
        "label": label,
        "type": "line" if over_time and len(rows) > 6 else "bar",
        "x": x,
        "series": numeric[:3],
        "rows": clean,
    }


# ---------------------------------------------------------------- runs
def _save(run: dict[str, Any]) -> None:
    with _LOCK:
        _RUNS[run["run_id"]] = run
        while len(_RUNS) > _CAP:
            _RUNS.pop(next(iter(_RUNS)))
    draft_files.save(KIND, run["run_id"], run)


def load(run_id: str) -> dict[str, Any] | None:
    with _LOCK:
        run = _RUNS.get(run_id)
    return run if run is not None else draft_files.load(KIND, run_id)


def new_run(
    sections: list[dict[str, Any]], *, title: str, org: str, space_id: str, maker: str
) -> dict[str, Any]:
    if not sections:
        raise SlidesError("no_figures")
    sections = sections[:MAX_PARTS]
    if not title:
        many = len(sections) > 1 and org
        title = f"{org}: what the numbers say" if many else sections[0]["title"]
    artifact = {"title": title, "parts": sections}
    said: dict[str, Any] = {"kind": "deck", "goal": "", "audience": ""}
    evidence = deck_design.evidence_from(artifact, **said)
    shared = deck_design.evidence_from(artifact, mask=True, **said)
    for copy in (evidence, shared):
        if org:
            copy["org"] = org[:80]
    run = {
        "run_id": uuid.uuid4().hex,
        "space_id": space_id,
        "maker": maker,
        "asked": [s["asked"] for s in sections if s.get("asked")],
        "evidence": evidence,
        "shared": shared,
        "look": FIRST_LOOK,
        "versions": [],
    }
    _save(run)
    return run


def current(run: Mapping[str, Any]) -> dict[str, Any]:
    versions = run.get("versions") or []
    if not versions:
        raise SlidesError("no_slides")
    return versions[-1]["spec"]


def _keep(run: dict[str, Any], spec: dict[str, Any], by: str) -> None:
    run["versions"] = [*(run.get("versions") or []), {"spec": spec, "by": by}][-_KEEP:]
    _save(run)


def _in_look(spec: dict[str, Any], look: str) -> dict[str, Any]:
    return {**spec, "style": {**(spec.get("style") or {}), "pack": LOOKS[look]}}


def _drawn(
    run: Mapping[str, Any], report: Mapping[str, Any], slides: list[str]
) -> Iterator[dict[str, Any]]:
    spec = current(run)
    yield {
        "type": "deck",
        "run_id": run["run_id"],
        "version": len(run["versions"]),
        "by": run["versions"][-1]["by"],
        "look": run["look"],
        "title": _plain(str((spec.get("meta") or {}).get("title") or "")),
        "titles": [_plain(str(s.get("title") or "")) for s in spec.get("slides") or []],
        "score": report.get("score"),
    }
    for n, src in enumerate(slides):
        yield {"type": "slide", "n": n, "src": src}


def _plain(text: str) -> str:
    return " ".join(text.replace("==", "").replace("**", "").split())


def start(run: dict[str, Any]) -> Iterator[dict[str, Any]]:
    """The deck with no model in it: the engine copies the figures and makes none."""
    spec = deck_engine.compose({**run["evidence"], "pack": LOOKS[run["look"]]})["spec"]
    slides = [s for s in spec["slides"] if s.get("layout") != "closing" or s.get("items")]
    spec = {**spec, "slides": slides}
    report, images = deck_engine.preview(spec)
    if report["fails"]:
        raise SlidesError("draft_refused")
    _keep(run, spec, "engine")
    yield from _drawn(run, report, images)


def change_look(run: dict[str, Any], look: str) -> Iterator[dict[str, Any]]:
    if look not in LOOKS:
        raise SlidesError("look_unknown")
    spec = _in_look(current(run), look)
    report, images = deck_engine.preview(spec)
    run["look"] = look
    _keep(run, spec, run["versions"][-1]["by"])
    yield from _drawn(run, report, images)


def undo(run: dict[str, Any]) -> Iterator[dict[str, Any]]:
    if len(run.get("versions") or []) < 2:
        raise SlidesError("nothing_to_undo")
    run["versions"] = run["versions"][:-1]
    pack = (current(run).get("style") or {}).get("pack")
    run["look"] = next((k for k, v in LOOKS.items() if v == pack), run["look"])
    _save(run)
    report, images = deck_engine.preview(current(run))
    yield from _drawn(run, report, images)


def design(
    run: dict[str, Any], *, api_key: str, ask: str = "", transport: Transport | None = None
) -> Iterator[dict[str, Any]]:
    """The model's layout of the same evidence. Nothing it may not say reaches the screen."""
    send = transport or default_transport
    skills = deck_engine.fetch_skills("deck")
    skills = {**skills, "prompt": _guide(str(skills.get("prompt") or ""))}
    baseline = current(run)
    issues: list[str] = []
    for turn in range(_TRIES):
        body = deck_design.design_body(skills, run["shared"], baseline, issues)
        body["max_tokens"] = _MAX_TOKENS
        body["messages"][1]["content"] += _order(ask)
        try:
            raw = send(body, api_key)
        except GeneratorError as exc:
            yield {"type": "kept", "code": exc.code}
            return
        spec = deck_design.parse_spec(raw)
        if spec is None:
            issues = ["deck:unreadable"]
            continue
        spec = _in_look(deck_design.tidy(spec, baseline, skills), run["look"])
        issues = deck_design.spec_issues(spec, _judged(run))
        # Layouts are a wish: said once, and never a reason to throw a correct deck away. "auto",
        # which the engine's guide asks for, reads as the same layout twice here.
        if ask or turn == _TRIES - 1:
            issues = [i for i in issues if not i.startswith("layout_")]
        if issues:
            continue
        try:
            report, images = deck_engine.preview(spec)
        except deck_engine.DeckEngineError as exc:
            issues = [f"deck:{exc.code}", *exc.errors[:8]]
            continue
        if report["fails"]:
            issues = [str(line) for line in report.get("repair") or []][:12] or ["deck:fails"]
            continue
        _keep(run, spec, "model")
        yield from _drawn(run, report, images)
        return
    figures = any("unsupported_number" in i for i in issues)
    yield {"type": "kept", "code": "figure_not_in_data" if figures else "design_refused"}


def _judged(run: Mapping[str, Any]) -> dict[str, Any]:
    """The evidence for the check. Of a question used as a title only its counts and years stay:
    "top 5" is no claim about the data, "did we sell RM 9,999,999" would be."""
    asked = [str(q) for q in run.get("asked") or []]

    def of(title: Any) -> str:
        return " ".join(_SMALL.findall(title)) if str(title) in asked else str(title)

    held = run["evidence"]
    parts = [{**s, "title": of(s.get("title"))} for s in held["sections"]]
    parts.append({"title": " ".join(_SMALL.findall(" ".join(asked)))})
    return {**held, "title": of(held.get("title")), "sections": parts}


def _guide(prompt: str) -> str:
    """The engine's guide without the parts for packed work reports and for documents.

    A deck from a chat uses neither, and they are half of what every change would pay for.
    """
    first, *parts = prompt.split("\n## ")
    kept = [p for p in parts if not any(w in p.split("\n", 1)[0] for w in _NOT_HERE)]
    return "\n## ".join([first, *kept])


def _order(ask: str) -> str:
    text = " ".join(ask.split())[:400]
    if not text:
        return _NO_DATES
    return _NO_DATES + (
        "\n<change_request>\nThe person looked at the baseline and typed this. Return the full "
        "deck with this change and nothing else changed. If it needs a figure that is not in "
        f"<evidence>, leave that part out.\n{text}\n</change_request>"
    )


def file(run: Mapping[str, Any], fmt: str) -> bytes:
    if fmt not in {"pptx", "pdf"}:
        raise SlidesError("format_unknown")
    return deck_engine.render(current(run), fmt)[0]
