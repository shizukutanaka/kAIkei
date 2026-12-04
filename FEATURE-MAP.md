# kAIkei 機能地図

この文書は、曖昧なバグ報告や改善依頼から担当者が該当機能へ辿るための地図です。値はこのワークツリーの現行コード（起点: `origin/main` `db25e71`）から静的に列挙・確認したものです。コードに存在しない機能やショートカットは記載していません。

## 計測範囲と数え方

- フロントエンド画面: `frontend/app/**/page.tsx` を数えた **39件**。動的ルート `/journals/[id]` は1画面として数える。
- バックエンドAPI: `backend/app/api/v1/router.py` に登録された36ルーター内の明示的な `@router.get/post/put/patch/delete` を数えた **273件**（method+pathで重複なし）。
- 追加の直接登録ルート: `backend/app/main.py` の `GET /health` と `GET /api/v1/health` の **2件**。したがってHTTPルート総数は **275件**。FastAPI/Starletteが暗黙に許すHEAD/OPTIONSは数えていない。
- APIパスは、フロントエンド `frontend/lib/api.ts` が前置する `/api/v1` を含めて記載する。
- 会社スコープの画面は、原則としてサイドバー上部の会社セレクタで会社を選んでから使う。サイドバー項目は権限のある場合だけ表示される。

## 共通シェルが呼ぶAPI

個別画面表のAPI列は画面固有の呼び出しを示す。認証済みシェルや共通コンポーネントは追加で次を呼ぶ。

| 場所 | API | 用途 | 実装 |
|---|---|---|---|
| 会社セレクタ | `GET /api/v1/companies`; `POST /api/v1/companies` | 会社一覧の取得、初回会社作成 | `frontend/components/company-selector.tsx` |
| 通知ベル | `GET /api/v1/notifications/unread-count`; `GET /api/v1/notifications`; `POST /api/v1/notifications/mark-read/{notification_id}`; `POST /api/v1/notifications/mark-all-read` | 未読数、最新通知、既読化 | `frontend/components/notification-bell.tsx` |
| ユーザー/権限取得 | `GET /api/v1/rbac/me` | 表示中ユーザーのロールと権限。権限依存のサイドバー/ボタン判定に使う | `frontend/lib/use-user.ts` |
| APIクライアント | `POST /api/v1/auth/refresh` | 401応答時にリフレッシュトークンでアクセストークンを更新 | `frontend/lib/api.ts` |

## 画面・機能一覧（39件）

