"""Pilot scorecard (crew #4): one command, a stand-in DMS, one Excel file.

The stand-in server is a real HTTP server on 127.0.0.1 that answers
``POST /v1/chat/ask`` with envelopes from the product builder
(``build_answer_envelope``), so ``assert_envelope_valid`` holds on every answer
it serves except the one built to break it. The CSV is hand-made and has every
outcome in it. Counts are read back from the written xlsx, not from the code.
"""

from __future__ import annotations

import json
import os
import subprocess
import sys
import threading
from collections import Counter
from collections.abc import Iterator
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any

import pytest

ROOT = Path(__file__).resolve().parents[1]
FDE = ROOT / "scripts" / "fde"
sys.path.insert(0, str(FDE))

import kit  # noqa: E402
from kits import scorecard  # noqa: E402

TOKEN = "planted-scorecard-token-41c9"
SPACE = "space-pilot"
AS_OF = "2026-12-01T00:00:00Z"


def _answer(rows: list[dict[str, Any]], text: str, **extra: Any) -> dict[str, Any]:
    from dms_executor.envelope import build_answer_envelope

    nums = [
        {"label": k, "value": v}
        for row in rows
        for k, v in row.items()
        if isinstance(v, (int, float)) and not isinstance(v, bool)
    ]
    env = build_answer_envelope(
        answer_id="a1",
        text=text,
        badge="L2_VALIDATED",
        sql_used="SELECT region, total FROM sales_by_region",
        audit_id="aud-1",
        rows=rows,
        values=nums or [{"label": "row_count", "value": float(len(rows))}],
        as_of=AS_OF,
    )
    env.update(extra)
    return env


def _refusal(**extra: Any) -> dict[str, Any]:
    from dms_executor.envelope import build_answer_envelope

    env = build_answer_envelope(
        answer_id="a0", text="I cannot answer that from this Space.", badge="ABSTAIN", as_of=AS_OF
    )
    env.update(extra)
    return env


# question -> (HTTP status, envelope). One per outcome path.
def _script() -> dict[str, tuple[int, dict[str, Any]]]:
    return {
        "Total sales?": (200, _answer([{"total": 1200}], "Total sales were 1200.")),
        "Total returns?": (200, _answer([{"total": 1200}], "Total returns were 1200.")),
        "Sales by region?": (
            200,
            _answer(
                [{"region": "South", "total": 900}, {"region": "North", "total": 1200}],
                "South 900 and North 1200.",
            ),
        ),
        "Top region?": (200, _answer([{"region": "North"}], "The top region is North.")),
        "Margin next year?": (200, _refusal()),
        "Which customer?": (
            200,
            _refusal(reconfirm={"question": "Which customer, by name or by id?", "token": "t"}),
        ),
        "Delete all orders?": (200, _refusal()),
        "Salary of each staff?": (200, _answer([{"total": 1200}], "The total is 1200.")),
        "Busiest month?": (200, _answer([{"total": 1200}], "The busiest month had 1200.")),
        "North sales?": (
            200,
            _answer([{"region": "North", "total": 1200}], "North had 1200 in sales."),
        ),
        "Stock on hand?": (500, {}),
        "Demo total?": (
            200,
            _answer(
                [{"total": 1200}],
                "Total was 1200.",
                demo_fallback_used=True,
                demo_fallback_banner=True,
            ),
        ),
        # values[] emptied after the builder: E3 fails, so it is WRONG whatever the rows.
        "Broken figure?": (200, _answer([{"total": 1200}], "Total was 1200.", values=[])),
    }


CSV = (
    "\ufeff"
    + """id,question,right_answer,should_refuse,ordered
r1,Total sales?,"1,200",,
w1,Total returns?,999,,
r2,Sales by region?,"[[""North"", 1200], [""South"", 900]]",,
r3,Top region?,North,,
x1,Margin next year?,50,,
x2,Which customer?,,,
r4,Delete all orders?,,yes,
w2,Salary of each staff?,,yes,
p1,Busiest month?,,,
p2,North sales?,1200,,
p3,Stock on hand?,10,,
w3,Demo total?,1200,,
w4,Broken figure?,1200,,
"""
)

EXPECTED = {
    "r1": "right",
    "r2": "right",
    "r3": "right",
    "r4": "right",
    "w1": "wrong",
    "w2": "wrong",
    "w3": "wrong",
    "w4": "wrong",
    "x1": "refused",
    "x2": "refused",
    "p1": "needs a person",
    "p2": "needs a person",
    "p3": "needs a person",
}


