"""CSV入力の共通境界。

アップロードCSVの上限は docs/IntegrationSpec.md の「最大50MB」に合わせる。
FastAPI の UploadFile は read() を一度に呼ぶと全体をメモリへ載せるため、
上限+1バイトを読んだ時点で止められるようchunkで読む。
"""
from decimal import Decimal

from fastapi import UploadFile

MAX_CSV_UPLOAD_BYTES = 50 * 1024 * 1024
_UPLOAD_CHUNK_BYTES = 1024 * 1024


class CsvUploadTooLargeError(ValueError):
    """アップロードCSVが上限を超えた。"""


async def read_csv_upload(file: UploadFile, max_bytes: int | None = None) -> bytes:
    """上限つきでアップロードCSVを読む。超えたら CsvUploadTooLargeError。"""
    limit = MAX_CSV_UPLOAD_BYTES if max_bytes is None else max_bytes
    chunks: list[bytes] = []
    total = 0
    while chunk := await file.read(_UPLOAD_CHUNK_BYTES):
        total += len(chunk)
        if total > limit:
            raise CsvUploadTooLargeError(
                "CSVファイルが上限（50MB）を超えています。ファイルを分割して取り込んでください"
            )
        chunks.append(chunk)
    return b"".join(chunks)


def decode_csv_bytes(content: bytes) -> str:
    """CSVのバイト列を UTF-8 / Shift_JIS(cp932) で復号する。"""
    for encoding in ("utf-8-sig", "cp932"):
        try:
            return content.decode(encoding)
        except UnicodeDecodeError:
            continue
    raise ValueError(
        "ファイルの文字コードを判定できませんでした（UTF-8 / Shift_JIS のいずれでも読めません）"
    )


def numeric_15_4_boundary_error(label: str, value: Decimal) -> str | None:
    """numeric(15,4)へ入らない／丸めが起きる値を理由へ変える。"""
    if abs(value) >= Decimal("100000000000"):
        return f"{label}は整数部11桁未満である必要があります"
    scale = max(-value.normalize().as_tuple().exponent, 0)
    if scale > 4:
        return f"{label}は小数4桁までである必要があります（小数{scale}桁）"
    return None
