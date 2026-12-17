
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

    def test_extract_structured_dates_and_tax_rates_unchanged(self, monkeypatch):
        text = "発行日 2026年4月15日 消費税 10%"
        monkeypatch.setattr(PdfTextExtractor, "extract", staticmethod(lambda _b: text))

        entities = PdfTextExtractor.extract_structured(b"%PDF-dummy")

        assert entities["dates"] == ["2026年4月15日"]
        assert entities["tax_rates"] == [0.1]
