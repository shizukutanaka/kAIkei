"""書き出し共通の仕訳ルール表（持ち回れる単一の表）。

会計ソフトごとに「科目名や税区分をどう出すか」を別々に持つと、ソフトを
乗り換えるたびに同じ対応付けを教え直すことになる。ここでは、その対応付けを
利用者の環境に置く1つのCSVファイル（この表）へ寄せ、freee・弥生・
マネーフォワードの全書き出しが同じ表を参照する形にする。表の1行を変えれば、
3形式すべての書き出し結果に同じ変更が反映される。

表の形式（UTF-8 CSV、ヘッダ行つき）:

    account_code,account_name,tax_category
    833,雑費（書き出し用）,課税仕入10%

- `account_code`: 自社の勘定科目コード（必須キー）。
- `account_name`: 書き出しに使う科目名。空なら仕訳側の科目名をそのまま使う。
- `tax_category`: 書き出しに使う税区分名。空なら仕訳側の税区分をそのまま使う。

この表は変換の「見せ方」だけを決める。仕訳そのものや学習ルールを書き換える
ことは決してない（書き出しは読み取り専用の変換）。ファイルは利用者の環境の
中だけにあり、外部へ送信されることはない。
"""

import csv
import io
from dataclasses import dataclass, field
from pathlib import Path

from app.core.csv_input import MAX_CSV_UPLOAD_BYTES, csv_dict_reader

RULE_TABLE_COLUMNS = ("account_code", "account_name", "tax_category")


@dataclass(frozen=True)
class JournalRule:
    """ルール表の1行（科目コード1件分の書き出しルール）。"""

    account_code: str
    account_name: str = ""
    tax_category: str = ""


@dataclass(frozen=True)
class JournalRuleTable:
    """科目コード → 書き出しルールの表。"""

    rules: dict[str, JournalRule] = field(default_factory=dict)

    def lookup(self, account_code: str) -> JournalRule | None:
        if not account_code:
            return None
        return self.rules.get(account_code)

    def __len__(self) -> int:
        return len(self.rules)

    # -- 読み書き（利用者の環境に置くプレーンなファイル） ---------------------

    @classmethod
    def from_csv_text(cls, text: str) -> "JournalRuleTable":
        reader = csv_dict_reader(text, max_text_bytes=MAX_CSV_UPLOAD_BYTES)
        if reader.fieldnames is None or "account_code" not in reader.fieldnames:
            raise ValueError("ルール表には account_code 列が必要です")
        rules: dict[str, JournalRule] = {}
        for row in reader:
            code = (row.get("account_code") or "").strip()
            if not code:
                continue
            rules[code] = JournalRule(
                account_code=code,
                account_name=(row.get("account_name") or "").strip(),
                tax_category=(row.get("tax_category") or "").strip(),
            )
        return cls(rules=rules)

    @classmethod
    def load(cls, path: str | Path) -> "JournalRuleTable":
        content = Path(path).read_bytes()
        if len(content) > MAX_CSV_UPLOAD_BYTES:
            raise ValueError("ルール表CSVが上限（50MB）を超えています")
        try:
            text = content.decode("utf-8")
        except UnicodeDecodeError as e:
            raise ValueError("ルール表CSVはUTF-8で保存してください") from e
        return cls.from_csv_text(text)

    def to_csv_text(self) -> str:
        buffer = io.StringIO()
        writer = csv.writer(buffer, lineterminator="\n")
        writer.writerow(RULE_TABLE_COLUMNS)
        for code in sorted(self.rules):
            rule = self.rules[code]
            writer.writerow([rule.account_code, rule.account_name, rule.tax_category])
        return buffer.getvalue()

    def save(self, path: str | Path) -> None:
        Path(path).write_text(self.to_csv_text(), encoding="utf-8")


def load_rule_table(path: str | None) -> JournalRuleTable | None:
    """設定されたパスからルール表を読む。未設定・不存在なら None（＝表なし）。

    表が無い場合は従来どおり仕訳側の科目名・税区分で書き出す。読み込みに
    失敗した表を黙って使うと誤った内容が会計ソフトへ渡るため、形式が
    壊れている場合は例外にして呼び出し側へ知らせる。
    """
    if not path:
        return None
    file_path = Path(path)
    if not file_path.exists():
        return None
    return JournalRuleTable.load(file_path)
