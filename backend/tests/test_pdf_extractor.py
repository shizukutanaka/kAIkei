
import math

import pytest

from app.services.ai.pdf_extractor import PdfTextExtractor


class TestPdfTextExtractor:
    def test_is_pdf_valid(self):
        pdf_header = b"%PDF-1.4 some content"
        assert PdfTextExtractor.is_pdf(pdf_header) is True

    def test_is_pdf_invalid(self):
        text_header = b"Hello World"
        assert PdfTextExtractor.is_pdf(text_header) is False

    def test_is_pdf_empty(self):
        assert PdfTextExtractor.is_pdf(b"") is False

    def test_extract_from_non_pdf_returns_empty(self):
        result = PdfTextExtractor.extract(b"Hello World")
        assert result == ""

    def test_extract_structured_amounts(self):

        entities = PdfTextExtractor.extract_structured(b"dummy")
        # Without a real PDF, raw_text will be empty but structure is valid
        assert "raw_text" in entities
        assert "amounts" in entities
        assert "dates" in entities
        assert "tax_rates" in entities
        assert "potential_partner_names" in entities

    def test_extract_structured_partner_names(self):
        entities = PdfTextExtractor.extract_structured(b"dummy")
        assert isinstance(entities["potential_partner_names"], list)

    @pytest.mark.parametrize(
        ("text", "expected_date"),
        [
            ("Date: 2026/4/15 / Total: 11,000", "2026/4/15"),
            ("発行日 2026年4月15日 合計 ¥11,000", "2026年4月15日"),
        ],
    )
    def test_extract_structured_amounts_exclude_date_fragments(self, monkeypatch, text, expected_date):
        monkeypatch.setattr(PdfTextExtractor, "extract", staticmethod(lambda _b: text))

        entities = PdfTextExtractor.extract_structured(b"%PDF-dummy")

        assert entities["amounts"] == [11000.0]
        assert 202.0 not in entities["amounts"]
        assert 6.0 not in entities["amounts"]
        assert 4.0 not in entities["amounts"]
        assert 15.0 not in entities["amounts"]
        assert 2026.0 not in entities["amounts"]
        assert entities["dates"] == [expected_date]

    @pytest.mark.parametrize(
        ("text", "expected_amount", "date_fragments"),
        [
            ("発行日 2026-04-15 合計 ¥11,000", 11000.0, [2026.0, 4.0, 15.0]),
            ("Date: 2026.04.15 / Total: 11,000", 11000.0, [2026.04, 4.0, 15.0]),
            ("2026-04-15 振込 5000円", 5000.0, [2026.0, 4.0, 15.0]),
        ],
    )
    def test_extract_structured_amounts_exclude_hyphen_and_dot_date_fragments(
        self, monkeypatch, text, expected_amount, date_fragments
    ):
        monkeypatch.setattr(PdfTextExtractor, "extract", staticmethod(lambda _b: text))

        entities = PdfTextExtractor.extract_structured(b"%PDF-dummy")

        assert entities["amounts"] == [expected_amount]
        for fragment in date_fragments:
            assert fragment not in entities["amounts"]
        assert entities["dates"] == []

    @pytest.mark.parametrize(
        ("text", "expected_amount"),
        [
            ("金額 5000円", 5000.0),
            ("¥1,234,567", 1234567.0),
            ("1234.56", 1234.56),
        ],
    )
    def test_extract_structured_amount_formats(self, monkeypatch, text, expected_amount):
        monkeypatch.setattr(PdfTextExtractor, "extract", staticmethod(lambda _b: text))

        entities = PdfTextExtractor.extract_structured(b"%PDF-dummy")

        assert entities["amounts"] == [expected_amount]

    def test_extract_structured_amounts_ignore_non_finite_candidates(self, monkeypatch):
        overflowing_digits = "9" * 400
        text = f"口座番号 {overflowing_digits} 合計 ¥11,000"
        monkeypatch.setattr(PdfTextExtractor, "extract", staticmethod(lambda _b: text))

        entities = PdfTextExtractor.extract_structured(b"%PDF-dummy")

        assert entities["amounts"] == [11000.0]
        assert all(math.isfinite(amount) for amount in entities["amounts"])

    def test_extract_structured_tax_rates_ignore_non_finite_candidates(self, monkeypatch):
        overflowing_digits = "9" * 400
        text = f"税率 {overflowing_digits}% 消費税 10%"
        monkeypatch.setattr(PdfTextExtractor, "extract", staticmethod(lambda _b: text))

        entities = PdfTextExtractor.extract_structured(b"%PDF-dummy")

        assert entities["tax_rates"] == [0.1]
        assert all(math.isfinite(rate) for rate in entities["tax_rates"])

    def test_extract_structured_dates_and_tax_rates_unchanged(self, monkeypatch):
        text = "発行日 2026年4月15日 消費税 10%"
        monkeypatch.setattr(PdfTextExtractor, "extract", staticmethod(lambda _b: text))

        entities = PdfTextExtractor.extract_structured(b"%PDF-dummy")

        assert entities["dates"] == ["2026年4月15日"]
        assert entities["tax_rates"] == [0.1]
