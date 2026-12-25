import logging
import math
from datetime import date
from types import SimpleNamespace

import pytest

import app.services.integrations.freee_adapter as freee_adapter_module
from app.services.integrations.freee_adapter import FreeeAccountingAdapter
from app.services.integrations.generic_csv_adapter import GenericCsvAdapter
from app.services.integrations.yayoi_adapter import YayoiAccountingAdapter

SAMPLE_YAYOI_CSV = """取引日,伝票番号,借方科目コード,借方科目名,借方補助科目,借方金額,貸方科目コード,貸方科目名,貸方補助科目,貸方金額,摘要,税区分,部門
2026/04/15,Y-000001,1110,現金,,5000,4110,売上,,5000,現金売上,1,営業部
2026/04/16,Y-000002,1120,預金,,10000,4110,売上,,10000,振込売上,1,営業部
"""

SAMPLE_GENERIC_CSV = """取引日,伝票番号,借方科目コード,借方科目名,借方金額,貸方科目コード,貸方科目名,貸方金額,摘要,税区分,部門
2026/04/15,GEN-001,1110,現金,5000,4110,売上,5000,現金売上,1,営業部
2026/04/16,GEN-002,1120,預金,10000,4110,売上,10000,振込売上,1,営業部
"""

UNBALANCED_CSV = """取引日,伝票番号,借方科目コード,借方科目名,借方金額,貸方科目コード,貸方科目名,貸方金額,摘要,税区分,部門
2026/04/15,BAD-001,1110,現金,5000,4110,売上,3000,貸借不一致,1,営業部
"""

# freeeの振替形式CSV（勘定科目は名称、税区分はラベル、金額は桁区切り）。
SAMPLE_FREEE_CSV = """発生日,取引No,借方勘定科目,借方金額,借方税区分,貸方勘定科目,貸方金額,貸方税区分,摘要
2026/04/15,F-001,現金,"5,000",対象外,売上高,"5,000",課税売上10%,現金売上
2026/04/16,F-002,普通預金,"10,000",対象外,売上高,"10,000",課税売上10%,振込売上
"""

_MISSING = object()


def _freee_api_journal(item_id, txn_date="2026-04-15", debit_amount=5000, credit_amount=5000):
    debit_detail = {
        "debit_credit": "debit",
        "account_item_id": 1110,
        "account_item_name": "現金",
        "sub_account_item_name": "本店",
        "tax_id": 0,
        "section_name": "営業部",
    }
    credit_detail = {
        "debit_credit": "credit",
        "account_item_id": 4110,
        "account_item_name": "売上高",
        "sub_account_item_name": "",
        "tax_id": 1,
        "section_name": "営業部",
    }
    if debit_amount is not _MISSING:
        debit_detail["amount"] = debit_amount
    if credit_amount is not _MISSING:
        credit_detail["amount"] = credit_amount
    return {
        "id": item_id,
        "date": txn_date,
        "description": f"仕訳{item_id}",
        "details": [debit_detail, credit_detail],
    }


def _patch_freee_journals_api(monkeypatch, journals):
    class _FakeClient:
        async def __aenter__(self):
            return self

        async def __aexit__(self, *args):
            return False

        async def get(self, *args, **kwargs):
            return SimpleNamespace(status_code=200, text="", json=lambda: {"journals": journals})

    monkeypatch.setattr(freee_adapter_module.httpx, "AsyncClient", _FakeClient)


def _authenticated_freee_adapter():
    adapter = FreeeAccountingAdapter()
    adapter._access_token = "token"
    adapter._company_id = 123
    return adapter


