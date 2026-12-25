"""仕訳CSV取り込みの import ループ単体テスト。

DBを必要とする実HTTP経路は test_journal_csv_import_db.py が見る。ここでは
FastAPI の依存性注入を通さず endpoint 関数を直接呼び、CSV行の判定部分を
DBなしで検証する。
"""
import uuid
from io import BytesIO
from types import SimpleNamespace

import pytest
from fastapi import UploadFile

import app.api.v1.endpoints.journals as journals_module


class _ScalarResult:
    def __init__(self, rows):
        self._rows = rows

    def all(self):
        return self._rows


class _ExecuteResult:
    def __init__(self, rows):
        self._rows = rows

    def scalars(self):
        return _ScalarResult(self._rows)


class _FakeDb:
    def __init__(self, accounts):
        self._accounts = accounts
        self.added = []

    async def execute(self, _query):
        return _ExecuteResult(self._accounts)

    def add(self, row):
        self.added.append(row)

    async def flush(self):
        return None


def _accounts():
    return [
        SimpleNamespace(account_id=uuid.uuid4(), account_name="現金", account_code="1000"),
        SimpleNamespace(account_id=uuid.uuid4(), account_name="売上", account_code="4000"),
    ]


def _upload(content: str) -> UploadFile:
    return UploadFile(BytesIO(content.encode("utf-8")), filename="journals.csv")


async def _call_import(monkeypatch, content: str):
    db = _FakeDb(_accounts())

    async def fake_insert_with_number(db_arg, company_id, factory):
        return SimpleNamespace(journal_header_id=uuid.uuid4())

    monkeypatch.setattr(journals_module, "insert_with_number", fake_insert_with_number)
    result = await journals_module.import_journals_csv(
        company_id=uuid.uuid4(),
        file=_upload(content),
        current_user=SimpleNamespace(user_id=uuid.uuid4()),
        db=db,
    )
    return result, db


@pytest.mark.asyncio
async def test_nonempty_extra_cells_are_reported_not_imported(monkeypatch):
    result, db = await _call_import(monkeypatch, (
        "取引日,借方勘目,貸方勘目,摘要,金額\n"
        "2026-06-15,現金,売上,余分なセル,1000,9999\n"
    ))

    assert result["imported"] == 0
    assert result["total_rows"] == 1
    assert len(result["errors"]) == 1
    assert "ヘッダより多い非空セル" in result["errors"][0]
    assert db.added == []


@pytest.mark.asyncio
async def test_trailing_empty_extra_cells_keep_existing_import_behavior(monkeypatch):
    result, db = await _call_import(monkeypatch, (
        "取引日,借方勘目,貸方勘目,摘要,金額\n"
        "2026-06-15,現金,売上,末尾空セル,1000,\n"
    ))

    assert result["imported"] == 1
    assert result["errors"] == []
    assert len(db.added) == 2
