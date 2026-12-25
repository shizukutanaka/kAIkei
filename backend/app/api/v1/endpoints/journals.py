from datetime import date
from decimal import Decimal, InvalidOperation
from typing import Annotated
from uuid import UUID

from fastapi import APIRouter, Depends, File, HTTPException, Query, Response, UploadFile, status
from fastapi.responses import PlainTextResponse
from sqlalchemy import case, exists, func, or_, select
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import selectinload

from app.core.csv_export import csv_document, csv_line
from app.core.csv_input import (
    CsvUploadTooLargeError,
    csv_dict_reader,
    decode_csv_bytes,
    nonempty_extra_cells,
    numeric_15_4_boundary_error,
    read_csv_upload,
)
from app.core.database import get_db
from app.core.deps import CurrentUser, require_permission, verified_company_id
from app.core.rbac import Permission
from app.core.tenant_scope import assert_company_access, assert_owns, scope_to_tenant
from app.models.models import Account, JournalHeader, JournalLine, SubAccount, TaxRule
from app.schemas.schemas import (
    EventJournalDraftRequest,
    EventJournalDraftResponse,
    JournalCreate,
    JournalLineDraftResponse,
    JournalListResponse,
    JournalResponse,
)
from app.services.approval_service import ApprovalWorkflowService
from app.services.event_journal import EventJournalService
from app.services.journal_export import (
    ExportJournal,
    ExportLine,
    build_freee_rows,
    build_moneyforward_rows,
    build_yayoi_rows,
    validate_export_rows,
)
from app.services.journal_numbering import insert_with_number
from app.services.journal_rule_table import JournalRuleTable, load_rule_table
from app.services.validation_engine import ValidationEngine, ValidationError

router = APIRouter()


@router.post("/from-event", response_model=EventJournalDraftResponse)
async def draft_journal_from_event(
    payload: EventJournalDraftRequest,
    current_user: CurrentUser = Depends(require_permission(Permission.JOURNAL_CREATE)),  # noqa: B008
) -> EventJournalDraftResponse:
    """業務イベントから貸借一致の仕訳ドラフト（勘定ロール表現）をプレビュー生成する。"""
    try:
        draft = EventJournalService.build_journal_draft(
            event_type=payload.event_type,
            amount=payload.amount,
            tax_rate=payload.tax_rate,
            is_tax_inclusive=payload.is_tax_inclusive,
        )
    except ValueError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc
    return EventJournalDraftResponse(
        event_type=draft.event_type,
        description=draft.description,
        total_debit=draft.total_debit,
        total_credit=draft.total_credit,
        lines=[
            JournalLineDraftResponse(account_role=line.account_role, debit=line.debit, credit=line.credit)
            for line in draft.lines
        ],
    )


@router.post("", response_model=JournalResponse, status_code=status.HTTP_201_CREATED)
async def create_journal(
    payload: JournalCreate,
    current_user: CurrentUser = Depends(require_permission(Permission.JOURNAL_CREATE)),
    db: AsyncSession = Depends(get_db),
) -> JournalHeader:
    """Create a new journal entry after validation."""
    await assert_company_access(db, current_user, payload.company_id)
    try:
        ValidationEngine.validate(payload, created_by=current_user.user_id)
    except ValidationError as e:
        raise HTTPException(status_code=400, detail={"code": e.code, "message": e.message, "field": e.field}) from e

    # 採番と登録は journal_numbering に集約してある。番号が衝突したら採り直す
    # （同時に作ると同じ番号を読んでしまうため。DBの一意制約が最後の砦）。
    header = await insert_with_number(
        db,
        payload.company_id,
        lambda number: JournalHeader(
            company_id=payload.company_id,
            journal_number=number,
            transaction_date=payload.transaction_date,
            voucher_type=payload.voucher_type,
            summary=payload.summary,
            approval_status="draft",
            created_by=current_user.user_id,
        ),
    )

    for i, line in enumerate(payload.lines, start=1):
        db.add(
            JournalLine(
                journal_header_id=header.journal_header_id,
                line_number=i,
                debit_credit=line.debit_credit,
                account_id=line.account_id,
                sub_account_id=line.sub_account_id,
                department_id=line.department_id,
                tax_rule_id=line.tax_rule_id,
                amount=line.amount,
                tax_amount=line.tax_amount,
                description=line.description,
            )
        )

    await db.flush()
    # 応答に明細を含めるため、遅延ロードにせず明示的に読み込む。
    await db.refresh(header, attribute_names=["lines"])
    return header


