"""Webhook配信サブシステム。

Webhook登録先(WebhookEndpoint)の管理と、イベント発生時の配信キュー
(WebhookDelivery)への投入・配信・指数バックオフ再試行を担う。

署名・バックオフ・イベント突合などのコアロジックは純粋関数として切り出し、
DB/ネットワークに依存せず単体テスト可能にしている。
"""
import asyncio
import hashlib
import hmac
import ipaddress
import json
import logging
import random
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from time import monotonic
from typing import Any, TypeAlias
from urllib.parse import urlparse, urlsplit
from urllib.request import getproxies
from uuid import UUID, uuid4

import httpx
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.models.models import WebhookDelivery, WebhookEndpoint

logger = logging.getLogger(__name__)

# 指数バックオフの基準秒数と上限。
BACKOFF_BASE_SECONDS = 60
BACKOFF_MAX_SECONDS = 3600
DELIVERY_TIMEOUT_SECONDS = 10.0
FAILOVER_CONNECT_BUDGET_SECONDS = DELIVERY_TIMEOUT_SECONDS

# 配信全体のwall-clock deadline（秒）。配信の生成時刻(created_at)からこの秒数を
# 超えた配信は、それ以上試行せず "failed" として確定する。
#
# 根拠: 既定の再試行スケジュール（max_attempts=5、バックオフ60/120/240/480秒）は
# ジッター最大(×1.2)でも待機合計1080秒＋試行時間(名前解決10秒＋リクエスト10秒)×5
# で約19分に収まる。deadlineはその約3倍の3600秒とし、既定スケジュールの運用では
# 絶対に先に発火しない（低速・一時停止中の正当なreceiverを切り捨てない）。
# deadlineが効くのは、max_attemptsやバックオフ定数の変更でスケジュール自体が
# 伸びた場合と、ワーカー長時間停止後に古いpending配信を処理する場合のみで、
# 「生成から1時間を超えたイベントは配信しない」という仕様上の外枠を与える。
# なおreplay_deliveryはattempt_countをリセットするが生成時刻は変えないため、
# deadline超過後の再キューは次回試行時に即failedとなる（鮮度切れイベントの
# 再送を防ぐ意図的な帰結）。
DELIVERY_DEADLINE_SECONDS = 3600.0
# 1試行内の名前解決＋ピン留めに許す上限（秒）。従来はコード上の上限が無く、
# リゾルバのハングが試行全体（ひいては逐次処理するワーカーバッチ）を
# 無制限に引き延ばし得たため、リクエスト側と同じ10秒で頭打ちにする。
DELIVERY_RESOLUTION_TIMEOUT_SECONDS = DELIVERY_TIMEOUT_SECONDS

SIGNATURE_HEADER = "X-Kaikei-Signature"
TIMESTAMP_HEADER = "X-Kaikei-Timestamp"
EVENT_HEADER = "X-Kaikei-Event"

# リプレイ防止: 署名タイムスタンプの許容ウィンドウ（秒）。
SIGNATURE_TOLERANCE_SECONDS = 300

ALLOWED_WEBHOOK_URL_SCHEMES = {"http", "https"}


class UnsafeWebhookUrlError(Exception):
    """Webhook URLがSSRF的に危険（内部/予約アドレス等）と判定された場合に送出する。"""


# --- 純粋関数（DB非依存・テスト可能） ---------------------------------------

def serialize_payload(payload: dict) -> bytes:
    """ペイロードを署名・送信用に決定的なJSONバイト列へ直列化する。"""
    return json.dumps(
        payload, sort_keys=True, separators=(",", ":"), ensure_ascii=False
    ).encode("utf-8")


def sign_payload(secret: str, body: bytes, timestamp: int | None = None) -> str:
    """HMAC-SHA256でペイロードに署名する。返り値は "sha256=<hex>"。

    timestamp指定時は "{timestamp}.{body}" を署名対象にし、署名の再利用
    （リプレイ攻撃）を防ぐ。Stripe/GitHub等と同方式。
    """
    message = body if timestamp is None else f"{timestamp}.".encode() + body
    digest = hmac.new(secret.encode("utf-8"), message, hashlib.sha256).hexdigest()
    return f"sha256={digest}"


