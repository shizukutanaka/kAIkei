from fastapi import Request

from app.core import csv_input


def declared_body_size(request: Request) -> int | None:
    raw = request.headers.get("content-length")
    if raw is None:
        return None
    try:
        return int(raw)
    except ValueError:
        return None


def body_exceeds_upload_limit(request: Request) -> bool:
    size = declared_body_size(request)
    return size is not None and size > csv_input.MAX_UPLOAD_BYTES