def _ilike_pattern(keyword: str) -> str:
    """ILIKE の部分一致パターン。利用者入力の % / _ はワイルドカードとして
    解釈させない（検索語そのものに含まれる文字として扱う）。"""
    escaped = keyword.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_")
    return f"%{escaped}%"


def _journal_search_conditions(
    *,
    date_from: date | None,
    date_to: date | None,
    amount_min: Decimal | None,
    amount_max: Decimal | None,
    counterparty: str | None,
) -> list:
    """優良な電子帳簿の検索要件（電帳法施行規則5条5項ハ）に対応する絞り込み条件。

    取引年月日・取引金額・取引先を条件にでき、日付と金額は範囲指定ができ、
    複数条件は AND で組み合わせる。金額と取引先は明細行が持つ値なので、
    ヘッダへの相関 EXISTS で判定する（取引先名は銀行取込時に摘要・明細摘要へ
    記録されるため、摘要の部分一致で引く）。
    """
    conditions: list = []
    if date_from is not None:
        conditions.append(JournalHeader.transaction_date >= date_from)
    if date_to is not None:
        conditions.append(JournalHeader.transaction_date <= date_to)

    line_conditions = [
        JournalLine.journal_header_id == JournalHeader.journal_header_id,
        JournalLine.is_deleted == False,  # noqa: E712
    ]
    line_scoped = False
    if amount_min is not None:
        line_conditions.append(JournalLine.amount >= amount_min)
        line_scoped = True
    if amount_max is not None:
        line_conditions.append(JournalLine.amount <= amount_max)
        line_scoped = True
    if line_scoped:
        conditions.append(exists(select(1).where(*line_conditions)))

    if counterparty:
        pattern = _ilike_pattern(counterparty)
        conditions.append(
            or_(
                JournalHeader.summary.ilike(pattern, escape="\\"),
                exists(
                    select(1).where(
                        JournalLine.journal_header_id == JournalHeader.journal_header_id,
                        JournalLine.is_deleted == False,  # noqa: E712
                        JournalLine.description.ilike(pattern, escape="\\"),
                    )
                ),
            )
        )
    return conditions


@router.get("", response_model=JournalListResponse)
async def list_journals(
    company_id: Annotated[UUID, Depends(verified_company_id)],
    page: int = Query(1, ge=1),
    page_size: int = Query(50, ge=1, le=200),
    approval_status: str | None = Query(None, description="Filter by approval status"),
    date_from: date | None = Query(None, description="取引年月日の下限（含む）"),
    date_to: date | None = Query(None, description="取引年月日の上限（含む）"),
    amount_min: Decimal | None = Query(None, ge=0, description="明細金額の下限（含む）"),
    amount_max: Decimal | None = Query(None, ge=0, description="明細金額の上限（含む）"),
    counterparty: str | None = Query(None, description="取引先（摘要・明細摘要の部分一致）"),
    current_user: CurrentUser = Depends(require_permission(Permission.JOURNAL_READ)),
    db: AsyncSession = Depends(get_db),
) -> JournalListResponse:
    """List journals for a company with pagination and optional status filter.

    検索条件（取引年月日・金額・取引先、範囲指定、組合せ）は優良な電子帳簿の
    検索要件に対応する。条件はすべて任意で、指定したものだけが AND で効く。
    """
    if date_from is not None and date_to is not None and date_from > date_to:
        raise HTTPException(status_code=400, detail="date_from must not be after date_to")
    if amount_min is not None and amount_max is not None and amount_min > amount_max:
        raise HTTPException(status_code=400, detail="amount_min must not exceed amount_max")

    conditions = _journal_search_conditions(
        date_from=date_from,
        date_to=date_to,
        amount_min=amount_min,
        amount_max=amount_max,
        counterparty=counterparty,
    )
    if approval_status:
        conditions.append(JournalHeader.approval_status == approval_status)

    offset = (page - 1) * page_size
    query = (
        select(JournalHeader)
        .options(selectinload(JournalHeader.lines))
        .where(JournalHeader.company_id == company_id, JournalHeader.is_deleted == False, *conditions)  # noqa: E712
    )
    query = query.order_by(JournalHeader.transaction_date.desc(), JournalHeader.created_at.desc())
    result = await db.execute(query.offset(offset).limit(page_size))
    items = result.scalars().all()

    count_query = (
        select(func.count())
        .select_from(JournalHeader)
        .where(JournalHeader.company_id == company_id, JournalHeader.is_deleted == False, *conditions)  # noqa: E712
    )
    count_result = await db.execute(count_query)
    total = count_result.scalar() or 0

    return JournalListResponse(items=items, total=total, page=page, page_size=page_size)


