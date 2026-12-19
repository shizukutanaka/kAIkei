"""CSV入力の共通境界（形式エラー・行数・JSON文字列サイズ）の回帰テスト。"""
import uuid

import httpx
import pytest
import pytest_asyncio

from app.core import csv_input
from app.core.csv_input import csv_dict_reader, validate_csv_text_size
from app.core.deps import CurrentUser
from app.services import journal_rule_table, payroll_wage_import
from app.services.attendance_import import AttendanceImportService
from app.services.bank_reconciliation import parse_bank_csv_detailed
from app.services.bonus_import import BonusImportService
from app.services.integrations.freee_adapter import FreeeAccountingAdapter
from app.services.integrations.generic_csv_adapter import GenericCsvAdapter
from app.services.integrations.yayoi_adapter import YayoiAccountingAdapter
from app.services.journal_rule_table import JournalRuleTable
from app.services.payroll_wage_import import PayrollWageImportService
from app.services.revision_import import RevisionImportService
from app.services.santei_import import SanteiImportService


def _oversized_field_csv(header: str, row_tail: str) -> str:
    return header + "\n" + "x" * 131073 + row_tail + "\n"


def test_csv_field_limit_error_is_converted_to_reasoned_value_error():
    reader = csv_dict_reader("a\n" + "x" * 131073 + "\n")

    with pytest.raises(ValueError, match="CSVファイルの形式が不正です"):
        list(reader)


def test_csv_rows_over_limit_are_rejected():
    reader = csv_dict_reader("a\n1\n2\n", max_rows=1)

    with pytest.raises(ValueError, match="行数が上限"):
        list(reader)


@pytest.mark.parametrize(
    ("header", "duplicate_label"),
    [
        ("取引日,借方金額,借方金額,貸方金額", "借方金額"),
        ("取引日,借方金額, 借方金額,貸方金額", "借方金額"),
        ("取引日,,", "（空の列名）"),
    ],
)
def test_duplicate_csv_headers_are_rejected_when_iterating_without_fieldnames(header, duplicate_label):
    reader = csv_dict_reader(header + "\n2026/04/15,1000,9999,1000\n")

    with pytest.raises(ValueError) as exc_info:
        list(reader)

    message = str(exc_info.value)
    assert "重複" in message
    assert duplicate_label in message
    assert "どの値を使うか判断できない" in message


def test_duplicate_csv_headers_are_rejected_when_fieldnames_are_accessed():
    reader = csv_dict_reader("取引日,残高,残高\n2026/04/15,5000,9999\n")

    with pytest.raises(ValueError) as exc_info:
        _ = reader.fieldnames

    message = str(exc_info.value)
    assert "重複" in message
    assert "残高" in message


def test_generic_csv_adapter_propagates_duplicate_headers_instead_of_overwriting_values():
    csv_text = "取引日,借方金額,借方金額,貸方金額\n2026/04/15,1000,9999,1000\n"

    with pytest.raises(ValueError, match="重複"):
        GenericCsvAdapter().parse_csv(csv_text)


def test_csv_without_duplicate_headers_and_with_trailing_blank_lines_is_unchanged():
    reader = csv_dict_reader("a,b\n1,2\n\n\n")

    assert reader.fieldnames == ["a", "b"]
    assert list(reader) == [{"a": "1", "b": "2"}]


def test_csv_text_size_counts_utf8_bytes_not_character_count():
    validate_csv_text_size("あ" * 10, max_bytes=30)
    with pytest.raises(csv_input.CsvUploadTooLargeError, match="50MB|上限"):
        validate_csv_text_size("あ" * 11, max_bytes=30)


def test_csv_text_with_unpaired_surrogate_is_rejected_as_invalid():
    with pytest.raises(ValueError, match="UTF-8として表せない文字"):
        validate_csv_text_size("x" * 13 + "\ud800", max_bytes=50)


def test_payroll_csv_text_size_limit_is_enforced_before_parsing(monkeypatch):
    monkeypatch.setattr(payroll_wage_import, "MAX_CSV_UPLOAD_BYTES", 10)

    with pytest.raises(csv_input.CsvUploadTooLargeError, match="上限"):
        PayrollWageImportService.parse_csv("社員番号,賃金\nE1,1000\n")


def test_rule_table_rejects_non_utf8_file_with_reason(tmp_path):
    path = tmp_path / "rules.csv"
    path.write_bytes(b"account_code,account_name\n1000,\xff\n")

    with pytest.raises(ValueError, match="UTF-8"):
        JournalRuleTable.load(path)


