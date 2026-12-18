"""銀行明細CSVの汎用取り込み（文字コード・日付・列対応・読み飛ばし報告）のテスト。

金銭データの取り込みで最も悪いのは「黙って行が消える」こと。読めなかった行は
必ず理由つきで返ること、銀行ごとに違うファイル形式（Shift_JIS、日付表記、
列名、金額1列形式）を吸収できることを固定する。
"""
from datetime import date
from decimal import Decimal

from app.services.bank_reconciliation import (
    decode_statement_bytes,
    import_keys_for_rows,
    parse_bank_csv,
    parse_bank_csv_detailed,
)

HEADER = "取引日,入金額,出金額,残高,摘要,振込人名カナ\n"


class TestDecodeStatementBytes:
    def test_utf8_with_bom(self):
        text = "取引日,入金額\n2026/04/15,1000\n"
        assert decode_statement_bytes(text.encode("utf-8-sig")) == text

    def test_shift_jis(self):
        text = "取引日,入金額\n2026/04/15,1000\n"
        assert decode_statement_bytes(text.encode("cp932")) == text

    def test_undecodable_raises_with_reason(self):
        import pytest

        with pytest.raises(ValueError, match="文字コード"):
            decode_statement_bytes(b"\xff\xfe\x00\x01\x82\x83\x84")


class TestDateFormats:
    def _parse_one(self, date_text: str):
        result = parse_bank_csv_detailed(HEADER + f"{date_text},1000,,5000,入金,テスト\n")
        assert result.skipped == []
        return result.rows[0].transaction_date

    def test_slash(self):
        assert self._parse_one("2026/04/15") == date(2026, 4, 15)

    def test_slash_single_digits(self):
        assert self._parse_one("2026/4/5") == date(2026, 4, 5)

    def test_dash(self):
        assert self._parse_one("2026-04-15") == date(2026, 4, 15)

    def test_compact(self):
        assert self._parse_one("20260415") == date(2026, 4, 15)

    def test_japanese_separated(self):
        assert self._parse_one("2026年4月15日") == date(2026, 4, 15)

    def test_era_reiwa(self):
        assert self._parse_one("R08/04/15") == date(2026, 4, 15)
        assert self._parse_one("令和8年4月15日") == date(2026, 4, 15)

    def test_era_heisei(self):
        assert self._parse_one("H31/04/30") == date(2019, 4, 30)

    def test_fullwidth_digits(self):
        assert self._parse_one("２０２６/０４/１５") == date(2026, 4, 15)

    def test_bad_date_is_reported_not_dropped(self):
        result = parse_bank_csv_detailed(HEADER + "15/04/2026,1000,,5000,入金,テスト\n")
        assert result.rows == []
        assert len(result.skipped) == 1
        assert result.skipped[0].row_number == 2
        assert "日付" in result.skipped[0].reason