@router.get("/general-ledger")
async def get_general_ledger(
    company_id: Annotated[UUID, Depends(verified_company_id)],
    start_date: date = Query(..., description="開始日"),
    end_date: date = Query(..., description="終了日"),
    account_code: str | None = Query(None, description="科目コード（指定時は該当科目のみ）"),
    current_user: CurrentUser = Depends(require_permission(Permission.JOURNAL_READ)),
    db: AsyncSession = Depends(get_db),
) -> dict:
    """総勘定元帳を取得する。

    指定期間の取引を科目ごとに集計し、期首残高・借方発生・貸方発生・期末残高を返す。
    """
    # Build query
    query = (
        select(
            Account.account_id,
            Account.account_code,
            Account.account_name,
            Account.account_type,
            Account.debit_credit,
            JournalHeader.transaction_date,
            JournalHeader.journal_number,
            JournalHeader.summary,
            JournalLine.debit_credit,
            JournalLine.amount,
            JournalLine.description,
        )
        .join(JournalLine, Account.account_id == JournalLine.account_id)
        .join(JournalHeader, JournalLine.journal_header_id == JournalHeader.journal_header_id)
        .where(
            Account.company_id == company_id,
            Account.is_deleted == False,  # noqa: E712
            JournalHeader.is_deleted == False,  # noqa: E712
            JournalHeader.is_voided == False,  # noqa: E712
            JournalLine.is_deleted == False,  # noqa: E712
            JournalHeader.transaction_date >= start_date,
            JournalHeader.transaction_date <= end_date,
        )
        .order_by(Account.account_code, JournalHeader.transaction_date, JournalHeader.journal_number)
    )

    if account_code:
        query = query.where(Account.account_code == account_code)

    result = await db.execute(query)
    rows = result.all()

    # Get opening balances (transactions before start_date)
    opening_query = (
        select(
            Account.account_id,
            Account.account_code,
            Account.account_name,
            Account.account_type,
            Account.debit_credit,
            func.coalesce(
                func.sum(
                    case(
                        (
                            JournalHeader.journal_header_id.is_not(None)
                            & (JournalLine.debit_credit == "debit"),
                            JournalLine.amount,
                        ),
                        else_=Decimal("0"),
                    )
                ), 0
            ).label("opening_debit"),
            func.coalesce(
                func.sum(
                    case(
                        (
                            JournalHeader.journal_header_id.is_not(None)
                            & (JournalLine.debit_credit == "credit"),
                            JournalLine.amount,
                        ),
                        else_=Decimal("0"),
                    )
                ), 0
            ).label("opening_credit"),
        )
        .outerjoin(
            JournalLine,
            (JournalLine.account_id == Account.account_id) & (JournalLine.is_deleted == False),  # noqa: E712
        )
        .outerjoin(
            JournalHeader,
            (JournalHeader.journal_header_id == JournalLine.journal_header_id)
            & (JournalHeader.company_id == company_id)
            & (JournalHeader.transaction_date < start_date)
            & (JournalHeader.is_deleted == False)  # noqa: E712
            & (JournalHeader.is_voided == False),  # noqa: E712
        )
        .where(
            Account.company_id == company_id,
            Account.is_deleted == False,  # noqa: E712
            Account.is_active == True,  # noqa: E712
        )
        .group_by(
            Account.account_id,
            Account.account_code,
            Account.account_name,
            Account.account_type,
            Account.debit_credit,
        )
        .order_by(Account.account_code)
    )

    if account_code:
        opening_query = opening_query.where(Account.account_code == account_code)

    opening_result = await db.execute(opening_query)
    opening_rows = opening_result.all()

    # Build opening balance map
    opening_map: dict[UUID, dict] = {}
    for row in opening_rows:
        op_debit = Decimal(row.opening_debit) if row.opening_debit else Decimal("0")
        op_credit = Decimal(row.opening_credit) if row.opening_credit else Decimal("0")
        balance = op_debit - op_credit
        if row.debit_credit == "credit":
            balance = -balance
        opening_map[row.account_id] = {
            "account_code": row.account_code,
            "account_name": row.account_name,
            "account_type": row.account_type,
            "opening_balance": balance,
            "entries": [],
            "total_debit": Decimal("0"),
            "total_credit": Decimal("0"),
        }

    # Add current period entries
    for row in rows:
        if row.account_id not in opening_map:
            opening_map[row.account_id] = {
                "account_code": row.account_code,
                "account_name": row.account_name,
                "account_type": row.account_type,
                "opening_balance": Decimal("0"),
                "entries": [],
                "total_debit": Decimal("0"),
                "total_credit": Decimal("0"),
            }
        entry = {
            "date": row.transaction_date.isoformat(),
            "journal_number": row.journal_number,
            "summary": row.summary or "",
            "debit_credit": row.debit_credit,
            "amount": str(row.amount),
            "description": row.description or "",
        }
        opening_map[row.account_id]["entries"].append(entry)
        if row.debit_credit == "debit":
            opening_map[row.account_id]["total_debit"] += Decimal(row.amount)
        else:
            opening_map[row.account_id]["total_credit"] += Decimal(row.amount)

    # Build response
    accounts_list = []
    for _acct_id, data in opening_map.items():
        opening = data["opening_balance"]
        total_debit = data["total_debit"]
        total_credit = data["total_credit"]
        # Calculate closing balance
        if data["account_type"] in ("asset", "expense"):
            closing = opening + total_debit - total_credit
        else:
            closing = opening - total_debit + total_credit

        accounts_list.append({
            "account_code": data["account_code"],
            "account_name": data["account_name"],
            "account_type": data["account_type"],
            "opening_balance": str(opening),
            "total_debit": str(total_debit),
            "total_credit": str(total_credit),
            "closing_balance": str(closing),
            "entries": data["entries"],
        })

    return {
        "start_date": str(start_date),
        "end_date": str(end_date),
        "accounts": accounts_list,
    }