| # | 画面 | 何をするものか | UIでの到達方法 | 対応API（method + path） | 実装ファイル |
|---:|---|---|---|---|---|
| 1 | `/`<br>ルートリダイレクト | localStorage の token 有無を見て `/dashboard` または `/login` へブラウザ遷移する。 | URL `/` を直接開く。 | なし | `frontend/app/page.tsx` |
| 2 | `/login`<br>ログイン | メールアドレス・パスワード・必要時MFAコードでログインし、アクセス/リフレッシュトークンを保存する。 | URL `/login`。未認証で `/` を開いた場合の遷移先。APIが401を返し、リフレッシュにも失敗した場合のリダイレクト先。 | `POST /api/v1/auth/login` | `frontend/app/login/page.tsx` |
| 3 | `/dashboard`<br>ダッシュボード | 運用アラート、仕訳ステータス、システム状態、給与・賞与・年末調整・勤怠・経費・請求・消費税申告・損益の概要を集約表示する。 | サイドバー「メイン > ダッシュボード」。 | `GET /api/v1/health`; `GET /api/v1/bank/statement-lines`; `GET /api/v1/audit-detection/detections`; `GET /api/v1/office-tasks/progress`; `GET /api/v1/journals`; `GET /api/v1/masters`; `GET /api/v1/fixed-assets`; `GET /api/v1/payroll/employees`; `GET /api/v1/partners`; `GET /api/v1/payroll/records`; `GET /api/v1/bonus/records`; `GET /api/v1/year-end/records`; `GET /api/v1/attendance/summary`; `GET /api/v1/expenses/reports`; `GET /api/v1/invoices/stats`; `GET /api/v1/tax-returns/records`; `GET /api/v1/reports/income-statement` | `frontend/app/dashboard/page.tsx` |
| 4 | `/journals/new`<br>仕訳入力 | 借方・貸方の明細行を入力して貸借一致を確認し、仕訳を下書き保存する。保存後はそのまま承認提出できる。摘要から自動仕訳学習の候補を取得してフォームへ反映できる。 | サイドバー「会計 > 仕訳入力」（`journal:create`）。仕訳一覧の「新規仕訳入力」。AI仕訳推論結果の「仕訳入力へ反映」。 | `GET /api/v1/masters`; `POST /api/v1/ai/suggest-journal`; `POST /api/v1/journals`; `POST /api/v1/approvals/submit` | `frontend/app/journals/new/page.tsx` |
| 5 | `/journals`<br>仕訳一覧 | 仕訳を番号・摘要で検索し、ステータスで絞り込んでページング表示する。CSV/freee-MoneyForward互換出力、弥生形式出力、CSVインポート、詳細・総勘定元帳への導線を持つ。 | サイドバー「会計 > 仕訳一覧」（`journal:read`）。 | `GET /api/v1/journals`; `GET /api/v1/journals/export/csv`; `GET /api/v1/journals/export/yayoi`; `POST /api/v1/journals/import/csv` | `frontend/app/journals/page.tsx` |
| 6 | `/journals/[id]`<br>仕訳詳細 | 仕訳のヘッダ・明細・借貸合計を表示し、権限と状態に応じて承認提出・承認・差戻し・転記を実行する。 | 仕訳一覧の仕訳番号リンク。サイドバーには直接項目なし。 | `GET /api/v1/journals/{journal_header_id}`; `POST /api/v1/approvals/submit`; `POST /api/v1/approvals/approve`; `POST /api/v1/approvals/reject`; `POST /api/v1/approvals/post` | `frontend/app/journals/[id]/page.tsx; frontend/app/journals/[id]/journal-detail.tsx` |
| 7 | `/journals/general-ledger`<br>総勘定元帳 | 期間と任意の科目コードで総勘定元帳を表示し、CSV出力する。 | 仕訳一覧の「総勘定元帳」ボタン。サイドバーには直接項目なし。 | `GET /api/v1/journals/general-ledger`; `GET /api/v1/journals/general-ledger/export` | `frontend/app/journals/general-ledger/page.tsx` |
| 8 | `/ai-inference`<br>AI仕訳推論 | 取引日・摘要・金額またはPDFからAI仕訳候補を推論し、科目・税率・信頼度・理由を表示する。結果を仕訳入力画面へ引き継げる。 | サイドバー「会計 > AI仕訳推論」（`ai:infer` または `ai:review`）。 | `POST /api/v1/ai/infer-from-pdf`; `POST /api/v1/ai/infer-journal-enhanced` | `frontend/app/ai-inference/page.tsx` |
| 9 | `/ai-inference-logs`<br>AI推論証跡 | AI推論ログを推論元・適用状態で絞り込み、信頼度やプロバイダ、精度統計を表示する。 | サイドバー「会計 > AI推論証跡」（`ai:review`）。 | `GET /api/v1/ai-inference-logs`; `GET /api/v1/ai-inference-logs/stats` | `frontend/app/ai-inference-logs/page.tsx` |
| 10 | `/approvals`<br>承認ワークフロー | 仕訳をステータス別に選び、承認履歴を見ながら承認提出・承認・差戻し・転記する。コメントは承認/差戻し時に送れる。 | サイドバー「会計 > 承認ワークフロー」（`journal:approve`・`journal:post`・`journal:create` のいずれか）。 | `GET /api/v1/journals`; `GET /api/v1/approvals/history/{journal_header_id}`; `POST /api/v1/approvals/submit`; `POST /api/v1/approvals/approve`; `POST /api/v1/approvals/reject`; `POST /api/v1/approvals/post` | `frontend/app/approvals/page.tsx` |
| 11 | `/approval-policies`<br>承認ポリシー | 文書種別・金額範囲ごとの承認ロール列を登録/削除し、指定文書・金額に必要な承認ステップを確認する。 | サイドバー「会計 > 承認ポリシー」（`master:read`）。 | `GET /api/v1/approval-policies`; `POST /api/v1/approval-policies`; `DELETE /api/v1/approval-policies/{policy_id}`; `GET /api/v1/approval-policies/resolve` | `frontend/app/approval-policies/page.tsx` |
| 12 | `/masters`<br>マスタ管理（勘定科目） | 勘定科目の一覧・新規作成・編集・有効/無効切替、および日本標準勘定科目セットの初期化を行う。 | サイドバー「会計 > マスタ」（`master:read` または `master:create`）。 | `GET /api/v1/masters`; `POST /api/v1/masters`; `PUT /api/v1/masters/{account_id}`; `POST /api/v1/masters/initialize-standard-accounts` | `frontend/app/masters/page.tsx` |
| 13 | `/partners`<br>取引先マスタ | 取引先を一覧・検索し、新規登録、編集、削除/無効化を行う。 | サイドバー「会計 > 取引先」（`master:read` または `master:create`）。 | `GET /api/v1/partners`; `POST /api/v1/partners`; `PUT /api/v1/partners/{partner_id}`; `DELETE /api/v1/partners/{partner_id}` | `frontend/app/partners/page.tsx` |
| 14 | `/reports`<br>帳票 | 試算表、月次残高、給与/賞与/勤怠/経費の集計、損益計算書、貸借対照表、キャッシュフロー、月次締切状態を切り替えて表示し、対応する財務帳票のCSV出力と締切/再開を操作する。 | サイドバー「会計 > 帳票」（`report:read`）。 | `GET /api/v1/reports/trial-balance`; `GET /api/v1/reports/monthly-balances`; `GET /api/v1/reports/income-statement`; `GET /api/v1/reports/balance-sheet`; `GET /api/v1/reports/cash-flow`; `GET /api/v1/reports/trial-balance/export`; `GET /api/v1/reports/income-statement/export`; `GET /api/v1/reports/balance-sheet/export`; `GET /api/v1/reports/cash-flow/export`; `GET /api/v1/reports/period-closes`; `POST /api/v1/reports/period-closes`; `GET /api/v1/payroll/records`; `GET /api/v1/bonus/records`; `GET /api/v1/attendance/summary`; `GET /api/v1/expenses/reports` | `frontend/app/reports/page.tsx` |
| 15 | `/ar-aging`<br>債権年齢表 | 基準日を指定して売掛金の年齢区分・取引先別合計・最長延滞を集計表示する。 | サイドバー「会計 > 債権年齢表」（`report:read`）。 | `GET /api/v1/reports/ar-aging` | `frontend/app/ar-aging/page.tsx` |
| 16 | `/budgets`<br>予算管理 | 年度予算を作成・一覧・削除し、科目/月単位の予算・実績・差異・執行率を表示する。 | サイドバー「会計 > 予算管理」（`master:read`）。 | `GET /api/v1/budgets`; `POST /api/v1/budgets`; `DELETE /api/v1/budgets/{budget_id}`; `GET /api/v1/budgets/{budget_id}/variance`; `GET /api/v1/masters` | `frontend/app/budgets/page.tsx` |
| 17 | `/assets`<br>固定資産 | 固定資産を登録・一覧し、減価償却実行と除却を行う。取得価額、償却累計額、帳簿価額、ステータスを表示する。 | サイドバー「会計 > 固定資産」。 | `GET /api/v1/fixed-assets`; `POST /api/v1/fixed-assets`; `POST /api/v1/fixed-assets/{asset_id}/depreciate`; `DELETE /api/v1/fixed-assets/{asset_id}` | `frontend/app/assets/page.tsx` |
| 18 | `/payroll`<br>給与 | 従業員マスタの登録/削除、月次給与計算、給与レコードの状態一括遷移、給与明細CSV出力を行う。 | サイドバー「人事・給与 > 給与」。 | `GET /api/v1/payroll/employees`; `POST /api/v1/payroll/employees`; `DELETE /api/v1/payroll/employees/{employee_id}`; `GET /api/v1/payroll/records`; `POST /api/v1/payroll/calculate`; `POST /api/v1/payroll/records/batch-transition`; `GET /api/v1/payroll/payslip/{payroll_id}` | `frontend/app/payroll/page.tsx` |
| 19 | `/bonus`<br>賞与 | 賞与計算を実行し、従業員ごとの業績係数・税保険料・差引支給額を表示、状態を一括遷移し、賞与明細CSVを出力する。 | サイドバー「人事・給与 > 賞与」。 | `GET /api/v1/bonus/records`; `POST /api/v1/bonus/calculate`; `POST /api/v1/bonus/records/batch-transition`; `GET /api/v1/bonus/export/{bonus_id}`; `GET /api/v1/payroll/employees` | `frontend/app/bonus/page.tsx` |
| 20 | `/year-end`<br>年末調整 | 対象年の年末調整を計算し、扶養人数の個別設定、全件確定、年末調整明細CSV出力を行う。 | サイドバー「人事・給与 > 年末調整」。 | `GET /api/v1/year-end/records`; `POST /api/v1/year-end/calculate`; `POST /api/v1/year-end/records/batch-transition`; `GET /api/v1/year-end/export/{adjustment_id}`; `GET /api/v1/payroll/employees` | `frontend/app/year-end/page.tsx` |
| 21 | `/attendance`<br>勤怠管理 | 出勤/退勤打刻、手動勤怠登録、勤怠記録一覧と月次サマリーを表示する。 | サイドバー「人事・給与 > 勤怠管理」。 | `POST /api/v1/attendance/clock-in`; `POST /api/v1/attendance/clock-out`; `POST /api/v1/attendance/manual`; `GET /api/v1/attendance/records`; `GET /api/v1/attendance/summary`; `GET /api/v1/payroll/employees` | `frontend/app/attendance/page.tsx` |
| 22 | `/expenses`<br>経費精算 | 経費精算を明細付きで申請し、一覧・詳細表示、承認/差戻し/支払などの状態遷移、CSV出力を行う。 | サイドバー「取引・税務 > 経費精算」。 | `GET /api/v1/expenses/reports`; `POST /api/v1/expenses/reports`; `POST /api/v1/expenses/reports/{report_id}/transition`; `GET /api/v1/expenses/reports/{report_id}/export`; `GET /api/v1/payroll/employees` | `frontend/app/expenses/page.tsx` |
| 23 | `/invoices`<br>請求書管理 | 請求書を明細付きで作成し、一覧・詳細表示、発行/入金/キャンセル等の状態遷移、CSV出力、Peppol/JP PINT XML出力を行う。 | サイドバー「取引・税務 > 請求書」。 | `GET /api/v1/invoices/invoices`; `POST /api/v1/invoices/invoices`; `POST /api/v1/invoices/invoices/{invoice_id}/transition`; `GET /api/v1/invoices/invoices/{invoice_id}/export`; `GET /api/v1/invoices/invoices/{invoice_id}/peppol-xml`; `GET /api/v1/partners` | `frontend/app/invoices/page.tsx` |
| 24 | `/tax-returns`<br>消費税申告 | 対象年度の消費税を一般/簡易課税で計算し、申告一覧・詳細、状態遷移、CSV出力を行う。 | サイドバー「取引・税務 > 消費税申告」。 | `GET /api/v1/tax-returns/records`; `POST /api/v1/tax-returns/calculate`; `POST /api/v1/tax-returns/records/{return_id}/transition`; `GET /api/v1/tax-returns/records/{return_id}/export` | `frontend/app/tax-returns/page.tsx` |
| 25 | `/tax-adjustments`<br>税務調整 | 加算/減算の税務調整ルールを登録・削除し、会計上の当期純利益から課税所得を計算する。 | サイドバー「取引・税務 > 税務調整」（`master:read`）。 | `GET /api/v1/tax-adjustments/rules`; `POST /api/v1/tax-adjustments/rules`; `DELETE /api/v1/tax-adjustments/rules/{rule_id}`; `POST /api/v1/tax-adjustments/compute` | `frontend/app/tax-adjustments/page.tsx` |
| 26 | `/bank`<br>銀行明細・自動消込 | 銀行明細CSVを取り込み、明細一覧、自動消込、消込解除、学習候補の確認、明細からの仕訳ドラフト作成を行う。 | サイドバー「取引・税務 > 銀行明細・消込」（`journal:read`）。 | `POST /api/v1/bank/import-statement`; `GET /api/v1/bank/statement-lines`; `GET /api/v1/bank/statement-lines/{line_id}/suggestion`; `POST /api/v1/bank/statement-lines/{line_id}/create-journal`; `POST /api/v1/bank/auto-reconcile`; `POST /api/v1/bank/statement-lines/{line_id}/unmatch`; `GET /api/v1/masters` | `frontend/app/bank/page.tsx` |
| 27 | `/payments`<br>支払申請 | 振込先・金額・支払日を登録し、支払申請の一覧と承認・実行・取消の状態遷移を行う。 | サイドバー「取引・税務 > 支払申請」（`master:read`）。 | `GET /api/v1/payments`; `POST /api/v1/payments`; `POST /api/v1/payments/{request_id}/approve`; `POST /api/v1/payments/{request_id}/execute`; `POST /api/v1/payments/{request_id}/cancel` | `frontend/app/payments/page.tsx` |
| 28 | `/treasury`<br>資金繰り予測 | 基準日を指定して期間別の入金予定・出金予定・純キャッシュフローを予測表示する。 | サイドバー「取引・税務 > 資金繰り予測」（`report:read`）。 | `GET /api/v1/treasury/cashflow-forecast` | `frontend/app/treasury/page.tsx` |
| 29 | `/knowledge`<br>ナレッジ検索 | GitHub/Qiita/Zenn/論文の情報源を横断検索し、ソース別件数・要約・関連度・外部リンクを表示する。定義済みトピックからも検索できる。 | サイドバー「システム > ナレッジ検索」（`knowledge:search`）。 | `POST /api/v1/knowledge/search` | `frontend/app/knowledge/page.tsx` |
| 30 | `/audit`<br>操作証跡ログ | 操作証跡を日時・メソッド・アクション・リソース・パス・ステータス・IPで一覧し、監査エクスポートZIPを取得する。 | サイドバー「システム > 操作証跡ログ」（`report:read`）。 | `GET /api/v1/audit/logs`; `GET /api/v1/audit/export` | `frontend/app/audit/page.tsx` |
| 31 | `/audit-detection`<br>監査・リスク検知 | 仕訳スキャンを実行し、リスクレベル/状態で検知ログを絞り込み、確認済・却下へ更新する。 | サイドバー「システム > 監査・リスク検知」（`audit:review`）。 | `POST /api/v1/audit-detection/scan`; `GET /api/v1/audit-detection/detections`; `PATCH /api/v1/audit-detection/detections/{detection_id}` | `frontend/app/audit-detection/page.tsx` |
| 32 | `/documents`<br>証憑アーカイブ | 証憑ファイルを登録し、取引日・金額・取引先の3軸で検索、ファイル抽出、ダウンロードを行う。 | サイドバー「システム > 証憑アーカイブ」（`document:manage`）。 | `POST /api/v1/documents/extract`; `POST /api/v1/documents`; `GET /api/v1/documents/search`; `GET /api/v1/documents/{document_id}/download` | `frontend/app/documents/page.tsx` |
| 33 | `/office-tasks`<br>月次業務タスク | 対象月の月次業務タスクを生成し、一覧・進捗を見ながらタスク状態を更新する。 | サイドバー「システム > 月次業務タスク」。 | `POST /api/v1/office-tasks/generate`; `GET /api/v1/office-tasks`; `GET /api/v1/office-tasks/progress`; `PATCH /api/v1/office-tasks/{task_id}` | `frontend/app/office-tasks/page.tsx` |
| 34 | `/security-policy`<br>セキュリティポリシー | MFA必須化、許可IP帯域、セッション有効時間、パスワード長、ロックアウト回数のテナントポリシーを表示・保存する。 | サイドバー「システム > セキュリティポリシー」（`user:manage`）。 | `GET /api/v1/security-policy`; `PUT /api/v1/security-policy` | `frontend/app/security-policy/page.tsx` |
| 35 | `/webhooks`<br>Webhook管理 | Webhookエンドポイントを登録/削除し、購読イベント、配信履歴、失敗配信の再送を管理する。 | サイドバー「システム > Webhook管理」（`webhook:manage`）。 | `GET /api/v1/webhooks`; `POST /api/v1/webhooks`; `DELETE /api/v1/webhooks/{endpoint_id}`; `GET /api/v1/webhooks/{endpoint_id}/deliveries`; `POST /api/v1/webhooks/deliveries/{delivery_id}/replay` | `frontend/app/webhooks/page.tsx` |
| 36 | `/jobs`<br>スケジュールジョブ | ジョブを登録し、登録済みジョブ・次回実行・実行履歴を表示、手動実行と期限到来ジョブのディスパッチを行う。 | サイドバー「システム > スケジュールジョブ」（`master:read`）。 | `GET /api/v1/jobs`; `POST /api/v1/jobs`; `POST /api/v1/jobs/{scheduled_job_id}/run`; `POST /api/v1/jobs/dispatch`; `GET /api/v1/jobs/executions` | `frontend/app/jobs/page.tsx` |
| 37 | `/ops`<br>運用モニタリング | スケジュールジョブ、Webhook配信、期限超過タスクの失敗率・確定失敗・総合ステータスを表示する。 | サイドバー「システム > 運用モニタリング」（`master:read`）。 | `GET /api/v1/ops/health` | `frontend/app/ops/page.tsx` |
| 38 | `/settings`<br>設定 | ユーザー情報・権限・システム情報を表示し、通知チャネル設定とMFAセットアップ/有効化/無効化/バックアップコード再生成を行う。ログアウトはローカルのトークン削除で行う。 | サイドバー「システム > 設定」。 | `GET /api/v1/auth/mfa/status`; `POST /api/v1/auth/mfa/setup`; `POST /api/v1/auth/mfa/enable`; `POST /api/v1/auth/mfa/disable`; `GET /api/v1/auth/mfa/backup-codes/status`; `POST /api/v1/auth/mfa/backup-codes`; `GET /api/v1/notifications/preferences`; `PUT /api/v1/notifications/preferences/{category}` | `frontend/app/settings/page.tsx` |
| 39 | `/notifications`<br>通知 | 通知をページング表示し、未読のみの切替、個別既読、全件既読、通知のaction_urlから関連画面へ遷移する。 | サイドバー上部のベルアイコンを開き、「すべての通知を見る」。 | `GET /api/v1/notifications`; `POST /api/v1/notifications/mark-read/{notification_id}`; `POST /api/v1/notifications/mark-all-read` | `frontend/app/notifications/page.tsx` |

