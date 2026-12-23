"""Brokers: Motilal and HKKR. Each broker's data lives in its own database with the same collections, so
every import, calculation and report works the same way for both. Login (users, refresh tokens) stays in
the Motilal database (MONGODB_DATABASE) and is shared.

The browser sends the broker in the ``X-Broker`` header (default MOTILAL); ``BrokerMiddleware`` makes it
the current broker for the request and ``broker_database()`` names its database."""

import json
from contextvars import ContextVar

from .config import HKKR_DATABASE, MONGODB_DATABASE

BROKERS = {
    "MOTILAL": {"label": "Motilal", "database": MONGODB_DATABASE},
    "HKKR": {"label": "HKKR", "database": HKKR_DATABASE},
}
DEFAULT_BROKER = "MOTILAL"
HEADER = b"x-broker"

_current = ContextVar("broker", default=DEFAULT_BROKER)


def current_broker():
    return _current.get()


def broker_database(broker=None):
    return BROKERS[broker or _current.get()]["database"]


def broker_list():
    return [{"value": key, "label": item["label"]} for key, item in BROKERS.items()]


class BrokerMiddleware:
    """Plain ASGI middleware (so the value reaches the endpoint, also when it runs in the thread pool)."""

    def __init__(self, app):
        self.app = app

    async def __call__(self, scope, receive, send):
        if scope["type"] != "http":
            await self.app(scope, receive, send)
            return
        raw = dict(scope.get("headers") or []).get(HEADER, b"").decode("latin-1").strip().upper()
        broker = raw or DEFAULT_BROKER
        if broker not in BROKERS:
            body = json.dumps({"detail": f"Unknown broker {raw!r}; use one of {', '.join(BROKERS)}."}).encode()
            await send({"type": "http.response.start", "status": 400,
                        "headers": [(b"content-type", b"application/json"), (b"content-length", str(len(body)).encode())]})
            await send({"type": "http.response.body", "body": body})
            return
        token = _current.set(broker)
        try:
            await self.app(scope, receive, send)
        finally:
            _current.reset(token)
