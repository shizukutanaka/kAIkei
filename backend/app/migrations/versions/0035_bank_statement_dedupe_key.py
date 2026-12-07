"""銀行明細の二重取り込み防止キーを追加する。

銀行CSVには取引IDが無いことが多い。内容（日付・摘要・方向・金額）だけでは
同日・同摘要・同額の正当な2件を区別できないため、同一ファイル内での出現回数を
含めたキーを保存し、会社ごとの一意制約を最終防衛線にする。

既存行については、元のCSV内での出現回数を後から完全には復元できない。
そこで作成日時順に同一内容へ連番を付けて埋める。重複が無い既存行（大多数と
想定される）は1件目として再取り込みと同じキーになり、少なくとも通常の
「同じCSVを再度取り込む」操作を防げる。

Revision ID: 0035_bank_statement_dedupe_key
Revises: 0034_journal_number_unique
"""
import hashlib
import json
from collections.abc import Sequence
from decimal import Decimal

import sqlalchemy as sa
from alembic import op

revision: str = "0035_bank_statement_dedupe_key"
down_revision: str | None = "0034_journal_number_unique"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def _canonical_amount(value) -> str:
    amount = value if isinstance(value, Decimal) else Decimal(str(value))
    return format(amount.normalize(), "f")


def _content_key(row) -> str:
    return json.dumps(
        [
            row["transaction_date"].isoformat(),
            row["description"] or "",
            row["direction"],
            _canonical_amount(row["amount"]),
        ],
        ensure_ascii=False,
        separators=(",", ":"),
    )


def upgrade() -> None:
    op.add_column("bank_statement_lines", sa.Column("dedupe_key", sa.String(64), nullable=True))

    connection = op.get_bind()
    rows = connection.execute(
        sa.text(
            """
            SELECT bank_statement_line_id, company_id, transaction_date, direction, amount, description
            FROM bank_statement_lines
            ORDER BY company_id, created_at, bank_statement_line_id
            """
        )
    ).mappings()

    seen: dict[tuple[object, str], int] = {}
    for row in rows:
        base = _content_key(row)
        group = (row["company_id"], base)
        seen[group] = seen.get(group, 0) + 1
        dedupe_key = hashlib.sha256(f"{base}|{seen[group]}".encode()).hexdigest()
        connection.execute(
            sa.text(
                "UPDATE bank_statement_lines SET dedupe_key = :dedupe_key "
                "WHERE bank_statement_line_id = :line_id"
            ),
            {"dedupe_key": dedupe_key, "line_id": row["bank_statement_line_id"]},
        )

    op.create_unique_constraint(
        "uq_bank_statement_lines_company_dedupe_key",
        "bank_statement_lines",
        ["company_id", "dedupe_key"],
    )


def downgrade() -> None:
    op.drop_constraint(
        "uq_bank_statement_lines_company_dedupe_key", "bank_statement_lines", type_="unique"
    )
    op.drop_column("bank_statement_lines", "dedupe_key")
