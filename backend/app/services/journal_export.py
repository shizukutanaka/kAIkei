"""仕訳の外部形式への書き出し。

弥生会計・freee・マネーフォワードの取り込み形式への変換を、DB非依存の
純粋関数として実装する。3形式とも、科目名・税区分の対応付けは共通の
仕訳ルール表（`journal_rule_table`）を参照する。表が無い・該当ルールが
無い場合は、仕訳側の科目名・税区分をそのまま使う（従来の挙動）。

弥生形式の要点:

- 1行25項目のカンマ区切り、ヘッダ行なし。
- 借方・貸方が各1行の仕訳は識別フラグ「2000」（伝票以外の仕訳データ）。
- 複数行の仕訳は伝票形式: 1行目「2110」・中間の行「2100」・最終行「2101」。
  片側しかない行は、空いた側の税区分に「対象外」、金額に「0」を入れる（必須項目）。
- 税区分は必須項目。仕訳明細に税ルールが付いていればその名称を使い、
  無ければ「対象外」とする。
- 金額・消費税金額は整数（円）。四捨五入で円未満を丸める。
- 摘要は64文字で切り捨てられる仕様のため、こちらで先に64文字へ丸める。
- タイプは「0」（仕訳データ）、調整は「no」。
- 伝票Noは弥生側の付番に任せるため空欄にする（自社の仕訳番号は JRN- 形式で
  弥生の伝票No（数字6桁以内）には入らない）。
"""

from dataclasses import dataclass, field, replace
from datetime import date
from decimal import ROUND_HALF_UP, Decimal

from app.core.csv_export import csv_line
from app.services.journal_rule_table import JournalRuleTable

YAYOI_COLUMN_COUNT = 25
FREEE_COLUMN_COUNT = 12
MONEYFORWARD_COLUMN_COUNT = 27
DEFAULT_TAX_CATEGORY = "対象外"


@dataclass(frozen=True)
class ExportLine:
    debit_credit: str  # "debit" | "credit"
    account_name: str
    sub_account_name: str = ""
    amount: Decimal = Decimal("0")
    tax_amount: Decimal = Decimal("0")
    tax_category: str = DEFAULT_TAX_CATEGORY
    description: str = ""
    # ルール表のキー。空ならルール解決の対象にならない。
    account_code: str = ""


@dataclass(frozen=True)
class ExportJournal:
    transaction_date: date
    summary: str = ""
    lines: list[ExportLine] = field(default_factory=list)
    journal_number: str = ""


def _resolve_line(line: ExportLine, rules: JournalRuleTable | None) -> ExportLine:
    """ルール表があれば科目名・税区分を表の指定へ差し替えた行を返す。

    仕訳そのものは書き換えない（frozen のコピーを返す）。表に該当コードが
    無い、または表の項目が空の場合は、仕訳側の値をそのまま使う。
    """
    if rules is None:
        return line
    rule = rules.lookup(line.account_code)
    if rule is None:
        return line
    return replace(
        line,
        account_name=rule.account_name or line.account_name,
        tax_category=rule.tax_category or line.tax_category,
    )


def _resolve_journal(journal: ExportJournal, rules: JournalRuleTable | None) -> ExportJournal:
    if rules is None:
        return journal
    return replace(journal, lines=[_resolve_line(line, rules) for line in journal.lines])


def _yen(amount: Decimal) -> str:
    """金額を円単位の整数文字列にする（弥生形式は整数必須）。"""
    return str(Decimal(amount).quantize(Decimal("1"), rounding=ROUND_HALF_UP))


def _date_text(value) -> str:
    return value.strftime("%Y/%m/%d")


def _row(
    *,
    flag: str,
    journal: ExportJournal,
    debit: ExportLine | None,
    credit: ExportLine | None,
    summary: str,
) -> list[str]:
    row = [""] * YAYOI_COLUMN_COUNT
    row[0] = flag
    # row[1] 伝票No: 弥生側の付番に任せるため空欄
    # row[2] 決算: 通常の仕訳なので空欄
    row[3] = _date_text(journal.transaction_date)
    if debit is not None:
        row[4] = debit.account_name
        row[5] = debit.sub_account_name
        row[7] = debit.tax_category or DEFAULT_TAX_CATEGORY
        row[8] = _yen(debit.amount)
        row[9] = _yen(debit.tax_amount)
    else:
        row[7] = DEFAULT_TAX_CATEGORY
        row[8] = "0"
        row[9] = "0"
    if credit is not None:
        row[10] = credit.account_name
        row[11] = credit.sub_account_name
        row[13] = credit.tax_category or DEFAULT_TAX_CATEGORY
        row[14] = _yen(credit.amount)
        row[15] = _yen(credit.tax_amount)
    else:
        row[13] = DEFAULT_TAX_CATEGORY
        row[14] = "0"
        row[15] = "0"
    row[16] = (summary or "")[:64]
    row[19] = "0"  # タイプ: 仕訳データ
    row[24] = "no"  # 調整: チェックを付けない
    return row


