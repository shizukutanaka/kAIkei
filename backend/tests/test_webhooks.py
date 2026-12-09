
import asyncio
import socket
from datetime import UTC, datetime, timedelta
from types import SimpleNamespace

from app.services import webhook_service
from app.services.webhook_service import (
    BACKOFF_MAX_SECONDS,
    DELIVERY_DEADLINE_SECONDS,
    DELIVERY_RESOLUTION_TIMEOUT_SECONDS,
    DELIVERY_TIMEOUT_SECONDS,
    build_event_payload,
    compute_backoff_seconds,
    env_proxy_configured,
    event_matches,
    is_delivery_expired,
    is_unsafe_ip,
    resolve_and_check_safe,
    resolve_and_pin_safe_url,
    serialize_payload,
    sign_payload,
    validate_webhook_url_scheme,
    verify_signature,
)


class TestSigning:
    def test_sign_is_deterministic_and_prefixed(self):
        body = b'{"a":1}'
        sig1 = sign_payload("secret", body)
        sig2 = sign_payload("secret", body)
        assert sig1 == sig2
        assert sig1.startswith("sha256=")

    def test_different_secret_changes_signature(self):
        body = b'{"a":1}'
        assert sign_payload("secret-a", body) != sign_payload("secret-b", body)

    def test_verify_signature_roundtrip(self):
        body = serialize_payload({"event": "test", "n": 1})
        sig = sign_payload("s3cr3t!!", body)
        assert verify_signature("s3cr3t!!", body, sig) is True

    def test_verify_signature_rejects_tampered(self):
        body = serialize_payload({"amount": 100})
        sig = sign_payload("s3cr3t!!", body)
        tampered = serialize_payload({"amount": 999})
        assert verify_signature("s3cr3t!!", tampered, sig) is False

    def test_verify_signature_rejects_empty(self):
        body = serialize_payload({"x": 1})
        assert verify_signature("s3cr3t!!", body, "") is False


class TestSerializePayload:
    def test_key_order_is_deterministic(self):
        a = serialize_payload({"b": 2, "a": 1})
        b = serialize_payload({"a": 1, "b": 2})
        assert a == b

    def test_japanese_not_escaped(self):
        body = serialize_payload({"title": "現金売上"})
        assert "現金売上".encode() in body


class TestBackoff:
    def test_exponential_growth(self):
        assert compute_backoff_seconds(1) == 60
        assert compute_backoff_seconds(2) == 120
        assert compute_backoff_seconds(3) == 240
        assert compute_backoff_seconds(4) == 480
        assert compute_backoff_seconds(5) == 960

    def test_capped_at_max(self):
        assert compute_backoff_seconds(20) == BACKOFF_MAX_SECONDS

    def test_zero_or_negative_treated_as_first_attempt(self):
        assert compute_backoff_seconds(0) == 60
        assert compute_backoff_seconds(-3) == 60


class TestEventMatches:
    def test_wildcard_matches_everything(self):
        assert event_matches(["*"], "notification.approval") is True
        assert event_matches(["*"], "journal.posted") is True

    def test_exact_match(self):
        assert event_matches(["journal.posted"], "journal.posted") is True
        assert event_matches(["journal.posted"], "journal.voided") is False

    def test_prefix_wildcard(self):
        assert event_matches(["notification.*"], "notification.approval") is True
        assert event_matches(["notification.*"], "notification.ai") is True
        assert event_matches(["notification.*"], "journal.posted") is False

    def test_empty_subscription_matches_nothing(self):
        assert event_matches([], "notification.approval") is False
        assert event_matches(None, "notification.approval") is False

    def test_multiple_patterns(self):
        subs = ["journal.posted", "notification.*"]
        assert event_matches(subs, "journal.posted") is True
        assert event_matches(subs, "notification.tax") is True
        assert event_matches(subs, "payroll.run") is False


class TestBuildEventPayload:
    def test_structure(self):
        payload = build_event_payload(
            "notification.approval",
            {"title": "承認依頼"},
            event_id="evt-1",
            occurred_at="2026-07-08T00:00:00+00:00",
        )
        assert payload["event_id"] == "evt-1"
        assert payload["event_type"] == "notification.approval"
        assert payload["occurred_at"] == "2026-07-08T00:00:00+00:00"
        assert payload["data"]["title"] == "承認依頼"

class TestTimestampedSigning:
    """リプレイ防止（タイムスタンプ込み署名）のテスト。"""

    def test_timestamp_changes_signature(self):
        body = serialize_payload({"a": 1})
        assert sign_payload("s", body) != sign_payload("s", body, 1700000000)
        assert sign_payload("s", body, 1700000000) != sign_payload("s", body, 1700000001)

    def test_verify_within_window(self):
        body = serialize_payload({"a": 1})
        ts = 1700000000
        sig = sign_payload("s", body, ts)
        assert verify_signature("s", body, sig, timestamp=ts, now=ts + 200) is True

    def test_verify_rejects_expired(self):
        body = serialize_payload({"a": 1})
        ts = 1700000000
        sig = sign_payload("s", body, ts)
        assert verify_signature("s", body, sig, timestamp=ts, now=ts + 301) is False

    def test_verify_rejects_future_timestamp(self):
        body = serialize_payload({"a": 1})
        now = 1700000000
        ts = now + 301
        sig = sign_payload("s", body, ts)
        assert verify_signature("s", body, sig, timestamp=ts, now=now) is False

    def test_verify_rejects_mismatched_timestamp(self):
        body = serialize_payload({"a": 1})
        ts = 1700000000
        sig = sign_payload("s", body, ts)
        # ウィンドウ内でもタイムスタンプが署名と食い違えば拒否される
        assert verify_signature("s", body, sig, timestamp=ts + 1, now=ts + 2) is False