def test_rule_table_rejects_file_over_size_limit(tmp_path, monkeypatch):
    monkeypatch.setattr(journal_rule_table, "MAX_CSV_UPLOAD_BYTES", 16)
    path = tmp_path / "rules.csv"
    path.write_text("account_code,account_name\n1000,現金\n", encoding="utf-8")

    with pytest.raises(ValueError, match="50MB|上限"):
        JournalRuleTable.load(path)


@pytest.mark.parametrize(
    ("parse", "header", "row"),
    [
        (PayrollWageImportService.parse_csv, "社員番号,賃金\n", "E1,1000\n"),
        (AttendanceImportService.parse_csv, "社員番号,時給,時間外\n", "E1,2000,1\n"),
        (BonusImportService.parse_csv, "被保険者整理番号,氏名,支給年月日,賞与額\n", "1,A,2025-07-10,1000\n"),
        (
            SanteiImportService.parse_csv,
            "被保険者整理番号,氏名,生年月日,支払月,支払基礎日数,通貨支給\n",
            "1,A,1985-04-01,4,30,300000\n",
        ),
        (
            RevisionImportService.parse_csv,
            "被保険者整理番号,氏名,支払月,支払基礎日数,通貨支給,固定的賃金変動\n",
            "1,A,4,30,300000,1\n",
        ),
        (parse_bank_csv_detailed, "取引日,入金額,出金額,残高,摘要,振込人名カナ\n", "2026/04/15,1000,,5000,入金,A\n"),
        (lambda text: GenericCsvAdapter().parse_csv(text), "取引日,伝票番号,借方科目コード,借方科目名,借方金額,貸方科目コード,貸方科目名,貸方金額,摘要\n", "2026/04/15,G-1,1110,現金,5000,4110,売上,5000,摘要\n"),
        (lambda text: YayoiAccountingAdapter().parse_csv(text), "取引日,伝票番号,借方科目コード,借方科目名,借方補助科目,借方金額,貸方科目コード,貸方科目名,貸方補助科目,貸方金額,摘要\n", "2026/04/15,Y-1,1110,現金,,5000,4110,売上,,5000,摘要\n"),
        (lambda text: YayoiAccountingAdapter().parse_master_csv(text), "科目コード,科目名,科目分類,貸借区分\n", "1110,現金,資産,借方\n"),
        (lambda text: FreeeAccountingAdapter().parse_csv(text), "発生日,取引No,借方勘定科目,借方金額,貸方勘定科目,貸方金額,摘要\n", "2026/04/15,F-1,現金,5000,売上高,5000,摘要\n"),
        (JournalRuleTable.from_csv_text, "account_code,account_name,tax_category\n", "1000,現金,対象外\n"),
    ],
)
def test_reachable_csv_parsers_share_the_row_limit(monkeypatch, parse, header, row):
    monkeypatch.setattr(csv_input, "MAX_CSV_ROWS", 2)

    with pytest.raises(ValueError, match="行数が上限"):
        parse(header + row * 3)


@pytest.mark.parametrize(
    ("parse", "csv_text"),
    [
        (PayrollWageImportService.parse_csv, _oversized_field_csv("社員番号,賃金", ",1000")),
        (AttendanceImportService.parse_csv, _oversized_field_csv("社員番号,時給,時間外", ",2000,1")),
        (BonusImportService.parse_csv, _oversized_field_csv("被保険者整理番号,氏名,支給年月日,賞与額", ",A,2025-07-10,1000")),
        (SanteiImportService.parse_csv, _oversized_field_csv("被保険者整理番号,氏名,生年月日,支払月,支払基礎日数,通貨支給", ",A,1985-04-01,4,30,300000")),
        (RevisionImportService.parse_csv, _oversized_field_csv("被保険者整理番号,氏名,支払月,支払基礎日数,通貨支給,固定的賃金変動", ",A,4,30,300000,1")),
        (lambda text: GenericCsvAdapter().parse_csv(text), _oversized_field_csv("取引日,伝票番号", ",G-1")),
        (lambda text: YayoiAccountingAdapter().parse_csv(text), _oversized_field_csv("取引日,伝票番号", ",Y-1")),
        (lambda text: YayoiAccountingAdapter().parse_master_csv(text), _oversized_field_csv("科目コード,科目名", ",現金")),
        (lambda text: FreeeAccountingAdapter().parse_csv(text), _oversized_field_csv("発生日,取引No", ",F-1")),
        (JournalRuleTable.from_csv_text, _oversized_field_csv("account_code,account_name", ",現金")),
    ],
)
def test_reachable_parsers_convert_csv_field_errors_to_value_errors(parse, csv_text):
    with pytest.raises(ValueError, match="CSVファイルの形式が不正です"):
        parse(csv_text)


