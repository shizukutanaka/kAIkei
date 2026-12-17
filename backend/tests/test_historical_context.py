"""AI 仕訳推論が使う過去パターン取得の回帰テスト。"""
import uuid
from contextlib import asynccontextmanager
from datetime import date
from decimal import Decimal

import pytest
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine
from sqlalchemy.pool import StaticPool

from app.core.database import Base
from app.models.models import Account, JournalHeader, JournalLine, SubAccount
from app.services.ai.historical_context import HistoricalContextProvider

pytestmark = pytest.mark.asyncio


@asynccontextmanager
async def sqlite_session():
    engine = create_async_engine(
        "sqlite+aiosqlite:///:memory:",
        connect_args={"check_same_thread": False},
        poolclass=StaticPool,
    )
    tables = [Account.__table__, SubAccount.__table__, JournalHeader.__table__, JournalLine.__table__]
    async with engine.begin() as conn:
        await conn.run_sync(lambda sync_conn: Base.metadata.create_all(sync_conn, tables=tables))
    try:
        async with async_sessionmaker(engine, expire_on_commit=False)() as session:
            yield session
    finally:
        await engine.dispose()


def _account(company_id, code, name):
    return Account(
        company_id=company_id,
        account_code=code,
        account_name=name,
        account_type="expense" if code.startswith("5") else "asset",
        debit_credit="debit",
    )


async def _add_posted_journal(session, company_id, journal_number, summary, lines, transaction_date):
    header = JournalHeader(
        company_id=company_id,
        journal_number=journal_number,
        transaction_date=transaction_date,
        summary=summary,
        approval_status="posted",
        created_by=uuid.uuid4(),
    )
    session.add(header)
    await session.flush()
    for line_number, account, amount, debit_credit, sub_account_id in lines:
        session.add(JournalLine(
            journal_header_id=header.journal_header_id,
            line_number=line_number,
            debit_credit=debit_credit,
            account_id=account.account_id,
            sub_account_id=sub_account_id,
            amount=Decimal(amount),
        ))
    await session.flush()


async def test_get_account_patterns_uses_the_lines_direct_account_and_aggregates_matches():
    company_id = uuid.uuid4()
    async with sqlite_session() as session:
        supplies = _account(company_id, "5000", "消耗品費")
        cash = _account(company_id, "1000", "現金")
        indirect = _account(company_id, "9999", "補助科目経由の科目")
        session.add_all([supplies, cash, indirect])
        await session.flush()

        sub_account = SubAccount(
            account_id=indirect.account_id,
            sub_account_code="99",
            sub_account_name="別科目への補助科目",
        )
        session.add(sub_account)
        await session.flush()

        # 借方は sub_account 経由なら indirect に辿れる配置にして、
        # 明細本来の account_id（supplies）を使うことを結果で固定する。
        await _add_posted_journal(session, company_id, "J-1", "消耗品 購入", [
            (1, supplies, "1000", "debit", sub_account.sub_account_id),
            (2, cash, "1000", "credit", None),
        ], date(2026, 6, 10))
        await _add_posted_journal(session, company_id, "J-2", "事務所の消耗品", [
            (1, supplies, "3000", "debit", sub_account.sub_account_id),
            (2, cash, "3000", "credit", None),
        ], date(2026, 6, 11))
        await _add_posted_journal(session, company_id, "J-3", "家賃 支払い", [
            (1, supplies, "9999", "debit", None),
            (2, cash, "9999", "credit", None),
        ], date(2026, 6, 12))

        patterns = await HistoricalContextProvider.get_account_patterns(
            session, company_id, ["消耗品"]
        )

    by_key = {(p["account_code"], p["debit_credit"]): p for p in patterns}
    assert set(by_key) == {("5000", "debit"), ("1000", "credit")}

    supplies_pattern = by_key[("5000", "debit")]
    assert supplies_pattern["account_name"] == "消耗品費"
    assert supplies_pattern["count"] == 2
    assert supplies_pattern["total_amount"] == 4000.0
    assert supplies_pattern["avg_amount"] == 2000.0
    assert supplies_pattern["sample_summaries"] == ["事務所の消耗品", "消耗品 購入"]
    assert all("家賃" not in summary for summary in supplies_pattern["sample_summaries"])