def verify_signature(
    secret: str,
    body: bytes,
    signature: str,
    timestamp: int | None = None,
    now: int | None = None,
    tolerance_seconds: int = SIGNATURE_TOLERANCE_SECONDS,
) -> bool:
    """署名を定数時間比較で検証する。

    timestamp/now指定時は許容ウィンドウ外（期限切れ・未来時刻）を拒否したうえで、
    タイムスタンプ込みの署名を検証する。
    """
    if timestamp is not None and now is not None:
        if timestamp > now + tolerance_seconds:
            return False
        if now - timestamp > tolerance_seconds:
            return False
    expected = sign_payload(secret, body, timestamp)
    return hmac.compare_digest(expected, signature or "")


def compute_backoff_seconds(attempt: int) -> int:
    """失敗した試行回数(1始まり)に対する次回再試行までの秒数を計算する。

    指数バックオフ: BASE * 2**(attempt-1) を上限BACKOFF_MAX_SECONDSでクリップ。
    """
    if attempt < 1:
        attempt = 1
    return min(BACKOFF_BASE_SECONDS * (2 ** (attempt - 1)), BACKOFF_MAX_SECONDS)


def is_delivery_expired(
    created_at: datetime | None,
    now: datetime,
    deadline_seconds: float = DELIVERY_DEADLINE_SECONDS,
) -> bool:
    """配信全体のdeadline（生成時刻＋deadline_seconds）をnowが過ぎているか判定する。

    created_atがNone（生成時刻不明）の場合は期限切れとみなさない。実DB行は
    server_defaultで必ず生成時刻を持つため、これはテスト用ダブル等への防御。
    タイムゾーンなしのcreated_atはUTCとして解釈する。
    """
    if created_at is None:
        return False
    if created_at.tzinfo is None:
        created_at = created_at.replace(tzinfo=UTC)
    return now >= created_at + timedelta(seconds=deadline_seconds)


def event_matches(subscribed_events: list[str], event_type: str) -> bool:
    """購読イベント指定がイベント種別に一致するか判定する。

    - "*"            … 全イベントに一致
    - "notification.*" … 接頭辞一致（"notification." で始まるもの）
    - それ以外       … 完全一致
    """
    for pattern in subscribed_events or []:
        if pattern == "*" or pattern == event_type:
            return True
        if pattern.endswith(".*") and event_type.startswith(pattern[:-1]):
            return True
    return False


def build_event_payload(event_type: str, data: dict, event_id: str, occurred_at: str) -> dict:
    """配信するイベントペイロードを組み立てる。"""
    return {
        "event_id": event_id,
        "event_type": event_type,
        "occurred_at": occurred_at,
        "data": data,
    }


