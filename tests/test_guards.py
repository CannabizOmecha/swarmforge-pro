import logging

from fastapi import APIRouter

from swarmforge.middleware import client_key
from swarmforge.ratelimit import TokenBucketLimiter
from tests.conftest import make_client


def test_security_headers_on_every_response(client):
    for path in ["/", "/healthz", "/dashboard", "/nope"]:
        h = client.get(path).headers
        assert h["x-content-type-options"] == "nosniff"
        assert h["x-frame-options"] == "DENY"
        assert "default-src 'self'" in h["content-security-policy"]
        assert "frame-ancestors 'none'" in h["content-security-policy"]
        assert "strict-transport-security" not in h  # HTTP must not advertise HSTS
        assert h["x-request-id"]


def test_request_id_is_echoed_when_safe(client):
    r = client.get("/", headers={"X-Request-ID": "abc-123"})
    assert r.headers["x-request-id"] == "abc-123"


def test_request_id_is_replaced_when_unsafe(client):
    r = client.get("/", headers={"X-Request-ID": "bad id\nwith newline" * 5})
    assert r.headers["x-request-id"] != "bad id"
    assert len(r.headers["x-request-id"]) == 32


def test_rate_limit_returns_429_with_retry_after():
    c = make_client(rate_limit_per_minute="3")
    codes = [c.get("/").status_code for _ in range(5)]
    assert codes[:3] == [200, 200, 200] and codes[3:] == [429, 429]
    r = c.get("/")
    assert r.json()["error"]["code"] == "rate_limited"
    assert int(r.headers["retry-after"]) >= 1


def test_health_checks_are_never_rate_limited():
    c = make_client(rate_limit_per_minute="1")
    c.get("/")
    assert all(c.get("/healthz").status_code == 200 for _ in range(20))


def test_global_limit_applies_across_clients():
    c = make_client(rate_limit_per_minute="100", global_rate_limit_per_minute="2", trusted_proxy_hops="1")
    codes = [c.get("/", headers={"X-Forwarded-For": f"10.0.0.{i}"}).status_code for i in range(3)]
    assert codes == [200, 200, 429]


def test_oversized_body_rejected_by_header():
    c = make_client(max_body_bytes="1024", api_key="k" * 40)
    r = c.post("/deploy", content=b"x" * 2000,
               headers={"X-API-Key": "k" * 40, "Content-Type": "application/json"})
    assert r.status_code == 413 and r.json()["error"]["code"] == "payload_too_large"


def test_oversized_streamed_body_rejected():
    c = make_client(max_body_bytes="1024", api_key="k" * 40)

    async def chunks():
        for _ in range(4):
            yield b"x" * 600

    r = c.post("/deploy", content=chunks(),
               headers={"X-API-Key": "k" * 40, "Content-Type": "application/json"})
    assert r.status_code == 413


def test_unhandled_error_hides_internals(caplog):
    c = make_client()
    router = APIRouter()

    @router.get("/boom")
    def boom():
        raise RuntimeError("secret internal detail")

    c.app.include_router(router)
    with caplog.at_level(logging.ERROR, logger="swarmforge.http"):
        r = c.get("/boom")
    assert r.status_code == 500
    assert "secret internal detail" not in r.text
    assert r.json()["error"]["code"] == "internal_error"
    assert r.headers["x-content-type-options"] == "nosniff"


def test_client_key_ignores_untrusted_forwarded_headers():
    scope = {"headers": [(b"x-forwarded-for", b"1.1.1.1, 2.2.2.2")], "client": ("9.9.9.9", 1)}
    assert client_key(scope) == "9.9.9.9"


def test_client_key_uses_only_configured_and_validated_proxy_chain():
    scope = {"headers": [(b"x-forwarded-for", b"1.1.1.1, 2.2.2.2")], "client": ("9.9.9.9", 1)}
    assert client_key(scope, trusted_proxy_hops=1) == "2.2.2.2"
    assert client_key(scope, trusted_proxy_hops=2) == "1.1.1.1"
    bad = {"headers": [(b"x-forwarded-for", b"attacker-value")], "client": ("9.9.9.9", 1)}
    assert client_key(bad, trusted_proxy_hops=1) == "9.9.9.9"


def test_hsts_only_sent_for_secure_transport(client):
    from tests.conftest import SyncASGIClient
    secure = SyncASGIClient(client.app, base_url="https://testserver")
    assert "strict-transport-security" in secure.get("/").headers
    assert "strict-transport-security" not in client.get("/").headers


def test_token_bucket_refills_over_time():
    now = [0.0]
    limiter = TokenBucketLimiter(per_minute=60, clock=lambda: now[0])
    for _ in range(60):
        assert limiter.allow("a")[0]
    allowed, wait = limiter.allow("a")
    assert not allowed and 0 < wait <= 1.0
    now[0] += 1.0
    assert limiter.allow("a")[0]


def test_token_bucket_memory_is_bounded():
    limiter = TokenBucketLimiter(per_minute=5, max_keys=10)
    for i in range(100):
        limiter.allow(f"client-{i}")
    assert len(limiter._buckets) == 10


def test_cors_only_for_listed_origins():
    c = make_client(allowed_origins="https://ok.example")
    ok = c.get("/", headers={"Origin": "https://ok.example"})
    bad = c.get("/", headers={"Origin": "https://evil.example"})
    assert ok.headers.get("access-control-allow-origin") == "https://ok.example"
    assert "access-control-allow-origin" not in bad.headers