@router.get("/{journal_header_id}", response_model=JournalResponse)
async def get_journal(
    journal_header_id: UUID,
    current_user: CurrentUser = Depends(require_permission(Permission.JOURNAL_READ)),
    db: AsyncSession = Depends(get_db),
) -> JournalHeader:
    result = await db.execute(
        scope_to_tenant(
            select(JournalHeader)
            .options(selectinload(JournalHeader.lines))
            .where(
                JournalHeader.journal_header_id == journal_header_id,
                JournalHeader.is_deleted == False,  # noqa: E712
            ),
            JournalHeader,
            current_user.tenant_id,
        )
    )
    journal = result.scalar_one_or_none()
    if not journal:
        raise HTTPException(status_code=404, detail="Journal not found")
    return journal


@router.put("/{journal_header_id}/void", response_model=JournalResponse)
async def void_journal(
    journal_header_id: UUID,
    current_user: CurrentUser = Depends(require_permission(Permission.JOURNAL_VOID)),
    db: AsyncSession = Depends(get_db),
) -> JournalHeader:
    result = await db.execute(
        scope_to_tenant(
            select(JournalHeader)
            .options(selectinload(JournalHeader.lines))
            .where(
                JournalHeader.journal_header_id == journal_header_id,
                JournalHeader.is_deleted == False,  # noqa: E712
            ),
            JournalHeader,
            current_user.tenant_id,
        )
    )
    journal = result.scalar_one_or_none()
    if not journal:
        raise HTTPException(status_code=404, detail="Journal not found")
    if journal.is_voided:
        raise HTTPException(status_code=409, detail="Journal is already voided")

    journal.is_voided = True
    await db.flush()
    await db.refresh(journal, attribute_names=["lines"])
    return journal


@router.put("/{journal_header_id}/approve", response_model=JournalResponse)
async def approve_journal(
    journal_header_id: UUID,
    current_user: CurrentUser = Depends(require_permission(Permission.JOURNAL_APPROVE)),
    db: AsyncSession = Depends(get_db),
) -> JournalHeader:
    """Approve a journal entry (SoD check enforced).

    承認の状態機械は `ApprovalWorkflowService` に一本化してある。以前ここには
    `draft/waiting` を受け付ける別実装があり、承認履歴（ApprovalLog）を残さず、
    提出を飛ばして draft→approved できた。`/approvals/approve` と同じ実体に
    委譲することで、どちらの経路でも履歴・SoD・状態遷移が同一になる。
    """
    await assert_owns(
        db, current_user, JournalHeader, JournalHeader.journal_header_id,
        journal_header_id, "Journal",
    )
    try:
        journal = await ApprovalWorkflowService.approve(db, journal_header_id, current_user.user_id)
    except ValidationError as e:
        raise HTTPException(status_code=403, detail={"code": e.code, "message": e.message}) from e
    except ValueError as e:
        raise HTTPException(status_code=400, detail=str(e)) from e
    # 応答に明細を含めるため明示的に読み込む（遅延ロードは MissingGreenlet になる）。
    await db.refresh(journal, attribute_names=["lines"])
    return journal


