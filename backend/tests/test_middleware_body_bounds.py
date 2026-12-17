"""ミドルウェア段のリクエスト本文バッファリング境界の回帰テスト。"""
import hashlib
import json

import httpx
import pytest
import pytest_asyncio
from fastapi import FastAPI, Request
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker
from starlette.middleware.base import _CachedRequest
from starlette.requests import Request as StarletteRequest

from app.core import csv_input
from app.core.database import create_app_engine
from app.middleware import audit_log, idempotency
from app.middleware.audit_log import AuditLogMiddleware
from app.middleware.idempotency import IdempotencyMiddleware
from app.models.models import AuditLog, IdempotencyRecord
from app.standalone import init_schema_if_sqlite


async def _sqlite_session_factory(tmp_path, filename: str):
    engine = create_app_engine(f"sqlite+aiosqlite:///{tmp_path}/{filename}")
    assert await init_schema_if_sqlite(engine) is True
    factory = async_sessionmaker(engine, class_=AsyncSession, expire_on_commit=False)
    return engine, factory


@pytest_asyncio.fixture
async def audit_db(monkeypatch, tmp_path):
    engine, factory = await _sqlite_session_factory(tmp_path, "audit.db")
    try:
        monkeypatch.setattr(audit_log, "async_session_factory", factory)
        yield factory
    finally:
        await engine.dispose()


@pytest_asyncio.fixture
async def idempotency_db(monkeypatch, tmp_path):
    engine, factory = await _sqlite_session_factory(tmp_path, "idempotency.db")
    try:
        monkeypatch.setattr(idempotency, "async_session_factory", factory)
        yield factory
    finally:
        await engine.dispose()


async def _rows(factory, model):
    async with factory() as session:
        return list((await session.execute(select(model))).scalars().all())


@pytest.fixture
def middleware_body_calls(monkeypatch):
    """BaseHTTPMiddleware が受け取るリクエストで body() が呼ばれた回数を記録する。"""
    calls = []
    original_body = StarletteRequest.body

    async def body(self):
        calls.append(self)
        return await original_body(self)

    monkeypatch.setattr(_CachedRequest, "body", body)
    return calls


def _echo_app(*, audit=False, use_idempotency=False):
    app = FastAPI()
    state = {"calls": 0}

    @app.post("/echo")
    async def echo(request: Request):
        body = await request.body()
        state["calls"] += 1
        return {
            "length": len(body),
            "sha256": hashlib.sha256(body).hexdigest(),
            "calls": state["calls"],
        }

    if use_idempotency:
        app.add_middleware(IdempotencyMiddleware)
    if audit:
        app.add_middleware(AuditLogMiddleware)
    return app, state


async def _post(app, body: bytes, **kwargs):
    transport = httpx.ASGITransport(app=app)
    async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
        return await client.post("/echo", content=body, **kwargs)


def _streaming_echo_app():
    app = FastAPI()

    @app.post("/stream")
    async def stream(request: Request):
        chunk_sizes = []
        async for chunk in request.stream():
            chunk_sizes.append(len(chunk))
        return {"chunk_sizes": chunk_sizes}

    app.add_middleware(AuditLogMiddleware)
    return app


async def _post_asgi_chunks(app, chunks: list[bytes]):
    index = 0
    final_sent = False
    messages = []

    async def receive():
        nonlocal index, final_sent
        if index < len(chunks):
            body = chunks[index]
            index += 1
            return {"type": "http.request", "body": body, "more_body": True}
        if not final_sent:
            final_sent = True
            return {"type": "http.request", "body": b"", "more_body": False}
        return {"type": "http.disconnect"}

    async def send(message):
        messages.append(message)

    total = sum(len(chunk) for chunk in chunks)
    scope = {
        "type": "http",
        "asgi": {"version": "3.0"},
        "http_version": "1.1",
        "method": "POST",
        "scheme": "http",
        "path": "/stream",
        "raw_path": b"/stream",
        "query_string": b"",
        "root_path": "",
        "headers": [(b"host", b"test"), (b"content-length", str(total).encode())],
        "client": ("testclient", 50000),
        "server": ("test", 80),
    }
    await app(scope, receive, send)
    status = next(message["status"] for message in messages if message["type"] == "http.response.start")
    response_body = b"".join(
        message.get("body", b"") for message in messages if message["type"] == "http.response.body"
    )
    return status, json.loads(response_body)


