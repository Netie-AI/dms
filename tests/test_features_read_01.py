"""GET /v1/features is always mounted. Each flag is on only for the digit 1."""

from dms_api.app import create_app
from dms_api.settings import get_settings
from fastapi.testclient import TestClient

_FLAGS = (
    "DMS_READY_GUIDE",
    "DMS_SIGN",
    "DMS_INSIGHT_PROOF",
    "DMS_GOV_CONSOLE",
    "DMS_ACTIONS",
    "DMS_FIGURE_DRILL",
    "DMS_ONTO_REVIEW_UI",
    "DMS_FEEDBACK_LOOP",
    "DMS_SKILLS",
    "DMS_SKILL_RUNNER",
    "DMS_ESTATE_CATALOG",
    "DMS_SLIDES",
    "DMS_CREATE_DECK_ENGINE",
    "DMS_WAIT_VIEW",
)


def _body(monkeypatch, **env: str) -> dict[str, bool]:
    for name in _FLAGS:
        monkeypatch.delenv(name, raising=False)
    for name, value in env.items():
        monkeypatch.setenv(name, value)
    get_settings.cache_clear()
    try:
        res = TestClient(create_app()).get("/v1/features")
    finally:
        get_settings.cache_clear()
    assert res.status_code == 200
    body = res.json()
    assert isinstance(body, dict)
    return body


def test_features_default_off(monkeypatch) -> None:
    assert _body(monkeypatch) == {
        "ready_guide": False,
        "sign": False,
        "insight_proof": False,
        "context_lens": False,
        "business_view": False,
        "gov_console": False,
        "actions": False,
        "sources_page": False,
        "figure_drill": False,
        "onto_review_ui": False,
        "onto_review": False,
        "feedback": False,
        "skills": False,
        "skill_runner": False,
        "estate_catalog": False,
        "slides": False,
        "wait_view": False,
    }


def test_features_reject_words(monkeypatch) -> None:
    assert _body(
        monkeypatch,
        DMS_READY_GUIDE="true",
        DMS_SIGN="yes",
        DMS_INSIGHT_PROOF="on",
        DMS_GOV_CONSOLE="true",
        DMS_ACTIONS="true",
        DMS_FIGURE_DRILL="true",
        DMS_ONTO_REVIEW_UI="true",
        DMS_ONTO_ASK="true",
        DMS_FEEDBACK_LOOP="true",
        DMS_SKILLS="true",
        DMS_SKILL_RUNNER="true",
        DMS_ESTATE_CATALOG="true",
        DMS_WAIT_VIEW="true",
    ) == {
        "ready_guide": False,
        "sign": False,
        "insight_proof": False,
        "context_lens": False,
        "business_view": False,
        "gov_console": False,
        "actions": False,
        "sources_page": False,
        "figure_drill": False,
        "onto_review_ui": False,
        "onto_review": False,
        "feedback": False,
        "skills": False,
        "skill_runner": False,
        "estate_catalog": False,
        "slides": False,
        "wait_view": False,
    }


def test_features_figure_drill_padded_digit_off(monkeypatch) -> None:
    assert _body(monkeypatch, DMS_FIGURE_DRILL=" 1 ")["figure_drill"] is False
    assert _body(monkeypatch, DMS_FIGURE_DRILL="1\n")["figure_drill"] is False
    assert _body(monkeypatch, DMS_FIGURE_DRILL="01")["figure_drill"] is False


def test_features_digit_one(monkeypatch) -> None:
    assert _body(
        monkeypatch,
        DMS_READY_GUIDE="1",
        DMS_SIGN="1",
        DMS_INSIGHT_PROOF="1",
        DMS_CONTEXT_LENS="1",
        DMS_BUSINESS_VIEW="1",
        DMS_GOV_CONSOLE="1",
        DMS_ACTIONS="1",
        DMS_SOURCES_PAGE="1",
        DMS_FIGURE_DRILL="1",
        DMS_ONTO_REVIEW_UI="1",
        DMS_ONTO_ASK="1",
        DMS_FEEDBACK_LOOP="1",
        DMS_SKILLS="1",
        DMS_SKILL_RUNNER="1",
        DMS_ESTATE_CATALOG="1",
        DMS_WAIT_VIEW="1",
    ) == {
        "ready_guide": True,
        "sign": True,
        "insight_proof": True,
        "context_lens": True,
        "business_view": True,
        "gov_console": True,
        "actions": True,
        "sources_page": True,
        "figure_drill": True,
        "onto_review_ui": True,
        "onto_review": True,
        "feedback": True,
        "skills": True,
        "skill_runner": True,
        "estate_catalog": True,
        "slides": False,
        "wait_view": True,
    }


def test_features_wait_view_exact_digit(monkeypatch) -> None:
    """FILM-20: the waiting view and figure are on only for the exact digit 1."""
    assert _body(monkeypatch)["wait_view"] is False
    assert _body(monkeypatch, DMS_WAIT_VIEW="1")["wait_view"] is True
    for value in (" 1", "1 ", "01", "true", "yes", "0", ""):
        assert _body(monkeypatch, DMS_WAIT_VIEW=value)["wait_view"] is False