## キーボード操作

**アプリ固有のグローバルショートカット（Ctrl/⌘系、画面間ジャンプ、コマンドパレット等）はコード上存在しない。** 実測できたローカルなキー操作は次のとおり。

| 場所 | キー | 動作 | 実装 |
|---|---|---|---|
| 確認ダイアログ | Enter | 確認を実行 | `frontend/components/confirm-dialog.tsx` |
| 確認ダイアログ | Escape | キャンセル | `frontend/components/confirm-dialog.tsx` |
| 確認ダイアログ | Tab / Shift+Tab | ダイアログ内でフォーカスを循環 | `frontend/components/confirm-dialog.tsx` |
| 通知ベルのドロップダウン | Escape | ドロップダウンを閉じる | `frontend/components/notification-bell.tsx` |
| ナレッジ検索入力 | Enter | 検索実行 | `frontend/app/knowledge/page.tsx` |
| 給与・勤怠のタブ | ArrowRight / ArrowLeft / Home / End | タブ移動 | `frontend/app/payroll/page.tsx`; `frontend/app/attendance/page.tsx` |
| 経費・請求書・消費税申告の一覧行 | Enter | 行の詳細を開く | `frontend/app/expenses/page.tsx`; `frontend/app/invoices/page.tsx`; `frontend/app/tax-returns/page.tsx` |

## 操作対象の識別子

主要な内部IDは SQLAlchemy モデルで `UUID(as_uuid=True)`・`default=uuid.uuid4` のUUIDです。API/画面ではハイフン付きUUID文字列として扱われます。

| 対象 | 識別子 | 形式 | 画面・APIでの指定方法 |
|---|---|---|---|
| テナント | `tenant_id` | UUID | ユーザー登録/ログイン後はJWTに入り、クライアントが画面で直接選ぶ項目はない。 |
| 会社 | `company_id` | UUID | サイドバーの会社セレクタで選択し `localStorage.company_id` に保持。APIでは主に `company_id` クエリまたはJSONボディで指定。バックエンドはJWTのテナント内会社か検証する。 |
| ユーザー | `user_id` | UUID | ログインJWTの `sub` から解決。画面では直接入力しない。 |
| 勘定科目 | `account_id` / `account_code` | UUID / 文字列コード | 画面では科目名・コードで選択し、APIボディでは `account_id`（UUID）を送る。補助科目は `sub_account_id`。 |
| 税ルール | `tax_rule_id` / `tax_code` | UUID / 文字列コード | 仕訳明細では `tax_rule_id` を指定。`tax_code` は表示・連携用のコード。 |
| 仕訳ヘッダ | `journal_header_id` / `journal_number` | UUID / `JRN-` + 8桁連番 | 画面URLは `/journals/{journal_header_id}`。APIもパスまたはボディの `journal_header_id` で指定。`journal_number` は会社内一意の表示・監査用番号で、自動採番は `JRN-00000001` 形式。 |
| 仕訳明細 | `journal_line_id` | UUID | 銀行消込では `reconciled_journal_line_id` として参照。手動消込APIではボディの `journal_line_id` を使う。 |
| 自動仕訳学習のルール | 永続IDなし | 借方科目コード列 × 貸方科目コード列の組 | `journal_learning.py` は呼び出しごとに posted 済み仕訳から学習する。独立した「学習ルール」テーブルやUUIDは存在しない。候補は `support`・`exact_matches`・`reliable` 付きで返る。 |
| 税務調整ルール | `tax_adjustment_rule_id` | UUID | 税務調整画面/APIでは `rules/{rule_id}` のパスで指定。自動仕訳学習とは別物。 |
| 銀行明細 | `bank_statement_line_id` | UUID | 銀行画面の行操作では `/bank/statement-lines/{line_id}/...` のパスで指定し、`company_id` をクエリで併せる。 |
| 取引先 | `partner_id` / `partner_code` | UUID / 文字列コード | 画面ではコード・名称を表示し、更新/削除APIではパスの `partner_id` を使う。 |
| 従業員 | `employee_id` / `employee_code` | UUID / 文字列コード | 給与・勤怠・賞与画面では従業員を選択し、APIでは `employee_id` または計算対象の従業員ID辞書を使う。削除は `/employees/{employee_id}`。 |
| 給与レコード | `payroll_id` | UUID | 給与明細CSVは `/payroll/payslip/{payroll_id}`、個別状態遷移は `/records/{payroll_id}/transition`。 |
| 賞与レコード | `bonus_id` | UUID | 賞与明細CSVは `/bonus/export/{bonus_id}`。 |
| 年末調整 | `adjustment_id` | UUID | 年末調整CSVは `/year-end/export/{adjustment_id}`。 |
| 勤怠記録 | `attendance_id` | UUID | 勤怠記録の主キー。現在の勤怠画面は打刻/手動登録/集計中心で、詳細行IDを直接表示しない。 |
| 経費精算 | `report_id` / `item_id` | UUID / UUID | 状態遷移・詳細・CSVは `/expenses/reports/{report_id}`。明細は `item_id`。 |
| 請求書 | `invoice_id` / `invoice_number` | UUID / ユーザー入力文字列 | 詳細・状態遷移・出力は `/invoices/invoices/{invoice_id}`。`invoice_number` は会社内一意の入力項目。 |
| 消費税申告 | `return_id` | UUID | 詳細・状態遷移・CSV出力は `/tax-returns/records/{return_id}`。 |
| 支払申請 | `payment_request_id` | UUID | 承認/実行/取消は `/payments/{request_id}/{action}`。 |
| 証憑 | `archived_document_id` | UUID | 検索結果の行からダウンロード/差替/検証。APIパスは `{document_id}` と短い名前でも同じUUIDを受ける。 |
| 承認ポリシー | `approval_policy_id` | UUID | 削除は `/approval-policies/{policy_id}`。 |
| 承認履歴 | `log_id` | UUID | 履歴取得は仕訳ID `/approvals/history/{journal_header_id}` を使い、各履歴行が `log_id` を持つ。 |
| 監査検知ログ | `audit_detection_log_id` | UUID | 確認状態更新は `/audit-detection/detections/{detection_id}`。 |
| Webhook endpoint/delivery | `webhook_endpoint_id` / `webhook_delivery_id` | UUID / UUID | endpoint削除や履歴は `/{endpoint_id}`、再送は `/deliveries/{delivery_id}/replay`。 |
| 通知 | `notification_id` | UUID | 既読化は `/notifications/mark-read/{notification_id}`。 |
| 予算 | `budget_id` / `budget_line_id` | UUID / UUID | 削除・予実は `/budgets/{budget_id}`。明細は `budget_line_id`。 |
| スケジュールジョブ/実行 | `scheduled_job_id` / `job_execution_id` | UUID / UUID | 手動実行は `/jobs/{scheduled_job_id}/run`、実行開始/完了は `/jobs/executions/{job_execution_id}/...`。 |

## バックエンド主要モジュール対応表

### APIエンドポイントモジュール