class TestIsUnsafeIp:
    def test_public_ip_is_safe(self):
        assert is_unsafe_ip("8.8.8.8") is False
        assert is_unsafe_ip("1.1.1.1") is False

    def test_private_ranges_unsafe(self):
        assert is_unsafe_ip("10.0.0.1") is True
        assert is_unsafe_ip("192.168.1.1") is True
        assert is_unsafe_ip("172.16.0.1") is True

    def test_loopback_unsafe(self):
        assert is_unsafe_ip("127.0.0.1") is True
        assert is_unsafe_ip("::1") is True

    def test_cloud_metadata_ip_unsafe(self):
        # 169.254.169.254 はAWS/GCP/Azure等のインスタンスメタデータエンドポイント
        assert is_unsafe_ip("169.254.169.254") is True

    def test_unspecified_and_multicast_unsafe(self):
        assert is_unsafe_ip("0.0.0.0") is True
        assert is_unsafe_ip("224.0.0.1") is True

    def test_unparseable_treated_as_unsafe(self):
        assert is_unsafe_ip("not-an-ip") is True

    def test_cgnat_shared_address_space_unsafe(self):
        assert is_unsafe_ip("100.64.0.1") is True
        assert is_unsafe_ip("100.127.255.254") is True
        assert is_unsafe_ip("100.128.0.1") is False

    def test_ipv6_site_local_unsafe(self):
        # fec0::/10 はRFC 3879で廃止された旧サイトローカル。
        # Pythonのis_private/is_globalでは公開扱いされるため明示判定の回帰テスト。
        assert is_unsafe_ip("fec0::1") is True
        assert is_unsafe_ip("fec0::ffff") is True
        assert is_unsafe_ip("2001:4860:4860::8888") is False

    def test_ipv6_documentation_prefix_unsafe(self):
        # 3fff::/20 はRFC 9637の文書用プレフィックス。
        # Pythonのis_private/is_globalでは公開扱いされるため明示判定の回帰テスト。
        assert is_unsafe_ip("3fff::1") is True
        assert is_unsafe_ip("3fff:0fff:ffff:ffff:ffff:ffff:ffff:ffff") is True
        assert is_unsafe_ip("3fff:1000::") is False

    def test_ipv6_orchidv2_prefix_unsafe(self):
        # 2001:20::/28 はRFC 7343のORCHIDv2ホスト識別子空間。
        # Pythonのis_private/is_globalでは公開扱いされるため明示判定の回帰テスト。
        assert is_unsafe_ip("2001:20::") is True
        assert is_unsafe_ip("2001:20::1") is True
        assert is_unsafe_ip("2001:2f:ffff:ffff:ffff:ffff:ffff:ffff") is True
        assert is_unsafe_ip("2001:4860:4860::8888") is False

    def test_ipv6_dets_prefix_unsafe(self):
        # 2001:30::/28 はRFC 9374のDETs（Drone Remote ID Protocol Entity Tags） prefix。
        # non-routableな識別子アドレスであり、Pythonのis_private/is_globalでは公開扱いされるため
        # 明示判定の回帰テスト。
        assert is_unsafe_ip("2001:30::") is True
        assert is_unsafe_ip("2001:30::1") is True
        assert is_unsafe_ip("2001:3f:ffff:ffff:ffff:ffff:ffff:ffff") is True
        assert is_unsafe_ip("2001:40::") is True  # 直外だが2001::/23側の既存判定で unsafe
        assert is_unsafe_ip("2001:200::") is False  # 2001::/23の外側にあるAPNIC割当側の公開制御値
        assert is_unsafe_ip("2001:4860:4860::8888") is False

    def test_ipv4_special_service_anycast_ranges_unsafe(self):
        # IANA special-purpose registry上の anycast/service infrastructure prefix。
        # Pythonのis_private/is_globalでは公開扱いされるため明示判定の回帰テスト。
        # AS112-v4 (RFC 7535): 先頭・BLACKHOLE anycast・末端と、直外の公開制御値。
        assert is_unsafe_ip("192.31.196.0") is True
        assert is_unsafe_ip("192.31.196.1") is True
        assert is_unsafe_ip("192.31.196.255") is True
        assert is_unsafe_ip("192.31.195.255") is False
        assert is_unsafe_ip("192.31.197.0") is False

        # Direct Delegation AS112 Service (RFC 7534): 同じAS112 anycast DNS sink infrastructure。
        assert is_unsafe_ip("192.175.48.0") is True
        assert is_unsafe_ip("192.175.48.1") is True
        assert is_unsafe_ip("192.175.48.255") is True
        assert is_unsafe_ip("192.175.47.255") is False
        assert is_unsafe_ip("192.175.49.0") is False

        # AMT (RFC 7450): relay discovery addressは .1、残りはfuture use reserved。
        assert is_unsafe_ip("192.52.193.0") is True
        assert is_unsafe_ip("192.52.193.1") is True
        assert is_unsafe_ip("192.52.193.255") is True
        assert is_unsafe_ip("192.52.192.255") is False
        assert is_unsafe_ip("192.52.194.0") is False

        # Deprecated 6to4 relay anycast (RFC 7526): /24 は standards actionなしに再割当不可。
        assert is_unsafe_ip("192.88.99.0") is True
        assert is_unsafe_ip("192.88.99.1") is True
        assert is_unsafe_ip("192.88.99.2") is True  # 6a44-relay anycastも同じ/24内
        assert is_unsafe_ip("192.88.99.255") is True
        assert is_unsafe_ip("192.88.98.255") is False
        assert is_unsafe_ip("192.88.100.0") is False

    def test_single_address_ipv4_service_anycast_unsafe(self):
        # PCP/TURN discovery の well-known anycast single address (RFC 7723/RFC 8155)。
        # 直近の192.0.0.8/.11は既存の192.0.0.0/24側判定で unsafe なため、
        # 公開制御値はspecial-purpose /24の外側の192.0.1.xを使う。
        assert is_unsafe_ip("192.0.0.9") is True
        assert is_unsafe_ip("192.0.0.10") is True
        assert is_unsafe_ip("192.0.0.8") is True  # 直外だが192.0.0.0/24側の既存判定で unsafe
        assert is_unsafe_ip("192.0.0.11") is True  # 同上
        assert is_unsafe_ip("192.0.1.0") is False
        assert is_unsafe_ip("192.0.1.1") is False

    def test_ipv6_special_service_anycast_ranges_unsafe(self):
        # PCP/TURN discovery の well-known anycast single address (RFC 7723/RFC 8155)。
        assert is_unsafe_ip("2001:1::1") is True
        assert is_unsafe_ip("2001:1::2") is True

        # AMT (RFC 7450): relay discovery addressは ::1、残りはfuture use reserved。
        assert is_unsafe_ip("2001:3::") is True
        assert is_unsafe_ip("2001:3::1") is True
        assert is_unsafe_ip("2001:3:ffff:ffff:ffff:ffff:ffff") is True

        # AS112-v6 (RFC 7535): BLACKHOLE anycast service prefix。
        assert is_unsafe_ip("2001:4:112::") is True
        assert is_unsafe_ip("2001:4:112::1") is True
        assert is_unsafe_ip("2001:4:112:ffff:ffff:ffff:ffff:ffff") is True

        # Direct Delegation AS112 Service (RFC 7534): 直外は公開制御値として使える。
        assert is_unsafe_ip("2620:4f:8000::") is True
        assert is_unsafe_ip("2620:4f:8000::1") is True
        assert is_unsafe_ip("2620:4f:8000:ffff:ffff:ffff:ffff:ffff") is True
        assert is_unsafe_ip("2620:4f:7fff:ffff:ffff:ffff:ffff:ffff") is False
        assert is_unsafe_ip("2620:4f:8001::") is False

        # これらの直外は2001::/23内で既存判定により unsafe になるため、公開制御値は
        # /23外のAPNIC割当側を使う。
        assert is_unsafe_ip("2001:200::") is False
        assert is_unsafe_ip("2001:4860:4860::8888") is False