def test_json_formatter_omits_unapproved_sensitive_fields():
    import json
    import logging

    from swarmforge.logs import JsonFormatter

    record = logging.LogRecord("test", logging.INFO, __file__, 1, "safe event", (), None)
    record.request_id = "req-123"
    record.authorization = "Bearer do-not-log-this"
    record.api_key = "super-secret"
    rendered = JsonFormatter().format(record)
    payload = json.loads(rendered)
    assert payload["request_id"] == "req-123"
    assert "authorization" not in payload and "api_key" not in payload
    assert "do-not-log-this" not in rendered and "super-secret" not in rendered


# ---- fixes from the independent review (Dec 12) -----------------------------

def test_global_limit_is_off_by_default():
    c = make_client(rate_limit_per_minute="100")
    codes = [c.get("/", headers={"X-Forwarded-For": f"10.0.1.{i}"}).status_code for i in range(50)]
    assert set(codes) == {200}


def test_all_forwarded_for_lines_are_read_as_one_list():
    scope = {"headers": [(b"x-forwarded-for", b"6.6.6.6"), (b"x-forwarded-for", b"2.2.2.2")],
             "client": ("9.9.9.9", 1)}
    assert client_key(scope, trusted_proxy_hops=1) == "2.2.2.2"
    assert client_key(scope) == "9.9.9.9"  # forwarded headers ignored by default


def test_ipv6_clients_share_one_bucket_per_64():
    a = {"headers": [(b"x-forwarded-for", b"2001:db8:1:2::1")], "client": None}
    b = {"headers": [(b"x-forwarded-for", b"2001:db8:1:2:ffff::9")], "client": None}
    other = {"headers": [(b"x-forwarded-for", b"2001:db8:1:3::1")], "client": None}
    assert client_key(a, 1) == client_key(b, 1) == "2001:db8:1:2::/64"
    assert client_key(other, 1) != client_key(a, 1)
    mapped = {"headers": [(b"x-forwarded-for", b"::ffff:1.2.3.4")], "client": None}
    assert client_key(mapped, 1) == "1.2.3.4"
    assert client_key({"headers": [], "client": ("2001:db8:9:9::5", 1)}) == "2001:db8:9:9::/64"


def test_request_id_with_trailing_newline_is_not_accepted():
    from swarmforge.middleware import _REQUEST_ID_OK
    assert _REQUEST_ID_OK.fullmatch("abc-123")
    assert _REQUEST_ID_OK.fullmatch("abc\n") is None


def test_negative_content_length_is_rejected():
    import asyncio

    from swarmforge.middleware import GuardMiddleware

    called = []

    async def inner(scope, receive, send):
        called.append(True)

    mw = GuardMiddleware(inner, per_client=TokenBucketLimiter(100), global_limiter=None,
                         max_body_bytes=1024)
    sent = []

    async def receive():
        return {"type": "http.request", "body": b"", "more_body": False}

    async def send(message):
        sent.append(message)

    scope = {"type": "http", "method": "POST", "path": "/deploy",
             "headers": [(b"content-length", b"-5")], "client": ("1.1.1.1", 1)}
    asyncio.run(mw(scope, receive, send))
    assert not called and sent[0]["status"] == 400


def test_head_works_on_health_routes(client):
    assert client.head("/healthz").status_code == 200
    assert client.head("/readyz").status_code == 200


def test_access_log_shows_rate_limit_buckets_without_ip_addresses():
    import json as _json

    from swarmforge.logs import JsonFormatter
    from swarmforge.middleware import bucket_id, forwarded_hop_count

    records: list[logging.LogRecord] = []

    class Keep(logging.Handler):
        def emit(self, record):
            records.append(record)

    c = make_client(trusted_proxy_hops="1")
    handler = Keep(level=logging.INFO)
    http_logger = logging.getLogger("swarmforge.http")
    http_logger.addHandler(handler)
    try:
        c.get("/", headers={"X-Forwarded-For": "203.0.113.7, 198.51.100.9"})
        c.get("/", headers={"X-Forwarded-For": "203.0.113.8"})
    finally:
        http_logger.removeHandler(handler)
    lines = [_json.loads(JsonFormatter().format(r)) for r in records if r.getMessage() == "request"]
    first, second = lines[-2], lines[-1]
    assert first["forwarded_hops"] == 2 and second["forwarded_hops"] == 1
    assert first["client_bucket"] == bucket_id("198.51.100.9")  # trusted boundary = last entry
    assert first["client_bucket"] != second["client_bucket"]
    rendered = " ".join(_json.dumps(x) for x in lines)
    assert "203.0.113" not in rendered and "198.51.100" not in rendered
    assert forwarded_hop_count({"headers": [(b"x-forwarded-for", b" , ")]}) == 0


def test_peer_bucket_matches_client_bucket_without_a_proxy():
    from swarmforge.middleware import bucket_id

    for peer in ("203.0.113.7", "2001:db8:1:2::1", "::ffff:203.0.113.7"):
        assert bucket_id(client_key({"client": (peer, 1)})) == bucket_id(
            client_key({"headers": [], "client": (peer, 1)}))