@router.put("/{journal_header_id}/post", response_model=JournalResponse)
async def post_journal(
    journal_header_id: UUID,
    current_user: CurrentUser = Depends(require_permission(Permission.JOURNAL_POST)),
    db: AsyncSession = Depends(get_db),
) -> JournalHeader:
    """Post an approved journal entry and update monthly balances."""
    await assert_owns(
        db, current_user, JournalHeader, JournalHeader.journal_header_id,
        journal_header_id, "Journal",
    )
    try:
        journal = await ApprovalWorkflowService.post(db, journal_header_id, current_user.user_id)
    except ValidationError as e:
        raise HTTPException(status_code=403, detail={"code": e.code, "message": e.message}) from e
    except ValueError as e:
        raise HTTPException(status_code=400, detail=str(e)) from e
    # 応答に明細を含めるため明示的に読み込む（遅延ロードは MissingGreenlet になる）。
    await db.refresh(journal, attribute_names=["lines"])
    return journal


# ---------------------------------------------------------------------------
# Journal CSV Export (標準フォーマット: Freee/MoneyForward互換)
# ---------------------------------------------------------------------------

@router.get("/export/csv", response_class=PlainTextResponse)
async def export_journals_csv(
    company_id: Annotated[UUID, Depends(verified_company_id)],
    start_date: date = Query(..., description="開始日"),
    end_date: date = Query(..., description="終了日"),
    current_user: CurrentUser = Depends(require_permission(Permission.JOURNAL_READ)),
    db: AsyncSession = Depends(get_db),
) -> str:
    """仕訳CSVを標準フォーマット（Freee/MoneyForward互換）で出力する。

    ヘッダー: 取引No,取引日,借方勘目,借方補助勘目,貸方勘目,貸方補助勘目,摘要,金額,税区分
    複式仕訳を1行1取引に展開（借方・貸方のペアを1行に出力）。
    """
    result = await db.execute(
        select(JournalHeader, Account, JournalLine)
        .join(JournalLine, JournalHeader.journal_header_id == JournalLine.journal_header_id)
        .join(Account, JournalLine.account_id == Account.account_id)
        .where(
            JournalHeader.company_id == company_id,
            JournalHeader.is_deleted == False,  # noqa: E712
            JournalHeader.is_voided == False,  # noqa: E712
            JournalLine.is_deleted == False,  # noqa: E712
            JournalHeader.transaction_date >= start_date,
            JournalHeader.transaction_date <= end_date,
        )
        .order_by(JournalHeader.transaction_date, JournalHeader.journal_number, JournalLine.line_number)
    )
    rows = result.all()

    # Group lines by journal header
    headers_map: dict[UUID, dict] = {}
    for header, account, line in rows:
        if header.journal_header_id not in headers_map:
            headers_map[header.journal_header_id] = {
                "number": header.journal_number,
                "date": header.transaction_date.isoformat(),
                "summary": header.summary or "",
                "debit_lines": [],
                "credit_lines": [],
            }
        entry = {
            "account_code": account.account_code,
            "account_name": account.account_name,
            "amount": str(line.amount),
            "description": line.description or "",
        }
        if line.debit_credit == "debit":
            headers_map[header.journal_header_id]["debit_lines"].append(entry)
        else:
            headers_map[header.journal_header_id]["credit_lines"].append(entry)

    # 摘要・勘定科目名は利用者が自由入力するため、カンマ・改行・数式記号が含まれうる。
    # f文字列連結だと列ずれ・行注入・数式インジェクションが起きるので必ずcsv_documentを通す。
    csv_rows = [
        [
            data["number"],
            data["date"],
            d["account_name"],
            "",
            c["account_name"],
            "",
            data["summary"],
            d["amount"],
            "対象外",
        ]
        for data in headers_map.values()
        for d in data["debit_lines"]
        for c in data["credit_lines"]
    ]
    return csv_document(
        ["取引No", "取引日", "借方勘目", "借方補助勘目", "貸方勘目", "貸方補助勘目", "摘要", "金額", "税区分"],
        csv_rows,
    )


