"""仕訳帳の検索機能（優良な電子帳簿の検索要件）。

電帳法施行規則5条5項ハは、帳簿の記録事項について
  (1) 取引年月日・取引金額・取引先を条件として検索できること
  (2) 日付・金額は範囲を指定して検索できること
  (3) 2以上の項目を組み合わせて検索できること
を求める。GET /journals は承認状態の絞り込みしか無く、この要件を満たして
いなかった。検索条件の追加を経路ごと固定する。
"""
import uuid

import pytest
import pytest_asyncio

from app.models.models import Account, Company, Tenant, User

pytestmark = [pytest.mark.db, pytest.mark.asyncio(loop_scope="module")]


@pytest_asyncio.fixture(loop_scope="module")
async def api(api_client):
    return api_client


@pytest_asyncio.fixture(loop_scope="module")
async def books(db_session):
    from app.core.security import create_access_token

    tenant = Tenant(tenant_name="JS", tenant_code=f"JS-{uuid.uuid4().hex[:6]}")
    db_session.add(tenant)
    await db_session.flush()
    co = Company(
        tenant_id=tenant.tenant_id,
        company_name="検索商事",
        company_code=f"JS-{uuid.uuid4().hex[:6]}",
    )
    db_session.add(co)
    await db_session.flush()
    user = User(
        tenant_id=tenant.tenant_id,
        email=f"js-{uuid.uuid4().hex[:6]}@example.com",
        password_hash="x",
        display_name="経理",
        role="admin",
        is_active=True,
    )
    db_session.add(user)
    await db_session.flush()

    cash = Account(
        company_id=co.company_id,
        account_code="1000",
        account_name="現金",
        account_type="asset",
        debit_credit="debit",
    )
    sales = Account(
        company_id=co.company_id,
        account_code="4000",
        account_name="売上",
        account_type="revenue",
        debit_credit="credit",
    )
    db_session.add_all([cash, sales])
    await db_session.flush()

    return {
        "company_id": co.company_id,
        "token": create_access_token(str(user.user_id)),
        "cash": cash,
        "sales": sales,
    }


def _auth(books):
    return {"Authorization": f"Bearer {books['token']}"}


async def _create(api, books, *, day: str, amount: str, summary: str):
    res = await api.post(
        "/api/v1/journals",
        json={
            "company_id": str(books["company_id"]),
            "transaction_date": day,
            "voucher_type": "transfer",
            "summary": summary,
            "lines": [
                {
                    "line_number": 1,
                    "debit_credit": "debit",
                    "account_id": str(books["cash"].account_id),
                    "amount": amount,
                },
                {
                    "line_number": 2,
                    "debit_credit": "credit",
                    "account_id": str(books["sales"].account_id),
                    "amount": amount,
                },
            ],
        },
        headers=_auth(books),
    )
    assert res.status_code == 201, res.text
    return res.json()


async def _search(api, books, **params):
    res = await api.get(
        "/api/v1/journals",
        params={"company_id": str(books["company_id"]), **params},
        headers=_auth(books),
    )
    assert res.status_code == 200, res.text
    return res.json()


@pytest_asyncio.fixture(loop_scope="module")
async def seeded(api, books):
    """日付・金額・取引先が互いに異なる3件を入れる。"""
    await _create(api, books, day="2027-01-10", amount="10000", summary="山田商店 売上")
    await _create(api, books, day="2027-02-15", amount="50000", summary="鈴木工業 売上")
    await _create(api, books, day="2027-03-20", amount="120000", summary="山田商店 売上")
    return books


async def test_search_by_date_range(api, seeded):
    body = await _search(api, seeded, date_from="2027-02-01", date_to="2027-03-01")

    assert body["total"] == 1
    assert body["items"][0]["transaction_date"] == "2027-02-15"


async def test_search_by_single_date_bound(api, seeded):
    body = await _search(api, seeded, date_from="2027-03-01")

    assert body["total"] == 1
    assert body["items"][0]["transaction_date"] == "2027-03-20"


async def test_search_by_amount_range(api, seeded):
    body = await _search(api, seeded, amount_min="20000", amount_max="100000")

    assert body["total"] == 1
    assert body["items"][0]["summary"] == "鈴木工業 売上"


async def test_search_by_counterparty(api, seeded):
    body = await _search(api, seeded, counterparty="山田商店")

    assert body["total"] == 2


async def test_search_combination_is_and(api, seeded):
    """複数条件は AND で効く（組合せ検索）。"""
    body = await _search(
        api,
        seeded,
        counterparty="山田商店",
        date_from="2027-03-01",
        amount_min="100000",
    )

    assert body["total"] == 1
    assert body["items"][0]["transaction_date"] == "2027-03-20"


async def test_search_without_conditions_returns_all(api, seeded):
    body = await _search(api, seeded)

    assert body["total"] == 3


async def test_inverted_date_range_is_rejected(api, seeded):
    res = await api.get(
        "/api/v1/journals",
        params={
            "company_id": str(seeded["company_id"]),
            "date_from": "2027-03-01",
            "date_to": "2027-01-01",
        },
        headers=_auth(seeded),
    )

    assert res.status_code == 400


async def test_inverted_amount_range_is_rejected(api, seeded):
    res = await api.get(
        "/api/v1/journals",
        params={
            "company_id": str(seeded["company_id"]),
            "amount_min": "100000",
            "amount_max": "1000",
        },
        headers=_auth(seeded),
    )

    assert res.status_code == 400