class TestYayoiAdapter:
    def test_parse_csv(self):
        adapter = YayoiAccountingAdapter()
        journals = adapter.parse_csv(SAMPLE_YAYOI_CSV)

        assert len(journals) == 2
        assert journals[0].transaction_date == date(2026, 4, 15)
        assert journals[0].journal_number == "Y-000001"
        assert journals[0].summary == "現金売上"
        assert len(journals[0].lines) == 2
        assert journals[0].lines[0]["debit_credit"] == "debit"
        assert journals[0].lines[0]["amount"] == 5000.0
        assert journals[0].lines[1]["debit_credit"] == "credit"
        assert journals[0].lines[1]["amount"] == 5000.0

    def test_software_info(self):
        adapter = YayoiAccountingAdapter()
        assert adapter.software_code == "yayoi_accounting"
        assert adapter.software_name == "弥生会計"
        assert adapter.supports_csv is True
        assert adapter.supports_api is False

    def test_empty_csv(self):
        adapter = YayoiAccountingAdapter()
        journals = adapter.parse_csv("取引日,伝票番号,借方科目コード\n")
        assert len(journals) == 0

    def test_nonempty_extra_cells_are_not_imported_silently(self):
        csv_text = (
            "取引日,伝票番号,借方科目コード,借方科目名,借方補助科目,借方金額,貸方科目コード,貸方科目名,貸方補助科目,貸方金額,摘要,税区分,部門\n"
            "2026/04/15,Y-BAD,1110,現金,,5000,4110,売上,,5000,余分なセル,1,営業部,9999\n"
            "2026/04/16,Y-000002,1120,預金,,10000,4110,売上,,10000,正常行,1,営業部\n"
        )
        adapter = YayoiAccountingAdapter()

        journals = adapter.parse_csv(csv_text)

        assert [journal.journal_number for journal in journals] == ["Y-000002"]
        errors = adapter.get_parse_errors()
        assert len(errors) == 1
        assert errors[0]["row"] == 2
        assert "ヘッダより多い非空セル" in errors[0]["errors"][0]

    def test_trailing_empty_extra_cells_keep_existing_import_behavior(self):
        csv_text = (
            "取引日,伝票番号,借方科目コード,借方科目名,借方補助科目,借方金額,貸方科目コード,貸方科目名,貸方補助科目,貸方金額,摘要,税区分,部門\n"
            "2026/04/15,Y-000001,1110,現金,,5000,4110,売上,,5000,末尾空セル,1,営業部,\n"
        )
        adapter = YayoiAccountingAdapter()

        journals = adapter.parse_csv(csv_text)

        assert [journal.journal_number for journal in journals] == ["Y-000001"]
        assert adapter.get_parse_errors() == []


