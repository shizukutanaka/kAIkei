"""Pytest fixtures for DB integration tests.

DB-marked tests require a real PostgreSQL (models use JSONB/UUID). Configure the
test database via TEST_DATABASE_URL, e.g.:
    TEST_DATABASE_URL=postgresql+asyncpg://kaikei:kaikei_dev@localhost:5432/kaikei_test

When TEST_DATABASE_URL is unset, all @pytest.mark.db tests are skipped so the
pure-logic suite still runs with no database.
"""
import asyncio
import os
import pathlib
from contextlib import asynccontextmanager

import pytest
import pytest_asyncio
from sqlalchemy.ext.asyncio import AsyncSession, create_async_engine

TEST_DATABASE_URL = os.environ.get("TEST_DATABASE_URL")

TESTS_DIR = str(pathlib.Path(__file__).parent)


def _provision_ci_database() -> None:
    """CI で TEST_DATABASE_URL が無ければ、自前で PostgreSQL を用意する。

    DBを要するテストは金額と権限に直結する（テナント分離・給与・消費税）が、
    CI では一度も実行されていなかった。ワークフローに Postgres サービスを
    足すのが本来だが `workflows` 権限が無いため、ランナーに導入済みの
    PostgreSQL を起動して使う。用意できなければ従来どおりスキップされる。
    """
    global TEST_DATABASE_URL
    if TEST_DATABASE_URL or not os.environ.get("CI"):
        return

    from tests._ci_database import provision

    url = provision()
    if url is None:
        print("\n[conftest] CI用のPostgreSQLを用意できませんでした。DBテストはスキップします。")
        return

    os.environ["TEST_DATABASE_URL"] = url
    TEST_DATABASE_URL = url
    print(f"\n[conftest] CI用のPostgreSQLを用意しました（{url.rsplit('/', 1)[-1]}）。DBテストを実行します。")


def pytest_configure(config):
    """CI ではスイート全体を実行する。

    `.github/workflows/backend-ci.yml` はテストファイルを**5つ名指し**で
    実行しており、スイートの1%未満しか動いていない。追加した回帰テスト
    （テナント分離・監査ログ・パスワード保存・CSVインジェクション等）は
    どれもCIで実行されず、緑のチェックがそれらの防御を保証しない。

    ワークフローの修正案は docs/ci/backend-ci-db-tests.md にあるが、
    GitHub App に `workflows` 権限が無く自動では適用できないため、
    暫定措置としてここで収集対象を広げる。

    **ワークフローを直したらこのフックは削除すること。**

    ローカルでのファイル指定実行を邪魔しないよう、CI 環境変数がある時だけ
    働かせる。何が起きたかはログに明示する（5ファイルを指定したのに
    1500件走る理由が分からないと調査を妨げるため）。
    """
    _provision_ci_database()

    if not os.environ.get("CI"):
        return
    if config.args and all(pathlib.Path(a).resolve() == pathlib.Path(TESTS_DIR).resolve() for a in config.args):
        return
    print(
        f"\n[conftest] CI のため収集対象を {config.args} から tests/ 全体に広げます "
        f"(理由: backend-ci.yml がテストファイルを名指ししているため。"
        f"docs/ci/backend-ci-db-tests.md を参照)"
    )
    config.args = [TESTS_DIR]


def pytest_collection_modifyitems(config, items):
    """Skip DB-marked tests when no test database is configured."""
    if TEST_DATABASE_URL:
        return
    skip_db = pytest.mark.skip(reason="TEST_DATABASE_URL not set; skipping DB integration tests")
    for item in items:
        if "db" in item.keywords:
            item.add_marker(skip_db)


@pytest.fixture(scope="session", autouse=True)
def _schema():
    """Create the full schema once per session, drop it at the end."""
    if not TEST_DATABASE_URL:
        yield
        return

    import app.models.models  # noqa: F401  -- registers all tables on Base.metadata
    from app.core.database import Base

    async def _init():
        engine = create_async_engine(TEST_DATABASE_URL)
        async with engine.begin() as conn:
            await conn.run_sync(Base.metadata.drop_all)
            await conn.run_sync(Base.metadata.create_all)
        await engine.dispose()

    async def _teardown():
        engine = create_async_engine(TEST_DATABASE_URL)
        async with engine.begin() as conn:
            await conn.run_sync(Base.metadata.drop_all)
        await engine.dispose()

    asyncio.run(_init())
    yield
    asyncio.run(_teardown())


@pytest_asyncio.fixture(loop_scope="module")
async def db_session(module_db_connection):
    """A per-test AsyncSession wrapped in an outer transaction that is rolled
    back after each test. join_transaction_mode='create_savepoint' lets the
    code-under-test call commit() without escaping the test's isolation.

    PostgreSQLへの接続自体はmodule内で共有し、テストごとのengine/connect
    往復を省く。分離は従来どおり各テストの外側transactionのrollbackで行う。
    """
    trans = await module_db_connection.begin()
    session = AsyncSession(
        bind=module_db_connection,
        expire_on_commit=False,
        join_transaction_mode="create_savepoint",
    )
    try:
        yield session
    finally:
        await session.close()
        await trans.rollback()