def is_unsafe_ip(ip_str: str) -> bool:
    """SSRF標的として危険なIPアドレス（プライベート/ループバック/リンクローカル等）か判定する。

    169.254.169.254（クラウドメタデータエンドポイント）は is_link_local に含まれる。
    """
    try:
        ip = ipaddress.ip_address(ip_str)
    except ValueError:
        return True  # パースできないものは安全側に倒し危険扱いとする
    # Pythonのis_privateはRFC 6598の共有アドレス空間(100.64.0.0/10)を含まないため明示する。
    # 同様にIPv6の旧サイトローカル(fec0::/10, RFC 3879で廃止)はPythonのis_private/is_globalでは
    # 公開アドレス扱いされるため明示する。文書用IPv6プレフィックス(3fff::/20, RFC 9637)、
    # ORCHIDv2(2001:20::/28, RFC 7343のホスト識別子空間)、DETs(2001:30::/28,
    # RFC 9374のドローン識別子空間)もPythonでは公開アドレス扱いされるため明示する。
    # anycast/service infrastructure向けのIANA special-purpose範囲、AS112-v4/v6
    # (192.31.196.0/24, 2001:4:112::/48, RFC 7535)、Direct Delegation AS112
    # (192.175.48.0/24, 2620:4f:8000::/48, RFC 7534)、AMT(192.52.193.0/24, 2001:3::/32,
    # RFC 7450)、deprecated 6to4 relay anycast(192.88.99.0/24, RFC 7526)、
    # PCP/TURN anycast(192.0.0.9/32, 192.0.0.10/32, 2001:1::1/128, 2001:1::2/128,
    # RFC 7723/RFC 8155)も利用者が運用する通常のwebhook receiverではないため明示する。
    # is_site_local属性はIPv4Addressに存在しないため、CGNATと同様にネットワーク所属で
    # 明示判定する。
    return (
        ip in ipaddress.ip_network("100.64.0.0/10")
        or ip in ipaddress.ip_network("fec0::/10")
        or ip in ipaddress.ip_network("3fff::/20")
        or ip in ipaddress.ip_network("2001:20::/28")
        or ip in ipaddress.ip_network("2001:30::/28")
        or ip in ipaddress.ip_network("192.31.196.0/24")
        or ip in ipaddress.ip_network("192.175.48.0/24")
        or ip in ipaddress.ip_network("192.52.193.0/24")
        or ip in ipaddress.ip_network("192.88.99.0/24")
        or ip in ipaddress.ip_network("192.0.0.9/32")
        or ip in ipaddress.ip_network("192.0.0.10/32")
        or ip in ipaddress.ip_network("2001:1::1/128")
        or ip in ipaddress.ip_network("2001:1::2/128")
        or ip in ipaddress.ip_network("2001:3::/32")
        or ip in ipaddress.ip_network("2001:4:112::/48")
        or ip in ipaddress.ip_network("2620:4f:8000::/48")
        or ip.is_private
        or ip.is_loopback
        or ip.is_link_local
        or ip.is_multicast
        or ip.is_reserved
        or ip.is_unspecified
    )


def validate_webhook_url_scheme(url: str) -> str | None:
    """WebhookのURLがhttp/httpsスキーム・ホスト指定を持つか検証する（純粋・同期）。

    問題があれば理由文字列、なければNoneを返す。
    """
    try:
        parsed = urlparse(url)
    except ValueError:
        return "Invalid webhook URL"
    if parsed.scheme not in ALLOWED_WEBHOOK_URL_SCHEMES:
        return "Webhook URL must use http or https"
    if not parsed.hostname:
        return "Webhook URL must include a hostname"
    return None


_AddrInfo: TypeAlias = tuple[Any, ...]
_WebhookResolver: TypeAlias = Callable[[str, int], Awaitable[list[_AddrInfo]]]


async def _default_resolver(hostname: str, port: int) -> list[_AddrInfo]:
    """既定の名前解決（実DNS）。テストではこの関数をmonkeypatchして差し替える。"""
    return await asyncio.get_event_loop().getaddrinfo(hostname, port)


@dataclass(frozen=True)
class PinnedWebhookUrl:
    """検証済みアドレスへピン留めしたWebhook接続情報。"""

    connect_urls: tuple[str, ...]
    pinned_addresses: tuple[str, ...]
    host_header: str
    sni_hostname: str | None

    @property
    def connect_url(self) -> str:
        """後方互換と単一アドレス経路のための先頭接続URL。"""
        return self.connect_urls[0]