class TestValidateWebhookUrlScheme:
    def test_http_and_https_allowed(self):
        assert validate_webhook_url_scheme("https://example.com/hook") is None
        assert validate_webhook_url_scheme("http://example.com/hook") is None

    def test_other_schemes_rejected(self):
        assert validate_webhook_url_scheme("file:///etc/passwd") is not None
        assert validate_webhook_url_scheme("ftp://example.com") is not None
        assert validate_webhook_url_scheme("gopher://example.com") is not None

    def test_missing_hostname_rejected(self):
        assert validate_webhook_url_scheme("https:///path") is not None


class _FakeResolver:
    """asyncio getaddrinfo互換の戻り値形状を模したフェイク名前解決。"""

    def __init__(self, addresses: list[str]):
        self._addresses = addresses

    async def __call__(self, hostname, port):
        return [(2, 1, 6, "", (addr, port)) for addr in self._addresses]


class TestResolveAndCheckSafe:
    async def test_public_address_allowed(self):
        resolver = _FakeResolver(["8.8.8.8"])
        assert await resolve_and_check_safe("https://example.com/hook", resolver=resolver) is None

    async def test_private_address_blocked(self):
        resolver = _FakeResolver(["10.0.0.5"])
        reason = await resolve_and_check_safe("https://internal.example/hook", resolver=resolver)
        assert reason is not None and "10.0.0.5" in reason

    async def test_metadata_address_blocked(self):
        resolver = _FakeResolver(["169.254.169.254"])
        reason = await resolve_and_check_safe("http://169.254.169.254/latest/meta-data/", resolver=resolver)
        assert reason is not None

    async def test_mixed_addresses_blocked_if_any_unsafe(self):
        # DNSラウンドロビンで複数アドレスが返る場合、1つでも危険なら拒否する
        resolver = _FakeResolver(["8.8.8.8", "127.0.0.1"])
        assert await resolve_and_check_safe("https://example.com/hook", resolver=resolver) is not None

    async def test_bad_scheme_rejected_without_resolving(self):
        called = False

        async def resolver(hostname, port):
            nonlocal called
            called = True
            return []

        reason = await resolve_and_check_safe("ftp://example.com", resolver=resolver)
        assert reason is not None
        assert called is False  # スキーム不正の時点で名前解決を試みない

    async def test_unresolvable_hostname_blocked(self):
        async def resolver(hostname, port):
            raise OSError("name resolution failed")

        reason = await resolve_and_check_safe("https://does-not-exist.invalid/hook", resolver=resolver)
        assert reason is not None

    async def test_empty_resolution_blocked(self):
        async def resolver(hostname, port):
            return []

        reason = await resolve_and_check_safe("https://example.com/hook", resolver=resolver)
        assert reason is not None


class TestResolveAndPinSafeUrl:
    async def test_ipv4_pin_preserves_host_header_port_and_sni(self):
        reason, pinned = await resolve_and_pin_safe_url(
            "https://example.com:8443/hook?q=1", resolver=_FakeResolver(["8.8.8.8"])
        )
        assert reason is None
        assert pinned is not None
        assert pinned.connect_url == "https://8.8.8.8:8443/hook?q=1"
        assert pinned.host_header == "example.com:8443"
        assert pinned.sni_hostname == "example.com"

    async def test_ipv6_pin_is_bracketed_in_connect_url(self):
        reason, pinned = await resolve_and_pin_safe_url(
            "https://example.com/hook", resolver=_FakeResolver(["2001:4860:4860::8888"])
        )
        assert reason is None
        assert pinned is not None
        assert pinned.connect_url == "https://[2001:4860:4860::8888]/hook"
        assert pinned.host_header == "example.com"
        assert pinned.sni_hostname == "example.com"

    async def test_unsafe_resolution_returns_no_pin(self):
        reason, pinned = await resolve_and_pin_safe_url(
            "https://example.com/hook", resolver=_FakeResolver(["127.0.0.1"])
        )
        assert reason is not None
        assert pinned is None

    async def test_multi_address_resolution_preserves_all_verified_pins_in_order(self):
        reason, pinned = await resolve_and_pin_safe_url(
            "https://example.com:8443/hook", resolver=_FakeResolver(["8.8.8.8", "1.1.1.1", "8.8.8.8"])
        )
        assert reason is None
        assert pinned is not None
        assert pinned.connect_urls == (
            "https://8.8.8.8:8443/hook",
            "https://1.1.1.1:8443/hook",
        )
        assert pinned.connect_url == "https://8.8.8.8:8443/hook"
        assert pinned.pinned_addresses == ("8.8.8.8", "1.1.1.1")