| モジュール | 責務 | 起点ファイル | API数 |
|---|---|---|---:|
| 認証 | 登録、ログイン、リフレッシュトークン、MFAの状態/設定/有効化/無効化/バックアップコード。 | `backend/app/api/v1/endpoints/auth.py` | 9 |
| RBAC | ロール一覧、自分の権限、指定権限の有無確認。 | `backend/app/api/v1/endpoints/rbac.py` | 3 |
| 会社 | テナント内会社の一覧と作成。 | `backend/app/api/v1/endpoints/companies.py` | 2 |
| 仕訳 | 仕訳ドラフト/作成/一覧/詳細/無効化/承認/転記、CSV各形式の入出力、総勘定元帳。 | `backend/app/api/v1/endpoints/journals.py` | 14 |
| 承認 | 仕訳の提出・承認・差戻し・転記、履歴、ワークフロー定義。 | `backend/app/api/v1/endpoints/approvals.py` | 7 |
| マスタ | 勘定科目・補助科目・税ルールの管理と標準科目セット初期化。 | `backend/app/api/v1/endpoints/masters.py` | 10 |
| 帳票 | 債権年齢表、試算表、月次残高、P/L、B/S、KPI、キャッシュフロー、CSV出力、月次締切。 | `backend/app/api/v1/endpoints/reports.py` | 13 |
| 予算 | 予算の作成/一覧/取得/削除と予実差異。 | `backend/app/api/v1/endpoints/budgets.py` | 5 |
| 銀行消込 | 銀行明細CSV取込、一覧、学習候補、仕訳ドラフト作成、自動/手動消込と解除。 | `backend/app/api/v1/endpoints/bank.py` | 7 |
| 支払 | 支払申請の一覧/作成/承認/実行/取消、全銀データ、入出金消込、支払日計算。 | `backend/app/api/v1/endpoints/payments.py` | 10 |
| 証憑 | 証憑の抽出/登録/3軸検索/差替/ダウンロード/改ざん検証、電帳法チェック。 | `backend/app/api/v1/endpoints/documents.py` | 8 |
| AI推論 | 仕訳推論、PDF推論、税区分予測、異常検知、AI状態とローカルモデル。 | `backend/app/api/v1/endpoints/ai.py` | 8 |
| 外部連携 | 対応会計ソフト一覧とCSVインポート。 | `backend/app/api/v1/endpoints/integrations.py` | 2 |
| ナレッジ | トピック/情報源/ヘルス、横断検索、詳細取得、AIコンテキスト構築。 | `backend/app/api/v1/endpoints/knowledge.py` | 8 |
| 固定資産 | 資産登録/一覧/詳細、償却スケジュール、償却実行、除却。 | `backend/app/api/v1/endpoints/fixed_assets.py` | 6 |
| 給与・社会保険 | 従業員、給与計算/レコード/明細、社会保険・労働保険・各種給付・届出CSV、月次締め、仕訳ドラフト。 | `backend/app/api/v1/endpoints/payroll.py` | 50 |
| 取引先 | 取引先の一覧/作成/更新/削除。 | `backend/app/api/v1/endpoints/partners.py` | 4 |
| 賞与 | 賞与計算、一覧、状態一括遷移、明細CSV。 | `backend/app/api/v1/endpoints/bonus.py` | 4 |
| 年末調整 | 年末調整計算、一覧、給与所得控除、状態一括遷移、明細CSV。 | `backend/app/api/v1/endpoints/year_end.py` | 5 |
| 勤怠 | 出勤/退勤打刻、手動登録、記録一覧、月次集計。 | `backend/app/api/v1/endpoints/attendance.py` | 5 |
| 経費 | 経費精算の申請/一覧/詳細/状態遷移/CSV出力。 | `backend/app/api/v1/endpoints/expenses.py` | 5 |
| 請求 | 請求書の作成/一覧/詳細/状態遷移/CSV/Peppol XML、登録番号検証、税計算、与信・滞留・売上締め。 | `backend/app/api/v1/endpoints/invoices.py` | 14 |
| 税務計算 | 税額予測、源泉・消費税・法人税・地方税・貸倒・交際費などの計算API。 | `backend/app/api/v1/endpoints/tax_forecast.py` | 20 |
| ジョブ | スケジュールジョブの登録/一覧/手動実行/ディスパッチ、実行開始/完了/履歴。 | `backend/app/api/v1/endpoints/jobs.py` | 7 |
| 消費税申告 | 消費税申告の計算/一覧/詳細/状態遷移/CSV出力。 | `backend/app/api/v1/endpoints/tax_returns.py` | 5 |
| 資金繰り | キャッシュフロー予測。 | `backend/app/api/v1/endpoints/treasury.py` | 1 |
| Webhook | エンドポイント管理、配信履歴、保留配信処理、再送。 | `backend/app/api/v1/endpoints/webhooks.py` | 6 |
| 操作証跡/監査 | 操作証跡一覧、元帳整合チェック、監査検査、監査エクスポート。 | `backend/app/api/v1/endpoints/audit.py` | 4 |
| 通知 | 通知一覧/未読数/既読化/作成、通知設定。 | `backend/app/api/v1/endpoints/notifications.py` | 7 |
| 監査検知 | 仕訳リスクスキャン、検知ログ一覧、確認状態更新。 | `backend/app/api/v1/endpoints/audit_detection.py` | 3 |
| 税務調整 | 調整ルールの作成/一覧/削除と課税所得計算。 | `backend/app/api/v1/endpoints/tax_adjustments.py` | 4 |
| 承認ポリシー | ポリシー作成/一覧/削除と承認ステップ解決。 | `backend/app/api/v1/endpoints/approval_policies.py` | 4 |
| セキュリティポリシー | テナントのセキュリティポリシー取得/更新。 | `backend/app/api/v1/endpoints/security_policy.py` | 2 |
| AI推論証跡 | 推論証跡の記録/一覧/統計/較正、適用差分の記録。 | `backend/app/api/v1/endpoints/ai_inference_logs.py` | 5 |
| 月次業務 | 月次タスク生成/個別作成/一覧/進捗/状態更新。 | `backend/app/api/v1/endpoints/office_tasks.py` | 5 |
| 運用監視 | ジョブ・Webhook・期限超過タスクの運用ヘルス集計。 | `backend/app/api/v1/endpoints/ops.py` | 1 |

### 横断・サービス層

| モジュール/ファイル | 責務 |
|---|---|
| `backend/app/main.py` | FastAPIアプリ組立、ミドルウェア、ヘルスチェック、単体モードUI配信。 |
| `backend/app/api/v1/router.py` | 36個のAPIRouterを `/api/v1` 配下へ登録する起点。 |
| `backend/app/core/config.py` | 環境変数・設定値。 |
| `backend/app/core/database.py` | SQLAlchemyエンジン/セッション/Base。 |
| `backend/app/core/security.py` | JWT・認証トークンまわり。 |
| `backend/app/core/deps.py` | 認証ユーザー取得、権限チェック、`company_id` 検証の依存関係。 |
| `backend/app/core/tenant_scope.py` | Tenant > Company のスコープ条件とIDOR防止。 |
| `backend/app/models/models.py` | SQLAlchemyモデル/テーブル定義。 |
| `backend/app/schemas/schemas.py` | Pydanticリクエスト/レスポンス定義。 |
| `backend/app/middleware/` | レート制限、冪等性、操作証跡、IP制限。 |
| `backend/app/services/journal_learning.py` | 確定済み仕訳だけを使う決定的な自動仕訳学習。 |
| `backend/app/services/bank_journal.py` | 銀行明細から学習候補提示と仕訳ドラフト作成。 |
| `backend/app/services/auto_journal.py` | 請求・給与などの業務イベントからの自動仕訳生成。 |
| `backend/app/services/ai/` | AIプロバイダ、推論エンジン、PDF抽出、タスクルーティング。 |
| `backend/app/services/integrations/` | freee/弥生/汎用CSVなど外部会計ソフト連携アダプタ。 |
| `backend/app/services/knowledge/` | GitHub/Qiita/Zenn/論文ソースのナレッジ集約。 |
| `backend/app/services/job_*` / `background_jobs.py` | スケジュールジョブとバックグラウンド配信/実行。 |
| `backend/app/standalone.py` | SQLite単体モードの初期化と静的UI配信。 |

## APIルート一覧（ルーター登録 273件 + app直接登録 2件）

### 認証 — `backend/app/api/v1/endpoints/auth.py`（9件）

| # | Method | Path | 実装関数 | コード上の説明 |
|---:|---|---|---|---|
| 1 | `POST` | `/api/v1/auth/register` | `register` | — |
| 2 | `POST` | `/api/v1/auth/login` | `login` | — |
| 3 | `POST` | `/api/v1/auth/refresh` | `refresh_token` | リフレッシュトークンを1回だけ使い、新しい組に交換する。 |
| 4 | `GET` | `/api/v1/auth/mfa/status` | `mfa_status` | 自ユーザーのMFA有効状態を返す。 |
| 5 | `POST` | `/api/v1/auth/mfa/setup` | `mfa_setup` | TOTP秘密鍵を発行する（認証アプリ登録用。enableで有効化するまで未適用）。 |
| 6 | `POST` | `/api/v1/auth/mfa/enable` | `mfa_enable` | 認証アプリのコードを検証してMFAを有効化する。 |
| 7 | `GET` | `/api/v1/auth/mfa/backup-codes/status` | `mfa_backup_codes_status` | 未使用のバックアップコード残数を返す。 |
| 8 | `POST` | `/api/v1/auth/mfa/backup-codes` | `mfa_regenerate_backup_codes` | 現在のTOTPコードを検証し、バックアップコードを再生成する（平文は一度だけ返す）。 |
| 9 | `POST` | `/api/v1/auth/mfa/disable` | `mfa_disable` | コードを検証してMFAを無効化し、秘密鍵を破棄する。 |

### RBAC — `backend/app/api/v1/endpoints/rbac.py`（3件）

| # | Method | Path | 実装関数 | コード上の説明 |
|---:|---|---|---|---|
| 10 | `GET` | `/api/v1/rbac/roles` | `list_roles` | システムロール一覧を取得する。 |
| 11 | `GET` | `/api/v1/rbac/me` | `get_my_permissions` | 現在のユーザーの権限を取得する。 |
| 12 | `GET` | `/api/v1/rbac/check/{permission}` | `check_permission` | 指定権限を持っているか確認する。 |

### 会社 — `backend/app/api/v1/endpoints/companies.py`（2件）

| # | Method | Path | 実装関数 | コード上の説明 |
|---:|---|---|---|---|
| 13 | `GET` | `/api/v1/companies` | `list_companies` | テナント内の会社一覧を取得する。 |
| 14 | `POST` | `/api/v1/companies` | `create_company` | 会社を作成する。 |

### 仕訳 — `backend/app/api/v1/endpoints/journals.py`（14件）

| # | Method | Path | 実装関数 | コード上の説明 |
|---:|---|---|---|---|
| 15 | `POST` | `/api/v1/journals/from-event` | `draft_journal_from_event` | 業務イベントから貸借一致の仕訳ドラフト（勘定ロール表現）をプレビュー生成する。 |
| 16 | `POST` | `/api/v1/journals` | `create_journal` | Create a new journal entry after validation. |
| 17 | `GET` | `/api/v1/journals` | `list_journals` | List journals for a company with pagination and optional status filter. |
| 18 | `GET` | `/api/v1/journals/general-ledger` | `get_general_ledger` | 総勘定元帳を取得する。 |
| 19 | `GET` | `/api/v1/journals/{journal_header_id}` | `get_journal` | — |
| 20 | `PUT` | `/api/v1/journals/{journal_header_id}/void` | `void_journal` | — |
| 21 | `PUT` | `/api/v1/journals/{journal_header_id}/approve` | `approve_journal` | Approve a journal entry (SoD check enforced). |
| 22 | `PUT` | `/api/v1/journals/{journal_header_id}/post` | `post_journal` | Post an approved journal entry and update monthly balances. |
| 23 | `GET` | `/api/v1/journals/export/csv` | `export_journals_csv` | 仕訳CSVを標準フォーマット（Freee/MoneyForward互換）で出力する。 |
| 24 | `GET` | `/api/v1/journals/export/yayoi` | `export_journals_yayoi` | 仕訳を弥生会計の取り込み形式（25項目・Shift_JIS）で出力する。 |
| 25 | `GET` | `/api/v1/journals/export/freee` | `export_journals_freee` | 仕訳を freee の仕訳帳インポート形式（12列）で出力する。 |
| 26 | `GET` | `/api/v1/journals/export/moneyforward` | `export_journals_moneyforward` | 仕訳をマネーフォワードの仕訳インポート形式（27列）で出力する。 |
| 27 | `POST` | `/api/v1/journals/import/csv` | `import_journals_csv` | Freee/MoneyForward互換のCSVファイルから仕訳を一括インポートする。 |
| 28 | `GET` | `/api/v1/journals/general-ledger/export` | `export_general_ledger_csv` | 総勘定元帳をCSV形式で出力する。 |