async def resolve_and_pin_safe_url(
    url: str, resolver: _WebhookResolver | None = None
) -> tuple[str | None, PinnedWebhookUrl | None]:
    """WebhookのURLを検証し、検証済みアドレスへ接続をピン留めした情報を返す。

    安全性検査と実接続で別々に名前解決すると、その間にDNS応答が変化する
    check-use gapが残る。ここで検証した各アドレスを接続先URLへ直接埋め込み、
    HostヘッダーとTLSのSNI/証明書検証には元のホスト名を残す。

    Returns:
        (問題があれば理由文字列、なければNone, ピン留め接続情報)。
    """
    reason = validate_webhook_url_scheme(url)
    if reason:
        return reason, None
    try:
        parsed = urlparse(url)
        port = parsed.port or (443 if parsed.scheme == "https" else 80)
        httpx_url = httpx.URL(url)
    except (ValueError, httpx.InvalidURL):
        return "Invalid webhook URL", None
    resolve = resolver or _default_resolver
    hostname = parsed.hostname
    if hostname is None:
        return "Webhook URL must include a hostname", None
    try:
        infos = await resolve(hostname, port)
    except OSError:
        return "Webhook URL hostname could not be resolved", None
    if not infos:
        return "Webhook URL hostname could not be resolved", None

    addresses = []
    for info in infos:
        addr = info[4][0]
        if is_unsafe_ip(addr):
            return f"Webhook URL resolves to a disallowed address ({addr})", None
        if addr not in addresses:
            addresses.append(addr)

    connect_urls = tuple(str(httpx_url.copy_with(host=address)) for address in addresses)
    host_header = httpx_url.netloc.decode("ascii")
    sni_hostname = httpx_url.raw_host.decode("ascii") if parsed.scheme == "https" else None
    return None, PinnedWebhookUrl(
        connect_urls=connect_urls,
        pinned_addresses=tuple(addresses),
        host_header=host_header,
        sni_hostname=sni_hostname,
    )


def is_unsupported_https_proxy_active(pinned_url: PinnedWebhookUrl) -> bool:
    """HTTPS webhookがHTTP CONNECT proxy経路になり、pinning後のTLS名検証が壊れるか判定する。

    httpxは環境変数のproxyを既定で使う。httpx 0.28.1/httpcore 1.0.9の
    HTTP CONNECT経路では、CONNECT先とtunnel後TLSのserver_hostnameの両方が
    接続URLのhost（ここではpinned IP）になり、request extensionsの
    sni_hostnameが使われない。元ホスト名をCONNECTへ戻すとproxy側DNSへ
    解決を委ねてpinningを失うため、この構成はfail-closed対象とする。

    NO_PROXYが "*" または全pinned addressの完全一致で bypass する場合は直接接続に
    なるため対象外。それ以外のNO_PROXY記法はhttpxのURLPattern解釈とずれ得るため、
    安全側にproxy経由とみなす。SOCKS proxyはhttpcoreがsni_hostnameをtunnel後TLSへ
    使うため対象外。
    """
    try:
        proxies = getproxies()
    except Exception:  # proxy検出自体に失敗しても直接接続へfall backしない
        return True
    configured_proxy = proxies.get("https") or proxies.get("all")
    if not configured_proxy:
        return False
    no_proxy_entries = [entry.strip() for entry in proxies.get("no", "").split(",")]
    bypasses_all = "*" in no_proxy_entries or all(
        host in no_proxy_entries for host in pinned_url.pinned_addresses
    )
    if bypasses_all:
        return False
    normalized = configured_proxy if "://" in configured_proxy else f"http://{configured_proxy}"
    try:
        scheme = urlsplit(normalized).scheme.lower()
    except ValueError:
        return True  # 不正なproxy指定でも直接接続へfallbackせず安全側に止める
    return scheme in {"http", "https"}