@pytest.mark.asyncio
async def test_audit_passes_over_limit_body_chunks_through_without_joining_them(
    audit_db, middleware_body_calls, monkeypatch
):
    monkeypatch.setattr(csv_input, "MAX_UPLOAD_BYTES", 8)
    app = _streaming_echo_app()

    status, response_body = await _post_asgi_chunks(app, [b"aa", b"bbb", b"cccc"])

    assert status == 200
    assert response_body["chunk_sizes"] == [2, 3, 4, 0]
    assert middleware_body_calls == []
    rows = await _rows(audit_db, AuditLog)
    assert len(rows) == 1
    assert rows[0].request_body == (
        "[本文未記録: サイズ超過（Content-Length: 9 bytes, 上限: 8 bytes）]"
    )


@pytest.mark.asyncio
async def test_audit_does_not_buffer_an_over_limit_body_but_downstream_can_read_it(
    audit_db, middleware_body_calls, monkeypatch
):
    monkeypatch.setattr(csv_input, "MAX_UPLOAD_BYTES", 8)
    app, state = _echo_app(audit=True)
    body = b'{"name":"over-limit-body"}'

    response = await _post(app, body)

    assert response.status_code == 200, response.text
    assert response.json()["length"] == len(body)
    assert response.json()["sha256"] == hashlib.sha256(body).hexdigest()
    assert state["calls"] == 1
    assert middleware_body_calls == []
    rows = await _rows(audit_db, AuditLog)
    assert len(rows) == 1

    log = rows[0]
    assert log.method == "POST"
    assert log.path == "/echo"
    assert log.status_code == 200
    assert log.request_body == (
        f"[本文未記録: サイズ超過（Content-Length: {len(body)} bytes, 上限: 8 bytes）]"
    )
    assert "over-limit-body" not in log.request_body


@pytest.mark.asyncio
async def test_audit_records_a_body_at_the_limit_exactly_as_before(
    audit_db, middleware_body_calls, monkeypatch
):
    app, _state = _echo_app(audit=True)
    body = b'{"name":"at-boundary"}'
    monkeypatch.setattr(csv_input, "MAX_UPLOAD_BYTES", len(body))

    response = await _post(app, body)

    assert response.status_code == 200, response.text
    assert len(middleware_body_calls) == 1
    rows = await _rows(audit_db, AuditLog)
    assert len(rows) == 1
    log = rows[0]
    assert log.request_body == '{"name": "at-boundary"}'
    assert log.method == "POST"
    assert log.path == "/echo"
    assert log.status_code == 200


@pytest.mark.asyncio
async def test_idempotency_replays_and_conflicts_at_or_below_the_limit(
    idempotency_db, middleware_body_calls, monkeypatch
):
    body = b'{"amount":1000}'
    monkeypatch.setattr(csv_input, "MAX_UPLOAD_BYTES", len(body))
    app, state = _echo_app(use_idempotency=True)
    headers = {"Idempotency-Key": "same-key"}

    first = await _post(app, body, headers=headers)
    second = await _post(app, body, headers=headers)
    conflict = await _post(app, b'{"amount":2000}', headers=headers)

    assert first.status_code == 200, first.text
    assert "x-idempotent-replay" not in first.headers
    assert second.status_code == 200, second.text
    assert second.headers["x-idempotent-replay"] == "true"
    assert second.content == first.content
    assert second.json() == first.json()
    assert conflict.status_code == 409, conflict.text
    assert conflict.json()["code"] == "IDEMPOTENCY_CONFLICT"
    assert state["calls"] == 1
    rows = await _rows(idempotency_db, IdempotencyRecord)
    assert len(rows) == 1
    assert rows[0].request_hash == hashlib.sha256(body).hexdigest()
    assert len(middleware_body_calls) == 3


@pytest.mark.asyncio
async def test_idempotency_is_bypassed_for_an_over_limit_body_without_buffering(
    idempotency_db, middleware_body_calls, monkeypatch
):
    monkeypatch.setattr(csv_input, "MAX_UPLOAD_BYTES", 16)
    app, state = _echo_app(use_idempotency=True)
    headers = {"Idempotency-Key": "oversized-key"}
    body = b'{"amount":1000,"padding":"0123456789"}'
    assert len(body) > 16

    first = await _post(app, body, headers=headers)
    second = await _post(app, body, headers=headers)

    assert first.status_code == 200, first.text
    assert second.status_code == 200, second.text
    assert first.json()["calls"] == 1
    assert second.json()["calls"] == 2
    assert "x-idempotent-replay" not in second.headers
    assert state["calls"] == 2
    assert await _rows(idempotency_db, IdempotencyRecord) == []
    assert middleware_body_calls == []
