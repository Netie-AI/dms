"""NO-DEAD-END-01 Part C: the page offers no other question where the refusal names its own step.

``apps/ui/src/lib/nextSteps.ts`` keeps the next steps DMS writes that belong to someone else
(a missing right, a busy AI service, an administrator's setup). They are DMS's own sentences,
never the person's question. This keeps the page's copy equal to the table that writes them,
so a reworded step cannot quietly put "You can ask:" under a refusal it does not help.
"""

from __future__ import annotations

import json
import re
from pathlib import Path

from dms_core.ov_chat import busy_text
from dms_executor import plain_reasons
from dms_executor.plain_path import ungranted_text

_PAGE = Path(__file__).resolve().parents[1] / "apps" / "ui" / "src" / "lib" / "nextSteps.ts"


def _page_steps() -> list[str]:
    source = _PAGE.read_text(encoding="utf-8")
    block = re.search(r"export const OWN_STEPS = \[(.*?)\];", source, re.S)
    assert block, "OWN_STEPS is gone from nextSteps.ts"
    return [json.loads(item) for item in re.findall(r'"(?:[^"\\]|\\.)*"', block.group(1))]


def test_every_step_that_belongs_to_someone_else_is_on_the_page() -> None:
    steps = _page_steps()
    for step in (
        plain_reasons.STEWARD,
        plain_reasons.GRANT,
        plain_reasons.SOURCES,
        plain_reasons.RETRY,
        plain_reasons.ADMIN,
        plain_reasons.TOMORROW,
        plain_reasons.SETUP,
    ):
        assert step in steps, step


def test_the_busy_and_ungranted_sentences_are_found_by_the_page(monkeypatch) -> None:
    steps = _page_steps()
    assert any(step in busy_text(None) for step in steps)
    assert any(step in busy_text(7) for step in steps)
    for flag in ("0", "1"):
        monkeypatch.setenv(plain_reasons.FLAG, flag)
        assert any(step in ungranted_text("t") for step in steps), flag


def test_a_step_another_question_helps_is_not_held_back() -> None:
    steps = _page_steps()
    for step in (plain_reasons.REPHRASE, plain_reasons.VALUES, plain_reasons.NARROW):
        assert not any(own in step for own in steps), step
    assert not any(own in plain_reasons.GENERIC for own in steps)
