"""アップロード入力の共通境界。

アップロードの上限は docs/IntegrationSpec.md の「最大50MB」に合わせる。
FastAPI の UploadFile は read() を一度に呼ぶと全体をメモリへ載せるため、
上限+1バイトを読んだ時点で止められるようchunkで読む。
"""
import csv
from decimal import Decimal
from io import StringIO

from fastapi import UploadFile

MAX_UPLOAD_BYTES = 50 * 1024 * 1024
MAX_CSV_UPLOAD_BYTES = MAX_UPLOAD_BYTES
MAX_CSV_ROWS = 100_000
_UPLOAD_CHUNK_BYTES = 1024 * 1024


class UploadTooLargeError(ValueError):
    """アップロードファイルが上限を超えた。"""


class CsvUploadTooLargeError(UploadTooLargeError):
    """アップロードCSVが上限を超えた。"""


class PdfUploadTooLargeError(UploadTooLargeError):
    """アップロードPDFが上限を超えた。"""


async def _read_upload_bounded(
    file: UploadFile,
    *,
    limit: int,
    error_type: type[UploadTooLargeError],
    message: str,
) -> bytes:
    chunks: list[bytes] = []
    total = 0
    while chunk := await file.read(_UPLOAD_CHUNK_BYTES):
        total += len(chunk)
        if total > limit:
            raise error_type(message)
        chunks.append(chunk)
    return b"".join(chunks)


async def read_csv_upload(file: UploadFile, max_bytes: int | None = None) -> bytes:
    """上限つきでアップロードCSVを読む。超えたら CsvUploadTooLargeError。"""
    return await _read_upload_bounded(
        file,
        limit=MAX_CSV_UPLOAD_BYTES if max_bytes is None else max_bytes,
        error_type=CsvUploadTooLargeError,
        message="CSVファイルが上限（50MB）を超えています。ファイルを分割して取り込んでください",
    )


async def read_pdf_upload(file: UploadFile, max_bytes: int | None = None) -> bytes:
    """上限つきでアップロードPDFを読む。超えたら PdfUploadTooLargeError。"""
    return await _read_upload_bounded(
        file,
        limit=MAX_UPLOAD_BYTES if max_bytes is None else max_bytes,
        error_type=PdfUploadTooLargeError,
        message="ファイルが上限（50MB）を超えています。50MB以下のファイルをアップロードしてください",
    )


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


def validate_csv_text_size(csv_text: str, max_bytes: int | None = None) -> None:
    """JSON文字列として渡されたCSVが 50MB の境界を超えないことを確認する。"""
    limit = MAX_CSV_UPLOAD_BYTES if max_bytes is None else max_bytes
    char_count = len(csv_text)
    if char_count > limit:
        raise CsvUploadTooLargeError(
            "CSVデータが上限（50MB）を超えています。ファイルを分割して取り込んでください"
        )
    if char_count * 4 <= limit:
        return
    try:
        byte_count = len(csv_text.encode("utf-8"))
    except UnicodeEncodeError as e:
        raise ValueError("CSVデータにUTF-8として表せない文字が含まれています") from e
    if byte_count > limit:
        raise CsvUploadTooLargeError(
            "CSVデータが上限（50MB）を超えています。ファイルを分割して取り込んでください"
        )


def _format_error(error: csv.Error) -> ValueError:
    return ValueError(f"CSVファイルの形式が不正です: {error}")


def _duplicate_header_names(fieldnames: list[str]) -> list[str]:
    seen: set[str] = set()
    duplicate_keys: set[str] = set()
    duplicates: list[str] = []
    for name in fieldnames:
        normalized = name.strip()
        if normalized in seen:
            if normalized not in duplicate_keys:
                duplicate_keys.add(normalized)
                duplicates.append(normalized or "（空の列名）")
        else:
            seen.add(normalized)
    return duplicates


def _reject_duplicate_headers(fieldnames: list[str]) -> None:
    duplicates = _duplicate_header_names(fieldnames)
    if duplicates:
        raise ValueError(
            "CSVヘッダに重複した列があります: "
            f"{'、'.join(duplicates)}。"
            "同じ名前の列のどの値を使うか判断できないため、取り込みを中止しました"
        )


class BoundedCsvDictReader:
    """行数上限と csv.Error 変換を備えた DictReader。

    `csv.DictReader` は遅延に読むため、生成時点では巨大フィールドや行数超過が
    分からない。反復のたびにここで境界を効かせ、生の `_csv.Error` がサービスや
    エンドポイントから500として漏れないようにする。
    """

    def __init__(
        self,
        csv_text: str,
        *,
        max_rows: int | None = None,
        max_text_bytes: int | None = None,
    ) -> None:
        if max_text_bytes is not None:
            validate_csv_text_size(csv_text, max_text_bytes)
        self._reader = csv.DictReader(StringIO(csv_text))
        self._max_rows = MAX_CSV_ROWS if max_rows is None else max_rows
        self._rows_read = 0
        self._fieldnames_validated = False

    def _validated_fieldnames(self) -> list[str] | None:
        try:
            fieldnames = self._reader.fieldnames
        except csv.Error as e:
            raise _format_error(e) from e
        if not self._fieldnames_validated:
            if fieldnames is not None:
                _reject_duplicate_headers(fieldnames)
            self._fieldnames_validated = True
        return fieldnames

    @property
    def fieldnames(self) -> list[str] | None:
        return self._validated_fieldnames()

    def __iter__(self):
        return self

    def __next__(self) -> dict[str | None, str | None]:
        self._validated_fieldnames()
        try:
            row = next(self._reader)
        except csv.Error as e:
            raise _format_error(e) from e
        self._rows_read += 1
        if self._rows_read > self._max_rows:
            raise ValueError(
                f"CSVの行数が上限（{self._max_rows:,}行）を超えています。ファイルを分割して取り込んでください"
            )
        return row


def csv_dict_reader(
    csv_text: str,
    *,
    max_rows: int | None = None,
    max_text_bytes: int | None = None,
) -> BoundedCsvDictReader:
    """CSV文字列を、共通境界つきの DictReader として返す。"""
    return BoundedCsvDictReader(csv_text, max_rows=max_rows, max_text_bytes=max_text_bytes)


def nonempty_extra_cells(row: dict) -> list[str]:
    """DictReader がヘッダ外の余分セルへ集めた値のうち、非空のものを返す。"""
    extra_values = row.get(None)
    if not isinstance(extra_values, list):
        return []
    return [value for value in extra_values if value not in (None, "")]


def numeric_15_4_boundary_error(label: str, value: Decimal) -> str | None:
    """numeric(15,4)へ入らない／丸めが起きる値を理由へ変える。"""
    if abs(value) >= Decimal("100000000000"):
        return f"{label}は整数部11桁未満である必要があります"
    scale = max(-value.normalize().as_tuple().exponent, 0)
    if scale > 4:
        return f"{label}は小数4桁までである必要があります（小数{scale}桁）"
    return None