class TestGenericCsvAdapter:
    def test_parse_csv(self):
        adapter = GenericCsvAdapter()
        journals = adapter.parse_csv(SAMPLE_GENERIC_CSV)

        assert len(journals) == 2
        assert journals[0].transaction_date == date(2026, 4, 15)
        assert journals[0].journal_number == "GEN-001"
        assert len(journals[0].lines) == 2

    def test_validate_valid(self):
        adapter = GenericCsvAdapter()
        journals = adapter.parse_csv(SAMPLE_GENERIC_CSV)
        result = adapter.validate_import(journals)

        assert result["total"] == 2
        assert result["valid"] == 2
        assert result["errors"] == 0
        assert result["is_valid"] is True

    def test_validate_unbalanced(self):
        adapter = GenericCsvAdapter()
        journals = adapter.parse_csv(UNBALANCED_CSV)
        result = adapter.validate_import(journals)

        assert result["errors"] == 1
        assert result["is_valid"] is False
        assert len(result["error_details"]) == 1
        assert "貸借不一致" in result["error_details"][0]["errors"][0]

    def test_nonempty_extra_cells_are_not_imported_silently(self):
        csv_text = (
            "取引日,伝票番号,借方科目コード,借方科目名,借方金額,貸方科目コード,貸方科目名,貸方金額,摘要,税区分,部門\n"
            "2026/04/15,BAD-EXTRA,1110,現金,5000,4110,売上,5000,余分なセル,1,営業部,9999\n"
            "2026/04/16,GEN-002,1120,預金,10000,4110,売上,10000,正常行,1,営業部\n"
        )
        adapter = GenericCsvAdapter()

        journals = adapter.parse_csv(csv_text)

        assert [journal.journal_number for journal in journals] == ["GEN-002"]
        errors = adapter.get_parse_errors()
        assert len(errors) == 1
        assert errors[0]["row"] == 2
        assert "ヘッダより多い非空セル" in errors[0]["errors"][0]

    def test_trailing_empty_extra_cells_keep_existing_import_behavior(self):
        csv_text = (
            "取引日,伝票番号,借方科目コード,借方科目名,借方金額,貸方科目コード,貸方科目名,貸方金額,摘要,税区分,部門\n"
            "2026/04/15,GEN-001,1110,現金,5000,4110,売上,5000,末尾空セル,1,営業部,\n"
        )
        adapter = GenericCsvAdapter()

        journals = adapter.parse_csv(csv_text)

        assert len(journals) == 1
        assert journals[0].journal_number == "GEN-001"
        assert adapter.get_parse_errors() == []

    def test_normal_row_is_unchanged_by_extra_cell_guard(self):
        adapter = GenericCsvAdapter()

        journals = adapter.parse_csv(SAMPLE_GENERIC_CSV)

        assert len(journals) == 2
        assert journals[0].journal_number == "GEN-001"
        assert adapter.get_parse_errors() == []

    def test_software_info(self):
        adapter = GenericCsvAdapter()
        assert adapter.software_code == "generic_csv"
        assert adapter.supports_csv is True
        assert adapter.supports_api is False

    def test_custom_column_mapping(self):
        custom_mapping = {
            "transaction_date": "Date",
            "journal_number": "VoucherNo",
            "debit_account_code": "DrCode",
            "debit_account_name": "DrName",
            "debit_amount": "DrAmount",
            "credit_account_code": "CrCode",
            "credit_account_name": "CrName",
            "credit_amount": "CrAmount",
            "summary": "Notes",
            "tax_category": "Tax",
            "department": "Dept",
        }
        custom_csv = "Date,VoucherNo,DrCode,DrName,DrAmount,CrCode,CrName,CrAmount,Notes,Tax,Dept\n2026/05/01,C-001,1000,Cash,8000,4000,Sales,8000,Test sale,1,Sales\n"
        adapter = GenericCsvAdapter(column_mapping=custom_mapping)
        journals = adapter.parse_csv(custom_csv)

        assert len(journals) == 1
        assert journals[0].journal_number == "C-001"
        assert journals[0].summary == "Test sale"


class TestFreeeCsvImport:
    def test_supports_csv(self):
        adapter = FreeeAccountingAdapter()
        assert adapter.supports_csv is True

    def test_parse_csv(self):
        adapter = FreeeAccountingAdapter()
        journals = adapter.parse_csv(SAMPLE_FREEE_CSV)

        assert len(journals) == 2
        assert journals[0].transaction_date == date(2026, 4, 15)
        assert journals[0].journal_number == "F-001"
        assert journals[0].summary == "現金売上"
        assert len(journals[0].lines) == 2
        # 名称ベース: 借方=現金, 貸方=売上高
        assert journals[0].lines[0]["account_name"] == "現金"
        assert journals[0].lines[0]["amount"] == 5000.0
        assert journals[0].lines[1]["account_name"] == "売上高"
        # 桁区切りカンマを含む金額が正しくパースされる
        assert journals[1].lines[0]["amount"] == 10000.0

    def test_tax_label_mapping(self):
        adapter = FreeeAccountingAdapter()
        journals = adapter.parse_csv(SAMPLE_FREEE_CSV)
        credit_line = journals[0].lines[1]
        assert credit_line["tax_type"] == "tax_10_ex"

    def test_validate_name_based_import_is_valid(self):
        """freeeは科目コードを持たないが、名称で識別できれば有効と判定される。"""
        adapter = FreeeAccountingAdapter()
        journals = adapter.parse_csv(SAMPLE_FREEE_CSV)
        result = adapter.validate_import(journals)

        assert result["total"] == 2
        assert result["valid"] == 2
        assert result["is_valid"] is True

    def test_nonempty_extra_cells_are_not_imported_silently(self):
        csv_text = (
            "発生日,取引No,借方勘定科目,借方金額,借方税区分,貸方勘定科目,貸方金額,貸方税区分,摘要\n"
            "2026/04/15,F-BAD,現金,5000,対象外,売上高,5000,課税売上10%,余分なセル,9999\n"
            "2026/04/16,F-002,普通預金,10000,対象外,売上高,10000,課税売上10%,正常行\n"
        )
        adapter = FreeeAccountingAdapter()

        journals = adapter.parse_csv(csv_text)

        assert [journal.journal_number for journal in journals] == ["F-002"]
        errors = adapter.get_parse_errors()
        assert len(errors) == 1
        assert errors[0]["row"] == 2
        assert "ヘッダより多い非空セル" in errors[0]["errors"][0]

    def test_trailing_empty_extra_cells_keep_existing_import_behavior(self):
        csv_text = (
            "発生日,取引No,借方勘定科目,借方金額,借方税区分,貸方勘定科目,貸方金額,貸方税区分,摘要\n"
            "2026/04/15,F-001,現金,5000,対象外,売上高,5000,課税売上10%,末尾空セル,\n"
        )
        adapter = FreeeAccountingAdapter()

        journals = adapter.parse_csv(csv_text)

        assert [journal.journal_number for journal in journals] == ["F-001"]
        assert adapter.get_parse_errors() == []


