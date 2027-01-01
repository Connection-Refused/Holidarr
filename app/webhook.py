"""Lightweight HTTP webhook server for triggering cleanup on Kometa run_end."""

from __future__ import annotations

import hmac
import json
import logging
import threading
from http import HTTPStatus
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from typing import Callable
from urllib.parse import parse_qs, urlsplit

from app.config import AppConfig

logger = logging.getLogger(__name__)

_MAX_BODY_BYTES = 1024 * 1024  # 1 MiB safety limit


def _normalize_path(path: str) -> str:
    stripped = path.rstrip("/")
    return stripped or "/"


class WebhookServer(ThreadingHTTPServer):
    """ThreadingHTTPServer carrying cleanup callback, config, and concurrency lock."""

    daemon_threads = True
    allow_reuse_address = True

    def __init__(
        self,
        config: AppConfig,
        execute_fn: Callable[[AppConfig], int],
    ) -> None:
        self.app_config = config
        self.execute_fn = execute_fn
        self.webhook_path = _normalize_path(config.webhook.path)
        self.cleanup_lock = threading.Lock()
        self._active_worker: threading.Thread | None = None
        super().__init__((config.webhook.host, config.webhook.port), _WebhookHandler)

    def trigger_cleanup(self) -> bool:
        """Start a background cleanup pass if none is currently running.

        Returns True if a new pass was started, False if one is already in flight.
        """
        if not self.cleanup_lock.acquire(blocking=False):
            return False

        def _worker() -> None:
            try:
                exit_code = self.execute_fn(self.app_config)
                if exit_code == 0:
                    logger.info("Webhook-triggered cleanup completed successfully.")
                else:
                    logger.error(
                        "Webhook-triggered cleanup completed with errors (exit_code=%d).",
                        exit_code,
                    )
            except Exception:
                logger.exception("Unhandled error in webhook-triggered cleanup.")
            finally:
                self.cleanup_lock.release()

        thread = threading.Thread(target=_worker, name="cleanup-worker", daemon=True)
        self._active_worker = thread
        thread.start()
        return True

    def wait_for_active_worker(self, timeout: float = 5.0) -> None:
        """Wait briefly for an in-flight cleanup thread to finish (used in shutdown/tests)."""
        thread = self._active_worker
        if thread is not None and thread.is_alive():
            thread.join(timeout=timeout)


class _WebhookHandler(BaseHTTPRequestHandler):
    """HTTP request handler for /health and the configured Kometa webhook path."""

    server: WebhookServer

    def log_message(self, format: str, *args: object) -> None:
        # Suppress default stderr access logs (which may contain query tokens).
        logger.debug("Webhook HTTP: %s", format % args)

    def _send_json(self, status: HTTPStatus, payload: dict[str, str]) -> None:
        body = json.dumps(payload).encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def _is_authorized(self, query_params: dict[str, list[str]]) -> bool:
        expected = self.server.app_config.webhook.secret
        if not expected:
            return True

        provided = self.headers.get("X-Webhook-Secret", "").strip()
        if not provided:
            token_values = query_params.get("token") or query_params.get("secret")
            if token_values:
                provided = token_values[0].strip()

        if not provided:
            return False
        return hmac.compare_digest(provided, expected)

    def do_GET(self) -> None:
        parsed = urlsplit(self.path)
        if _normalize_path(parsed.path) == "/health":
            self._send_json(HTTPStatus.OK, {"status": "ok"})
            return
        self._send_json(HTTPStatus.NOT_FOUND, {"status": "not_found"})

    def do_POST(self) -> None:
        parsed = urlsplit(self.path)
        req_path = _normalize_path(parsed.path)
        if req_path != self.server.webhook_path:
            self._send_json(HTTPStatus.NOT_FOUND, {"status": "not_found"})
            return

        query_params = parse_qs(parsed.query)
        if not self._is_authorized(query_params):
            logger.warning("Rejected unauthorized webhook request to %s.", req_path)
            self._send_json(HTTPStatus.UNAUTHORIZED, {"status": "unauthorized"})
            return

        content_length_raw = self.headers.get("Content-Length")
        event_name: str | None = None
        if content_length_raw:
            try:
                content_length = int(content_length_raw)
            except ValueError:
                self._send_json(HTTPStatus.BAD_REQUEST, {"status": "invalid_content_length"})
                return
            if content_length < 0 or content_length > _MAX_BODY_BYTES:
                self._send_json(HTTPStatus.REQUEST_ENTITY_TOO_LARGE, {"status": "payload_too_large"})
                return
            raw_body = self.rfile.read(content_length) if content_length > 0 else b""
            if raw_body.strip():
                try:
                    data = json.loads(raw_body.decode("utf-8"))
                except (UnicodeDecodeError, json.JSONDecodeError):
                    self._send_json(HTTPStatus.BAD_REQUEST, {"status": "invalid_json"})
                    return
                if isinstance(data, dict) and isinstance(data.get("event"), str):
                    event_name = data["event"].strip().lower()

        if event_name is not None and event_name != "run_end":
            logger.info("Ignoring webhook event '%s' (waiting for 'run_end').", event_name)
            self._send_json(HTTPStatus.OK, {"status": "ignored", "event": event_name})
            return

        started = self.server.trigger_cleanup()
        if not started:
            logger.info("Webhook received while a cleanup pass is already running; skipping.")
            self._send_json(HTTPStatus.ACCEPTED, {"status": "already_running"})
            return

        logger.info("Accepted webhook trigger; cleanup pass started in background.")
        self._send_json(HTTPStatus.ACCEPTED, {"status": "accepted"})


def run_webhook_server(
    config: AppConfig,
    execute_fn: Callable[[AppConfig], int],
    stop_event: threading.Event,
) -> int:
    """Start the webhook server and block until stop_event is set."""
    server = WebhookServer(config, execute_fn)
    actual_host, actual_port = server.server_address[:2]
    logger.info(
        "Listening for Kometa run_end webhooks on http://%s:%s%s (auth=%s, run_on_start=%s).",
        actual_host,
        actual_port,
        server.webhook_path,
        "enabled" if config.webhook.secret else "disabled",
        config.webhook.run_on_start,
    )

    if config.webhook.run_on_start:
        logger.info("webhook.run_on_start is enabled; triggering initial cleanup pass.")
        server.trigger_cleanup()

    def _serve() -> None:
        server.serve_forever(poll_interval=0.5)

    serve_thread = threading.Thread(target=_serve, name="webhook-http", daemon=True)
    serve_thread.start()

    try:
        stop_event.wait()
    finally:
        server.shutdown()
        server.server_close()
        serve_thread.join(timeout=5.0)
        server.wait_for_active_worker(timeout=5.0)

    logger.info("Webhook server stopped.")
    return 0