def build_yayoi_rows(
    journals: list[ExportJournal], rules: JournalRuleTable | None = None
) -> list[list[str]]:
    """仕訳の列を弥生形式の25項目の行へ変換する。"""
    rows: list[list[str]] = []
    for journal in (_resolve_journal(j, rules) for j in journals):
        debits = [line for line in journal.lines if line.debit_credit == "debit"]
        credits = [line for line in journal.lines if line.debit_credit == "credit"]
        if len(debits) == 1 and len(credits) == 1:
            rows.append(
                _row(flag="2000", journal=journal, debit=debits[0], credit=credits[0], summary=journal.summary)
            )
            continue
        # 複合仕訳は伝票形式（2110/2100/2101）で1行に片側ずつ出す。
        ordered = [*debits, *credits]
        for index, line in enumerate(ordered):
            flag = "2110" if index == 0 else "2101" if index == len(ordered) - 1 else "2100"
            rows.append(
                _row(
                    flag=flag,
                    journal=journal,
                    debit=line if line.debit_credit == "debit" else None,
                    credit=line if line.debit_credit == "credit" else None,
                    summary=line.description or journal.summary,
                )
            )
    return rows


def build_yayoi_csv(
    journals: list[ExportJournal], rules: JournalRuleTable | None = None
) -> str:
    """弥生形式のCSV文字列を作る（文字コード変換は呼び出し側で行う）。"""
    return "\r\n".join(csv_line(row) for row in build_yayoi_rows(journals, rules))


# ---------------------------------------------------------------------------
# freee 形式（仕訳帳インポート: 12列、ヘッダ行あり）
#
# 列順は freee の仕訳帳CSVインポート形式に従う。1仕訳明細 = 1行で、
# 借方行は収支区分「支出」、貸方行は「収入」とする（freee の仕訳帳形式の
# 通例の対応付け）。金額・税額は明細の値を円未満四捨五入で出す。
# ---------------------------------------------------------------------------

FREEE_HEADER = [
    "収支区分",
    "取引日",
    "勘定科目",
    "税区分",
    "金額",
    "税額",
    "備考",
    "補助科目",
    "部門",
    "メモタグ",
    "取引先",
    "決算整理仕訳",
]


def build_freee_rows(
    journals: list[ExportJournal], rules: JournalRuleTable | None = None
) -> list[list[str]]:
    """仕訳を freee 形式の12列の行（ヘッダ行を含む）へ変換する。"""
    rows: list[list[str]] = [list(FREEE_HEADER)]
    for journal in (_resolve_journal(j, rules) for j in journals):
        for line in journal.lines:
            row = [""] * FREEE_COLUMN_COUNT
            row[0] = "支出" if line.debit_credit == "debit" else "収入"
            row[1] = _date_text(journal.transaction_date)
            row[2] = line.account_name
            row[3] = line.tax_category or DEFAULT_TAX_CATEGORY
            row[4] = _yen(line.amount)
            row[5] = _yen(line.tax_amount)
            row[6] = line.description or journal.summary
            row[7] = line.sub_account_name
            rows.append(row)
    return rows


def build_freee_csv(
    journals: list[ExportJournal], rules: JournalRuleTable | None = None
) -> str:
    """freee 形式のCSV文字列を作る。"""
    return "\r\n".join(csv_line(row) for row in build_freee_rows(journals, rules))


# ---------------------------------------------------------------------------
# マネーフォワード形式（仕訳インポート: 27列、ヘッダ行あり）
#
# 列順はマネーフォワード クラウド会計の仕訳インポート形式に従う。
# 1行に借方・貸方のペアを出す。複合仕訳は借方行と貸方行を順にペアにし、
# 片側が余る行は相手側を空欄にする（金額は各明細の値をそのまま出す）。
# ---------------------------------------------------------------------------