class TestFreeeApiImport:
    @pytest.mark.parametrize("broken_amount", [
        None,
        "not-a-number",
        "9" * 400,
        10**400,
        float("inf"),
        float("nan"),
    ])
    async def test_broken_amount_skips_only_that_journal(self, monkeypatch, caplog, broken_amount):
        adapter = _authenticated_freee_adapter()
        _patch_freee_journals_api(monkeypatch, [
            _freee_api_journal(1),
            _freee_api_journal(2, credit_amount=broken_amount),
            _freee_api_journal(3),
        ])

        with caplog.at_level(logging.WARNING, logger=freee_adapter_module.__name__):
            journals = await adapter.fetch_journals(date(2026, 4, 1), date(2026, 4, 30))

        assert [journal.journal_number for journal in journals] == ["F-1", "F-3"]
        assert all(math.isfinite(line["amount"]) for journal in journals for line in journal.lines)
        assert "Skipping malformed freee journal F-2" in caplog.text
        errors = adapter.get_parse_errors()
        assert len(errors) == 1
        assert errors[0]["row"] == 2
        assert errors[0]["journal_number"] == "F-2"

    async def test_missing_amount_is_not_filled_with_zero(self, monkeypatch, caplog):
        adapter = _authenticated_freee_adapter()
        _patch_freee_journals_api(monkeypatch, [
            _freee_api_journal(1),
            _freee_api_journal(2, credit_amount=_MISSING),
            _freee_api_journal(3),
        ])

        with caplog.at_level(logging.WARNING, logger=freee_adapter_module.__name__):
            journals = await adapter.fetch_journals(date(2026, 4, 1), date(2026, 4, 30))

        assert [journal.journal_number for journal in journals] == ["F-1", "F-3"]
        assert all(line["amount"] != 0 for journal in journals for line in journal.lines)
        assert "Skipping malformed freee journal F-2" in caplog.text
        assert len(adapter.get_parse_errors()) == 1

    async def test_broken_date_skips_only_that_journal(self, monkeypatch, caplog):
        adapter = _authenticated_freee_adapter()
        _patch_freee_journals_api(monkeypatch, [
            _freee_api_journal(1),
            _freee_api_journal(2, txn_date="not-a-date"),
            _freee_api_journal(3),
        ])

        with caplog.at_level(logging.WARNING, logger=freee_adapter_module.__name__):
            journals = await adapter.fetch_journals(date(2026, 4, 1), date(2026, 4, 30))

        assert [journal.journal_number for journal in journals] == ["F-1", "F-3"]
        assert "Skipping malformed freee journal F-2" in caplog.text
        errors = adapter.get_parse_errors()
        assert len(errors) == 1
        assert errors[0]["journal_number"] == "F-2"

    async def test_valid_journals_keep_existing_conversion(self, monkeypatch):
        adapter = _authenticated_freee_adapter()
        _patch_freee_journals_api(monkeypatch, [
            _freee_api_journal(1, debit_amount=5000, credit_amount=5000),
            _freee_api_journal(2, debit_amount="10000", credit_amount="10000"),
        ])

        journals = await adapter.fetch_journals(date(2026, 4, 1), date(2026, 4, 30))

        assert len(journals) == 2
        assert journals[0].transaction_date == date(2026, 4, 15)
        assert journals[0].journal_number == "F-1"
        assert journals[0].summary == "仕訳1"
        assert journals[0].source_software == "freee_accounting"
        assert journals[0].lines[0] == {
            "debit_credit": "debit",
            "account_code": "1110",
            "account_name": "現金",
            "sub_account_name": "本店",
            "amount": 5000.0,
            "tax_type": "non_taxable",
            "department": "営業部",
        }
        assert journals[0].lines[1]["amount"] == 5000.0
        assert journals[0].lines[1]["tax_type"] == "tax_10_ex"
        assert journals[1].lines[0]["amount"] == 10000.0
        assert journals[1].lines[1]["amount"] == 10000.0
        assert adapter.get_parse_errors() == []