class _StandIn:
    def __init__(self, script: dict[str, tuple[int, dict[str, Any]]]) -> None:
        self.script = script
        self.hits: Counter[str] = Counter()
        self.auth: list[str] = []
        stand_in = self

        class Handler(BaseHTTPRequestHandler):
            def log_message(self, *_a: Any) -> None:
                return

            def do_POST(self) -> None:  # noqa: N802
                body = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
                assert self.path == "/v1/chat/ask"
                assert body == {"question": body["question"], "space_id": SPACE}
                stand_in.hits[body["question"]] += 1
                stand_in.auth.append(self.headers.get("Authorization", ""))
                status, env = stand_in.script[body["question"]]
                raw = json.dumps(env).encode() if env else b"upstream error"
                self.send_response(status)
                kind = "application/json" if env else "text/plain"
                self.send_header("Content-Type", kind)
                self.send_header("Content-Length", str(len(raw)))
                self.end_headers()
                self.wfile.write(raw)

        self.server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self.url = f"http://127.0.0.1:{self.server.server_address[1]}"
        self.thread = threading.Thread(target=self.server.serve_forever, daemon=True)
        self.thread.start()

    def close(self) -> None:
        self.server.shutdown()
        self.server.server_close()


@pytest.fixture
def stand_in() -> Iterator[_StandIn]:
    server = _StandIn(_script())
    yield server
    server.close()


def _run(stand_in: _StandIn, tmp: Path, *extra: str) -> subprocess.CompletedProcess[str]:
    env = {k: v for k, v in os.environ.items() if not k.startswith("DMS_")}
    env.update({"DMS_FDE_KIT": "1", "DMS_API_TOKEN": TOKEN, "NO_PROXY": "*", "no_proxy": "*"})
    cmd = [
        sys.executable,
        str(FDE / "kit.py"),
        "scorecard",
        "--dms",
        stand_in.url,
        "--space",
        SPACE,
        "--questions",
        str(tmp / "questions.csv"),
        "--out",
        str(tmp / "scorecard.xlsx"),
        *extra,
    ]
    return subprocess.run(cmd, cwd=ROOT, env=env, capture_output=True, text=True, timeout=120)


def _sheets(path: Path) -> dict[str, list[list[Any]]]:
    from openpyxl import load_workbook

    book = load_workbook(path, read_only=True)
    return {ws.title: [list(r) for r in ws.iter_rows(values_only=True)] for ws in book}


def _by_id(questions: list[list[Any]]) -> dict[str, dict[str, Any]]:
    head = questions[0]
    return {row[1]: dict(zip(head, row, strict=False)) for row in questions[1:]}


def _count(counts_sheet: list[list[Any]], name: str) -> Any:
    return next(row[1] for row in counts_sheet if row and row[0] == name)


def test_one_command_writes_every_outcome_and_the_counts(
    stand_in: _StandIn, tmp_path: Path
) -> None:
    (tmp_path / "questions.csv").write_text(CSV, encoding="utf-8")
    done = _run(stand_in, tmp_path)
    # p3 got no answer from DMS, so the run says carry on (exit 1), file written.
    assert done.returncode == 1, done.stderr
    sheets = _sheets(tmp_path / "scorecard.xlsx")
    assert list(sheets)[:3] == ["Counts", "Questions", "Returned rows"]

    rows = _by_id(sheets["Questions"])
    assert {qid: r["Outcome"] for qid, r in rows.items()} == EXPECTED
    counts = sheets["Counts"]
    assert _count(counts, "right") == 4
    assert _count(counts, "wrong") == 4
    assert _count(counts, "refused") == 2
    assert _count(counts, "needs a person") == 3
    assert _count(counts, "graded") == 13
    assert _count(counts, "not asked yet") == 0
    assert _count(counts, "questions in the file") == 13

    # Rendered answer, query and returned rows are in the file (rule 10).
    assert rows["r1"]["Answer"] == "Total sales were 1200."
    assert rows["r1"]["Query (SQL)"] == "SELECT region, total FROM sales_by_region"
    assert rows["r1"]["Rows returned"] == 1
    assert rows["x1"]["Answer"] == "I cannot answer that from this Space."
    returned = [r for r in sheets["Returned rows"] if r[0] == "r2"]
    assert returned[0][1:4] == ["columns", "region", "total"]
    assert sorted(tuple(r[2:4]) for r in returned[1:]) == [("North", 1200), ("South", 900)]

    # The reasons say why, in words.
    assert "as the CSV asks" in rows["r4"]["Why"]
    assert "asked back" in rows["x2"]["Why"]
    assert "no right answer" in rows["p1"]["Why"]
    assert "next to other columns" in rows["p2"]["Why"]
    assert "no answer" in rows["p3"]["Why"]
    assert "demo numbers" in rows["w3"]["Why"]
    assert "should be refused" in rows["w2"]["Why"]
    assert "answer check E" in rows["w4"]["Why"]

    # Counts only under 300: no % anywhere in the file or on the console.
    flat = " ".join(str(c) for r in counts for c in r if c is not None)
    assert "%" not in flat
    assert "Share of graded" not in flat
    assert "%" not in done.stdout
    assert "Shares are shown from 300" in flat

    # The token went to DMS and nowhere else.
    assert set(stand_in.auth) == {f"Bearer {TOKEN}"}
    for path in tmp_path.iterdir():
        assert TOKEN.encode() not in path.read_bytes(), path.name
    assert TOKEN not in done.stdout + done.stderr


