"""CSV取り込みの数値入力が、壊れた値を別の値へ化かさないことのテスト。"""
import pytest

from app.services.attendance_import import AttendanceImportService
from app.services.bonus_import import BonusImportService
from app.services.payroll_wage_import import PayrollWageImportService
from app.services.revision_import import RevisionImportService
from app.services.santei_import import SanteiImportService


@pytest.mark.parametrize("token", ["NaN", "Infinity"])
@pytest.mark.parametrize(
    ("csv_template", "parse"),
    [
        ("社員番号,賃金\nE1,{token}\n", PayrollWageImportService.parse_csv),
        ("社員番号,時給,時間外\nE1,{token},1\n", AttendanceImportService.parse_csv),
        (
            "被保険者整理番号,氏名,支給年月日,賞与額\n1,A,2025-07-10,{token}\n",
            BonusImportService.parse_csv,
        ),
        (
            "被保険者整理番号,氏名,生年月日,支払月,支払基礎日数,通貨支給\n1,A,1985-04-01,4,30,{token}\n",
            SanteiImportService.parse_csv,
        ),
        (
            "被保険者整理番号,氏名,支払月,支払基礎日数,通貨支給,固定的賃金変動\n1,A,4,30,{token},1\n",
            RevisionImportService.parse_csv,
        ),
    ],
)
def test_nonfinite_amounts_are_rejected_as_value_errors(csv_template, parse, token):
    with pytest.raises(ValueError, match="finite|数値"):
        parse(csv_template.format(token=token))


@pytest.mark.parametrize("raw", ["1x7", "1x", "17abc"])
@pytest.mark.parametrize(
    ("csv_template", "parse"),
    [
        (
            "被保険者整理番号,氏名,生年月日,支払月,支払基礎日数,通貨支給\n1,A,1985-04-01,4,{raw},300000\n",
            SanteiImportService.parse_csv,
        ),
        (
            "被保険者整理番号,氏名,支払月,支払基礎日数,通貨支給,固定的賃金変動\n1,A,4,{raw},300000,1\n",
            RevisionImportService.parse_csv,
        ),
    ],
)
def test_payment_basis_days_is_not_reassembled_from_embedded_digits(csv_template, parse, raw):
    """`1x7` を 17 へ黙って組み替えない（支払基礎日数は法定判定の入力）。"""
    with pytest.raises(ValueError, match="invalid payment_basis_days"):
        parse(csv_template.format(raw=raw))


@pytest.mark.parametrize(
    ("csv_text", "parse"),
    [
        (
            "被保険者整理番号,氏名,生年月日,支払月,支払基礎日数,通貨支給\n1,A,1985-04-01,4月,30日,300000\n",
            SanteiImportService.parse_csv,
        ),
        (
            "被保険者整理番号,氏名,支払月,支払基礎日数,通貨支給,固定的賃金変動\n1,A,4月,30日,300000,1\n",
            RevisionImportService.parse_csv,
        ),
    ],
)
def test_single_month_or_day_suffix_is_still_accepted(csv_text, parse):
    rows = parse(csv_text)
    assert rows[0].month == 4
    assert rows[0].payment_basis_days == 30