async def _collect_export_journals(
    db: AsyncSession,
    company_id: UUID,
    start_date: date,
    end_date: date,
) -> list[ExportJournal]:
    """書き出し用の仕訳を期間で集める（全形式共通の収集処理）。"""
    result = await db.execute(
        select(JournalHeader, JournalLine, Account, SubAccount, TaxRule)
        .join(JournalLine, JournalHeader.journal_header_id == JournalLine.journal_header_id)
        .join(Account, JournalLine.account_id == Account.account_id)
        .outerjoin(SubAccount, JournalLine.sub_account_id == SubAccount.sub_account_id)
        .outerjoin(TaxRule, JournalLine.tax_rule_id == TaxRule.tax_rule_id)
        .where(
            JournalHeader.company_id == company_id,
            JournalHeader.is_deleted == False,  # noqa: E712
            JournalHeader.is_voided == False,  # noqa: E712
            JournalLine.is_deleted == False,  # noqa: E712
            JournalHeader.transaction_date >= start_date,
            JournalHeader.transaction_date <= end_date,
        )
        .order_by(JournalHeader.transaction_date, JournalHeader.journal_number, JournalLine.line_number)
    )

    journals: dict[UUID, ExportJournal] = {}
    order: list[UUID] = []
    for header, line, account, sub_account, tax_rule in result.all():
        if header.journal_header_id not in journals:
            journals[header.journal_header_id] = ExportJournal(
                transaction_date=header.transaction_date,
                summary=header.summary or "",
                lines=[],
                journal_number=header.journal_number or "",
            )
            order.append(header.journal_header_id)
        journals[header.journal_header_id].lines.append(
            ExportLine(
                debit_credit=line.debit_credit,
                account_name=account.account_name,
                sub_account_name=sub_account.sub_account_name if sub_account else "",
                amount=line.amount,
                tax_amount=line.tax_amount,
                tax_category=tax_rule.tax_name if tax_rule else "対象外",
                description=line.description or "",
                account_code=account.account_code,
            )
        )
    return [journals[key] for key in order]


def _export_rules() -> JournalRuleTable | None:
    """書き出し共通のルール表を読む（設定が無ければ表なし）。"""
    from app.core.config import settings

    return load_rule_table(settings.JOURNAL_RULE_TABLE_PATH or None)


@router.get("/export/yayoi")
async def export_journals_yayoi(
    company_id: Annotated[UUID, Depends(verified_company_id)],
    start_date: date = Query(..., description="開始日"),
    end_date: date = Query(..., description="終了日"),
    current_user: CurrentUser = Depends(require_permission(Permission.JOURNAL_READ)),
    db: AsyncSession = Depends(get_db),
) -> Response:
    """仕訳を弥生会計の取り込み形式（25項目・Shift_JIS）で出力する。

    形式は弥生公式「仕訳データの項目と記述形式」に従う。税区分は、仕訳明細に
    税ルールが付いていればその名称、無ければ「対象外」を出す。弥生側で科目名や
    税区分が登録と一致しない場合は、弥生のマッチング画面で対応付けできる。
    """
    journals = await _collect_export_journals(db, company_id, start_date, end_date)
    rows = build_yayoi_rows(journals, _export_rules())
    validate_export_rows("yayoi", rows)
    csv_text = "\r\n".join(csv_line(row) for row in rows)
    # 弥生会計の取り込みは Shift_JIS が前提。収まらない文字は弥生側の
    # マッチングで気付けるよう、金額・日付（ASCII範囲）は壊れない。
    payload = csv_text.encode("cp932", errors="replace")
    return Response(
        content=payload,
        media_type="text/csv; charset=shift_jis",
        headers={"Content-Disposition": "attachment; filename=journals_yayoi.csv"},
    )


@router.get("/export/freee", response_class=PlainTextResponse)
async def export_journals_freee(
    company_id: Annotated[UUID, Depends(verified_company_id)],
    start_date: date = Query(..., description="開始日"),
    end_date: date = Query(..., description="終了日"),
    current_user: CurrentUser = Depends(require_permission(Permission.JOURNAL_READ)),
    db: AsyncSession = Depends(get_db),
) -> str:
    """仕訳を freee の仕訳帳インポート形式（12列）で出力する。

    科目名・税区分の対応付けは弥生・マネーフォワードと共通のルール表
    （JOURNAL_RULE_TABLE_PATH）を参照する。書き出しは変換のみで、
    仕訳やルールそのものは変更しない。
    """
    journals = await _collect_export_journals(db, company_id, start_date, end_date)
    rows = build_freee_rows(journals, _export_rules())
    validate_export_rows("freee", rows)
    return "\r\n".join(csv_line(row) for row in rows)