MONEYFORWARD_HEADER = [
    "取引No",
    "取引日",
    "借方勘定科目",
    "借方補助科目",
    "借方部門",
    "借方取引先",
    "借方税区分",
    "借方インボイス",
    "金額（円）",
    "借方税額",
    "貸方勘定科目",
    "貸方補助科目",
    "貸方部門",
    "貸方取引先",
    "貸方税区分",
    "貸方インボイス",
    "金額（円）",
    "貸方税額",
    "摘要",
    "仕訳メモ",
    "タグ",
    "起票日",
    "起票者",
    "修正日",
    "修正者",
    "伝票No",
    "証憑",
]


def build_moneyforward_rows(
    journals: list[ExportJournal], rules: JournalRuleTable | None = None
) -> list[list[str]]:
    """仕訳をマネーフォワード形式の27列の行（ヘッダ行を含む）へ変換する。"""
    rows: list[list[str]] = [list(MONEYFORWARD_HEADER)]
    for journal in (_resolve_journal(j, rules) for j in journals):
        debits = [line for line in journal.lines if line.debit_credit == "debit"]
        credits = [line for line in journal.lines if line.debit_credit == "credit"]
        for index in range(max(len(debits), len(credits))):
            debit = debits[index] if index < len(debits) else None
            credit = credits[index] if index < len(credits) else None
            row = [""] * MONEYFORWARD_COLUMN_COUNT
            row[0] = journal.journal_number
            row[1] = _date_text(journal.transaction_date)
            if debit is not None:
                row[2] = debit.account_name
                row[3] = debit.sub_account_name
                row[6] = debit.tax_category or DEFAULT_TAX_CATEGORY
                row[8] = _yen(debit.amount)
                row[9] = _yen(debit.tax_amount)
            if credit is not None:
                row[10] = credit.account_name
                row[11] = credit.sub_account_name
                row[14] = credit.tax_category or DEFAULT_TAX_CATEGORY
                row[16] = _yen(credit.amount)
                row[17] = _yen(credit.tax_amount)
            row[18] = journal.summary
            row[21] = _date_text(journal.transaction_date)
            row[25] = journal.journal_number
            rows.append(row)
    return rows


def build_moneyforward_csv(
    journals: list[ExportJournal], rules: JournalRuleTable | None = None
) -> str:
    """マネーフォワード形式のCSV文字列を作る。"""
    return "\r\n".join(csv_line(row) for row in build_moneyforward_rows(journals, rules))


# ---------------------------------------------------------------------------
# 形式チェック: 書き出す前に、形式違い（列数・文字コード）を検出する。
# 列がずれたファイルを会計ソフトへ渡すと誤って取り込まれるため、
# ここで例外にして呼び出し側へ知らせる。
# ---------------------------------------------------------------------------


class ExportFormatError(ValueError):
    """書き出し形式の検証に失敗した。"""


_FORMAT_COLUMNS = {
    "freee": FREEE_COLUMN_COUNT,
    "yayoi": YAYOI_COLUMN_COUNT,
    "moneyforward": MONEYFORWARD_COLUMN_COUNT,
}

_FORMAT_HEADERS = {
    "freee": FREEE_HEADER,
    "moneyforward": MONEYFORWARD_HEADER,
}


def validate_export_rows(format_name: str, rows: list[list[str]]) -> None:
    """全行の列数が形式の定義と一致するか検証する。不一致は例外。"""
    expected = _FORMAT_COLUMNS.get(format_name)
    if expected is None:
        raise ExportFormatError(f"未知の書き出し形式です: {format_name}")
    header = _FORMAT_HEADERS.get(format_name)
    if header is not None:
        if not rows or rows[0] != header:
            raise ExportFormatError(f"{format_name} 形式のヘッダ行が定義と一致しません")
        body = rows[1:]
        offset = 2  # 行番号はヘッダを1行目として数える
    else:
        body = rows
        offset = 1
    for index, row in enumerate(body):
        if len(row) != expected:
            raise ExportFormatError(
                f"{format_name} 形式の {index + offset} 行目の列数が {len(row)} です"
                f"（{expected} 列でなければなりません）"
            )


def encode_yayoi_csv(csv_text: str) -> bytes:
    """弥生形式のCSVを Shift_JIS (cp932) のバイト列にする。

    収まらない文字がある場合は、黙って置き換えず例外にする。置き換えた
    ファイルを渡すと科目名が化けて取り込まれるため、書き出す前に
    呼び出し側が気付ける形にする。
    """
    try:
        return csv_text.encode("cp932", errors="strict")
    except UnicodeEncodeError as e:
        raise ExportFormatError(
            f"Shift_JIS に変換できない文字があります: {e.object[e.start:e.end]!r}"
        ) from e
