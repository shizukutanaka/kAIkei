import asyncio
import os
import uuid
from datetime import date
from decimal import Decimal

import pytest
from sqlalchemy import delete, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

from app.models.models import Account, BankStatementLine, Company, JournalHeader, JournalLine, Tenant
from app.services import bank_reconciliation

pytestmark = [pytest.mark.db, pytest.mark.asyncio(loop_scope="module")]


async def _seed_bank_journal_line(db_session, company_id, user_id, amount, txn_date, desc):
    account = Account(
        company_id=company_id, account_code="1120", account_name="普通預金",
        account_type="asset", debit_credit="debit",
    )
    db_session.add(account)
    await db_session.flush()
    header = JournalHeader(
        company_id=company_id, journal_number="J-0001", transaction_date=txn_date, created_by=user_id,
    )
    db_session.add(header)
    await db_session.flush()
    line = JournalLine(
        journal_header_id=header.journal_header_id, line_number=1, debit_credit="debit",
        account_id=account.account_id, amount=amount, description=desc,
    )
    db_session.add(line)
    await db_session.flush()
    return account.account_id, line.journal_line_id


async def test_import_and_auto_reconcile(db_session, seed_company):
    tid, cid, uid = seed_company["tenant_id"], seed_company["company_id"], seed_company["user_id"]
    account_id, jline_id = await _seed_bank_journal_line(
        db_session, cid, uid, Decimal("10000"), date(2026, 4, 15), "カイケイ",
    )

    csv_text = (
        "取引日,入金額,出金額,残高,摘要,振込人名カナ\n"
        "2026/04/15,\"10,000\",,\"110,000\",振込入金,カイケイ\n"
    )
    lines = await bank_reconciliation.import_statement_csv(db_session, tid, cid, csv_text)
    assert len(lines) == 1
    assert lines[0].is_reconciled is False

    result = await bank_reconciliation.auto_reconcile(db_session, cid, account_id)
    assert result["matched"] == 1

    reconciled = await bank_reconciliation.list_statement_lines(db_session, cid, reconciled=True)
    assert len(reconciled) == 1
    assert reconciled[0].reconciled_journal_line_id == jline_id

    # unmatch reverses it
    await bank_reconciliation.unmatch(db_session, cid, reconciled[0].bank_statement_line_id)
    assert await bank_reconciliation.list_statement_lines(db_session, cid, reconciled=True) == []


async def test_same_csv_is_not_imported_twice(db_session, seed_company):
    """同じCSVを2回取り込んでも、2回目は重複として理由つきで読み飛ばす。"""
    tid, cid = seed_company["tenant_id"], seed_company["company_id"]
    csv_text = (
        "取引日,入金額,出金額,残高,摘要,振込人名カナ\n"
        "2026/04/15,,1100,5000,コピー用紙,\n"
    )

    first_lines, first_skipped = await bank_reconciliation.import_statement_detailed(db_session, tid, cid, csv_text)
    assert len(first_lines) == 1
    assert first_skipped == []
    assert first_lines[0].dedupe_key is not None

    second_lines, second_skipped = await bank_reconciliation.import_statement_detailed(db_session, tid, cid, csv_text)

    assert second_lines == []
    assert len(second_skipped) == 1
    assert second_skipped[0].row_number == 2
    assert "既に取り込み済み" in second_skipped[0].reason


async def test_identical_rows_in_one_file_are_both_imported(db_session, seed_company):
    """同日・同摘要・同額の正当な2件は、出現回数で区別して両方取り込む。"""
    tid, cid = seed_company["tenant_id"], seed_company["company_id"]
    csv_text = (
        "取引日,入金額,出金額,残高,摘要,振込人名カナ\n"
        "2026/04/15,,1100,5000,コピー用紙,\n"
        "2026/04/15,,1100,3900,コピー用紙,\n"
    )

    lines, skipped = await bank_reconciliation.import_statement_detailed(db_session, tid, cid, csv_text)

    assert skipped == []
    assert len(lines) == 2
    assert len({line.dedupe_key for line in lines}) == 2