@router.get("/export/moneyforward", response_class=PlainTextResponse)
async def export_journals_moneyforward(
    company_id: Annotated[UUID, Depends(verified_company_id)],
    start_date: date = Query(..., description="開始日"),
    end_date: date = Query(..., description="終了日"),
    current_user: CurrentUser = Depends(require_permission(Permission.JOURNAL_READ)),
    db: AsyncSession = Depends(get_db),
) -> str:
    """仕訳をマネーフォワードの仕訳インポート形式（27列）で出力する。

    科目名・税区分の対応付けは freee・弥生と共通のルール表
    （JOURNAL_RULE_TABLE_PATH）を参照する。書き出しは変換のみで、
    仕訳やルールそのものは変更しない。
    """
    journals = await _collect_export_journals(db, company_id, start_date, end_date)
    rows = build_moneyforward_rows(journals, _export_rules())
    validate_export_rows("moneyforward", rows)
    return "\r\n".join(csv_line(row) for row in rows)


# ---------------------------------------------------------------------------
# Journal CSV Import (Freee/MoneyForward互換フォーマット)
# ---------------------------------------------------------------------------

@router.post("/import/csv")
async def import_journals_csv(
    company_id: Annotated[UUID, Depends(verified_company_id)],
    file: UploadFile = File(...),
    current_user: CurrentUser = Depends(require_permission(Permission.JOURNAL_CREATE)),
    db: AsyncSession = Depends(get_db),
) -> dict:
    """Freee/MoneyForward互換のCSVファイルから仕訳を一括インポートする。

    期待するCSVヘッダー: 取引日,借方勘目,貸方勘目,摘要,金額
    （借方補助勘目,貸方補助勘目,税区分は任意）
    """
    try:
        content = await read_csv_upload(file)
    except CsvUploadTooLargeError as e:
        raise HTTPException(status_code=413, detail=str(e)) from e
    try:
        text = decode_csv_bytes(content)
    except ValueError as e:
        raise HTTPException(status_code=400, detail=str(e)) from e

    reader = csv_dict_reader(text)
    try:
        # Normalize header names (strip whitespace, handle variations)
        fieldnames = reader.fieldnames or []
    except ValueError as e:
        raise HTTPException(status_code=400, detail=str(e)) from e

    # Map common header variations
    header_map = {}
    for raw_fn in fieldnames:
        fn = raw_fn.strip()
        fn_lower = fn.lower().replace(" ", "")
        if fn_lower in ("取引日", "日付", "date", "取引no"):
            if fn_lower != "取引no":
                header_map["date"] = raw_fn
        elif fn_lower in ("借方勘目", "借方科目", "debitaccount"):
            header_map["debit_account"] = raw_fn
        elif fn_lower in ("借方補助勘目", "借方補助科目", "debitsub"):
            header_map["debit_sub"] = raw_fn
        elif fn_lower in ("貸方勘目", "貸方科目", "creditaccount"):
            header_map["credit_account"] = raw_fn
        elif fn_lower in ("貸方補助勘目", "貸方補助科目", "creditsub"):
            header_map["credit_sub"] = raw_fn
        elif fn_lower in ("摘要", "備考", "summary", "description"):
            header_map["summary"] = raw_fn
        elif fn_lower in ("金額", "amount"):
            header_map["amount"] = raw_fn

    required = ["date", "debit_account", "credit_account", "amount"]
    missing = [r for r in required if r not in header_map]
    if missing:
        raise HTTPException(
            status_code=400,
            detail=f"CSVヘッダーに必須項目が不足しています: {', '.join(missing)}"
        )

    # Load all accounts for this company (by name and code)
    acct_result = await db.execute(
        select(Account).where(
            Account.company_id == company_id,
            Account.is_deleted == False,  # noqa: E712
            Account.is_active == True,  # noqa: E712
        )
    )
    accounts = acct_result.scalars().all()
    acct_by_name = {a.account_name: a for a in accounts}
    acct_by_code = {a.account_code: a for a in accounts}

    imported = 0
    errors: list[str] = []
    total_rows = 0

    try:
        for i, row in enumerate(reader, start=2):  # row 1 is header
            total_rows += 1
            extra_cells = nonempty_extra_cells(row)
            if extra_cells:
                errors.append(
                    f"行{i}: ヘッダより多い非空セルがあります（{len(extra_cells)}件）。"
                    "列ずれまたは破損の可能性があるため、この行を読み飛ばしました"
                )
                continue
            try:
                raw_date_value = row.get(header_map["date"])
                debit_value = row.get(header_map["debit_account"])
                credit_value = row.get(header_map["credit_account"])
                amount_value = row.get(header_map["amount"])
                raw_date = raw_date_value.strip() if raw_date_value else ""
                debit_name = debit_value.strip() if debit_value else ""
                credit_name = credit_value.strip() if credit_value else ""
                summary_value = row.get(header_map["summary"]) if header_map.get("summary") else ""
                summary = summary_value.strip() if summary_value else ""
                amount_str = amount_value.strip().replace(",", "").replace("¥", "") if amount_value else ""

                if not raw_date or not debit_name or not credit_name or not amount_str:
                    errors.append(f"行{i}: 必須項目が空です")
                    continue

                amount = Decimal(amount_str)
                if not amount.is_finite():
                    errors.append(f"行{i}: 金額は有限な数値である必要があります")
                    continue
                amount_error = numeric_15_4_boundary_error("金額", amount)
                if amount_error:
                    errors.append(f"行{i}: {amount_error}")
                    continue
                txn_date = date.fromisoformat(raw_date)

                # Find accounts by name or code
                debit_acct = acct_by_name.get(debit_name) or acct_by_code.get(debit_name)
                credit_acct = acct_by_name.get(credit_name) or acct_by_code.get(credit_name)

                if not debit_acct:
                    errors.append(f"行{i}: 借方勘定科目「{debit_name}」が見つかりません")
                    continue
                if not credit_acct:
                    errors.append(f"行{i}: 貸方勘定科目「{credit_name}」が見つかりません")
                    continue

                header = await insert_with_number(
                    db,
                    company_id,
                    lambda number, txn_date=txn_date, summary=summary: JournalHeader(
                        company_id=company_id,
                        journal_number=number,
                        transaction_date=txn_date,
                        voucher_type="import",
                        summary=summary,
                        approval_status="draft",
                        source_type="csv_import",
                        created_by=current_user.user_id,
                    ),
                )

                db.add(JournalLine(
                    journal_header_id=header.journal_header_id,
                    line_number=1,
                    debit_credit="debit",
                    account_id=debit_acct.account_id,
                    amount=amount,
                    description=summary,
                ))
                db.add(JournalLine(
                    journal_header_id=header.journal_header_id,
                    line_number=2,
                    debit_credit="credit",
                    account_id=credit_acct.account_id,
                    amount=amount,
                    description=summary,
                ))

                imported += 1
            except (InvalidOperation, ValueError) as e:
                errors.append(f"行{i}: {str(e)}")
                continue
    except ValueError as e:
        raise HTTPException(status_code=400, detail=str(e)) from e

    await db.flush()

    return {
        "imported": imported,
        "errors": errors,
        "total_rows": total_rows,
    }