class _FakeDeliveryDB:
    async def commit(self):
        pass

    async def refresh(self, obj):
        pass


def _delivery_probe_objects(url: str):
    delivery = SimpleNamespace(
        webhook_delivery_id="probe-delivery",
        payload={"probe": True},
        event_type="probe.event",
        attempt_count=0,
        max_attempts=1,
        last_status_code=None,
        last_error=None,
        status="pending",
        delivered_at=None,
        next_retry_at=None,
    )
    endpoint = SimpleNamespace(url=url, secret="probe-secret")
    return delivery, endpoint


def _patch_public_resolver(monkeypatch, address="8.8.8.8"):
    async def resolver(hostname, port):
        return [(socket.AF_INET, socket.SOCK_STREAM, 6, "", (address, port))]

    monkeypatch.setattr(webhook_service, "_default_resolver", resolver)


def _clear_proxy_env(monkeypatch):
    for key in (
        "HTTP_PROXY", "HTTPS_PROXY", "ALL_PROXY", "NO_PROXY",
        "http_proxy", "https_proxy", "all_proxy", "no_proxy",
    ):
        monkeypatch.delenv(key, raising=False)


class TestPinnedDelivery:
    async def test_attempt_delivery_posts_to_pinned_url_with_original_host_and_sni(self, monkeypatch):
        _clear_proxy_env(monkeypatch)
        _patch_public_resolver(monkeypatch)
        posted = {}
        client_kwargs = {}

        class _CaptureClient:
            def __init__(self, *args, **kwargs):
                client_kwargs.update(kwargs)

            async def __aenter__(self):
                return self

            async def __aexit__(self, *args):
                return False

            async def post(self, *args, **kwargs):
                posted["args"] = args
                posted["kwargs"] = kwargs
                return SimpleNamespace(status_code=200)

        monkeypatch.setattr(webhook_service.httpx, "AsyncClient", _CaptureClient)
        delivery, endpoint = _delivery_probe_objects("https://example.com:8443/hook?q=1")

        ok = await webhook_service.attempt_delivery(_FakeDeliveryDB(), delivery, endpoint)

        assert ok is True
        assert posted["args"] == ("https://8.8.8.8:8443/hook?q=1",)
        assert posted["kwargs"]["headers"]["Host"] == "example.com:8443"
        assert posted["kwargs"]["extensions"] == {"sni_hostname": "example.com"}
        assert client_kwargs["follow_redirects"] is False

    async def test_connect_failure_fails_over_only_within_verified_addresses(self, monkeypatch):
        _clear_proxy_env(monkeypatch)

        async def resolver(hostname, port):
            return [
                (socket.AF_INET, socket.SOCK_STREAM, 6, "", ("8.8.8.8", port)),
                (socket.AF_INET, socket.SOCK_STREAM, 6, "", ("1.1.1.1", port)),
            ]

        monkeypatch.setattr(webhook_service, "_default_resolver", resolver)
        posted = []

        class _FailFirstClient:
            def __init__(self, *args, **kwargs):
                pass

            async def __aenter__(self):
                return self

            async def __aexit__(self, *args):
                return False

            async def post(self, *args, **kwargs):
                posted.append((args, kwargs))
                if len(posted) == 1:
                    raise webhook_service.httpx.ConnectError("connect refused")
                return SimpleNamespace(status_code=200)

        monkeypatch.setattr(webhook_service.httpx, "AsyncClient", _FailFirstClient)
        delivery, endpoint = _delivery_probe_objects("https://example.com:8443/hook?q=1")

        ok = await webhook_service.attempt_delivery(_FakeDeliveryDB(), delivery, endpoint)

        assert ok is True
        assert delivery.status == "delivered"
        assert [call[0][0] for call in posted] == [
            "https://8.8.8.8:8443/hook?q=1",
            "https://1.1.1.1:8443/hook?q=1",
        ]
        assert all(call[1]["headers"]["Host"] == "example.com:8443" for call in posted)
        assert all(call[1]["extensions"] == {"sni_hostname": "example.com"} for call in posted)

    async def test_connect_timeouts_share_total_failover_budget(self, monkeypatch):
        _clear_proxy_env(monkeypatch)

        async def resolver(hostname, port):
            return [
                (socket.AF_INET, socket.SOCK_STREAM, 6, "", ("8.8.8.8", port)),
                (socket.AF_INET, socket.SOCK_STREAM, 6, "", ("1.1.1.1", port)),
                (socket.AF_INET, socket.SOCK_STREAM, 6, "", ("9.9.9.9", port)),
            ]

        monkeypatch.setattr(webhook_service, "_default_resolver", resolver)
        clock = [0.0]
        monkeypatch.setattr(webhook_service, "monotonic", lambda: clock[0])
        posted = []
        connect_timeouts = []

        class _ConnectTimeoutClient:
            def __init__(self, *args, **kwargs):
                pass

            async def __aenter__(self):
                return self

            async def __aexit__(self, *args):
                return False

            async def post(self, *args, **kwargs):
                posted.append(args[0])
                connect_timeouts.append(kwargs["timeout"].connect)
                clock[0] += 6.0 if len(posted) == 1 else 4.0
                raise webhook_service.httpx.ConnectTimeout("connect timed out")

        monkeypatch.setattr(webhook_service.httpx, "AsyncClient", _ConnectTimeoutClient)
        delivery, endpoint = _delivery_probe_objects("https://example.com/hook")

        ok = await webhook_service.attempt_delivery(_FakeDeliveryDB(), delivery, endpoint)

        assert ok is False
        assert posted == [
            "https://8.8.8.8/hook",
            "https://1.1.1.1/hook",
        ]
        assert connect_timeouts == [10.0, 4.0]
        assert "failover connect budget exhausted" in delivery.last_error

    async def test_fast_connect_failures_can_use_all_verified_addresses(self, monkeypatch):
        _clear_proxy_env(monkeypatch)

        async def resolver(hostname, port):
            return [
                (socket.AF_INET, socket.SOCK_STREAM, 6, "", ("8.8.8.8", port)),
                (socket.AF_INET, socket.SOCK_STREAM, 6, "", ("1.1.1.1", port)),
                (socket.AF_INET, socket.SOCK_STREAM, 6, "", ("9.9.9.9", port)),
            ]

        monkeypatch.setattr(webhook_service, "_default_resolver", resolver)
        clock = [0.0]
        monkeypatch.setattr(webhook_service, "monotonic", lambda: clock[0])
        posted = []
        connect_timeouts = []

        class _FastFailureClient:
            def __init__(self, *args, **kwargs):
                pass

            async def __aenter__(self):
                return self

            async def __aexit__(self, *args):
                return False

            async def post(self, *args, **kwargs):
                posted.append(args[0])
                connect_timeouts.append(kwargs["timeout"].connect)
                raise webhook_service.httpx.ConnectError("connect refused")

        monkeypatch.setattr(webhook_service.httpx, "AsyncClient", _FastFailureClient)
        delivery, endpoint = _delivery_probe_objects("https://example.com/hook")

        ok = await webhook_service.attempt_delivery(_FakeDeliveryDB(), delivery, endpoint)

        assert ok is False
        assert posted == [
            "https://8.8.8.8/hook",
            "https://1.1.1.1/hook",
            "https://9.9.9.9/hook",
        ]
        assert connect_timeouts == [10.0, 10.0, 10.0]

    async def test_http_error_response_does_not_fail_over_to_next_address(self, monkeypatch):
        _clear_proxy_env(monkeypatch)

        async def resolver(hostname, port):
            return [
                (socket.AF_INET, socket.SOCK_STREAM, 6, "", ("8.8.8.8", port)),
                (socket.AF_INET, socket.SOCK_STREAM, 6, "", ("1.1.1.1", port)),
            ]

        monkeypatch.setattr(webhook_service, "_default_resolver", resolver)
        posted = []

        class _StatusClient:
            def __init__(self, *args, **kwargs):
                pass

            async def __aenter__(self):
                return self

            async def __aexit__(self, *args):
                return False

            async def post(self, *args, **kwargs):
                posted.append(args[0])
                return SimpleNamespace(status_code=500)

        monkeypatch.setattr(webhook_service.httpx, "AsyncClient", _StatusClient)
        delivery, endpoint = _delivery_probe_objects("https://example.com/hook")

        ok = await webhook_service.attempt_delivery(_FakeDeliveryDB(), delivery, endpoint)

        assert ok is False
        assert posted == ["https://8.8.8.8/hook"]
        assert delivery.last_status_code == 500

    async def test_https_delivery_ignores_proxy_env_and_connects_directly(self, monkeypatch, caplog):
        """proxy設定がある環境でも、HTTPS配信はプロキシを経由せず検証済みアドレスへ直接接続する。

        従来はHTTP CONNECT経由ではトンネル後のTLS名検証が壊れるためfail-closedで
        遮断していたが、仕様を「proxy設定は無視し直接接続のみ」へ統一した
        （env_proxy_configuredのdocstring参照）。遮断ではなく直接配信されることと、
        クライアントがtrust_env=Falseで作られること、警告ログが出ることを固定する。
        """
        import logging

        _clear_proxy_env(monkeypatch)
        monkeypatch.setenv("HTTPS_PROXY", "http://proxy.invalid:3128")
        _patch_public_resolver(monkeypatch)
        posted = {}
        client_kwargs = {}

        class _CaptureClient:
            def __init__(self, *args, **kwargs):
                client_kwargs.update(kwargs)

            async def __aenter__(self):
                return self

            async def __aexit__(self, *args):
                return False

            async def post(self, *args, **kwargs):
                posted["args"] = args
                posted["kwargs"] = kwargs
                return SimpleNamespace(status_code=200)

        monkeypatch.setattr(webhook_service.httpx, "AsyncClient", _CaptureClient)
        delivery, endpoint = _delivery_probe_objects("https://example.com/hook")

        with caplog.at_level(logging.WARNING, logger="app.services.webhook_service"):
            ok = await webhook_service.attempt_delivery(_FakeDeliveryDB(), delivery, endpoint)

        assert ok is True
        assert client_kwargs["trust_env"] is False
        assert posted["args"] == ("https://8.8.8.8/hook",)
        assert posted["kwargs"]["extensions"] == {"sni_hostname": "example.com"}
        assert "ignored for webhook delivery" in caplog.text

    def test_env_proxy_configured_detects_proxy_settings(self, monkeypatch):
        _clear_proxy_env(monkeypatch)
        assert env_proxy_configured() is False
        monkeypatch.setenv("HTTPS_PROXY", "http://proxy.invalid:3128")
        assert env_proxy_configured() is True

    def test_env_proxy_configured_ignores_no_proxy_only(self, monkeypatch):
        _clear_proxy_env(monkeypatch)
        monkeypatch.setenv("NO_PROXY", "example.com")
        assert env_proxy_configured() is False

    async def test_http_delivery_with_proxy_env_reaches_receiver_directly(self, monkeypatch):
        """HTTP_PROXY設定時でも、実HTTP配信はプロキシを経由せず受信側へ直接届く。

        プロキシ側サーバーへの接続が1件も発生しないことと、受信側へ
        元のHostヘッダーで届くことの両方を実ソケットで固定する。
        trust_envが既定（True）へ戻るとプロキシへ接続しに行き、接続先
        ガードで失敗するため、このテストが落ちて気付ける。
        """
        import anyio._core._sockets as anyio_sockets
        from anyio._backends._asyncio import AsyncIOBackend

        _clear_proxy_env(monkeypatch)
        received = {}

        async def handle(reader, writer):
            header_bytes = await reader.readuntil(b"\r\n\r\n")
            headers = {}
            for line in header_bytes.decode("latin1").split("\r\n")[1:]:
                if line:
                    name, value = line.split(":", 1)
                    headers[name.lower()] = value.strip()
            body = await reader.readexactly(int(headers["content-length"]))
            received["headers"] = headers
            received["body"] = body
            writer.write(b"HTTP/1.1 200 OK\r\nContent-Length: 0\r\nConnection: close\r\n\r\n")
            await writer.drain()
            writer.close()
            await writer.wait_closed()

        server = await asyncio.start_server(handle, "127.0.0.1", 0)
        port = server.sockets[0].getsockname()[1]

        proxy_hits = []

        async def proxy_handle(reader, writer):
            proxy_hits.append(await reader.readline())
            writer.close()

        proxy_server = await asyncio.start_server(proxy_handle, "127.0.0.1", 0)
        proxy_port = proxy_server.sockets[0].getsockname()[1]
        monkeypatch.setenv("HTTP_PROXY", f"http://127.0.0.1:{proxy_port}")

        _patch_public_resolver(monkeypatch)

        async def unexpected_connect_resolver(host, port_arg, *args, **kwargs):
            raise AssertionError("pinned delivery must not resolve at connect time")

        monkeypatch.setattr(anyio_sockets, "getaddrinfo", unexpected_connect_resolver)

        real_connect_tcp = AsyncIOBackend.connect_tcp

        async def redirect_only_pinned_target_to_local(cls, host, port_arg, local_address=None):
            if host != "8.8.8.8":
                raise OSError(f"unexpected connect target: {host}")
            return await real_connect_tcp("127.0.0.1", port_arg, local_address=local_address)

        monkeypatch.setattr(AsyncIOBackend, "connect_tcp", classmethod(redirect_only_pinned_target_to_local))
        delivery, endpoint = _delivery_probe_objects(f"http://example.com:{port}/hook")

        try:
            ok = await webhook_service.attempt_delivery(_FakeDeliveryDB(), delivery, endpoint)
        finally:
            server.close()
            await server.wait_closed()
            proxy_server.close()
            await proxy_server.wait_closed()

        assert ok is True
        assert delivery.status == "delivered"
        assert proxy_hits == []
        assert received["headers"]["host"] == f"example.com:{port}"
        assert received["body"] == serialize_payload({"probe": True})

    async def test_https_delivery_with_proxy_and_no_proxy_env_still_delivers_directly(self, monkeypatch):
        # proxy/NO_PROXYの組み合わせによらず直接配信される（直接接続のみの仕様）。
        _clear_proxy_env(monkeypatch)
        monkeypatch.setenv("HTTPS_PROXY", "http://proxy.invalid:3128")
        monkeypatch.setenv("NO_PROXY", "8.8.8.8")
        _patch_public_resolver(monkeypatch)
        posted = []

        class _CaptureClient:
            def __init__(self, *args, **kwargs):
                pass

            async def __aenter__(self):
                return self

            async def __aexit__(self, *args):
                return False

            async def post(self, *args, **kwargs):
                posted.append(args[0])
                return SimpleNamespace(status_code=200)

        monkeypatch.setattr(webhook_service.httpx, "AsyncClient", _CaptureClient)
        delivery, endpoint = _delivery_probe_objects("https://example.com/hook")

        ok = await webhook_service.attempt_delivery(_FakeDeliveryDB(), delivery, endpoint)

        assert ok is True
        assert posted == ["https://8.8.8.8/hook"]

    async def test_normal_http_delivery_reaches_receiver_with_original_host(self, monkeypatch):
        """正当な配信経路では、ピン留め後も実HTTP配信と元Hostヘッダーが維持される。"""
        import anyio._core._sockets as anyio_sockets
        from anyio._backends._asyncio import AsyncIOBackend

        _clear_proxy_env(monkeypatch)

        received = {}

        async def handle(reader, writer):
            header_bytes = await reader.readuntil(b"\r\n\r\n")
            headers = {}
            for line in header_bytes.decode("latin1").split("\r\n")[1:]:
                if line:
                    name, value = line.split(":", 1)
                    headers[name.lower()] = value.strip()
            body = await reader.readexactly(int(headers["content-length"]))
            received["headers"] = headers
            received["body"] = body
            writer.write(b"HTTP/1.1 200 OK\r\nContent-Length: 0\r\nConnection: close\r\n\r\n")
            await writer.drain()
            writer.close()
            await writer.wait_closed()

        server = await asyncio.start_server(handle, "127.0.0.1", 0)
        port = server.sockets[0].getsockname()[1]

        _patch_public_resolver(monkeypatch)

        connect_resolution_calls = []

        async def unexpected_connect_resolver(host, port_arg, *args, **kwargs):
            connect_resolution_calls.append((host, port_arg))
            return [(socket.AF_INET, socket.SOCK_STREAM, 6, "", ("127.0.0.1", port_arg))]

        monkeypatch.setattr(anyio_sockets, "getaddrinfo", unexpected_connect_resolver)

        real_connect_tcp = AsyncIOBackend.connect_tcp

        async def redirect_only_pinned_target_to_local(cls, host, port_arg, local_address=None):
            if host != "8.8.8.8":
                raise OSError(f"unexpected connect target: {host}")
            return await real_connect_tcp("127.0.0.1", port_arg, local_address=local_address)

        monkeypatch.setattr(AsyncIOBackend, "connect_tcp", classmethod(redirect_only_pinned_target_to_local))
        delivery, endpoint = _delivery_probe_objects(f"http://example.com:{port}/hook")

        try:
            ok = await webhook_service.attempt_delivery(_FakeDeliveryDB(), delivery, endpoint)
        finally:
            server.close()
            await server.wait_closed()

        assert ok is True
        assert delivery.status == "delivered"
        assert connect_resolution_calls == []
        assert received["headers"]["host"] == f"example.com:{port}"
        assert received["headers"]["x-kaikei-event"] == "probe.event"
        assert received["body"] == serialize_payload({"probe": True})

    async def test_real_http_delivery_fails_over_to_second_verified_address(self, monkeypatch):
        """最初の検証済みアドレスが接続不能でも、2番目の検証済みアドレスで実HTTP配信できる。"""
        import anyio._core._sockets as anyio_sockets
        from anyio._backends._asyncio import AsyncIOBackend

        _clear_proxy_env(monkeypatch)
        received = 0

        async def handle(reader, writer):
            nonlocal received
            header_bytes = await reader.readuntil(b"\r\n\r\n")
            headers = {}
            for line in header_bytes.decode("latin1").split("\r\n")[1:]:
                if line:
                    name, value = line.split(":", 1)
                    headers[name.lower()] = value.strip()
            await reader.readexactly(int(headers["content-length"]))
            received += 1
            writer.write(b"HTTP/1.1 200 OK\r\nContent-Length: 0\r\nConnection: close\r\n\r\n")
            await writer.drain()
            writer.close()
            await writer.wait_closed()

        server = await asyncio.start_server(handle, "127.0.0.1", 0)
        port = server.sockets[0].getsockname()[1]

        async def resolver(hostname, port_arg):
            return [
                (socket.AF_INET, socket.SOCK_STREAM, 6, "", ("8.8.8.8", port_arg)),
                (socket.AF_INET, socket.SOCK_STREAM, 6, "", ("1.1.1.1", port_arg)),
            ]

        monkeypatch.setattr(webhook_service, "_default_resolver", resolver)

        async def unexpected_connect_resolver(host, port_arg, *args, **kwargs):
            raise AssertionError("pinned delivery must not resolve at connect time")

        monkeypatch.setattr(anyio_sockets, "getaddrinfo", unexpected_connect_resolver)

        real_connect_tcp = AsyncIOBackend.connect_tcp
        connect_targets = []

        async def fail_first_then_redirect_second(cls, host, port_arg, local_address=None):
            connect_targets.append(host)
            if host == "8.8.8.8":
                raise OSError("first verified address is unreachable in probe")
            if host != "1.1.1.1":
                raise OSError(f"unexpected connect target: {host}")
            return await real_connect_tcp("127.0.0.1", port_arg, local_address=local_address)

        monkeypatch.setattr(AsyncIOBackend, "connect_tcp", classmethod(fail_first_then_redirect_second))
        delivery, endpoint = _delivery_probe_objects(f"http://example.com:{port}/hook")

        try:
            ok = await webhook_service.attempt_delivery(_FakeDeliveryDB(), delivery, endpoint)
        finally:
            server.close()
            await server.wait_closed()

        assert ok is True
        assert delivery.status == "delivered"
        assert connect_targets == ["8.8.8.8", "1.1.1.1"]
        assert received == 1

    async def test_attempt_delivery_does_not_reresolve_hostname_at_connect_time(self, monkeypatch):
        """検査時の安全な解決結果へ接続し、接続時の危険な再解決を使わない。"""
        import anyio._core._sockets as anyio_sockets
        from anyio._backends._asyncio import AsyncIOBackend

        _clear_proxy_env(monkeypatch)
        _patch_public_resolver(monkeypatch)

        connect_resolution_calls = []

        async def dangerous_connect_resolver(host, port, *args, **kwargs):
            connect_resolution_calls.append((host, port))
            return [(socket.AF_INET, socket.SOCK_STREAM, 6, "", ("127.0.0.1", port))]

        monkeypatch.setattr(anyio_sockets, "getaddrinfo", dangerous_connect_resolver)

        connect_targets = []

        async def stop_before_network(cls, host, port, local_address=None):
            connect_targets.append((host, port))
            raise OSError("test stops before network access")

        monkeypatch.setattr(AsyncIOBackend, "connect_tcp", classmethod(stop_before_network))
        delivery, endpoint = _delivery_probe_objects("http://rebinding.example:18080/hook")

        ok = await webhook_service.attempt_delivery(_FakeDeliveryDB(), delivery, endpoint)

        assert ok is False
        assert connect_targets == [("8.8.8.8", 18080)]
        assert connect_resolution_calls == []