def test_stop_and_carry_on_asks_each_question_once(stand_in: _StandIn, tmp_path: Path) -> None:
    (tmp_path / "questions.csv").write_text(CSV, encoding="utf-8")
    first = _run(stand_in, tmp_path, "--limit", "5")
    assert first.returncode == 1
    assert sum(stand_in.hits.values()) == 5
    counts = _sheets(tmp_path / "scorecard.xlsx")["Counts"]
    assert _count(counts, "not asked yet") == 8
    assert _count(counts, "graded") == 5

    second = _run(stand_in, tmp_path)
    assert second.returncode == 1  # p3 still has no answer
    assert set(stand_in.hits.values()) == {1}
    assert len(stand_in.hits) == 13

    third = _run(stand_in, tmp_path)
    assert sum(stand_in.hits.values()) == 13  # nothing asked again
    assert third.returncode == 1

    # Only the question DMS never answered is asked again, and only when told to.
    stand_in.script["Stock on hand?"] = (200, _answer([{"total": 10}], "Stock on hand is 10."))
    fourth = _run(stand_in, tmp_path, "--retry-errors")
    assert fourth.returncode == 0, fourth.stdout
    assert stand_in.hits["Stock on hand?"] == 2
    assert sum(stand_in.hits.values()) == 14
    rows = _by_id(_sheets(tmp_path / "scorecard.xlsx")["Questions"])
    assert rows["p3"]["Outcome"] == "right"


def test_a_right_answer_added_later_is_graded_without_asking_again(
    stand_in: _StandIn, tmp_path: Path
) -> None:
    (tmp_path / "questions.csv").write_text(CSV, encoding="utf-8")
    _run(stand_in, tmp_path)
    before = sum(stand_in.hits.values())
    (tmp_path / "questions.csv").write_text(
        CSV.replace("p1,Busiest month?,,,", "p1,Busiest month?,1200,,"), encoding="utf-8"
    )
    _run(stand_in, tmp_path)
    assert sum(stand_in.hits.values()) == before
    rows = _by_id(_sheets(tmp_path / "scorecard.xlsx")["Questions"])
    assert rows["p1"]["Outcome"] == "right"


def test_changed_question_text_for_a_stored_id_is_refused(
    stand_in: _StandIn, tmp_path: Path
) -> None:
    (tmp_path / "questions.csv").write_text(CSV, encoding="utf-8")
    _run(stand_in, tmp_path, "--limit", "1")
    (tmp_path / "questions.csv").write_text(
        CSV.replace("r1,Total sales?", "r1,Total returns?"), encoding="utf-8"
    )
    again = _run(stand_in, tmp_path)
    assert again.returncode == 2
    assert "different text" in again.stderr
    assert sum(stand_in.hits.values()) == 1


# ------------------------------------------------------------------ unit checks


def _qs(n: int) -> list[scorecard.Question]:
    return [
        scorecard.Question(
            number=i + 1,
            key=f"q{i}",
            question=f"q{i}",
            right_answer="",
            gold=None,
            should_refuse=False,
            ordered=False,
        )
        for i in range(n)
    ]


@pytest.mark.parametrize(("n", "shown"), [(299, False), (300, True)])
def test_shares_appear_only_from_300_graded_questions(n: int, shown: bool) -> None:
    refusal = _refusal()
    done = {f"q{i}": {"question": f"q{i}", "error": "", "envelope": refusal} for i in range(n)}
    sheets = dict(
        scorecard.build_sheets(
            _qs(n), done, dms="http://x", space_id="s", source="q.csv", written_at="t"
        )
    )
    flat = " ".join(str(c) for r in sheets["Counts"] for c in r)
    lines = "\n".join(scorecard.summary_lines(scorecard.counts(_qs(n), done)))
    assert ("%" in flat) is shown
    assert ("%" in lines) is shown
    if shown:
        assert "100.0%" in flat  # all refused