### 承認 — `backend/app/api/v1/endpoints/approvals.py`（7件）

| # | Method | Path | 実装関数 | コード上の説明 |
|---:|---|---|---|---|
| 29 | `POST` | `/api/v1/approvals/submit` | `submit_for_approval` | 仕訳を承認待ちに提出する（draft → submitted）。 |
| 30 | `POST` | `/api/v1/approvals/approve` | `approve_journal` | 仕訳を承認する（submitted → approved）。 |
| 31 | `POST` | `/api/v1/approvals/reject` | `reject_journal` | 仕訳を差し戻す（submitted → rejected）。 |
| 32 | `POST` | `/api/v1/approvals/post` | `post_journal` | 承認済み仕訳を転記する（approved → posted）。 |
| 33 | `GET` | `/api/v1/approvals/history/{journal_header_id}` | `get_approval_history` | 承認履歴を取得する。 |
| 34 | `POST` | `/api/v1/approvals/workflows` | `create_workflow` | 承認ワークフロー定義を作成する。 |
| 35 | `GET` | `/api/v1/approvals/workflows` | `list_workflows` | 会社の承認ワークフロー一覧を取得する。 |

### マスタ — `backend/app/api/v1/endpoints/masters.py`（10件）

| # | Method | Path | 実装関数 | コード上の説明 |
|---:|---|---|---|---|
| 36 | `POST` | `/api/v1/masters/initialize-standard-accounts` | `initialize_standard_accounts` | 日本標準勘定科目セットを初期化する。 |
| 37 | `POST` | `/api/v1/masters` | `create_account` | — |
| 38 | `GET` | `/api/v1/masters` | `list_accounts` | — |
| 39 | `GET` | `/api/v1/masters/tax-rules` | `list_tax_rules` | — |
| 40 | `GET` | `/api/v1/masters/{account_id}` | `get_account` | — |
| 41 | `PUT` | `/api/v1/masters/{account_id}` | `update_account` | — |
| 42 | `DELETE` | `/api/v1/masters/{account_id}` | `delete_account` | — |
| 43 | `POST` | `/api/v1/masters/sub-accounts` | `create_sub_account` | — |
| 44 | `GET` | `/api/v1/masters/sub-accounts/by-account/{account_id}` | `list_sub_accounts` | — |
| 45 | `POST` | `/api/v1/masters/tax-rules` | `create_tax_rule` | — |

### 帳票 — `backend/app/api/v1/endpoints/reports.py`（13件）

| # | Method | Path | 実装関数 | コード上の説明 |
|---:|---|---|---|---|
| 46 | `GET` | `/api/v1/reports/ar-aging` | `get_ar_aging` | 売掛金年齢調べ（債権年齢表）を取得する。 |
| 47 | `GET` | `/api/v1/reports/trial-balance` | `get_trial_balance` | 試算表（Trial Balance）を取得する。 |
| 48 | `GET` | `/api/v1/reports/monthly-balances` | `get_monthly_balances` | 月次残高を取得する。 |
| 49 | `GET` | `/api/v1/reports/income-statement` | `get_income_statement` | 損益計算書（P/L）を取得する。 |
| 50 | `GET` | `/api/v1/reports/balance-sheet` | `get_balance_sheet` | 貸借対照表（B/S）を取得する。 |
| 51 | `GET` | `/api/v1/reports/kpi` | `get_financial_kpi` | 経営ダッシュボード向け財務KPIを取得する。 |
| 52 | `GET` | `/api/v1/reports/cash-flow` | `get_cash_flow_statement` | キャッシュフロー計算書を取得する（簡易版・間接法）。 |
| 53 | `GET` | `/api/v1/reports/trial-balance/export` | `export_trial_balance_csv` | 試算表をCSV形式で出力する。 |
| 54 | `GET` | `/api/v1/reports/income-statement/export` | `export_income_statement_csv` | 損益計算書をCSV形式で出力する。 |
| 55 | `GET` | `/api/v1/reports/balance-sheet/export` | `export_balance_sheet_csv` | 貸借対照表をCSV形式で出力する。 |
| 56 | `GET` | `/api/v1/reports/cash-flow/export` | `export_cash_flow_csv` | キャッシュフロー計算書をCSV形式で出力する。 |
| 57 | `GET` | `/api/v1/reports/period-closes` | `list_period_closes` | 指定期間の月次締切状態を取得する。 |
| 58 | `POST` | `/api/v1/reports/period-closes` | `transition_period_close` | 月次締切状態を変更する（close / reopen）。 |

### 予算 — `backend/app/api/v1/endpoints/budgets.py`（5件）

| # | Method | Path | 実装関数 | コード上の説明 |
|---:|---|---|---|---|
| 59 | `POST` | `/api/v1/budgets` | `create_budget` | — |
| 60 | `GET` | `/api/v1/budgets` | `list_budgets` | — |
| 61 | `GET` | `/api/v1/budgets/{budget_id}` | `get_budget` | — |
| 62 | `DELETE` | `/api/v1/budgets/{budget_id}` | `delete_budget` | — |
| 63 | `GET` | `/api/v1/budgets/{budget_id}/variance` | `get_budget_variance` | — |

### 銀行消込 — `backend/app/api/v1/endpoints/bank.py`（7件）

| # | Method | Path | 実装関数 | コード上の説明 |
|---:|---|---|---|---|
| 64 | `POST` | `/api/v1/bank/import-statement` | `import_statement` | 銀行明細CSVをアップロードして取り込む。 |
| 65 | `GET` | `/api/v1/bank/statement-lines` | `list_statement_lines` | 銀行明細を一覧取得する。 |
| 66 | `GET` | `/api/v1/bank/statement-lines/{line_id}/suggestion` | `suggest_for_line` | 未消込の銀行明細について、学習した仕訳ルールから相手科目の候補を返す。 |
| 67 | `POST` | `/api/v1/bank/statement-lines/{line_id}/create-journal` | `create_journal_for_line` | 銀行明細1件から仕訳ドラフトを作る。相手科目は人が確定した値を使う。 |
| 68 | `POST` | `/api/v1/bank/auto-reconcile` | `auto_reconcile` | 未消込の銀行明細を仕訳明細に対して自動消込する。 |
| 69 | `POST` | `/api/v1/bank/statement-lines/{line_id}/match` | `match_line` | 銀行明細を仕訳明細に手動で消込する。 |
| 70 | `POST` | `/api/v1/bank/statement-lines/{line_id}/unmatch` | `unmatch_line` | 銀行明細の消込を解除する。 |

### 支払 — `backend/app/api/v1/endpoints/payments.py`（10件）

| # | Method | Path | 実装関数 | コード上の説明 |
|---:|---|---|---|---|
| 71 | `GET` | `/api/v1/payments` | `list_payment_requests` | 会社の支払申請を一覧取得する（任意でステータス絞り込み）。 |
| 72 | `POST` | `/api/v1/payments` | `create_payment_request` | — |
| 73 | `POST` | `/api/v1/payments/{request_id}/approve` | `approve_payment_request` | 下書きの支払申請を承認する（draft→approved）。 |
| 74 | `POST` | `/api/v1/payments/{request_id}/execute` | `execute_payment_request` | 承認済みの支払申請を実行済みにする（approved→executed）。 |
| 75 | `POST` | `/api/v1/payments/{request_id}/cancel` | `cancel_payment_request` | 支払申請を取り消す（draft/approved→cancelled）。 |
| 76 | `POST` | `/api/v1/payments/zengin/transfer-data` | `generate_zengin_transfer_data` | — |
| 77 | `POST` | `/api/v1/payments/bank-matching` | `match_payments_with_bank_withdrawals` | — |
| 78 | `POST` | `/api/v1/payments/receivable-matching` | `match_deposits_with_invoices` | — |
| 79 | `POST` | `/api/v1/payments/receivable-journal-drafts` | `generate_receivable_journal_drafts` | 入金明細と請求を消し込み、売掛金の消込仕訳ドラフトまで生成する。 |
| 80 | `GET` | `/api/v1/payments/payment-date` | `get_payment_date` | — |

### 証憑 — `backend/app/api/v1/endpoints/documents.py`（8件）

| # | Method | Path | 実装関数 | コード上の説明 |
|---:|---|---|---|---|
| 81 | `POST` | `/api/v1/documents/extract` | `extract_fields` | アップロード証憑から検索3軸（取引年月日・金額・取引先）を自動抽出する。 |
| 82 | `POST` | `/api/v1/documents` | `archive` | 証憑ファイルを電帳法アーカイブへ登録する（SHA-256ハッシュ付与）。 |
| 83 | `GET` | `/api/v1/documents/search` | `search` | 電帳法の検索3軸（日付・金額・取引先）で証憑を検索する。既定は現行版のみ。 |
| 84 | `POST` | `/api/v1/documents/{document_id}/supersede` | `supersede` | 既存証憑を差し替える。旧版は残し、新版へのリンク（訂正削除履歴）を張る。 |
| 85 | `GET` | `/api/v1/documents/{document_id}/download` | `download` | 保存済み証憑ファイル本体をダウンロードする。 |
| 86 | `POST` | `/api/v1/documents/{document_id}/verify` | `verify` | 改ざん検知。ファイル未指定時は保存済み本体を、指定時は再アップロード分を照合する。 |
| 87 | `POST` | `/api/v1/documents/denchou/electronic-transaction/check` | `check_denchou_electronic_transaction` | — |
| 88 | `POST` | `/api/v1/documents/denchou/scanner-storage/check` | `check_denchou_scanner_storage` | — |