async def test_overlapping_csv_imports_only_new_rows(db_session, seed_company):
    """期間が重なるCSVでは、重なった行を読み飛ばし新しい行だけを取り込む。"""
    tid, cid = seed_company["tenant_id"], seed_company["company_id"]
    header = "取引日,入金額,出金額,残高,摘要,振込人名カナ\n"
    first_csv = header + (
        "2026/04/15,,1100,5000,コピー用紙,\n"
        "2026/04/16,,2200,2800,消耗品,\n"
    )
    overlap_csv = header + (
        "2026/04/16,,2200,2800,消耗品,\n"
        "2026/04/17,,2300,500,交通費,\n"
    )

    first_lines, _ = await bank_reconciliation.import_statement_detailed(db_session, tid, cid, first_csv)
    second_lines, second_skipped = await bank_reconciliation.import_statement_detailed(db_session, tid, cid, overlap_csv)

    assert len(first_lines) == 2
    assert len(second_lines) == 1
    assert second_lines[0].description == "交通費"
    assert len(second_skipped) == 1
    assert second_skipped[0].row_number == 2
    assert "既に取り込み済み" in second_skipped[0].reason


async def test_duplicate_import_key_is_rejected_by_the_database(db_session, seed_company):
    """アプリ側の確認をすり抜けても、会社ごとの一意制約が最終防衛線になる。"""
    tid, cid = seed_company["tenant_id"], seed_company["company_id"]
    csv_text = (
        "取引日,入金額,出金額,残高,摘要,振込人名カナ\n"
        "2026/04/15,,1100,5000,コピー用紙,\n"
    )
    lines, _ = await bank_reconciliation.import_statement_detailed(db_session, tid, cid, csv_text)
    assert len(lines) == 1

    db_session.add(BankStatementLine(
        tenant_id=tid,
        company_id=cid,
        transaction_date=date(2026, 4, 15),
        direction="withdrawal",
        amount=Decimal("1100"),
        description="コピー用紙",
        source="csv",
        dedupe_key=lines[0].dedupe_key,
    ))

    with pytest.raises(IntegrityError):
        await db_session.flush()


async def test_import_endpoint_reports_duplicates_without_importing_them(api_client, db_session, seed_company):
    """HTTP経路でも、重複行は黙って捨てず skipped の理由として返る。"""
    from app.core.security import create_access_token

    cid = seed_company["company_id"]
    headers = {"Authorization": f"Bearer {create_access_token(str(seed_company['user_id']))}"}
    csv_text = (
        "取引日,入金額,出金額,残高,摘要,振込人名カナ\n"
        "2026/04/15,,1100,5000,コピー用紙,\n"
    )

    async def upload():
        return await api_client.post(
            "/api/v1/bank/import-statement",
            params={"company_id": str(cid)},
            files={"file": ("bank.csv", csv_text.encode("utf-8"), "text/csv")},
            headers=headers,
        )

    first = await upload()
    assert first.status_code == 201, first.text
    assert first.json()["imported"] == 1

    second = await upload()
    assert second.status_code == 201, second.text
    body = second.json()
    assert body["imported"] == 0
    assert len(body["skipped"]) == 1
    assert body["skipped"][0]["row_number"] == 2
    assert "既に取り込み済み" in body["skipped"][0]["reason"]


async def test_import_endpoint_rejects_duplicate_headers_without_importing(api_client, db_session, seed_company):
    """重複ヘッダはHTTP経路でも取り込み全体を止め、どの列かを返す。"""
    from app.core.security import create_access_token

    cid = seed_company["company_id"]
    csv_text = (
        "取引日,入金額,残高,残高\n"
        "2026/04/15,1000,5000,9999\n"
    )
    res = await api_client.post(
        "/api/v1/bank/import-statement",
        params={"company_id": str(cid)},
        files={"file": ("bank.csv", csv_text.encode("utf-8"), "text/csv")},
        headers={"Authorization": f"Bearer {create_access_token(str(seed_company['user_id']))}"},
    )

    assert res.status_code == 400, res.text
    assert "重複" in res.json()["detail"]
    assert "残高" in res.json()["detail"]
    assert await bank_reconciliation.list_statement_lines(db_session, cid) == []


async def test_import_endpoint_reports_nonempty_extra_cells_per_row(api_client, seed_company):
    """ヘッダを超える非空セルは、その行だけを理由つき skipped で返す。"""
    from app.core.security import create_access_token

    csv_text = (
        "取引日,入金額,摘要\n"
        "2026/04/15,1000,正常1\n"
        "2026/04/16,2000,列ずれ,unexpected-extra\n"
        "2026/04/17,3000,正常2\n"
    )
    res = await api_client.post(
        "/api/v1/bank/import-statement",
        params={"company_id": str(seed_company["company_id"])},
        files={"file": ("bank.csv", csv_text.encode("utf-8"), "text/csv")},
        headers={"Authorization": f"Bearer {create_access_token(str(seed_company['user_id']))}"},
    )

    assert res.status_code == 201, res.text
    body = res.json()
    assert body["imported"] == 2
    assert len(body["skipped"]) == 1
    assert body["skipped"][0]["row_number"] == 3
    assert "ヘッダより多い非空セル" in body["skipped"][0]["reason"]


