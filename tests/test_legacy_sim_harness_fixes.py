"""Tests for default-off harness fixes discovered during legacy messy-data simulation."""
from __future__ import annotations

from pathlib import Path
from unittest.mock import patch

import pytest

from dms_executor import document_chunks, envelope, onto_propose


def test_halfopen_year_range_flag_off_keeps_existing_behavior(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("DMS_ENVELOPE_SQL_GUARDS_V2", raising=False)
    sql = (
        "SELECT SUM(total_myr) FROM bronze.public_invoices "
        "WHERE status <> 'VOID' AND invoice_date >= DATE '2024-01-01' "
        "AND invoice_date < DATE '2027-01-01'"
    )
    assert envelope._year_in_sql(sql, "2026") is False


def test_halfopen_year_range_flag_on_accepts_covered_year_and_blocks_outside(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("DMS_ENVELOPE_SQL_GUARDS_V2", "1")
    sql = (
        "SELECT SUM(total_myr) FROM bronze.public_invoices "
        "WHERE status <> 'VOID' AND invoice_date >= DATE '2024-01-01' "
        "AND invoice_date < DATE '2027-01-01'"
    )
    assert envelope._year_in_sql(sql, "2024") is True
    assert envelope._year_in_sql(sql, "2025") is True
    assert envelope._year_in_sql(sql, "2026") is True
    assert envelope._year_in_sql(sql, "2023") is False
    assert envelope._year_in_sql(sql, "2028") is False
    assert envelope._year_in_sql(sql, "2099") is False


def test_landing_files_passes_warehouse_when_v2_flag_on(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    wh = tmp_path / "space.duckdb"
    monkeypatch.setenv("DMS_ENVELOPE_SQL_GUARDS_V2", "1")
    captured: list[Path | None] = []

    def fake_watermarks(*, path: Path | None = None) -> dict[str, dict[str, str]]:
        captured.append(path)
        return {
            "bronze.public_invoices": {"source_kind": "sql", "source": "postgresql://host/db"},
            "bronze.public_customers": {"source_kind": "sql", "source": "postgresql://host/db"},
        }

    with patch("dms_executor.bronze.lookup_ingest_watermarks", side_effect=fake_watermarks):
        comp = envelope.competing_category_scopes(
            ["bronze.public_invoices", "bronze.public_customers"], warehouse=wh
        )
    assert captured == [wh]
    assert comp == []


def test_document_chunks_pdf_ocr_flag_off_preserves_default(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    monkeypatch.delenv("DMS_DOC_PDF_OCR", raising=False)
    sample = tmp_path / "note.txt"
    sample.write_text("Chuan Hin 1926", encoding="utf-8")
    assert document_chunks.extract_text("note.txt", file_path=sample) == "Chuan Hin 1926"


def test_document_chunks_pdf_extracts_readable_text_when_flag_on(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    from reportlab.pdfgen import canvas

    monkeypatch.setenv("DMS_DOC_PDF_OCR", "1")
    pdf_path = tmp_path / "memo.pdf"
    c = canvas.Canvas(str(pdf_path))
    c.drawString(50, 750, "Founding Capital 1926: S$ 12,500 - Syarikat Maju Jaya Sdn Bhd")
    c.showPage()
    c.save()
    text = document_chunks.extract_text("memo.pdf", file_path=pdf_path)
    assert "12,500" in text
    assert "Syarikat Maju Jaya" in text
    assert not text.startswith("%PDF-")


def test_onto_propose_direct_hops_flag_on_uses_post_chat(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("DMS_ONTO_DIRECT_HOPS", "1")
    monkeypatch.setenv("DMS_LLM_DIRECT", "1")
    monkeypatch.setenv("DMS_TENANT_ID", "demo")
    fake_json = '{"objects": [{"table": "bronze.public_customers", "name": "Customer", "key": ["customer_id"]}], "links": [], "measures": []}'
    fake_reply = {"choices": [{"message": {"content": fake_json}}]}
    with patch("dms_core.ov_chat.post_chat", return_value=fake_reply) as mocked:
        draft, reason = onto_propose._ask_model({"tables": []}, None)
    assert mocked.called
    assert reason == ""
    assert draft is not None
    assert len(draft.objects) == 1
    assert draft.objects[0].table == "bronze.public_customers"