async def _post_with_verified_failover(
    client: httpx.AsyncClient,
    pinned_url: PinnedWebhookUrl,
    *,
    content: bytes,
    headers: dict[str, str],
    extensions: dict[str, str],
) -> httpx.Response:
    """検証済みアドレス群の中だけで、接続確立失敗時に次アドレスへfailoverする。

    ConnectError/ConnectTimeoutはリクエスト本文を送る前の失敗なので、次の
    検証済みアドレスへ送っても重複配信にはならない。HTTP応答やTLS後の送受信
    失敗ではfailoverしない。逐次failoverの接続待ちは全体で
    FAILOVER_CONNECT_BUDGET_SECONDSを超えないよう、残りbudgetを次のconnect
    timeoutへ引き継ぐ。
    """
    started_at = monotonic()
    last_connect_failure: httpx.ConnectError | httpx.ConnectTimeout | None = None
    last_index = len(pinned_url.connect_urls) - 1
    for index, connect_url in enumerate(pinned_url.connect_urls):
        remaining_connect_budget = FAILOVER_CONNECT_BUDGET_SECONDS - (monotonic() - started_at)
        if remaining_connect_budget <= 0:
            raise httpx.ConnectTimeout(
                "Webhook failover connect budget exhausted"
            ) from last_connect_failure
        timeout = httpx.Timeout(
            DELIVERY_TIMEOUT_SECONDS,
            connect=min(DELIVERY_TIMEOUT_SECONDS, remaining_connect_budget),
        )
        try:
            return await client.post(
                connect_url,
                content=content,
                headers=headers,
                extensions=extensions,
                timeout=timeout,
            )
        except (httpx.ConnectError, httpx.ConnectTimeout) as exc:
            last_connect_failure = exc
            if index == last_index:
                raise
            logger.info(
                "Webhook connect to verified address failed; trying next verified address"
            )
    raise RuntimeError("pinned webhook URL had no connect addresses")


async def resolve_and_check_safe(url: str, resolver: _WebhookResolver | None = None) -> str | None:
    """WebhookのURLがSSRF的に安全かを検証する（名前解決込み）。

    登録時・配信直前の双方で呼び出す。配信直前にも呼ぶのは、登録後に
    DNSの応答が変化する（DNSリバインディング）ことで安全なホスト名が
    後から内部アドレスへ差し替わるケースへの対策。resolver省略時は
    _default_resolver（実DNS）を使う。テストではresolver引数を渡すか、
    モジュールの_default_resolverをmonkeypatchすることで実ネットワークに
    依存せず検証できる。

    Returns:
        問題があれば理由文字列、なければNone。
    """
    reason, _ = await resolve_and_pin_safe_url(url, resolver=resolver)
    return reason


# --- 非同期サービス（DB/ネットワーク依存） ----------------------------------

async def create_endpoint(
    db: AsyncSession,
    tenant_id: UUID,
    url: str,
    secret: str,
    subscribed_events: list[str],
    company_id: UUID | None = None,
    description: str | None = None,
) -> WebhookEndpoint:
    """Webhook登録先を作成する。

    Raises:
        UnsafeWebhookUrlError: URLがSSRF的に危険（内部/予約アドレス等）な場合。
    """
    unsafe_reason = await resolve_and_check_safe(url)
    if unsafe_reason:
        raise UnsafeWebhookUrlError(unsafe_reason)
    endpoint = WebhookEndpoint(
        tenant_id=tenant_id,
        company_id=company_id,
        url=url,
        secret=secret,
        subscribed_events=subscribed_events or [],
        description=description,
        is_active=True,
    )
    db.add(endpoint)
    await db.commit()
    await db.refresh(endpoint)
    return endpoint


async def list_endpoints(
    db: AsyncSession,
    tenant_id: UUID,
    company_id: UUID | None = None,
    active_only: bool = False,
) -> list[WebhookEndpoint]:
    """テナントのWebhook登録先を一覧取得する。"""
    conditions = [WebhookEndpoint.tenant_id == tenant_id]
    if company_id is not None:
        conditions.append(WebhookEndpoint.company_id == company_id)
    if active_only:
        conditions.append(WebhookEndpoint.is_active == True)  # noqa: E712
    result = await db.execute(
        select(WebhookEndpoint).where(*conditions).order_by(WebhookEndpoint.created_at.desc())
    )
    return list(result.scalars().all())


async def get_endpoint(
    db: AsyncSession, endpoint_id: UUID, tenant_id: UUID
) -> WebhookEndpoint | None:
    """Webhook登録先を1件取得する（テナント境界を強制）。"""
    result = await db.execute(
        select(WebhookEndpoint).where(
            WebhookEndpoint.webhook_endpoint_id == endpoint_id,
            WebhookEndpoint.tenant_id == tenant_id,
        )
    )
    return result.scalar_one_or_none()


