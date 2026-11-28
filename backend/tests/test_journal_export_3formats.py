"""3形式（freee・弥生・マネーフォワード）書き出しと共通ルール表のテスト。

同じ仕訳から3形式を作り、列数・文字コード・ルール表の効き方を固定する。
列数や文字コードが崩れると会計ソフト側で誤って取り込まれるため、
サンプルの全行について構造を検証する。サンプルは銀行明細から作られる
典型的な仕訳（普通預金への入金・普通預金からの支払い）の形にする。
"""
import csv
import io
from datetime import date
from decimal import Decimal

import pytest

from app.services.journal_export import (
    ExportFormatError,
    ExportJournal,
    ExportLine,
    build_freee_csv,
    build_freee_rows,
    build_moneyforward_csv,
    build_moneyforward_rows,
    build_yayoi_csv,
    encode_yayoi_csv,
    validate_export_rows,
)
from app.services.journal_rule_table import JournalRuleTable


def _parse(text: str) -> list[list[str]]:
    return list(csv.reader(io.StringIO(text)))


def _bank_journals() -> list[ExportJournal]:
    """銀行CSV由来の典型的な仕訳2件（入金・出金）。"""
    return [
        ExportJournal(
            transaction_date=date(2026, 4, 1),
            summary="売掛金の回収",
            journal_number="JRN-0001",
            lines=[
                ExportLine(
                    debit_credit="debit",
                    account_name="普通預金",
                    account_code="101",
                    amount=Decimal("220000"),
                ),
                ExportLine(
                    debit_credit="credit",
                    account_name="売掛金",
                    account_code="103",
                    amount=Decimal("220000"),
                ),
            ],
        ),
        ExportJournal(
            transaction_date=date(2026, 4, 15),
            summary="事務所家賃の支払い",
            journal_number="JRN-0002",
            lines=[
                ExportLine(
                    debit_credit="debit",
                    account_name="地代家賃",
                    account_code="833",
                    amount=Decimal("110000"),
                    tax_amount=Decimal("10000"),
                    tax_category="課税仕入10%",
                ),
                ExportLine(
                    debit_credit="credit",
                    account_name="普通預金",
                    account_code="101",
                    amount=Decimal("110000"),
                ),
            ],
        ),
    ]


class TestColumnCounts:
    def test_freee_every_row_has_12_columns(self):
        rows = _parse(build_freee_csv(_bank_journals()))
        assert rows[0][0] == "収支区分"  # ヘッダ行
        assert len(rows) == 1 + 4  # ヘッダ + 仕訳明細4行
        for row in rows:
            assert len(row) == 12

    def test_freee_values_are_faithful(self):
        rows = build_freee_rows(_bank_journals())
        body = rows[1:]
        # 入金: 借方（普通預金）は支出、貸方（売掛金）は収入として出す
        assert body[0][0] == "支出"
        assert body[0][1] == "2026/04/01"
        assert body[0][2] == "普通預金"
        assert body[0][4] == "220000"
        assert body[1][0] == "収入"
        assert body[1][2] == "売掛金"
        # 家賃: 税区分と税額が仕訳の値のまま出る
        assert body[2][2] == "地代家賃"
        assert body[2][3] == "課税仕入10%"
        assert body[2][4] == "110000"
        assert body[2][5] == "10000"

    def test_moneyforward_every_row_has_27_columns(self):
        rows = _parse(build_moneyforward_csv(_bank_journals()))
        assert rows[0][0] == "取引No"  # ヘッダ行
        assert len(rows) == 1 + 2  # ヘッダ + 仕訳2件（1件1行）
        for row in rows:
            assert len(row) == 27

    def test_moneyforward_values_are_faithful(self):
        rows = build_moneyforward_rows(_bank_journals())
        row = rows[1]
        assert row[0] == "JRN-0001"
        assert row[1] == "2026/04/01"
        assert row[2] == "普通預金"
        assert row[8] == "220000"
        assert row[10] == "売掛金"
        assert row[16] == "220000"
        assert row[18] == "売掛金の回収"
        assert row[25] == "JRN-0001"

    def test_yayoi_every_row_has_25_columns(self):
        rows = _parse(build_yayoi_csv(_bank_journals()))
        assert len(rows) == 2
        for row in rows:
            assert len(row) == 25