### AI推論 — `backend/app/api/v1/endpoints/ai.py`（8件）

| # | Method | Path | 実装関数 | コード上の説明 |
|---:|---|---|---|---|
| 89 | `POST` | `/api/v1/ai/infer-journal` | `infer_journal` | AI仕訳推論: 自然言語の取引説明から仕訳を推論する。 |
| 90 | `POST` | `/api/v1/ai/infer-journal-enhanced` | `infer_journal_enhanced` | 拡張AI仕訳推論: 過去仕訳を参照して推論精度を向上させる。 |
| 91 | `POST` | `/api/v1/ai/suggest-journal` | `suggest_journal` | 自動仕訳学習による候補提示: 自社の確定済み仕訳から学んだ候補を返す。 |
| 92 | `POST` | `/api/v1/ai/infer-from-pdf` | `infer_from_pdf` | PDFファイルをアップロードして仕訳推論を行う。 |
| 93 | `POST` | `/api/v1/ai/predict-tax` | `predict_tax` | AI税務予測: 取引の消費税区分を予測する。 |
| 94 | `POST` | `/api/v1/ai/detect-anomaly` | `detect_anomaly` | AI異常検知: 仕訳データの異常を検出する。 |
| 95 | `GET` | `/api/v1/ai/status` | `get_ai_status` | AI プロバイダー状態・タスクルーティング設定を取得する。 |
| 96 | `GET` | `/api/v1/ai/models` | `list_local_models` | ローカルLLMで利用可能なモデル一覧を取得する。 |

### 外部連携 — `backend/app/api/v1/endpoints/integrations.py`（2件）

| # | Method | Path | 実装関数 | コード上の説明 |
|---:|---|---|---|---|
| 97 | `GET` | `/api/v1/integrations/supported-software` | `get_supported_software` | 対応ソフトウェア一覧を取得する。 |
| 98 | `POST` | `/api/v1/integrations/import-csv/{software_code}` | `import_csv` | CSVファイルをアップロードして取り込み（Dry-run対応）。 |

### ナレッジ — `backend/app/api/v1/endpoints/knowledge.py`（8件）

| # | Method | Path | 実装関数 | コード上の説明 |
|---:|---|---|---|---|
| 99 | `GET` | `/api/v1/knowledge/topics` | `get_topics` | 事前定義された検索トピック一覧を取得する。 |
| 100 | `GET` | `/api/v1/knowledge/sources` | `get_sources` | 利用可能な情報源一覧を取得する。 |
| 101 | `GET` | `/api/v1/knowledge/health` | `health_check` | 全情報源の可用性を確認する。 |
| 102 | `POST` | `/api/v1/knowledge/search` | `search_knowledge` | 全情報源を横断検索する。 |
| 103 | `GET` | `/api/v1/knowledge/search` | `search_knowledge_get` | GET でナレッジ検索（カンマ区切りキーワード）。 |
| 104 | `GET` | `/api/v1/knowledge/improvement/{topic}` | `search_for_improvement` | 事前定義トピックで改善情報を検索する。 |
| 105 | `GET` | `/api/v1/knowledge/detail/{source_code}` | `fetch_detail` | 特定の情報源から詳細情報を取得する。 |
| 106 | `POST` | `/api/v1/knowledge/ai-context` | `build_ai_context` | AI推論プロンプト用のナレッジコンテキストを構築する。 |

### 固定資産 — `backend/app/api/v1/endpoints/fixed_assets.py`（6件）

| # | Method | Path | 実装関数 | コード上の説明 |
|---:|---|---|---|---|
| 107 | `POST` | `/api/v1/fixed-assets` | `create_fixed_asset` | — |
| 108 | `GET` | `/api/v1/fixed-assets` | `list_fixed_assets` | — |
| 109 | `GET` | `/api/v1/fixed-assets/{asset_id}` | `get_fixed_asset` | — |
| 110 | `GET` | `/api/v1/fixed-assets/{asset_id}/schedule` | `get_depreciation_schedule` | — |
| 111 | `POST` | `/api/v1/fixed-assets/{asset_id}/depreciate` | `run_depreciation` | — |
| 112 | `DELETE` | `/api/v1/fixed-assets/{asset_id}` | `dispose_fixed_asset` | — |

### 給与・社会保険 — `backend/app/api/v1/endpoints/payroll.py`（50件）

| # | Method | Path | 実装関数 | コード上の説明 |
|---:|---|---|---|---|
| 113 | `POST` | `/api/v1/payroll/short-time-insurance/judge` | `judge_short_time_insurance` | — |
| 114 | `POST` | `/api/v1/payroll/childcare-leave-benefit/calculate` | `calculate_childcare_leave_benefit` | — |
| 115 | `POST` | `/api/v1/payroll/caregiver-leave-benefit/calculate` | `calculate_caregiver_leave_benefit` | — |
| 116 | `POST` | `/api/v1/payroll/workers-accident-leave/calculate` | `calculate_workers_accident_leave` | — |
| 117 | `POST` | `/api/v1/payroll/high-cost-medical/calculate` | `calculate_high_cost_medical` | — |
| 118 | `POST` | `/api/v1/payroll/postnatal-leave-benefit/calculate` | `calculate_postnatal_leave_benefit` | — |
| 119 | `POST` | `/api/v1/payroll/injury-allowance/calculate` | `calculate_injury_allowance` | — |
| 120 | `POST` | `/api/v1/payroll/maternity-allowance/calculate` | `calculate_maternity_allowance` | — |
| 121 | `POST` | `/api/v1/payroll/high-age-benefit/calculate` | `calculate_high_age_benefit` | — |
| 122 | `POST` | `/api/v1/payroll/legal-ledger/check` | `check_legal_ledger` | — |
| 123 | `GET` | `/api/v1/payroll/year-end-adjustment` | `calculate_year_end_adjustment` | — |
| 124 | `GET` | `/api/v1/payroll/social-insurance/leave-exemption` | `check_social_insurance_leave_exemption` | — |
| 125 | `GET` | `/api/v1/payroll/dependent-eligibility/check` | `check_dependent_eligibility` | — |
| 126 | `GET` | `/api/v1/payroll/minimum-wage/check` | `check_minimum_wage` | — |
| 127 | `GET` | `/api/v1/payroll/monthly-payslip` | `calculate_monthly_payslip` | — |
| 128 | `GET` | `/api/v1/payroll/retirement-income-tax` | `calculate_retirement_income_tax` | — |
| 129 | `POST` | `/api/v1/payroll/overtime-limit/check` | `check_overtime_limit` | — |
| 130 | `GET` | `/api/v1/payroll/paid-leave/grant` | `calculate_paid_leave_grant` | — |
| 131 | `GET` | `/api/v1/payroll/commute-allowance/non-taxable` | `calculate_commute_allowance_non_taxable` | — |
| 132 | `GET` | `/api/v1/payroll/residence-tax/special-collection` | `calculate_residence_tax_special_collection` | — |
| 133 | `GET` | `/api/v1/payroll/employees` | `list_employees` | — |
| 134 | `POST` | `/api/v1/payroll/employees` | `create_employee` | — |
| 135 | `DELETE` | `/api/v1/payroll/employees/{employee_id}` | `delete_employee` | — |
| 136 | `POST` | `/api/v1/payroll/calculate` | `calculate_payroll` | 月次給与計算を実行する。 |
| 137 | `GET` | `/api/v1/payroll/social-insurance-premium` | `calculate_social_insurance_premium` | — |
| 138 | `GET` | `/api/v1/payroll/bonus-employment-insurance` | `calculate_bonus_employment_insurance` | — |
| 139 | `GET` | `/api/v1/payroll/bonus-net-pay` | `calculate_bonus_net_pay` | — |
| 140 | `GET` | `/api/v1/payroll/bonus-withholding-tax` | `calculate_bonus_withholding_tax` | — |
| 141 | `GET` | `/api/v1/payroll/bonus-social-insurance-premium` | `calculate_bonus_social_insurance_premium` | — |
| 142 | `GET` | `/api/v1/payroll/labor-insurance/installment` | `calculate_labor_insurance_installment` | — |
| 143 | `POST` | `/api/v1/payroll/monthly-revision/export` | `export_monthly_revision` | — |
| 144 | `POST` | `/api/v1/payroll/bonus/export` | `export_bonus` | — |
| 145 | `POST` | `/api/v1/payroll/labor-insurance/annual-update/export` | `export_labor_insurance_annual_update` | — |
| 146 | `POST` | `/api/v1/payroll/bonus/import-generate` | `generate_bonus_report_from_payroll_data` | — |
| 147 | `POST` | `/api/v1/payroll/monthly-revision/import-judge` | `judge_monthly_revision_from_payroll_data` | — |
| 148 | `POST` | `/api/v1/payroll/santei/import-generate` | `generate_santei_from_payroll_data` | — |
| 149 | `POST` | `/api/v1/payroll/attendance/import-overtime-pay` | `calculate_overtime_pay_from_attendance_data` | — |
| 150 | `POST` | `/api/v1/payroll/labor-insurance/import-calculate` | `calculate_labor_insurance_from_payroll_data` | — |
| 151 | `GET` | `/api/v1/payroll/labor-insurance` | `calculate_labor_insurance` | — |
| 152 | `GET` | `/api/v1/payroll/records` | `list_payroll_records` | 給与記録一覧を取得する（ページネーション対応）。 |
| 153 | `GET` | `/api/v1/payroll/payslip/{payroll_id}` | `export_payslip` | 給与明細をCSV形式で出力する。 |
| 154 | `POST` | `/api/v1/payroll/qualification-acquisition/export` | `export_qualification_acquisition` | — |
| 155 | `POST` | `/api/v1/payroll/payment-tasks/generate` | `generate_payment_tasks` | — |
| 156 | `POST` | `/api/v1/payroll/journal-drafts/generate` | `generate_payroll_journal_drafts` | — |
| 157 | `POST` | `/api/v1/payroll/monthly-close/run` | `run_monthly_payroll_close` | — |
| 158 | `POST` | `/api/v1/payroll/qualification-loss/generate` | `generate_qualification_loss` | — |
| 159 | `POST` | `/api/v1/payroll/santei/export` | `export_santei` | — |
| 160 | `POST` | `/api/v1/payroll/records/{payroll_id}/transition` | `transition_payroll_status` | 給与レコードのステータスを遷移させる。 |
| 161 | `POST` | `/api/v1/payroll/records/batch-transition` | `batch_transition_payroll` | 指定月の全給与レコードのステータスを一括遷移させる。 |
| 162 | `GET` | `/api/v1/payroll/overtime-premium` | `calculate_overtime_premium` | — |