async def delete_endpoint(db: AsyncSession, endpoint_id: UUID, tenant_id: UUID) -> bool:
    """Webhook登録先を削除する。存在すればTrue。"""
    endpoint = await get_endpoint(db, endpoint_id, tenant_id)
    if endpoint is None:
        return False
    await db.delete(endpoint)
    await db.commit()
    return True


async def list_deliveries(
    db: AsyncSession,
    endpoint_id: UUID,
    status: str | None = None,
    limit: int = 50,
) -> list[WebhookDelivery]:
    """指定エンドポイントの配信履歴を取得する。"""
    conditions = [WebhookDelivery.webhook_endpoint_id == endpoint_id]
    if status is not None:
        conditions.append(WebhookDelivery.status == status)
    result = await db.execute(
        select(WebhookDelivery)
        .where(*conditions)
        .order_by(WebhookDelivery.created_at.desc())
        .limit(limit)
    )
    return list(result.scalars().all())


async def enqueue_event(
    db: AsyncSession,
    tenant_id: UUID,
    event_type: str,
    data: dict,
    company_id: UUID | None = None,
) -> list[WebhookDelivery]:
    """イベントを購読中のアクティブなエンドポイントへ配信キューへ投入する。

    一致するエンドポイントごとにpending状態のWebhookDeliveryを作成して返す。
    実際の送信はattempt_delivery/process_due_deliveriesが行う。
    """
    endpoints = await list_endpoints(db, tenant_id, active_only=True)
    now = datetime.now(UTC)
    event_id = str(uuid4())
    payload = build_event_payload(event_type, data, event_id, now.isoformat())

    created: list[WebhookDelivery] = []
    for endpoint in endpoints:
        if company_id is not None and endpoint.company_id not in (None, company_id):
            continue
        if not event_matches(endpoint.subscribed_events, event_type):
            continue
        delivery = WebhookDelivery(
            webhook_endpoint_id=endpoint.webhook_endpoint_id,
            event_type=event_type,
            payload=payload,
            status="pending",
            attempt_count=0,
            next_retry_at=now,
        )
        db.add(delivery)
        created.append(delivery)

    if created:
        await db.commit()
        for delivery in created:
            await db.refresh(delivery)
    return created