class TestColumnVariations:
    def test_bank_specific_headers(self):
        # お預り金額/お支払金額 型の列名（大手銀行のCSVで使われる表記）
        csv_text = (
            "日付,お支払金額,お預り金額,お取引後残高,お取引内容\n"
            "2026/04/15,,10000,110000,振込 テスト\n"
            "2026/04/16,3000,,107000,引落 デンキ\n"
        )
        result = parse_bank_csv_detailed(csv_text)
        assert result.skipped == []
        assert [r.direction for r in result.rows] == ["deposit", "withdrawal"]
        assert result.rows[0].amount == Decimal("10000")

    def test_column_map_override(self):
        csv_text = "年月日,入,出,コメント\n2026/04/15,1000,,テスト\n"
        result = parse_bank_csv_detailed(
            csv_text,
            column_map={"date": "年月日", "deposit": "入", "withdrawal": "出", "description": "コメント"},
        )
        assert result.skipped == []
        assert result.rows[0].amount == Decimal("1000")
        assert result.rows[0].description == "テスト"

    def test_single_amount_with_direction_column(self):
        csv_text = (
            "日付,入出金区分,金額,摘要\n"
            "2026/04/15,入金,10000,振込\n"
            "2026/04/16,出金,3000,引落\n"
        )
        result = parse_bank_csv_detailed(csv_text)
        assert result.skipped == []
        assert [(r.direction, r.amount) for r in result.rows] == [
            ("deposit", Decimal("10000")),
            ("withdrawal", Decimal("3000")),
        ]

    def test_single_amount_negative_is_withdrawal(self):
        csv_text = "日付,金額,摘要\n2026/04/15,-3000,カード利用\n"
        result = parse_bank_csv_detailed(csv_text)
        assert result.skipped == []
        assert result.rows[0].direction == "withdrawal"
        assert result.rows[0].amount == Decimal("3000")

    def test_single_amount_positive_without_direction_is_reported(self):
        # 方向が決められない行を、勝手に入金として取り込むことはしない。
        csv_text = "日付,金額,摘要\n2026/04/15,3000,不明\n"
        result = parse_bank_csv_detailed(csv_text)
        assert result.rows == []
        assert len(result.skipped) == 1
        assert "方向" in result.skipped[0].reason

    def test_both_amounts_is_reported(self):
        result = parse_bank_csv_detailed(HEADER + "2026/04/15,1000,500,5000,混在,テスト\n")
        assert result.rows == []
        assert len(result.skipped) == 1
        assert "両方" in result.skipped[0].reason

    def test_nonnumeric_deposit_does_not_fall_back_to_withdrawal(self):
        # 壊れた入金額を「空欄」と見なして出金として取り込むと、入出金が逆の仕訳になる。
        for bad_cell in ("abc", "¥", '","'):
            result = parse_bank_csv_detailed(HEADER + f"2026/04/15,{bad_cell},300,5000,引落,テスト\n")
            assert result.rows == []
            assert len(result.skipped) == 1
            assert "入金額" in result.skipped[0].reason

    def test_nonnumeric_withdrawal_does_not_fall_back_to_deposit(self):
        result = parse_bank_csv_detailed(HEADER + "2026/04/15,1000,abc,5000,入金,テスト\n")
        assert result.rows == []
        assert len(result.skipped) == 1
        assert "出金額" in result.skipped[0].reason

    def test_zero_in_unused_amount_column_is_treated_as_empty(self):
        result = parse_bank_csv_detailed(HEADER + "2026/04/15,0,300,5000,引落,テスト\n")
        assert result.skipped == []
        assert result.rows[0].direction == "withdrawal"
        assert result.rows[0].amount == Decimal("300")

    def test_nonfinite_amount_is_reported(self):
        result = parse_bank_csv_detailed(HEADER + "2026/04/15,NaN,,5000,入金,テスト\n")
        assert result.rows == []
        assert len(result.skipped) == 1
        assert "入金額" in result.skipped[0].reason
        assert "数値" in result.skipped[0].reason

    def test_no_amount_is_reported(self):
        result = parse_bank_csv_detailed(HEADER + "2026/04/15,,,5000,空,テスト\n")
        assert result.rows == []
        assert len(result.skipped) == 1

    def test_trailing_blank_lines_are_ignored(self):
        result = parse_bank_csv_detailed(HEADER + "2026/04/15,1000,,5000,入金,テスト\n\n\n")
        assert len(result.rows) == 1
        assert result.skipped == []

    def test_field_larger_than_csv_limit_raises_valueerror_with_reason(self):
        # 131072バイトを超えるフィールドは csv.Error（field larger than field limit）
        # を起こす。これを素通りさせるとエンドポイントでは理由のない500になり
        # 取り込み全体が落ちるため、理由つきの ValueError へ変換して止める。
        import pytest

        huge_field = "x" * 140000
        csv_text = HEADER + f"2026/04/15,1000,,5000,{huge_field},テスト\n"
        with pytest.raises(ValueError, match="CSVファイルの形式が不正"):
            parse_bank_csv_detailed(csv_text)

    def test_parse_bank_csv_compat_returns_only_rows(self):
        rows = parse_bank_csv(HEADER + "2026/04/15,1000,,5000,入金,テスト\nBAD,1,,2,x,y\n")
        assert len(rows) == 1