### 取引先 — `backend/app/api/v1/endpoints/partners.py`（4件）

| # | Method | Path | 実装関数 | コード上の説明 |
|---:|---|---|---|---|
| 163 | `GET` | `/api/v1/partners` | `list_partners` | 取引先一覧を取得する（ページネーション対応）。 |
| 164 | `POST` | `/api/v1/partners` | `create_partner` | — |
| 165 | `PUT` | `/api/v1/partners/{partner_id}` | `update_partner` | — |
| 166 | `DELETE` | `/api/v1/partners/{partner_id}` | `delete_partner` | — |

### 賞与 — `backend/app/api/v1/endpoints/bonus.py`（4件）

| # | Method | Path | 実装関数 | コード上の説明 |
|---:|---|---|---|---|
| 167 | `POST` | `/api/v1/bonus/calculate` | `calculate_bonus` | 賞与計算を実行する。 |
| 168 | `GET` | `/api/v1/bonus/records` | `list_bonus_records` | — |
| 169 | `POST` | `/api/v1/bonus/records/batch-transition` | `batch_transition_bonus` | 指定タームの全賞与レコードのステータスを一括遷移させる。 |
| 170 | `GET` | `/api/v1/bonus/export/{bonus_id}` | `export_bonus_slip` | 賞与明細をCSV形式で出力する。 |

### 年末調整 — `backend/app/api/v1/endpoints/year_end.py`（5件）

| # | Method | Path | 実装関数 | コード上の説明 |
|---:|---|---|---|---|
| 171 | `POST` | `/api/v1/year-end/calculate` | `calculate_year_end_adjustment` | 年末調整を計算する。 |
| 172 | `GET` | `/api/v1/year-end/records` | `list_year_end_adjustments` | — |
| 173 | `GET` | `/api/v1/year-end/salary-income-deduction` | `get_salary_income_deduction` | — |
| 174 | `POST` | `/api/v1/year-end/records/batch-transition` | `batch_transition_year_end` | 年末調整のステータスを一括遷移させる。 |
| 175 | `GET` | `/api/v1/year-end/export/{adjustment_id}` | `export_year_end_slip` | 年末調整明細をCSV形式で出力する。 |

### 勤怠 — `backend/app/api/v1/endpoints/attendance.py`（5件）

| # | Method | Path | 実装関数 | コード上の説明 |
|---:|---|---|---|---|
| 176 | `POST` | `/api/v1/attendance/clock-in` | `clock_in` | 出勤打刻。 |
| 177 | `POST` | `/api/v1/attendance/clock-out` | `clock_out` | 退勤打刻。 |
| 178 | `POST` | `/api/v1/attendance/manual` | `create_manual_attendance` | 手動で勤怠記録を作成する。 |
| 179 | `GET` | `/api/v1/attendance/records` | `list_attendance` | 指定期間の勤怠記録を取得する。 |
| 180 | `GET` | `/api/v1/attendance/summary` | `attendance_summary` | 月次勤怠サマリー（従業員ごとの集計）。 |

### 経費 — `backend/app/api/v1/endpoints/expenses.py`（5件）

| # | Method | Path | 実装関数 | コード上の説明 |
|---:|---|---|---|---|
| 181 | `POST` | `/api/v1/expenses/reports` | `create_expense_report` | 経費精算を提出する。 |
| 182 | `GET` | `/api/v1/expenses/reports` | `list_expense_reports` | 経費精算一覧を取得する（ページネーション対応）。 |
| 183 | `GET` | `/api/v1/expenses/reports/{report_id}` | `get_expense_report` | 経費精算詳細を取得する。 |
| 184 | `POST` | `/api/v1/expenses/reports/{report_id}/transition` | `transition_expense_report` | 経費精算のステータスを変更する。 |
| 185 | `GET` | `/api/v1/expenses/reports/{report_id}/export` | `export_expense_report` | 経費精算をCSV形式で出力する。 |

### 請求 — `backend/app/api/v1/endpoints/invoices.py`（14件）

| # | Method | Path | 実装関数 | コード上の説明 |
|---:|---|---|---|---|
| 186 | `GET` | `/api/v1/invoices/validate-registration-number` | `validate_registration_number` | 適格請求書発行事業者番号の書式・検査用数字をローカル検証する。 |
| 187 | `POST` | `/api/v1/invoices/invoices` | `create_invoice` | 請求書を作成する。 |
| 188 | `GET` | `/api/v1/invoices/invoices` | `list_invoices` | 請求書一覧を取得する（ページネーション対応）。 |
| 189 | `POST` | `/api/v1/invoices/check-qualified` | `check_qualified_invoice` | — |
| 190 | `POST` | `/api/v1/invoices/compute-tax` | `compute_invoice_tax` | — |
| 191 | `POST` | `/api/v1/invoices/receivable-aging` | `analyze_receivable_aging` | 売掛金の滞留状況を区分し、取引先単位の督促タスクを生成する。 |
| 192 | `POST` | `/api/v1/invoices/credit-check` | `check_credit_limits` | 受注額を含む与信使用額と滞留状況から、取引先ごとの受注可否を判定する。 |
| 193 | `POST` | `/api/v1/invoices/order-fulfillment` | `process_order_fulfillment` | 受注と出荷実績から売上計上明細・受注残・納期遅延を導出する。 |
| 194 | `POST` | `/api/v1/invoices/sales-closing` | `close_sales_into_invoices` | 売上明細を締めて請求・売上計上仕訳・入金予定日を生成する。 |
| 195 | `GET` | `/api/v1/invoices/invoices/{invoice_id}` | `get_invoice` | 請求書詳細を取得する。 |
| 196 | `POST` | `/api/v1/invoices/invoices/{invoice_id}/transition` | `transition_invoice` | 請求書のステータスを変更する。 |
| 197 | `GET` | `/api/v1/invoices/invoices/{invoice_id}/export` | `export_invoice` | 請求書をCSV形式で出力する。 |
| 198 | `GET` | `/api/v1/invoices/invoices/{invoice_id}/peppol-xml` | `export_invoice_peppol` | 請求書を Peppol / JP PINT 準拠の UBL Invoice XML で出力する。 |
| 199 | `GET` | `/api/v1/invoices/stats` | `invoice_stats` | 年次の請求書統計を取得する。 |

### 税務計算 — `backend/app/api/v1/endpoints/tax_forecast.py`（20件）

| # | Method | Path | 実装関数 | コード上の説明 |
|---:|---|---|---|---|
| 200 | `GET` | `/api/v1/tax/forecast` | `get_tax_forecast` | — |
| 201 | `GET` | `/api/v1/tax/withholding-professional-fee` | `get_withholding_professional_fee` | — |
| 202 | `GET` | `/api/v1/tax/simplified-consumption` | `get_simplified_consumption_tax` | — |
| 203 | `GET` | `/api/v1/tax/income-tax` | `get_income_tax` | — |
| 204 | `GET` | `/api/v1/tax/interim-consumption` | `get_interim_consumption_tax` | — |
| 205 | `GET` | `/api/v1/tax/interim-corporate` | `get_interim_corporate_tax` | — |
| 206 | `GET` | `/api/v1/tax/local-consumption` | `get_local_consumption_tax` | — |
| 207 | `GET` | `/api/v1/tax/special-20-percent` | `get_special_20_percent_consumption_tax` | — |
| 208 | `GET` | `/api/v1/tax/purchase-tax-credit` | `get_purchase_tax_credit` | — |
| 209 | `POST` | `/api/v1/tax/sales-return-tax` | `post_sales_return_tax` | — |
| 210 | `GET` | `/api/v1/tax/business-tax` | `get_business_tax` | — |
| 211 | `GET` | `/api/v1/tax/local-corporate-tax` | `get_local_corporate_tax` | — |
| 212 | `GET` | `/api/v1/tax/corporate-tax` | `get_corporate_tax` | — |
| 213 | `GET` | `/api/v1/tax/bad-debt-consumption-tax` | `get_bad_debt_consumption_tax` | — |
| 214 | `GET` | `/api/v1/tax/bad-debt-reserve` | `get_bad_debt_reserve` | — |
| 215 | `POST` | `/api/v1/tax/bad-debt-assessment` | `assess_bad_debts` | 滞留債権を貸倒損失・個別評価・一括評価に振り分け、繰入限度額を算定する。 |
| 216 | `POST` | `/api/v1/tax/bad-debt-journal-drafts` | `generate_bad_debt_journal_drafts` | 貸倒判定の結果から貸倒仕訳ドラフトと引当金の繰入・戻入仕訳を生成する。 |
| 217 | `GET` | `/api/v1/tax/taxable-enterprise` | `get_taxable_enterprise` | — |
| 218 | `GET` | `/api/v1/tax/transitional-deduction` | `get_invoice_transitional_deduction` | — |
| 219 | `GET` | `/api/v1/tax/entertainment-deduction` | `get_entertainment_deduction` | — |

### ジョブ — `backend/app/api/v1/endpoints/jobs.py`（7件）

| # | Method | Path | 実装関数 | コード上の説明 |
|---:|---|---|---|---|
| 220 | `POST` | `/api/v1/jobs` | `create_scheduled_job` | — |
| 221 | `GET` | `/api/v1/jobs` | `list_scheduled_jobs` | — |
| 222 | `POST` | `/api/v1/jobs/{scheduled_job_id}/run` | `run_scheduled_job` | — |
| 223 | `POST` | `/api/v1/jobs/dispatch` | `dispatch_due_jobs` | — |
| 224 | `POST` | `/api/v1/jobs/executions/{job_execution_id}/start` | `start_job_execution` | — |
| 225 | `POST` | `/api/v1/jobs/executions/{job_execution_id}/complete` | `complete_job_execution` | — |
| 226 | `GET` | `/api/v1/jobs/executions` | `list_job_executions` | — |

### 消費税申告 — `backend/app/api/v1/endpoints/tax_returns.py`（5件）

| # | Method | Path | 実装関数 | コード上の説明 |
|---:|---|---|---|---|
| 227 | `POST` | `/api/v1/tax-returns/calculate` | `calculate_tax_return` | 消費税申告を計算する（仕訳データから集計）。 |
| 228 | `GET` | `/api/v1/tax-returns/records` | `list_tax_returns` | 消費税申告一覧を取得する。 |
| 229 | `GET` | `/api/v1/tax-returns/records/{return_id}` | `get_tax_return` | 消費税申告詳細を取得する。 |
| 230 | `POST` | `/api/v1/tax-returns/records/{return_id}/transition` | `transition_tax_return` | 消費税申告のステータスを変更する。 |
| 231 | `GET` | `/api/v1/tax-returns/records/{return_id}/export` | `export_tax_return` | 消費税申告をCSV形式で出力する。 |

