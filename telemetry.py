"""Queue completed Langfuse OTLP spans on disk until the server accepts them."""

import base64
import hashlib
import json
import os
import secrets
import sqlite3
import sys
import tempfile
import time
import uuid
from contextlib import contextmanager, nullcontext
from pathlib import Path
from urllib.error import HTTPError, URLError
from urllib.parse import urlsplit
from urllib.request import HTTPRedirectHandler, Request, build_opener

TRACE_KEYS = ("LANGFUSE_BASE_URL", "LANGFUSE_PUBLIC_KEY", "LANGFUSE_SECRET_KEY")


def tracing_token():
    marker = Path.home() / ".config/prompt-review/tracing.enabled"
    try:
        return str(uuid.UUID(marker.read_text().strip()))
    except (OSError, ValueError):
        return None


def credentials():
    config = Path.home() / ".config/prompt-review/langfuse.json"
    settings = json.loads(config.read_text()) if config.exists() else os.environ
    if not all(settings.get(key) for key in TRACE_KEYS):
        raise ValueError("Set the three Langfuse settings before enabling tracing.")
    return tuple(settings[key] for key in TRACE_KEYS)


def set_tracing(mode):
    marker = Path.home() / ".config/prompt-review/tracing.enabled"
    if mode == "off":
        marker.unlink(missing_ok=True)
    elif mode == "on" and not tracing_token():
        credentials()
        marker.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
        with tempfile.NamedTemporaryFile(
            mode="w", dir=marker.parent, delete=False
        ) as tmp:
            tmp.write(str(uuid.uuid4()))
        os.replace(tmp.name, marker)
    return "on" if tracing_token() else "off"


class Untraced:
    trace_id = None

    def observation(self, *args):
        return nullcontext({})


def attr(key, value):
    return {"key": key, "value": {"stringValue": str(value)}}


class NoRedirect(HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return None


class Journal:
    def __init__(self, base, public_key, secret_key, directory, *, consent=None):
        self.consent = consent
        url = urlsplit(base)
        if (
            url.scheme not in ("http", "https")
            or not url.hostname
            or url.username
            or url.password
            or url.query
            or url.fragment
        ):
            raise ValueError("Set LANGFUSE_BASE_URL to your Langfuse server URL.")
        self.endpoint = base.rstrip("/") + "/api/public/otel/v1/traces"
        self.auth = base64.b64encode(f"{public_key}:{secret_key}".encode()).decode()
        # Keep queued records bound to the original destination and project.
        target = hashlib.sha256(f"{self.endpoint}|{public_key}".encode()).hexdigest()[
            :24
        ]
        directory.mkdir(parents=True, exist_ok=True, mode=0o700)
        path = directory / f"{target}.sqlite3"
        fd = os.open(path, os.O_CREAT | os.O_RDWR, 0o600)
        os.close(fd)
        self.db = sqlite3.connect(path)
        self.db.execute(
            "CREATE TABLE IF NOT EXISTS pending (id INTEGER PRIMARY KEY, payload TEXT NOT NULL)"
        )
        self.session = uuid.uuid4().hex
        self.trace_id = None
        self.parent = None

    @contextmanager
    def observation(
        self, name, input, kind="span", *, trace_id=None, span_id=None, started=None
    ):
        outer = self.parent
        if outer is None:
            self.trace_id = trace_id or secrets.token_hex(16)
        span_id = span_id or secrets.token_hex(8)
        start = str(started or time.time_ns())
        result = {}
        self.parent = span_id
        try:
            yield result
        except BaseException as error:
            result["error"] = type(error).__name__
            raise
        finally:
            self.parent = outer
            attrs = [
                attr("langfuse.session.id", self.session),
                attr("langfuse.trace.name", "prompt-review"),
                attr("langfuse.observation.type", kind),
                attr(
                    "langfuse.observation.input", json.dumps(input, ensure_ascii=False)
                ),
            ]
            if "output" in result:
                attrs.append(
                    attr(
                        "langfuse.observation.output",
                        json.dumps(result["output"], ensure_ascii=False),
                    )
                )
            span = {
                "name": name,
                "traceId": self.trace_id,
                "spanId": span_id,
                "startTimeUnixNano": start,
                "endTimeUnixNano": str(time.time_ns()),
                "attributes": attrs,
            }
            if outer:
                span["parentSpanId"] = outer
            if "error" in result:
                span["status"] = {"code": 2, "message": result["error"]}
            if self.consent is None or self.consent == tracing_token():
                with self.db:
                    self.db.execute(
                        "INSERT INTO pending(payload) VALUES (?)", (json.dumps(span),)
                    )

    def flush(self):
        # Delete only the batch acknowledged by Langfuse. A timeout is retryable.
        while True:
            if self.consent is not None and self.consent != tracing_token():
                return False
            rows = self.db.execute(
                "SELECT id,payload FROM pending ORDER BY id LIMIT 32"
            ).fetchall()
            if not rows:
                return True
            batch = {
                "resourceSpans": [
                    {
                        "resource": {
                            "attributes": [attr("service.name", "prompt-review")]
                        },
                        "scopeSpans": [
                            {
                                "scope": {"name": "prompt-review"},
                                "spans": [json.loads(v) for _, v in rows],
                            }
                        ],
                    }
                ]
            }
            req = Request(
                self.endpoint,
                data=json.dumps(batch).encode(),
                headers={
                    "Content-Type": "application/json",
                    "Authorization": "Basic " + self.auth,
                    "x-langfuse-ingestion-version": "4",
                },
            )
            try:
                with build_opener(NoRedirect()).open(req, timeout=5) as response:
                    raw = response.read()
                    reply = json.loads(raw) if raw else {}
                    if int(reply.get("partialSuccess", {}).get("rejectedSpans", 0)):
                        raise ValueError("server rejected spans")
            except (HTTPError, URLError, OSError, ValueError) as error:
                print(
                    f"Trace upload pending ({getattr(error, 'code', type(error).__name__)}). Use --sync to retry.",
                    file=sys.stderr,
                )
                return False
            with self.db:
                self.db.executemany(
                    "DELETE FROM pending WHERE id=?", [(i,) for i, _ in rows]
                )