class TestStructureValidation:
    def test_duplicate_headers_reject_the_whole_import_with_the_column_names(self):
        import pytest

        csv_text = (
            "取引日,入金額,残高,残高\n"
            "2026/04/15,1000,5000,9999\n"
        )
        with pytest.raises(ValueError) as exc_info:
            parse_bank_csv_detailed(csv_text)

        message = str(exc_info.value)
        assert "重複" in message
        assert "残高" in message

    def test_duplicate_headers_after_stripping_whitespace_are_rejected(self):
        import pytest

        csv_text = (
            "取引日,入金額,残高, 残高\n"
            "2026/04/15,1000,5000,9999\n"
        )
        with pytest.raises(ValueError, match="残高"):
            parse_bank_csv_detailed(csv_text)

    def test_duplicate_empty_headers_are_rejected(self):
        import pytest

        csv_text = (
            "取引日,入金額,,\n"
            "2026/04/15,1000,5000,9999\n"
        )
        with pytest.raises(ValueError) as exc_info:
            parse_bank_csv_detailed(csv_text)

        assert "（空の列名）" in str(exc_info.value)

    def test_nonempty_cells_beyond_the_header_are_reported_for_that_row_only(self):
        csv_text = (
            "取引日,入金額,摘要\n"
            "2026/04/15,1000,正常1\n"
            "2026/04/16,2000,列ずれ,unexpected-extra\n"
            "2026/04/17,3000,正常2\n"
        )

        result = parse_bank_csv_detailed(csv_text)

        assert [row.row_number for row in result.rows] == [2, 4]
        assert len(result.skipped) == 1
        assert result.skipped[0].row_number == 3
        assert "ヘッダより多い非空セル" in result.skipped[0].reason

    def test_empty_cells_beyond_the_header_remain_accepted(self):
        result = parse_bank_csv_detailed(HEADER + "2026/04/15,1000,,5000,入金,テスト,\n")

        assert result.skipped == []
        assert len(result.rows) == 1
        assert result.rows[0].amount == Decimal("1000")

    def test_blank_line_with_only_empty_extra_cells_is_ignored(self):
        result = parse_bank_csv_detailed(HEADER + "2026/04/15,1000,,5000,入金,テスト\n,,,,,,\n")

        assert len(result.rows) == 1
        assert result.skipped == []


class TestImportKeys:
    def test_identical_rows_in_one_file_get_distinct_keys(self):
        csv_text = HEADER + (
            "2026/04/15,,1100,5000,コピー用紙,\n"
            "2026/04/15,,1100,3900,コピー用紙,\n"
        )
        rows = parse_bank_csv_detailed(csv_text).rows
        assert len(rows) == 2

        keys = import_keys_for_rows(rows)

        assert len(keys) == 2
        assert len(set(keys)) == 2  # 出現回数が入るので正当な2件を誤判定しない
        assert all(len(key) == 64 for key in keys)

    def test_same_file_produces_the_same_key_set_on_reimport(self):
        csv_text = HEADER + (
            "2026/04/15,,1100,5000,コピー用紙,\n"
            "2026/04/15,,1100,3900,コピー用紙,\n"
        )
        first = import_keys_for_rows(parse_bank_csv_detailed(csv_text).rows)
        second = import_keys_for_rows(parse_bank_csv_detailed(csv_text).rows)
        assert first == second

    def test_amount_scale_does_not_change_the_key(self):
        a = parse_bank_csv_detailed(HEADER + "2026/04/15,,1100,5000,コピー用紙,\n").rows
        b = parse_bank_csv_detailed(HEADER + "2026/04/15,,1100.00,5000,コピー用紙,\n").rows
        assert import_keys_for_rows(a) == import_keys_for_rows(b)