async def attempt_delivery(
    db: AsyncSession, delivery: WebhookDelivery, endpoint: WebhookEndpoint
) -> bool:
    """1件の配信を試行し、結果に応じて状態・再試行時刻を更新する。

    2xx応答で "delivered"、それ以外は試行回数を加算し、上限未満なら
    指数バックオフでnext_retry_atを設定、上限到達で "failed" とする。
    配信全体のdeadline（生成時刻＋DELIVERY_DEADLINE_SECONDS）を過ぎた配信は
    試行せず "failed" とし、次回再試行時刻がdeadlineを超える場合も
    再試行を積まず "failed" として確定する。
    """
    body = serialize_payload(delivery.payload)
    now = datetime.now(UTC)
    timestamp = int(now.timestamp())
    headers = {
        "Content-Type": "application/json",
        SIGNATURE_HEADER: sign_payload(endpoint.secret, body, timestamp),
        TIMESTAMP_HEADER: str(timestamp),
        EVENT_HEADER: delivery.event_type,
    }
    # 配信全体のdeadline判定: 生成からDELIVERY_DEADLINE_SECONDSを超えた配信は
    # 試行自体を行わずfailedとして確定する（ワーカー長時間停止後の古い配信や、
    # deadline超過後に再キューされた配信がここに該当する）。試行回数は加算しない。
    created_at = getattr(delivery, "created_at", None)
    if is_delivery_expired(created_at, now):
        delivery.status = "failed"
        delivery.next_retry_at = None
        delivery.last_error = (
            f"Delivery deadline exceeded ({DELIVERY_DEADLINE_SECONDS:g}s from creation)"
        )
        logger.warning(
            "Webhook delivery %s exceeded delivery deadline; marking failed",
            delivery.webhook_delivery_id,
        )
        await db.commit()
        await db.refresh(delivery)
        return False

    delivery.attempt_count += 1

    # 配信直前にもURL安全性を再検証する（DNSリバインディング対策。登録時チェックだけでは
    # 登録後にホスト名の解決結果が内部アドレスへ変化するケースを防げない）。
    # 名前解決には上限を設ける: リゾルバのハングで試行が無制限に伸びることを防ぐ。
    resolution_timed_out = False
    try:
        unsafe_reason, pinned_url = await asyncio.wait_for(
            resolve_and_pin_safe_url(endpoint.url),
            timeout=DELIVERY_RESOLUTION_TIMEOUT_SECONDS,
        )
    except TimeoutError:
        resolution_timed_out = True
        unsafe_reason, pinned_url = None, None
    block_reason = unsafe_reason or ("Invalid webhook URL" if pinned_url is None else None)
    if (
        block_reason is None
        and pinned_url is not None
        and pinned_url.sni_hostname is not None
        and is_unsupported_https_proxy_active(pinned_url)
    ):
        block_reason = "HTTPS webhook delivery through an HTTP CONNECT proxy is unsupported"

    if resolution_timed_out:
        # 名前解決のタイムアウトは一時的な失敗として通常の再試行対象にする。
        delivery.last_status_code = None
        delivery.last_error = (
            f"DNS resolution timed out after {DELIVERY_RESOLUTION_TIMEOUT_SECONDS:g}s"
        )
        logger.warning(
            "Webhook delivery %s DNS resolution timed out", delivery.webhook_delivery_id
        )
    elif block_reason is not None:
        delivery.last_status_code = None
        delivery.last_error = f"Blocked: {block_reason}"
        logger.warning(
            "Webhook delivery %s blocked (unsafe URL): %s", delivery.webhook_delivery_id, block_reason
        )
    else:
        if pinned_url is None:  # block_reasonが無い限り到達しない型上のガード
            raise RuntimeError("pinned webhook URL missing without a block reason")
        try:
            request_headers = {**headers, "Host": pinned_url.host_header}
            extensions = {}
            if pinned_url.sni_hostname is not None:
                extensions["sni_hostname"] = pinned_url.sni_hostname
            async with httpx.AsyncClient(timeout=DELIVERY_TIMEOUT_SECONDS, follow_redirects=False) as client:
                response = await _post_with_verified_failover(
                    client,
                    pinned_url,
                    content=body,
                    headers=request_headers,
                    extensions=extensions,
                )
            delivery.last_status_code = response.status_code
            if 200 <= response.status_code < 300:
                delivery.status = "delivered"
                delivery.delivered_at = now
                delivery.next_retry_at = None
                delivery.last_error = None
                await db.commit()
                await db.refresh(delivery)
                return True
            delivery.last_error = f"HTTP {response.status_code}"
        except Exception as e:  # noqa: BLE001 - 送信失敗は種別を問わず再試行対象
            delivery.last_status_code = None
            delivery.last_error = str(e)[:500]
            logger.warning("Webhook delivery %s failed: %s", delivery.webhook_delivery_id, e)

    if delivery.attempt_count >= delivery.max_attempts:
        delivery.status = "failed"
        delivery.next_retry_at = None
    else:
        backoff = compute_backoff_seconds(delivery.attempt_count)
        # 同時多発失敗時の再試行集中（thundering herd）を避けるため±20%のジッターを付与。
        jitter = random.uniform(0.8, 1.2)
        next_retry_at = now + timedelta(seconds=int(backoff * jitter))
        if is_delivery_expired(created_at, next_retry_at):
            # 次回再試行がdeadlineを超える場合は、実行されない再試行を積まず
            # その場でfailedとして確定する。
            delivery.status = "failed"
            delivery.next_retry_at = None
            if delivery.last_error:
                delivery.last_error = (
                    f"{delivery.last_error} (delivery deadline reached; no further retries)"
                )[:500]
            logger.info(
                "Webhook delivery %s reached delivery deadline; marking failed",
                delivery.webhook_delivery_id,
            )
        else:
            delivery.status = "pending"
            delivery.next_retry_at = next_retry_at
    await db.commit()
    await db.refresh(delivery)
    return False