class TestYayoiEncoding:
    def test_yayoi_bytes_are_shift_jis_not_utf8(self):
        payload = encode_yayoi_csv(build_yayoi_csv(_bank_journals()))
        # Shift_JIS として読み戻せる
        text = payload.decode("cp932")
        assert "普通預金" in text
        # 日本語を含むため UTF-8 としては読めない（= Shift_JIS で出ている）
        with pytest.raises(UnicodeDecodeError):
            payload.decode("utf-8")

    def test_encode_yayoi_rejects_characters_outside_shift_jis(self):
        journal = ExportJournal(
            transaction_date=date(2026, 4, 1),
            summary="絵文字😀を含む摘要",
            lines=[
                ExportLine(debit_credit="debit", account_name="普通預金", amount=Decimal("100")),
                ExportLine(debit_credit="credit", account_name="現金", amount=Decimal("100")),
            ],
        )
        with pytest.raises(ExportFormatError):
            encode_yayoi_csv(build_yayoi_csv([journal]))


class TestFormatValidation:
    def test_valid_rows_pass_for_all_formats(self):
        journals = _bank_journals()
        validate_export_rows("freee", build_freee_rows(journals))
        validate_export_rows("moneyforward", build_moneyforward_rows(journals))
        from app.services.journal_export import build_yayoi_rows

        validate_export_rows("yayoi", build_yayoi_rows(journals))

    def test_wrong_column_count_is_caught_before_writing(self):
        rows = build_freee_rows(_bank_journals())
        rows[1] = rows[1][:-1]  # 1列欠けた行を混ぜる
        with pytest.raises(ExportFormatError):
            validate_export_rows("freee", rows)

    def test_wrong_header_is_caught(self):
        rows = build_moneyforward_rows(_bank_journals())
        rows[0] = ["取引No"] + rows[0][1:]
        rows[0][1] = "日付"  # ヘッダが定義と違う
        with pytest.raises(ExportFormatError):
            validate_export_rows("moneyforward", rows)

    def test_unknown_format_is_caught(self):
        with pytest.raises(ExportFormatError):
            validate_export_rows("unknown-format", [])


class TestSharedRuleTable:
    def _table(self) -> JournalRuleTable:
        return JournalRuleTable.from_csv_text(
            "account_code,account_name,tax_category\n"
            "833,地代家賃（本社）,課税仕入れ10%\n"
        )

    def test_one_rule_change_reaches_all_three_formats(self):
        journals = _bank_journals()
        rules = self._table()

        freee_text = build_freee_csv(journals, rules)
        yayoi_text = build_yayoi_csv(journals, rules)
        mf_text = build_moneyforward_csv(journals, rules)

        for text in (freee_text, yayoi_text, mf_text):
            assert "地代家賃（本社）" in text
            assert "課税仕入れ10%" in text
        # ルールが無い科目は仕訳側の名前のまま変わらない
        for text in (freee_text, yayoi_text, mf_text):
            assert "普通預金" in text

    def test_without_table_the_journal_values_are_used(self):
        journals = _bank_journals()
        for text in (
            build_freee_csv(journals),
            build_yayoi_csv(journals),
            build_moneyforward_csv(journals),
        ):
            assert "地代家賃" in text
            assert "地代家賃（本社）" not in text

    def test_export_does_not_mutate_the_journal(self):
        journals = _bank_journals()
        build_freee_csv(journals, self._table())
        build_yayoi_csv(journals, self._table())
        build_moneyforward_csv(journals, self._table())
        line = journals[1].lines[0]
        assert line.account_name == "地代家賃"
        assert line.tax_category == "課税仕入10%"

    def test_rule_table_round_trips_through_a_file(self, tmp_path):
        table = self._table()
        path = tmp_path / "journal_rules.csv"
        table.save(path)
        loaded = JournalRuleTable.load(path)
        assert loaded.lookup("833") is not None
        assert loaded.lookup("833").account_name == "地代家賃（本社）"
        assert loaded.lookup("101") is None

    def test_rule_table_requires_account_code_column(self):
        with pytest.raises(ValueError):
            JournalRuleTable.from_csv_text("name,tax\n雑費,対象外\n")