async def test_import_endpoint_rejects_rows_over_configured_limit(api_client, seed_company, monkeypatch):
    """銀行CSVでもレコード数上限はHTTP 400として返る（テストでは上限だけ縮める）。"""
    from app.core import csv_input
    from app.core.security import create_access_token

    monkeypatch.setattr(csv_input, "MAX_CSV_ROWS", 1)
    csv_text = (
        "取引日,入金額,出金額,残高,摘要,振込人名カナ\n"
        "2026/04/15,1000,,5000,入金1,A\n"
        "2026/04/16,1000,,6000,入金2,A\n"
    )
    res = await api_client.post(
        "/api/v1/bank/import-statement",
        params={"company_id": str(seed_company["company_id"])},
        files={"file": ("bank.csv", csv_text.encode("utf-8"), "text/csv")},
        headers={"Authorization": f"Bearer {create_access_token(str(seed_company['user_id']))}"},
    )

    assert res.status_code == 400, res.text
    assert "行数が上限" in res.json()["detail"]


async def test_concurrent_imports_are_stopped_by_the_unique_constraint(monkeypatch):
    """確認後に先を越されても、一意制約で片方だけが登録されること。

    通常の同時実行ではどちらが先に終わるか分からず競合を再現できない。
    そこで既存キー確認の直後に両方を待ち合わせ、「2つとも重複なしと判定した後で
    保存へ進む」状況を作る。これが一意制約を最終防衛線にする意味である。
    """
    engine = create_async_engine(os.environ["TEST_DATABASE_URL"])
    factory = async_sessionmaker(engine, expire_on_commit=False)

    async with factory() as setup:
        tenant = Tenant(tenant_name="同時取込", tenant_code=f"BI-{uuid.uuid4().hex[:6]}")
        setup.add(tenant)
        await setup.flush()
        company = Company(
            tenant_id=tenant.tenant_id,
            company_name="同時取込商事",
            company_code=f"BI-{uuid.uuid4().hex[:6]}",
        )
        setup.add(company)
        await setup.flush()
        await setup.commit()
        tenant_id, company_id = tenant.tenant_id, company.company_id

    csv_text = (
        "取引日,入金額,出金額,残高,摘要,振込人名カナ\n"
        "2026/04/15,,1100,5000,コピー用紙,\n"
    )
    original = bank_reconciliation.existing_import_keys
    checked = 0
    both_checked = asyncio.Event()

    async def check_then_wait(db, company_id_arg, keys):
        nonlocal checked
        found = await original(db, company_id_arg, keys)
        checked += 1
        if checked == 2:
            both_checked.set()
        await asyncio.wait_for(both_checked.wait(), timeout=5)
        return found

    monkeypatch.setattr(bank_reconciliation, "existing_import_keys", check_then_wait)

    async def import_one():
        async with factory() as session:
            return await bank_reconciliation.import_statement_detailed(session, tenant_id, company_id, csv_text)

    try:
        results = await asyncio.gather(import_one(), import_one(), return_exceptions=True)
        successes = [r for r in results if not isinstance(r, BaseException)]
        failures = [r for r in results if isinstance(r, BaseException)]

        assert len(successes) == 1, f"両方登録されたか両方失敗した: {results!r}"
        assert len(successes[0][0]) == 1  # 成功側は明細1件を登録する
        assert len(failures) == 1
        assert isinstance(failures[0], bank_reconciliation.DuplicateBankImportError)

        async with factory() as session:
            rows = await session.execute(
                select(BankStatementLine).where(BankStatementLine.company_id == company_id)
            )
            assert len(rows.scalars().all()) == 1
    finally:
        async with factory() as cleanup:
            await cleanup.execute(delete(BankStatementLine).where(BankStatementLine.company_id == company_id))
            await cleanup.execute(delete(Company).where(Company.company_id == company_id))
            await cleanup.execute(delete(Tenant).where(Tenant.tenant_id == tenant_id))
            await cleanup.commit()
        await engine.dispose()
