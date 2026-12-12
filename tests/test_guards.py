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

    def chunks():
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
    from fastapi.testclient import TestClient
    secure = TestClient(client.app, base_url="https://testserver")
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