def test_yayoi_master_csv_normal_row_shape_is_unchanged():
    master = YayoiAccountingAdapter().parse_master_csv(
        "科目コード,科目名,科目分類,貸借区分\n"
        "1110,現金,資産,借方\n"
    )

    assert master.accounts == [{
        "account_code": "1110",
        "account_name": "現金",
        "account_type": "資産",
        "debit_credit": "借方",
    }]
    assert master.partners == []
    assert master.departments == []


@pytest_asyncio.fixture
async def no_db_api(monkeypatch):
    """DB不要のCSV計算APIをASGI経由で叩く。認証とDBアクセス系middlewareだけをテスト用に通す。"""
    from app.core.deps import get_current_user
    from app.main import app
    from app.middleware.audit_log import AuditLogMiddleware
    from app.middleware.idempotency import IdempotencyMiddleware
    from app.middleware.ip_restriction import IpRestrictionMiddleware
    from app.middleware.rate_limit import RateLimitMiddleware

    async def passthrough(self, request, call_next):
        return await call_next(request)

    for cls in (AuditLogMiddleware, IdempotencyMiddleware, IpRestrictionMiddleware, RateLimitMiddleware):
        monkeypatch.setattr(cls, "dispatch", passthrough)

    async def current_user():
        return CurrentUser(
            user_id=uuid.uuid4(),
            tenant_id=uuid.uuid4(),
            email="csv-boundary@example.com",
            display_name="csv-boundary",
            role="admin",
            permissions=[],
        )

    app.dependency_overrides[get_current_user] = current_user
    transport = httpx.ASGITransport(app=app, raise_app_exceptions=False)
    try:
        async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
            yield client
    finally:
        app.dependency_overrides.pop(get_current_user, None)


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("path", "payload"),
    [
        (
            "/api/v1/payroll/bonus/import-generate",
            {"csv_text": _oversized_field_csv("被保険者整理番号,氏名,支給年月日,賞与額", ",A,2025-07-10,1000"), "fiscal_year": 2025},
        ),
        (
            "/api/v1/payroll/monthly-revision/import-judge",
            {"csv_text": _oversized_field_csv("被保険者整理番号,氏名,支払月,支払基礎日数,通貨支給,固定的賃金変動", ",A,4,30,300000,1"), "start_year": 2025},
        ),
        (
            "/api/v1/payroll/santei/import-generate",
            {"csv_text": _oversized_field_csv("被保険者整理番号,氏名,生年月日,支払月,支払基礎日数,通貨支給", ",A,1985-04-01,4,30,300000"), "applicable_year": 2025},
        ),
        (
            "/api/v1/payroll/attendance/import-overtime-pay",
            {"csv_text": _oversized_field_csv("社員番号,時給,時間外", ",2000,1")},
        ),
        (
            "/api/v1/payroll/labor-insurance/import-calculate",
            {"csv_text": _oversized_field_csv("社員番号,賃金", ",1000"), "business_type": "general"},
        ),
    ],
)
async def test_payroll_import_endpoints_return_422_not_500_for_oversized_fields(no_db_api, path, payload):
    response = await no_db_api.post(path, json=payload)

    assert response.status_code == 422, response.text
    assert "CSVファイルの形式が不正です" in response.json()["detail"]


@pytest.mark.asyncio
async def test_monthly_close_contains_oversized_field_error_in_the_failed_form(no_db_api):
    response = await no_db_api.post(
        "/api/v1/payroll/monthly-close/run",
        json={
            "fiscal_year": 2025,
            "target_month": 6,
            "attendance_csv": _oversized_field_csv("社員番号,時給,時間外", ",2000,1"),
            "labor_insurance_csv": "社員番号,賃金\nE1,1000000\n",
        },
    )

    assert response.status_code == 200, response.text
    outcome = next(x for x in response.json()["outcomes"] if x["form"] == "attendance_overtime")
    assert outcome["status"] == "failed"
    assert "CSVファイルの形式が不正です" in outcome["detail"]


@pytest.mark.asyncio
async def test_integration_import_endpoint_rejects_rows_over_limit(no_db_api, monkeypatch):
    monkeypatch.setattr(csv_input, "MAX_CSV_ROWS", 1)
    csv_text = (
        "取引日,伝票番号,借方科目コード,借方科目名,借方金額,貸方科目コード,貸方科目名,貸方金額,摘要\n"
        "2026/04/15,G-1,1110,現金,5000,4110,売上,5000,摘要1\n"
        "2026/04/16,G-2,1110,現金,5000,4110,売上,5000,摘要2\n"
    )

    response = await no_db_api.post(
        "/api/v1/integrations/import-csv/generic_csv",
        files={"file": ("journals.csv", csv_text.encode(), "text/csv")},
    )

    assert response.status_code == 400, response.text
    assert "行数が上限" in response.json()["detail"]