class TestStorageBoundaries:
    def test_invalid_balance_is_reported_not_silently_dropped(self):
        result = parse_bank_csv_detailed(HEADER + "2026/04/15,1000,,abc,入金,テスト\n")

        assert result.rows == []
        assert len(result.skipped) == 1
        assert "残高" in result.skipped[0].reason

    def test_amount_with_more_than_four_decimal_places_is_reported(self):
        # bank_statement_lines.amount は numeric(15,4)。小数5桁以上を通すと
        # PostgreSQL が黙って丸め、CSVの金額と帳簿上の金額が変わる。
        result = parse_bank_csv_detailed(HEADER + "2026/04/15,1000.12345,,5000,入金,テスト\n")

        assert result.rows == []
        assert len(result.skipped) == 1
        assert "小数" in result.skipped[0].reason

    def test_amount_beyond_numeric_15_4_is_reported(self):
        result = parse_bank_csv_detailed(HEADER + "2026/04/15,100000000000,,5000,入金,テスト\n")

        assert result.rows == []
        assert len(result.skipped) == 1
        assert "桁" in result.skipped[0].reason

    def test_numeric_15_4_boundary_is_accepted(self):
        result = parse_bank_csv_detailed(HEADER + "2026/04/15,99999999999.9999,,5000,入金,テスト\n")

        assert result.skipped == []
        assert result.rows[0].amount == Decimal("99999999999.9999")

    def test_counterparty_longer_than_storage_is_reported(self):
        result = parse_bank_csv_detailed(HEADER + f"2026/04/15,1000,,5000,入金,{'x' * 201}\n")

        assert result.rows == []
        assert len(result.skipped) == 1
        assert "振込人名" in result.skipped[0].reason

    def test_zero_balance_is_preserved(self):
        result = parse_bank_csv_detailed(HEADER + "2026/04/15,1000,,0,入金,テスト\n")

        assert result.skipped == []
        assert result.rows[0].balance == Decimal("0")

    def test_balance_chain_mismatch_is_reported_in_ascending_order(self):
        result = parse_bank_csv_detailed(HEADER + (
            "2026/04/15,1000,,5000,入金,A\n"
            "2026/04/16,,300,9999,出金,B\n"
        ))

        assert [row.row_number for row in result.rows] == [2]
        assert len(result.skipped) == 1
        assert result.skipped[0].row_number == 3
        assert "残高検算" in result.skipped[0].reason

    def test_balance_chain_detects_a_missing_transaction(self):
        result = parse_bank_csv_detailed(HEADER + (
            "2026/04/15,1000,,5000,入金,A\n"
            "2026/04/17,1000,,7000,入金,C\n"
        ))

        assert [row.row_number for row in result.rows] == [2]
        assert len(result.skipped) == 1
        assert result.skipped[0].row_number == 3
        assert "取り込み漏れ" in result.skipped[0].reason

    def test_balance_chain_mismatch_is_reported_in_descending_order(self):
        result = parse_bank_csv_detailed(HEADER + (
            "2026/04/16,,300,4700,出金,B\n"
            "2026/04/15,1000,,9999,入金,A\n"
        ))

        assert [row.row_number for row in result.rows] == [2]
        assert len(result.skipped) == 1
        assert result.skipped[0].row_number == 3
        assert "残高検算" in result.skipped[0].reason

    def test_valid_descending_balance_chain_is_accepted(self):
        result = parse_bank_csv_detailed(HEADER + (
            "2026/04/16,,300,4700,出金,B\n"
            "2026/04/15,1000,,5000,入金,A\n"
        ))

        assert result.skipped == []
        assert [row.row_number for row in result.rows] == [2, 3]
