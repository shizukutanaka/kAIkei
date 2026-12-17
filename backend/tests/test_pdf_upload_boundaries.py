"""PDFアップロードの共通境界とエンドポイントの413応答の回帰テスト。"""
import uuid
from io import BytesIO

import httpx
import pytest
import pytest_asyncio
from fastapi import UploadFile

from app.core import csv_input
from app.core.csv_input import (
    MAX_UPLOAD_BYTES,
    CsvUploadTooLargeError,
    PdfUploadTooLargeError,
    UploadTooLargeError,
    read_csv_upload,
    read_pdf_upload,
)
from app.core.database import get_db
from app.core.deps import CurrentUser, get_current_user, verified_company_id


@pytest.mark.asyncio
async def test_read_pdf_upload_accepts_bytes_at_the_limit():
    content = b"%PDF-1.4\n" + (b"x" * 20)
    upload = UploadFile(BytesIO(content), filename="invoice.pdf")

    assert await read_pdf_upload(upload, max_bytes=len(content)) == content


@pytest.mark.asyncio
async def test_read_pdf_upload_rejects_bytes_over_the_limit():
    upload = UploadFile(BytesIO(b"%PDF-1.4\n" + b"x" * 20), filename="invoice.pdf")

    with pytest.raises(PdfUploadTooLargeError, match="ファイルが上限（50MB）を超えています") as exc_info:
        await read_pdf_upload(upload, max_bytes=8)

    assert isinstance(exc_info.value, UploadTooLargeError)


def test_upload_limits_and_errors_share_the_integration_spec_boundary():
    assert MAX_UPLOAD_BYTES == 50 * 1024 * 1024
    assert issubclass(CsvUploadTooLargeError, UploadTooLargeError)
    assert issubclass(PdfUploadTooLargeError, UploadTooLargeError)


@pytest.mark.asyncio
async def test_read_csv_upload_still_uses_the_shared_bounded_reader():
    upload = UploadFile(BytesIO(b"a,b\n1,2\n"), filename="input.csv")

    with pytest.raises(CsvUploadTooLargeError, match="CSVファイルが上限"):
        await read_csv_upload(upload, max_bytes=4)


@pytest_asyncio.fixture
async def pdf_upload_api(monkeypatch):
    """PDFアップロードAPIをASGI経由で叩く。413になる分岐ではDBを使わない。"""
    from app.main import app
    from app.middleware.audit_log import AuditLogMiddleware
    from app.middleware.idempotency import IdempotencyMiddleware
    from app.middleware.ip_restriction import IpRestrictionMiddleware
    from app.middleware.rate_limit import RateLimitMiddleware

    async def passthrough(self, request, call_next):
        return await call_next(request)

    for cls in (AuditLogMiddleware, IdempotencyMiddleware, IpRestrictionMiddleware, RateLimitMiddleware):
        monkeypatch.setattr(cls, "dispatch", passthrough)

    tenant_id = uuid.uuid4()
    company_id = uuid.uuid4()

    async def current_user():
        return CurrentUser(
            user_id=uuid.uuid4(),
            tenant_id=tenant_id,
            email="pdf-boundary@example.com",
            display_name="pdf-boundary",
            role="admin",
            permissions=[],
        )

    async def verified_company():
        return company_id

    app.dependency_overrides[get_current_user] = current_user
    app.dependency_overrides[verified_company_id] = verified_company
    app.dependency_overrides[get_db] = lambda: object()
    transport = httpx.ASGITransport(app=app, raise_app_exceptions=False)
    try:
        async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
            yield client, company_id
    finally:
        app.dependency_overrides.pop(get_current_user, None)
        app.dependency_overrides.pop(verified_company_id, None)
        app.dependency_overrides.pop(get_db, None)


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("path_template", "params", "data"),
    [
        ("/api/v1/documents/extract", {}, None),
        (
            "/api/v1/documents",
            {},
            {"document_type": "invoice", "transaction_date": "2026-04-15"},
        ),
        (
            "/api/v1/documents/{document_id}/supersede",
            {},
            {"document_type": "invoice", "transaction_date": "2026-04-15"},
        ),
        ("/api/v1/documents/{document_id}/verify", {}, None),
        ("/api/v1/ai/infer-from-pdf", {"transaction_date": "2026-04-15"}, None),
    ],
)
async def test_pdf_upload_endpoints_return_413_over_limit(
    pdf_upload_api, monkeypatch, path_template, params, data
):
    client, company_id = pdf_upload_api
    monkeypatch.setattr(csv_input, "MAX_UPLOAD_BYTES", 8)
    from app.services.ai.inference_engine import ai_engine

    monkeypatch.setattr(ai_engine, "_providers", [object()])
    path = path_template.format(document_id=uuid.uuid4())
    params = {"company_id": str(company_id), **params} if path != "/api/v1/documents/extract" else params

    response = await client.post(
        path,
        params=params,
        data=data,
        files={"file": ("invoice.pdf", b"%PDF-123456789", "application/pdf")},
    )

    assert response.status_code == 413, response.text
    assert "ファイルが上限（50MB）を超えています" in response.json()["detail"]