async def process_due_deliveries(
    db: AsyncSession, limit: int = 50, tenant_id: UUID | None = None
) -> int:
    """再試行時刻を過ぎたpending配信を処理する。

    tenant_id指定時はそのテナントのエンドポイント宛ての配信のみを対象とする
    （テナント管理者が手動トリガーするAPI用。バックグラウンドワーカーは
    tenant_id未指定で全テナントを対象に呼び出す）。

    各配信は SELECT ... FOR UPDATE SKIP LOCKED で個別に確保してから送信する。
    これにより、同時に複数のワーカー/手動トリガーが実行されても同一配信が
    二重送信されない（確保できなかった配信は他の実行者が処理中とみなしスキップする）。

    Returns:
        送信を試行した件数。
    """
    now = datetime.now(UTC)
    id_query = (
        select(WebhookDelivery.webhook_delivery_id)
        .join(
            WebhookEndpoint,
            WebhookDelivery.webhook_endpoint_id == WebhookEndpoint.webhook_endpoint_id,
        )
        .where(
            WebhookDelivery.status == "pending",
            WebhookDelivery.next_retry_at <= now,
            WebhookEndpoint.is_active == True,  # noqa: E712
        )
    )
    if tenant_id is not None:
        id_query = id_query.where(WebhookEndpoint.tenant_id == tenant_id)
    id_query = id_query.order_by(WebhookDelivery.next_retry_at).limit(limit)

    due_ids = [row[0] for row in (await db.execute(id_query)).all()]

    processed = 0
    for delivery_id in due_ids:
        locked_result = await db.execute(
            select(WebhookDelivery)
            .where(
                WebhookDelivery.webhook_delivery_id == delivery_id,
                WebhookDelivery.status == "pending",
            )
            .with_for_update(skip_locked=True)
        )
        delivery = locked_result.scalar_one_or_none()
        if delivery is None:
            continue  # 他の実行者が既に確保済み、または状態が変化した

        endpoint_result = await db.execute(
            select(WebhookEndpoint).where(
                WebhookEndpoint.webhook_endpoint_id == delivery.webhook_endpoint_id
            )
        )
        endpoint = endpoint_result.scalar_one_or_none()
        if endpoint is None or not endpoint.is_active:
            continue
        await attempt_delivery(db, delivery, endpoint)
        processed += 1
    return processed


async def replay_delivery(
    db: AsyncSession, delivery_id: UUID, tenant_id: UUID
) -> WebhookDelivery | None:
    """失敗（DLQ相当）または保留中の配信を再キューする。

    次回のprocess_due_deliveriesで再送されるよう、状態をpendingへ戻し試行回数と
    エラーをリセットする。テナント境界はエンドポイント経由で強制する。
    """
    result = await db.execute(
        select(WebhookDelivery)
        .join(
            WebhookEndpoint,
            WebhookDelivery.webhook_endpoint_id == WebhookEndpoint.webhook_endpoint_id,
        )
        .where(
            WebhookDelivery.webhook_delivery_id == delivery_id,
            WebhookEndpoint.tenant_id == tenant_id,
        )
    )
    delivery = result.scalar_one_or_none()
    if delivery is None or delivery.status == "delivered":
        # 配信済み(delivered)は再キュー対象外（顧客側への重複配信を防ぐ）。
        return None
    delivery.status = "pending"
    delivery.attempt_count = 0
    delivery.next_retry_at = datetime.now(UTC)
    delivery.last_error = None
    delivery.last_status_code = None
    await db.commit()
    await db.refresh(delivery)
    return delivery
