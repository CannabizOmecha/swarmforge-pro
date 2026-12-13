"""One ASGI middleware that every HTTP request passes through.

In order, it:
1. gives the request an id (echoed in the X-Request-ID header and in errors),
2. applies per-client and whole-instance rate limits,
3. rejects request bodies over the size limit,
4. adds security headers to every response,
5. turns any unhandled exception into a plain JSON 500 with no internals,
6. writes one structured access-log line.

The access line carries `client_bucket` (the rate-limit key) and `peer_bucket`
(the address uvicorn reports) as short keyed hashes, plus `forwarded_hops`
(how many X-Forwarded-For entries arrived). The hash key is random per process
and never stored, so the log shows whether two requests share a rate-limit
bucket without recording anyone's IP address.
"""

from __future__ import annotations

import hashlib
import hmac
import ipaddress
import json
import logging
import math
import re
import secrets
import time
import uuid
from typing import Any, Awaitable, Callable

from .ratelimit import TokenBucketLimiter

logger = logging.getLogger("swarmforge.http")

_BUCKET_KEY = secrets.token_bytes(32)  # per process; IPs cannot be recovered from the log


def bucket_id(value: str) -> str:
    """Short keyed hash: equal inputs give equal ids within one process, nothing more."""
    return hmac.new(_BUCKET_KEY, value.encode("utf-8", "replace"), hashlib.sha256).hexdigest()[:12]


def forwarded_hop_count(scope: Scope) -> int:
    count = 0
    for name, value in scope.get("headers", []):
        if name == b"x-forwarded-for":
            count += sum(1 for part in value.split(b",") if part.strip())
    return count

Scope = dict[str, Any]
Message = dict[str, Any]
Receive = Callable[[], Awaitable[Message]]
Send = Callable[[Message], Awaitable[None]]
ASGIApp = Callable[[Scope, Receive, Send], Awaitable[None]]

_REQUEST_ID_OK = re.compile(r"[A-Za-z0-9._-]{1,64}")
_EXEMPT_FROM_RATE_LIMIT = {"/healthz", "/healthz/", "/readyz", "/readyz/"}

SECURITY_HEADERS: list[tuple[bytes, bytes]] = [
    (b"x-content-type-options", b"nosniff"),
    (b"x-frame-options", b"DENY"),
    (b"referrer-policy", b"no-referrer"),
    (b"permissions-policy", b"camera=(), microphone=(), geolocation=()"),
    (b"cross-origin-opener-policy", b"same-origin"),
]
# Strict CSP for the app's own pages. The interactive /docs page loads its
# assets from a CDN, so it gets a slightly wider policy.
CSP_DEFAULT = (
    b"default-src 'self'; script-src 'self'; style-src 'self'; img-src 'self' data:; "
    b"connect-src 'self'; object-src 'none'; frame-ancestors 'none'; base-uri 'none'; form-action 'self'"
)
CSP_DOCS = (
    b"default-src 'self'; script-src 'self' 'unsafe-inline' https://cdn.jsdelivr.net; "
    b"style-src 'self' 'unsafe-inline' https://cdn.jsdelivr.net; "
    b"img-src 'self' data: https://fastapi.tiangolo.com; object-src 'none'; frame-ancestors 'none'; base-uri 'none'; form-action 'self'"
)


def _normalize_ip(value: str) -> str:
    """Group IPv6 clients by /64, since one user typically controls a whole /64."""
    ip = ipaddress.ip_address(value)
    if isinstance(ip, ipaddress.IPv6Address):
        if ip.ipv4_mapped is not None:
            return str(ip.ipv4_mapped)
        return str(ipaddress.ip_network(f"{ip}/64", strict=False))
    return str(ip)


def client_key(scope: Scope, trusted_proxy_hops: int = 0) -> str:
    """Use the socket peer unless a known reverse-proxy chain is configured.

    Forwarded headers are untrusted by default. When trust is configured,
    read every X-Forwarded-For line as one list, select the client address at
    the trusted boundary and validate it. IPv6 clients are grouped per /64.
    """
    client = scope.get("client")
    try:
        fallback = _normalize_ip(str(client[0])) if client else "unknown"
    except ValueError:
        fallback = str(client[0])
    if trusted_proxy_hops < 1:
        return fallback
    parts: list[str] = []
    for name, value in scope.get("headers", []):
        if name == b"x-forwarded-for":
            parts.extend(p.strip() for p in value.decode("latin-1").split(",") if p.strip())
    index = len(parts) - trusted_proxy_hops
    if not parts or index < 0:
        return fallback
    try:
        return _normalize_ip(parts[index])
    except ValueError:
        return fallback


def error_body(status: int, code: str, message: str, request_id: str) -> bytes:
    return json.dumps(
        {"error": {"status": status, "code": code, "message": message, "request_id": request_id}}
    ).encode()


