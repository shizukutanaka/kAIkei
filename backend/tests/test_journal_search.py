"""仕訳検索の条件構築（DB不要の純粋テスト）。

検索語に含まれる % / _ をワイルドカードとして解釈させないことと、
条件の有無で組み立てる絞り込みが変わることを固定する。
"""
from datetime import date
from decimal import Decimal

from app.api.v1.endpoints.journals import _ilike_pattern, _journal_search_conditions


def test_ilike_pattern_escapes_wildcards():
    assert _ilike_pattern("100%") == "%100\\%%"
    assert _ilike_pattern("a_b") == "%a\\_b%"
    assert _ilike_pattern("a\\b") == "%a\\\\b%"
    assert _ilike_pattern("山田商店") == "%山田商店%"


def test_no_conditions_when_nothing_is_specified():
    assert (
        _journal_search_conditions(
            date_from=None, date_to=None, amount_min=None, amount_max=None, counterparty=None
        )
        == []
    )


def test_each_search_item_adds_a_condition():
    conditions = _journal_search_conditions(
        date_from=date(2027, 1, 1),
        date_to=date(2027, 12, 31),
        amount_min=Decimal("1000"),
        amount_max=Decimal("9999"),
        counterparty="山田商店",
    )

    # 日付の下限・上限、金額（明細へのEXISTS）、取引先（摘要へのOR条件）
    assert len(conditions) == 4