class TestParseErrorsAreNotSilent:
    cases = [
        (
            YayoiAccountingAdapter,
            "取引日,伝票番号,借方科目コード,借方科目名,借方補助科目,借方金額,貸方科目コード,貸方科目名,貸方補助科目,貸方金額,摘要\n"
            "BAD,Y-1,1110,現金,,5000,4110,売上,,5000,壊れた日付\n"
            "2026/04/15,Y-2,1110,現金,,5000,4110,売上,,5000,正常\n",
        ),
        (
            GenericCsvAdapter,
            "取引日,伝票番号,借方科目コード,借方科目名,借方金額,貸方科目コード,貸方科目名,貸方金額,摘要\n"
            "BAD,G-1,1110,現金,5000,4110,売上,5000,壊れた日付\n"
            "2026/04/15,G-2,1110,現金,5000,4110,売上,5000,正常\n",
        ),
        (
            FreeeAccountingAdapter,
            "発生日,取引No,借方勘定科目,借方金額,貸方勘定科目,貸方金額,摘要\n"
            "BAD,F-1,現金,5000,売上高,5000,壊れた日付\n"
            "2026/04/15,F-2,現金,5000,売上高,5000,正常\n",
        ),
    ]

    def test_bad_rows_are_exposed_as_parse_errors(self):
        for adapter_class, csv_text in self.cases:
            adapter = adapter_class()
            journals = adapter.parse_csv(csv_text)

            assert len(journals) == 1
            errors = adapter.get_parse_errors()
            assert len(errors) == 1, f"{adapter_class.__name__} が壊れた行を報告していない"
            assert errors[0]["row"] == 2
            assert "日付" in errors[0]["errors"][0] or "time data" in errors[0]["errors"][0]

    def test_parse_error_count_is_merged_into_validation_report(self):
        for adapter_class, csv_text in self.cases:
            adapter = adapter_class()
            journals = adapter.parse_csv(csv_text)
            report = adapter.validate_import(journals)
            merged = adapter.merge_parse_errors(report)

            assert merged["total"] == 2
            assert merged["valid"] == 1
            assert merged["errors"] == 1
            assert merged["is_valid"] is False
            assert merged["error_details"][0]["row"] == 2


class TestBaseValidateImport:
    def test_missing_account_code_and_name_flagged(self):
        from app.services.integrations.base_adapter import ImportedJournal

        journal = ImportedJournal(
            transaction_date=date(2026, 4, 15),
            journal_number="X-1",
            summary="科目なし",
            lines=[
                {"debit_credit": "debit", "account_code": "", "account_name": "", "amount": 100.0},
                {"debit_credit": "credit", "account_code": "", "account_name": "", "amount": 100.0},
            ],
            source_software="generic_csv",
        )
        result = GenericCsvAdapter().validate_import([journal])
        assert result["is_valid"] is False
        assert any("科目が空" in e for e in result["error_details"][0]["errors"])