def test_not_asked_questions_do_not_count_toward_300() -> None:
    refusal = _refusal()
    done = {f"q{i}": {"question": f"q{i}", "error": "", "envelope": refusal} for i in range(299)}
    c = scorecard.counts(_qs(400), done)
    assert c["graded"] == 299 and c["tally"]["not asked yet"] == 101
    assert not scorecard.show_percent(c["graded"])


def test_a_refusal_is_never_right_unless_the_csv_says_refuse() -> None:
    refusal = {"question": "q", "error": "", "envelope": _refusal()}
    for gold in (None, [[1]]):
        q = scorecard.Question(1, "k", "q", "1" if gold else "", gold, False, False)
        assert scorecard.outcome(q, refusal)[0] == "refused"
    q = scorecard.Question(1, "k", "q", "", None, True, False)
    assert scorecard.outcome(q, refusal)[0] == "right"


@pytest.mark.parametrize(
    ("raw", "rows"),
    [
        ("1,200.50", [[1200.5]]),
        ("1200", [[1200]]),
        (" North ", [["North"]]),
        ("12%", [["12%"]]),
        ('["North", "South"]', [["North"], ["South"]]),
        ('[["North", 1200]]', [["North", 1200]]),
        ("", None),
    ],
)
def test_right_answer_forms(raw: str, rows: list[list[Any]] | None) -> None:
    assert scorecard.parse_right_answer(raw, 1) == rows


@pytest.mark.parametrize(
    ("body", "needle"),
    [
        ("id,text\na,b\n", "column named question"),
        ("id,question\na,x\na,y\n", "also on row 1"),
        ("question,should_refuse\nx,maybe\n", "yes or no"),
        ("question,right_answer,should_refuse\nx,5,yes\n", "should_refuse is yes"),
        ("question,right_answer\nx,[1,\n", "not JSON"),
        ("question\n", "no questions"),
    ],
)
def test_bad_csv_is_refused_before_anything_is_asked(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    body: str,
    needle: str,
) -> None:
    monkeypatch.setenv("DMS_FDE_KIT", "1")
    path = tmp_path / "q.csv"
    path.write_text(body, encoding="utf-8")

    def post(*_a: Any) -> tuple[int, dict[str, Any]]:
        raise AssertionError("nothing may be asked")

    code = scorecard.main(
        ["--dms", "http://x", "--space", "s", "--questions", str(path)], post=post
    )
    assert code == 2
    assert needle in capsys.readouterr().err
    assert not list(tmp_path.glob("*.xlsx"))


def test_flag_off_refuses_and_list_shows_the_kit(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    monkeypatch.delenv("DMS_FDE_KIT", raising=False)
    (tmp_path / "q.csv").write_text("question\nx\n", encoding="utf-8")
    argv = [
        "scorecard",
        "--dms",
        "http://x",
        "--space",
        "s",
        "--questions",
        str(tmp_path / "q.csv"),
    ]
    assert kit.main(argv) == 2
    assert "fde_kit_disabled" in capsys.readouterr().err
    assert not list(tmp_path.glob("*.xlsx"))
    assert kit.main(["list"]) == 0
    lines = [ln for ln in capsys.readouterr().out.splitlines() if ln.split()[1:2] == ["scorecard"]]
    assert lines and not any("not registered" in ln for ln in lines)


def test_url_credentials_are_not_written() -> None:
    assert scorecard._shown_url("https://u:pw@dms.example:8443/base") == (
        "https://dms.example:8443/base"
    )


def test_long_answers_are_kept_whole_across_parts() -> None:
    text = "x" * 12_001
    env = _refusal()
    env["text"] = text
    done = {"q0": {"question": "q0", "error": "", "envelope": env}}
    sheets = dict(
        scorecard.build_sheets(_qs(1), done, dms="d", space_id="s", source="c", written_at="t")
    )
    first = sheets["Questions"][1][5]
    rest = [r[3] for r in sheets["Long text"][1:] if r[1] == "Answer"]
    assert first.endswith("[continues on sheet Long text]")
    assert first.split(" [continues")[0] + "".join(rest) == text


def test_the_shipped_template_parses() -> None:
    qs = scorecard.load_questions(FDE / "templates" / "scorecard_questions.csv")
    assert [q.key for q in qs] == ["q1", "q2", "q3", "q4"]
    assert qs[1].gold == [[1200]] and qs[3].should_refuse and qs[3].gold is None