class TestDeliveryDeadline:
    """配信全体のwall-clock deadline（生成時刻＋DELIVERY_DEADLINE_SECONDS）。

    時刻は固定値か「現在時刻からの相対オフセット」で与え、実時間で待つ
    テストは入れない。名前解決タイムアウトは上限0秒＋完了しないリゾルバで
    即座に打ち切られる形で再現する。
    """

    def test_not_expired_before_deadline(self):
        created = datetime(2026, 1, 1, tzinfo=UTC)
        just_before = created + timedelta(seconds=DELIVERY_DEADLINE_SECONDS - 1)
        assert is_delivery_expired(created, just_before) is False

    def test_expired_at_and_after_deadline(self):
        created = datetime(2026, 1, 1, tzinfo=UTC)
        at_deadline = created + timedelta(seconds=DELIVERY_DEADLINE_SECONDS)
        assert is_delivery_expired(created, at_deadline) is True
        assert is_delivery_expired(created, at_deadline + timedelta(hours=1)) is True

    def test_unknown_creation_time_never_expires(self):
        assert is_delivery_expired(None, datetime(2026, 1, 1, tzinfo=UTC)) is False

    def test_naive_creation_time_treated_as_utc(self):
        created = datetime(2026, 1, 1)  # タイムゾーンなしはUTCとして解釈する
        after = datetime(2026, 1, 2, tzinfo=UTC)
        assert is_delivery_expired(created, after) is True

    def test_default_schedule_fits_within_deadline(self):
        # 既定スケジュール（max_attempts=5）が最悪ケース（ジッター最大・
        # 名前解決とリクエストが毎回上限まで消費）でもdeadline内に収まり、
        # deadlineが正当な再試行を切り捨てないことを数値で固定する。
        worst_wait = sum(compute_backoff_seconds(a) * 1.2 for a in range(1, 5))
        worst_attempt = DELIVERY_RESOLUTION_TIMEOUT_SECONDS + DELIVERY_TIMEOUT_SECONDS
        worst_total = worst_wait + 5 * worst_attempt
        assert worst_total < DELIVERY_DEADLINE_SECONDS
        assert 2 * worst_total <= DELIVERY_DEADLINE_SECONDS

    async def test_expired_delivery_fails_without_attempting(self, monkeypatch):
        _clear_proxy_env(monkeypatch)

        async def forbidden_resolver(hostname, port):
            raise AssertionError("expired delivery must not resolve or send")

        monkeypatch.setattr(webhook_service, "_default_resolver", forbidden_resolver)
        delivery, endpoint = _delivery_probe_objects("https://example.com/hook")
        delivery.max_attempts = 5
        delivery.created_at = datetime.now(UTC) - timedelta(
            seconds=DELIVERY_DEADLINE_SECONDS + 60
        )

        ok = await webhook_service.attempt_delivery(_FakeDeliveryDB(), delivery, endpoint)

        assert ok is False
        assert delivery.status == "failed"
        assert delivery.next_retry_at is None
        assert delivery.attempt_count == 0  # 試行していないので加算されない
        assert "deadline" in delivery.last_error

    async def test_retry_beyond_deadline_fails_immediately(self, monkeypatch):
        _clear_proxy_env(monkeypatch)
        _patch_public_resolver(monkeypatch)

        class _ServerErrorClient:
            def __init__(self, *args, **kwargs):
                pass

            async def __aenter__(self):
                return self

            async def __aexit__(self, *args):
                return False

            async def post(self, *args, **kwargs):
                return SimpleNamespace(status_code=500)

        monkeypatch.setattr(webhook_service.httpx, "AsyncClient", _ServerErrorClient)
        delivery, endpoint = _delivery_probe_objects("https://example.com/hook")
        delivery.max_attempts = 5
        # 残り30秒では最短のバックオフ（60秒×0.8=48秒）でも次回がdeadlineを超える。
        delivery.created_at = datetime.now(UTC) - timedelta(
            seconds=DELIVERY_DEADLINE_SECONDS - 30
        )

        ok = await webhook_service.attempt_delivery(_FakeDeliveryDB(), delivery, endpoint)

        assert ok is False
        assert delivery.status == "failed"
        assert delivery.next_retry_at is None
        assert "HTTP 500" in delivery.last_error
        assert "deadline" in delivery.last_error

    async def test_retry_within_deadline_stays_pending(self, monkeypatch):
        _clear_proxy_env(monkeypatch)
        _patch_public_resolver(monkeypatch)

        class _ServerErrorClient:
            def __init__(self, *args, **kwargs):
                pass

            async def __aenter__(self):
                return self

            async def __aexit__(self, *args):
                return False

            async def post(self, *args, **kwargs):
                return SimpleNamespace(status_code=500)

        monkeypatch.setattr(webhook_service.httpx, "AsyncClient", _ServerErrorClient)
        delivery, endpoint = _delivery_probe_objects("https://example.com/hook")
        delivery.max_attempts = 5
        delivery.created_at = datetime.now(UTC)

        ok = await webhook_service.attempt_delivery(_FakeDeliveryDB(), delivery, endpoint)

        assert ok is False
        assert delivery.status == "pending"
        assert delivery.next_retry_at is not None
        assert delivery.last_error == "HTTP 500"

    async def test_resolution_timeout_is_retryable_failure(self, monkeypatch):
        _clear_proxy_env(monkeypatch)

        async def hanging_resolver(hostname, port):
            await asyncio.sleep(3600)

        monkeypatch.setattr(webhook_service, "_default_resolver", hanging_resolver)
        # 上限0秒で即座に打ち切る（実時間では待たない）。
        monkeypatch.setattr(webhook_service, "DELIVERY_RESOLUTION_TIMEOUT_SECONDS", 0.0)
        delivery, endpoint = _delivery_probe_objects("https://example.com/hook")
        delivery.max_attempts = 5
        delivery.created_at = datetime.now(UTC)

        ok = await webhook_service.attempt_delivery(_FakeDeliveryDB(), delivery, endpoint)

        assert ok is False
        assert delivery.status == "pending"  # 一時的失敗として再試行対象
        assert delivery.next_retry_at is not None
        assert delivery.attempt_count == 1
        assert "DNS resolution timed out" in delivery.last_error

    async def test_fresh_delivery_with_created_at_delivers(self, monkeypatch):
        _clear_proxy_env(monkeypatch)
        _patch_public_resolver(monkeypatch)

        class _OkClient:
            def __init__(self, *args, **kwargs):
                pass

            async def __aenter__(self):
                return self

            async def __aexit__(self, *args):
                return False

            async def post(self, *args, **kwargs):
                return SimpleNamespace(status_code=200)

        monkeypatch.setattr(webhook_service.httpx, "AsyncClient", _OkClient)
        delivery, endpoint = _delivery_probe_objects("https://example.com/hook")
        delivery.created_at = datetime.now(UTC)

        ok = await webhook_service.attempt_delivery(_FakeDeliveryDB(), delivery, endpoint)

        assert ok is True
        assert delivery.status == "delivered"
