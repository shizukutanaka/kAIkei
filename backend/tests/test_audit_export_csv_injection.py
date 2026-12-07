"""監査ZIP内CSVの数式インジェクション回帰テスト。

DBなしでエンドポイント本体を呼び、ZIPへ実際に書かれるセルを確認する。
総勘定元帳CSVには摘要・科目名、操作証跡CSVにはパス・User-Agentという
利用者入力由来の文字列が入る。
"""

import csv
import io
import zipfile
from datetime import date, datetime
from decimal import Decimal
from types import SimpleNamespace
from uuid import uuid4

from app.api.v1.endpoints.audit import export_audit_package


class _Result:
    def __init__(self, rows=None, scalar=None):
        self.rows = rows or []
        self.scalar = scalar

    def all(self):
        return self.rows

    def scalars(self):
        return self

    def scalar_one_or_none(self):
        return self.scalar


class _FakeDb:
    """export_audit_package が実行する3本のクエリ結果を順に返す。"""

    def __init__(self, results):
        self.results = list(results)

    async def execute(self, _stmt):
        return self.results.pop(0)


def _rows(zip_body: bytes, name: str) -> list[list[str]]:
    archive = zipfile.ZipFile(io.BytesIO(zip_body))
    text = archive.read(name).decode("utf-8-sig")
    return list(csv.reader(io.StringIO(text)))


async def test_audit_package_neutralises_formula_like_user_text():
    company_id = uuid4()
    account = SimpleNamespace(account_code="1000", account_name='=HYPERLINK("http://example.invalid")')
    header = SimpleNamespace(journal_number="JRN-00000001", transaction_date=date(2026, 6, 15))
    line = SimpleNamespace(amount=Decimal("1000"), debit_credit="debit", description="=cmd|'/c calc'!A1")
    log = SimpleNamespace(
        log_id=uuid4(),
        user_id=None,
        action="journal.create",
        resource_type="journal",
        resource_id="",
        method="POST",
        path="@evil",
        status_code=200,
        ip_address="",
        user_agent="\tagent",
        created_at=datetime(2026, 6, 15, 12, 0, 0),
    )
    company = SimpleNamespace(company_name="監査商事")
    db = _FakeDb([
        _Result(rows=[(header, line, account)]),
        _Result(rows=[log]),
        _Result(scalar=company),
    ])

    response = await export_audit_package(
        company_id=company_id,
        current_user=SimpleNamespace(),
        db=db,
    )

    ledger_rows = _rows(response.body, "general_ledger.csv")
    assert ledger_rows[1][3] == '\'=HYPERLINK("http://example.invalid")'
    assert ledger_rows[1][6] == "'=cmd|'/c calc'!A1"

    audit_rows = _rows(response.body, "audit_logs.csv")
    assert audit_rows[1][6] == "'@evil"
    assert audit_rows[1][9] == "'\tagent"


async def test_audit_package_preserves_negative_amounts():
    company_id = uuid4()
    account = SimpleNamespace(account_code="1000", account_name="現金")
    header = SimpleNamespace(journal_number="JRN-00000001", transaction_date=date(2026, 6, 15))
    line = SimpleNamespace(amount=Decimal("-1000"), debit_credit="debit", description="修正仕訳")
    company = SimpleNamespace(company_name="監査商事")
    db = _FakeDb([
        _Result(rows=[(header, line, account)]),
        _Result(rows=[]),
        _Result(scalar=company),
    ])

    response = await export_audit_package(
        company_id=company_id,
        current_user=SimpleNamespace(),
        db=db,
    )

    ledger_rows = _rows(response.body, "general_ledger.csv")
    assert ledger_rows[1][4] == "-1000"