# ---------------------------------------------------------------------------
# General Ledger (総勘定元帳)
# ---------------------------------------------------------------------------

@router.get("/general-ledger/export", response_class=PlainTextResponse)
async def export_general_ledger_csv(
    company_id: Annotated[UUID, Depends(verified_company_id)],
    start_date: date = Query(..., description="開始日"),
    end_date: date = Query(..., description="終了日"),
    account_code: str | None = Query(None, description="科目コード"),
    current_user: CurrentUser = Depends(require_permission(Permission.JOURNAL_READ)),
    db: AsyncSession = Depends(get_db),
) -> str:
    """総勘定元帳をCSV形式で出力する。"""
    # Reuse the general ledger logic
    result = await get_general_ledger(
        company_id=company_id,
        start_date=start_date,
        end_date=end_date,
        account_code=account_code,
        current_user=current_user,
        db=db,
    )

    header = ["科目コード", "科目名", "取引日", "伝票No", "摘要", "借方金額", "貸方金額", "残高"]
    # 摘要・科目名は自由入力のため、列ずれ・行注入・数式インジェクションを避けて
    # csv_documentで組み立てる。各行はヘッダと同じ順序・個数のフィールドで表現する
    # （従来は区切りカンマの数を数える書き方で、期首/期末残高のラベルが摘要ではなく
    #  借方金額の列に入る列ずれが生じていた）。
    rows: list[list[object]] = []

    for acct in result["accounts"]:
        running_balance = Decimal(acct["opening_balance"])
        code, name = acct["account_code"], acct["account_name"]
        rows.append([code, name, "", "", "期首残高", "", "", running_balance])

        for entry in acct["entries"]:
            amt = Decimal(entry["amount"])
            is_debit = entry["debit_credit"] == "debit"
            running_balance += amt if is_debit else -amt
            rows.append([
                code,
                name,
                entry["date"],
                entry["journal_number"],
                entry["summary"],
                amt if is_debit else "",
                "" if is_debit else amt,
                running_balance,
            ])

        rows.append([code, name, "", "", "期末残高", "", "", running_balance])
        rows.append([])  # 科目ごとの区切り（空行）

    return csv_document(header, rows)