### 資金繰り — `backend/app/api/v1/endpoints/treasury.py`（1件）

| # | Method | Path | 実装関数 | コード上の説明 |
|---:|---|---|---|---|
| 232 | `GET` | `/api/v1/treasury/cashflow-forecast` | `cashflow_forecast` | — |

### Webhook — `backend/app/api/v1/endpoints/webhooks.py`（6件）

| # | Method | Path | 実装関数 | コード上の説明 |
|---:|---|---|---|---|
| 233 | `POST` | `/api/v1/webhooks` | `register_endpoint` | Webhook登録先を作成する。 |
| 234 | `GET` | `/api/v1/webhooks` | `list_endpoints` | Webhook登録先を一覧取得する。 |
| 235 | `DELETE` | `/api/v1/webhooks/{endpoint_id}` | `delete_endpoint` | Webhook登録先を削除する。 |
| 236 | `GET` | `/api/v1/webhooks/{endpoint_id}/deliveries` | `list_deliveries` | Webhook配信履歴を取得する。 |
| 237 | `POST` | `/api/v1/webhooks/process` | `process_due_deliveries` | 再試行時刻を過ぎた保留中の配信を処理する（配信ワーカーの手動トリガー）。 |
| 238 | `POST` | `/api/v1/webhooks/deliveries/{delivery_id}/replay` | `replay_delivery` | 失敗した配信を再キューする（再送）。 |

### 操作証跡/監査 — `backend/app/api/v1/endpoints/audit.py`（4件）

| # | Method | Path | 実装関数 | コード上の説明 |
|---:|---|---|---|---|
| 239 | `GET` | `/api/v1/audit/logs` | `list_audit_logs` | 操作証跡ログ一覧を取得する。 |
| 240 | `POST` | `/api/v1/audit/ledger-check` | `ledger_check` | — |
| 241 | `POST` | `/api/v1/audit/inspect` | `inspect_audit` | — |
| 242 | `GET` | `/api/v1/audit/export` | `export_audit_package` | 監査データ一括エクスポート（ZIP・総勘定元帳CSV・操作証跡CSV）。 |

### 通知 — `backend/app/api/v1/endpoints/notifications.py`（7件）

| # | Method | Path | 実装関数 | コード上の説明 |
|---:|---|---|---|---|
| 243 | `GET` | `/api/v1/notifications` | `list_user_notifications` | 通知一覧を取得する。 |
| 244 | `GET` | `/api/v1/notifications/unread-count` | `unread_count` | 未読通知数を取得する。 |
| 245 | `POST` | `/api/v1/notifications/mark-read/{notification_id}` | `mark_notification_read` | 通知を既読にする。 |
| 246 | `POST` | `/api/v1/notifications/mark-all-read` | `mark_all_notifications_read` | 全通知を既読にする。 |
| 247 | `POST` | `/api/v1/notifications` | `create_notification_endpoint` | 通知を作成する（システム内部用）。 |
| 248 | `GET` | `/api/v1/notifications/preferences` | `list_preferences` | 通知設定一覧を取得する。 |
| 249 | `PUT` | `/api/v1/notifications/preferences/{category}` | `update_preference` | 通知設定を更新する。 |

### 監査検知 — `backend/app/api/v1/endpoints/audit_detection.py`（3件）

| # | Method | Path | 実装関数 | コード上の説明 |
|---:|---|---|---|---|
| 250 | `POST` | `/api/v1/audit-detection/scan` | `scan` | 会社の仕訳をスキャンし、リスク検知ログを記録する。 |
| 251 | `GET` | `/api/v1/audit-detection/detections` | `list_detections` | リスク検知ログを一覧取得する。 |
| 252 | `PATCH` | `/api/v1/audit-detection/detections/{detection_id}` | `update_detection_status` | 検知ログの確認状態を更新する（confirmed / dismissed）。 |

### 税務調整 — `backend/app/api/v1/endpoints/tax_adjustments.py`（4件）

| # | Method | Path | 実装関数 | コード上の説明 |
|---:|---|---|---|---|
| 253 | `POST` | `/api/v1/tax-adjustments/rules` | `create_rule` | 税務調整ルールを作成する。 |
| 254 | `GET` | `/api/v1/tax-adjustments/rules` | `list_rules` | 税務調整ルールを一覧取得する。 |
| 255 | `DELETE` | `/api/v1/tax-adjustments/rules/{rule_id}` | `delete_rule` | 税務調整ルールを削除する。 |
| 256 | `POST` | `/api/v1/tax-adjustments/compute` | `compute` | 有効な調整ルールを適用して課税所得を計算する。 |

### 承認ポリシー — `backend/app/api/v1/endpoints/approval_policies.py`（4件）

| # | Method | Path | 実装関数 | コード上の説明 |
|---:|---|---|---|---|
| 257 | `POST` | `/api/v1/approval-policies` | `create_policy` | 承認ポリシーを作成する。 |
| 258 | `GET` | `/api/v1/approval-policies` | `list_policies` | 承認ポリシーを一覧取得する。 |
| 259 | `DELETE` | `/api/v1/approval-policies/{policy_id}` | `delete_policy` | 承認ポリシーを削除する。 |
| 260 | `GET` | `/api/v1/approval-policies/resolve` | `resolve_steps` | 対象文書・金額に必要な承認ステップ（承認ロール列）を解決する。 |

### セキュリティポリシー — `backend/app/api/v1/endpoints/security_policy.py`（2件）

| # | Method | Path | 実装関数 | コード上の説明 |
|---:|---|---|---|---|
| 261 | `GET` | `/api/v1/security-policy` | `get_policy` | テナントのセキュリティポリシーを取得する（未設定なら既定値で作成）。 |
| 262 | `PUT` | `/api/v1/security-policy` | `update_policy` | テナントのセキュリティポリシーを更新する。 |

### AI推論証跡 — `backend/app/api/v1/endpoints/ai_inference_logs.py`（5件）

| # | Method | Path | 実装関数 | コード上の説明 |
|---:|---|---|---|---|
| 263 | `POST` | `/api/v1/ai-inference-logs` | `create_log` | AI推論の証跡を記録する。 |
| 264 | `GET` | `/api/v1/ai-inference-logs` | `list_logs` | AI推論証跡を一覧取得する。 |
| 265 | `GET` | `/api/v1/ai-inference-logs/stats` | `stats` | AI推論の精度指標を集計する。 |
| 266 | `GET` | `/api/v1/ai-inference-logs/calibration` | `calibration` | 信頼度バンド別の実正答率と較正誤差(ECE)を集計する（自動コミット閾値の検証用）。 |
| 267 | `POST` | `/api/v1/ai-inference-logs/{log_id}/apply` | `apply` | 推論を適用済みにし、確定内容との修正差分を記録する。 |

### 月次業務 — `backend/app/api/v1/endpoints/office_tasks.py`（5件）

| # | Method | Path | 実装関数 | コード上の説明 |
|---:|---|---|---|---|
| 268 | `POST` | `/api/v1/office-tasks/generate` | `generate` | 対象月の月次業務タスクをテンプレートから生成する。 |
| 269 | `POST` | `/api/v1/office-tasks` | `create` | 事務タスクを個別に作成する。 |
| 270 | `GET` | `/api/v1/office-tasks` | `list_tasks` | 事務タスクを一覧取得する。 |
| 271 | `GET` | `/api/v1/office-tasks/progress` | `progress` | 対象期間の月次業務進捗を取得する。 |
| 272 | `PATCH` | `/api/v1/office-tasks/{task_id}` | `update_status` | タスクのステータスを更新する。 |

### 運用監視 — `backend/app/api/v1/endpoints/ops.py`（1件）

| # | Method | Path | 実装関数 | コード上の説明 |
|---:|---|---|---|---|
| 273 | `GET` | `/api/v1/ops/health` | `get_operations_health` | — |

### app直接登録 — `backend/app/main.py`（2件）

| # | Method | Path | 実装関数 | コード上の説明 |
|---:|---|---|---|---|
| 274 | `GET` | `/health` | `health_check` | ヘルスチェック（DB接続確認付き）。 |
| 275 | `GET` | `/api/v1/health` | `health_check` | ヘルスチェック（DB接続確認付き）。フロントのAPIベース配下。 |

## 件数の突き合わせ

| 対象 | コード側の列挙 | 地図側 | 結果 |
|---|---:|---:|---|
| 画面（`frontend/app/**/page.tsx`） | 39 | 39 | 一致 |
| APIRouter登録ルート（`backend/app/api/v1/endpoints/*.py` の明示デコレータ） | 273 | 273 | 一致 |
| app直接登録ルート（`backend/app/main.py` の `@app.get`） | 2 | 2 | 一致 |
| HTTPルート総数 | 275 | 275 | 一致 |
| サイドバー直接項目 / 補助画面 | 34 / 5 | 34 / 5 | 一致（合計39画面） |

## 実測できなかった・コード上条件付きの項目

- AIプロバイダ（OpenAI/Anthropic/ローカルLLM）、外部ナレッジソース、外部会計ソフト連携の実通信結果は、資格情報・ネットワーク・外部サービス状態に依存するためこの地図では実行計測していない。画面/API/実装の対応関係のみをコードから記載した。
- サイドバーの表示可否はロール権限に依存する。画面表の到達方法にはコード上の権限条件を併記した。
- APIルート一覧には、現在の画面から直接呼ばれないAPI（給与・税務の個別計算、連携、内部/運用系など）も漏れなく含めた。
- `journal_learning` の学習状態はDBの独立ルールとして永続化されず、posted済み仕訳から再計算される設計のため、「学習ルールID」は実測できなかった（存在しない）。
- 個人用単体モードでは `backend/app/standalone.py` が条件付きで `/standalone-setup` の初回アカウント作成HTMLを配信し、`POST /api/v1/auth/register` を呼ぶ。これは `frontend/app` のルートではなく、SQLite+`WEB_DIR` かつ未登録時だけの条件付き画面なので39画面の計数には入れていない。同じく単体モードの `GET /{full_path:path}` は静的UI配信のフォールバックでありAPIではないため、APIルート275件には入れていない。