@pytest.mark.asyncio
async def test_document_extract_endpoint_still_extracts_a_normal_pdf(pdf_upload_api, monkeypatch):
    client, _company_id = pdf_upload_api
    from app.services.ai.pdf_extractor import PdfTextExtractor

    monkeypatch.setattr(
        PdfTextExtractor,
        "extract_structured",
        staticmethod(
            lambda _b: {
                "raw_text": "請求書 2026年4月15日 合計 ¥11,000",
                "amounts": [11000.0],
                "dates": ["2026年4月15日"],
                "tax_rates": [],
                "potential_partner_names": ["株式会社テスト"],
            }
        ),
    )
    monkeypatch.setattr(PdfTextExtractor, "pdf_to_images", staticmethod(lambda _b: []))

    response = await client.post(
        "/api/v1/documents/extract",
        files={"file": ("invoice.pdf", b"%PDF-normal", "application/pdf")},
    )

    assert response.status_code == 200, response.text
    body = response.json()
    assert body["transaction_date"] == "2026-04-15"
    assert body["amount"] == 11000.0
    assert body["counterparty_name"] == "株式会社テスト"
    assert body["ai_used"] is False


@pytest.mark.asyncio
async def test_ai_infer_from_pdf_endpoint_still_processes_a_normal_pdf(pdf_upload_api, monkeypatch):
    client, company_id = pdf_upload_api
    from app.services.ai.enhanced_inference import EnhancedInferenceEngine
    from app.services.ai.inference_engine import ai_engine
    from app.services.ai.pdf_extractor import PdfTextExtractor

    monkeypatch.setattr(ai_engine, "_providers", [object()])
    monkeypatch.setattr(PdfTextExtractor, "is_pdf", staticmethod(lambda _b: True))
    monkeypatch.setattr(
        PdfTextExtractor,
        "extract_structured",
        staticmethod(
            lambda _b: {
                "raw_text": "請求書 2026年4月15日 合計 ¥11,000",
                "amounts": [11000.0],
                "dates": ["2026年4月15日"],
                "tax_rates": [],
                "potential_partner_names": ["株式会社テスト"],
            }
        ),
    )

    async def infer_with_context(self, request, db, infer_company_id):
        assert str(company_id) == infer_company_id
        return {"status": "ok", "results": [], "description": request.description}

    monkeypatch.setattr(EnhancedInferenceEngine, "infer_with_context", infer_with_context)

    response = await client.post(
        "/api/v1/ai/infer-from-pdf",
        params={"company_id": str(company_id), "transaction_date": "2026-04-15"},
        files={"file": ("invoice.pdf", b"%PDF-normal", "application/pdf")},
    )

    assert response.status_code == 200, response.text
    body = response.json()
    assert body["status"] == "ok"
    assert body["pdf_extraction"]["file_name"] == "invoice.pdf"
    assert body["pdf_extraction"]["extracted_amounts"] == [11000.0]