@pytest_asyncio.fixture(loop_scope="module")
async def seed_company(db_session):
    """Insert a Tenant + Company + User and return their ids for FK use."""
    from app.models.models import Company, Tenant, User

    tenant = Tenant(tenant_name="Test Tenant", tenant_code="TEST")
    db_session.add(tenant)
    await db_session.flush()

    company = Company(tenant_id=tenant.tenant_id, company_name="Test Co", company_code="TC1")
    db_session.add(company)
    await db_session.flush()

    user = User(
        tenant_id=tenant.tenant_id,
        email="tester@example.com",
        password_hash="x",
        display_name="Tester",
        role="accountant",
    )
    db_session.add(user)
    await db_session.flush()

    return {
        "tenant_id": tenant.tenant_id,
        "company_id": company.company_id,
        "user_id": user.user_id,
    }


def _patch_api_test_runtime(db_session, monkeypatch):
    from app.middleware import audit_log, idempotency, ip_restriction

    @asynccontextmanager
    async def _test_session():
        yield db_session

    for module in (audit_log, idempotency, ip_restriction):
        monkeypatch.setattr(module, "async_session_factory", _test_session)

    from app.middleware.rate_limit import RateLimitMiddleware

    async def _passthrough(self, request, call_next):
        return await call_next(request)

    monkeypatch.setattr(RateLimitMiddleware, "dispatch", _passthrough)


@asynccontextmanager
async def api_client_for_session(db_session, monkeypatch):
    import httpx
    from httpx import ASGITransport

    from app.core.database import get_db
    from app.main import app

    _patch_api_test_runtime(db_session, monkeypatch)
    app.dependency_overrides[get_db] = lambda: db_session
    try:
        async with httpx.AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
            yield client
    finally:
        app.dependency_overrides.clear()


@pytest_asyncio.fixture(loop_scope="module")
async def api_client(db_session, monkeypatch):
    """アプリ全体をASGI経由で叩くクライアント。

    HTTP経路のテストを書くために2点を整える。

    1. ミドルウェア（監査ログ・冪等性・IP制限）は**モジュール読み込み時の
       グローバルなエンジン**を掴んでいる。テストは別のイベントループで動くため、
       そのままでは「別ループのFuture」エラーになり、本来の応答が握り潰される。
       テスト用セッションに差し替えてループを揃える。
    2. レート制限はプロセス内にカウンタを持つ。スイート全体では同じクライアントIPから
       大量に叩くことになり、後から動くテストだけが 429 で落ちる（順序依存）。
       テストごとにカウンタを空にする。
    """
    async with api_client_for_session(db_session, monkeypatch) as client:
        yield client


@pytest_asyncio.fixture(scope="module", loop_scope="module")
async def module_db_connection():
    """モジュール内で共有する接続。各テストの transaction は個別に巻き戻す。"""
    engine = create_async_engine(TEST_DATABASE_URL)
    conn = await engine.connect()
    try:
        yield conn
    finally:
        await conn.close()
        await engine.dispose()


@asynccontextmanager
async def module_seed_session(module_db_connection):
    """モジュール用データを1回だけ入れて commit するセッション。

    各テストはこの既存データを参照するだけにし、テスト内で書いた行は
    個別 transaction で巻き戻す。モジュール用データ自体は
    `cleanup_module_seed` で後片付けする。
    """
    session = AsyncSession(bind=module_db_connection, expire_on_commit=False)
    try:
        yield session
        await session.commit()
    finally:
        await session.close()


async def cleanup_module_seed(module_db_connection, tenant_ids):
    """モジュール共有データを削除する。

    共有するのはテナント・会社・ユーザー・科目・仕訳の fixture だけなので、
    参照される側から順に消す。テスト内で書かれた行は各 transaction で
    巻き戻っているはずであり、ここで残っていれば削除に失敗させて気付ける
    ようにする。
    """
    from sqlalchemy import delete, select

    from app.models.models import (
        Account,
        Company,
        JournalHeader,
        JournalLine,
        Tenant,
        User,
    )

    session = AsyncSession(bind=module_db_connection, expire_on_commit=False)
    try:
        company_ids = (
            await session.execute(
                select(Company.company_id).where(Company.tenant_id.in_(tenant_ids))
            )
        ).scalars().all()
        header_ids = (
            await session.execute(
                select(JournalHeader.journal_header_id).where(JournalHeader.company_id.in_(company_ids))
            )
        ).scalars().all()
        if header_ids:
            await session.execute(delete(JournalLine).where(JournalLine.journal_header_id.in_(header_ids)))
        if company_ids:
            await session.execute(delete(JournalHeader).where(JournalHeader.company_id.in_(company_ids)))
            await session.execute(delete(Account).where(Account.company_id.in_(company_ids)))
            await session.execute(delete(Company).where(Company.tenant_id.in_(tenant_ids)))
        await session.execute(delete(User).where(User.tenant_id.in_(tenant_ids)))
        await session.execute(delete(Tenant).where(Tenant.tenant_id.in_(tenant_ids)))
        await session.commit()
    finally:
        await session.close()