class GuardMiddleware:
    def __init__(
        self,
        app: ASGIApp,
        *,
        per_client: TokenBucketLimiter,
        global_limiter: TokenBucketLimiter | None,
        max_body_bytes: int,
        trusted_proxy_hops: int = 0,
    ) -> None:
        self.app = app
        self.per_client = per_client
        self.global_limiter = global_limiter
        self.max_body_bytes = max_body_bytes
        self.trusted_proxy_hops = trusted_proxy_hops

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] != "http":
            await self.app(scope, receive, send)
            return

        started = time.perf_counter()
        path: str = scope.get("path", "")
        headers = dict(scope.get("headers", []))
        incoming_id = headers.get(b"x-request-id", b"").decode("latin-1")
        request_id = incoming_id if _REQUEST_ID_OK.fullmatch(incoming_id) else uuid.uuid4().hex
        scope.setdefault("state", {})["request_id"] = request_id
        status_holder = {"status": 500, "started": False}
        csp = CSP_DOCS if path in ("/docs", "/redoc") else CSP_DEFAULT
        forwarded_proto = next((v for k, v in scope.get("headers", []) if k == b"x-forwarded-proto"), b"")
        secure_transport = scope.get("scheme") == "https" or (
            self.trusted_proxy_hops > 0 and forwarded_proto.split(b",")[-1].strip().lower() == b"https"
        )

        guard_responded = False
        rate_key = client_key(scope, self.trusted_proxy_hops)
        peer = scope.get("client")

        async def send_wrapper(message: Message) -> None:
            if guard_responded:
                return  # the guard already answered (e.g. 413); drop the app's late reply
            if message["type"] == "http.response.start":
                status_holder["status"] = message["status"]
                status_holder["started"] = True
                existing = [(k, v) for k, v in message.get("headers", [])
                            if k.lower() not in {h for h, _ in SECURITY_HEADERS}
                            and k.lower() not in (b"x-request-id", b"content-security-policy")]
                security = SECURITY_HEADERS + (
                    [(b"strict-transport-security", b"max-age=31536000")]
                    if secure_transport else []
                )
                message["headers"] = existing + security + [
                    (b"content-security-policy", csp),
                    (b"x-request-id", request_id.encode()),
                ]
            await send(message)

        async def respond(status: int, code: str, msg: str, extra: list[tuple[bytes, bytes]] = ()) -> None:
            body = error_body(status, code, msg, request_id)
            await send_wrapper({
                "type": "http.response.start",
                "status": status,
                "headers": [(b"content-type", b"application/json"),
                            (b"content-length", str(len(body)).encode()), *extra],
            })
            await send_wrapper({"type": "http.response.body", "body": body})

        try:
            # 2. Rate limits (health checks are exempt so Render never sees a false failure).
            if path not in _EXEMPT_FROM_RATE_LIMIT:
                ok, wait = self.per_client.allow(rate_key)
                if ok and self.global_limiter is not None:
                    ok, wait = self.global_limiter.allow("*")
                if not ok:
                    retry = str(max(1, math.ceil(wait))).encode()
                    await respond(429, "rate_limited", "Too many requests. Try again shortly.",
                                  [(b"retry-after", retry)])
                    return

            # 3. Body size: refuse early on Content-Length, and count streamed bytes too.
            declared = headers.get(b"content-length")
            if declared is not None:
                try:
                    size = int(declared)
                    if size < 0:
                        raise ValueError
                    too_big = size > self.max_body_bytes
                except ValueError:
                    await respond(400, "bad_request", "Invalid Content-Length header.")
                    return
                if too_big:
                    await respond(413, "payload_too_large",
                                  f"Request body is over {self.max_body_bytes} bytes.")
                    return

            received = 0

            async def receive_wrapper() -> Message:
                nonlocal received, guard_responded
                message = await receive()
                if message["type"] == "http.request":
                    received += len(message.get("body", b""))
                    if received > self.max_body_bytes:
                        # Answer 413 ourselves, then tell the app the client left,
                        # so it stops reading and nothing else is sent.
                        if not status_holder["started"]:
                            await respond(413, "payload_too_large",
                                          f"Request body is over {self.max_body_bytes} bytes.")
                        guard_responded = True
                        return {"type": "http.disconnect"}
                return message

            await self.app(scope, receive_wrapper, send_wrapper)
        except Exception:  # 5. Never leak internals to the caller.
            logger.exception("unhandled error", extra={"request_id": request_id, "path": path})
            if not status_holder["started"] and not guard_responded:
                await respond(500, "internal_error", "Something went wrong on our side.")
        finally:
            logger.info(
                "request",
                extra={
                    "request_id": request_id,
                    "method": scope.get("method"),
                    "path": path,
                    "status": status_holder["status"],
                    "duration_ms": round((time.perf_counter() - started) * 1000, 2),
                    "client_bucket": bucket_id(rate_key),
                    "peer_bucket": bucket_id(client_key({"client": peer})) if peer else None,
                    "forwarded_hops": forwarded_hop_count(scope),
                },
            )
