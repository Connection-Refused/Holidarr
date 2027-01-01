"""Unit tests for the optional HTTP webhook server."""

from __future__ import annotations

import threading
import time

import pytest
import requests

from app.config import AppConfig, PlexConfig, RadarrConfig, SettingsConfig, WebhookConfig
from app.webhook import WebhookServer


def _make_config(secret: str | None = None, path: str = "/webhook") -> AppConfig:
    return AppConfig(
        plex=PlexConfig(url="http://plex:32400", token="plex-tok", library_name="Movies"),
        radarr=RadarrConfig(url="http://radarr:7878", api_key="radarr-key"),
        collections={"seasonal-christmas": "Christmas Movies"},
        settings=SettingsConfig(dry_run=True),
        webhook=WebhookConfig(enabled=True, host="127.0.0.1", port=0, path=path, secret=secret),
    )


@pytest.fixture
def start_server():
    servers: list[WebhookServer] = []
    threads: list[threading.Thread] = []

    def _start(config: AppConfig, execute_fn):
        server = WebhookServer(config, execute_fn)
        thread = threading.Thread(target=server.serve_forever, kwargs={"poll_interval": 0.05}, daemon=True)
        thread.start()
        servers.append(server)
        threads.append(thread)
        host, port = server.server_address[:2]
        return server, f"http://{host}:{port}"

    yield _start

    for server, thread in zip(servers, threads):
        server.shutdown()
        server.server_close()
        thread.join(timeout=2.0)
        server.wait_for_active_worker(timeout=2.0)


def test_health_endpoint(start_server) -> None:
    _, base_url = start_server(_make_config(), lambda _cfg: 0)
    resp = requests.get(f"{base_url}/health", timeout=5)
    assert resp.status_code == 200
    assert resp.json() == {"status": "ok"}


def test_post_run_end_triggers_cleanup(start_server) -> None:
    triggered = threading.Event()

    def _execute(_cfg: AppConfig) -> int:
        triggered.set()
        return 0

    server, base_url = start_server(_make_config(), _execute)
    resp = requests.post(
        f"{base_url}/webhook",
        json={"event": "run_end", "run_time": "0:05:00"},
        timeout=5,
    )
    assert resp.status_code == 202
    assert resp.json() == {"status": "accepted"}
    assert triggered.wait(timeout=2.0)
    server.wait_for_active_worker(timeout=2.0)


def test_post_empty_body_triggers_cleanup(start_server) -> None:
    triggered = threading.Event()

    def _execute(_cfg: AppConfig) -> int:
        triggered.set()
        return 0

    server, base_url = start_server(_make_config(), _execute)
    resp = requests.post(f"{base_url}/webhook", timeout=5)
    assert resp.status_code == 202
    assert resp.json() == {"status": "accepted"}
    assert triggered.wait(timeout=2.0)
    server.wait_for_active_worker(timeout=2.0)


def test_ignores_non_run_end_events(start_server) -> None:
    calls: list[int] = []
    _, base_url = start_server(_make_config(), lambda _cfg: (calls.append(1) or 0))
    resp = requests.post(
        f"{base_url}/webhook",
        json={"event": "run_start"},
        timeout=5,
    )
    assert resp.status_code == 200
    assert resp.json() == {"status": "ignored", "event": "run_start"}
    assert calls == []


def test_secret_auth_header_and_query_param(start_server) -> None:
    triggered = threading.Event()

    def _execute(_cfg: AppConfig) -> int:
        triggered.set()
        return 0

    server, base_url = start_server(_make_config(secret="s3cr3t"), _execute)

    # Missing secret -> 401
    r1 = requests.post(f"{base_url}/webhook", json={"event": "run_end"}, timeout=5)
    assert r1.status_code == 401

    # Wrong secret -> 401
    r2 = requests.post(
        f"{base_url}/webhook",
        headers={"X-Webhook-Secret": "wrong"},
        json={"event": "run_end"},
        timeout=5,
    )
    assert r2.status_code == 401

    # Valid header -> 202
    r3 = requests.post(
        f"{base_url}/webhook",
        headers={"X-Webhook-Secret": "s3cr3t"},
        json={"event": "run_end"},
        timeout=5,
    )
    assert r3.status_code == 202
    assert triggered.wait(timeout=2.0)
    server.wait_for_active_worker(timeout=2.0)

    # Valid query token -> 202
    triggered.clear()
    r4 = requests.post(
        f"{base_url}/webhook?token=s3cr3t",
        json={"event": "run_end"},
        timeout=5,
    )
    assert r4.status_code == 202
    assert triggered.wait(timeout=2.0)
    server.wait_for_active_worker(timeout=2.0)


def test_concurrent_request_returns_already_running(start_server) -> None:
    started = threading.Event()
    release = threading.Event()

    def _slow_execute(_cfg: AppConfig) -> int:
        started.set()
        release.wait(timeout=3.0)
        return 0

    server, base_url = start_server(_make_config(), _slow_execute)
    r1 = requests.post(f"{base_url}/webhook", json={"event": "run_end"}, timeout=5)
    assert r1.status_code == 202
    assert started.wait(timeout=2.0)

    r2 = requests.post(f"{base_url}/webhook", json={"event": "run_end"}, timeout=5)
    assert r2.status_code == 202
    assert r2.json() == {"status": "already_running"}

    release.set()
    server.wait_for_active_worker(timeout=2.0)
    time.sleep(0.05)


def test_unknown_path_and_invalid_json(start_server) -> None:
    _, base_url = start_server(_make_config(), lambda _cfg: 0)
    assert requests.post(f"{base_url}/wrong", timeout=5).status_code == 404
    assert requests.get(f"{base_url}/webhook", timeout=5).status_code == 404
    r_bad = requests.post(
        f"{base_url}/webhook",
        data=b"{not-json",
        headers={"Content-Type": "application/json"},
        timeout=5,
    )
    assert r_bad.status_code == 400


def test_webhook_config_defaults_and_env_overrides(tmp_path) -> None:
    from app.config import ConfigError, load_config

    cfg_path = tmp_path / "config.yml"
    cfg_path.write_text(
        """
plex:
  url: http://plex:32400
  token: tok
radarr:
  url: http://radarr:7878
  api_key: key
webhook:
  path: /hooks/kometa/
  run_on_start: true
""",
        encoding="utf-8",
    )
    cfg = load_config(
        cfg_path,
        env={
            "WEBHOOK_ENABLED": "true",
            "WEBHOOK_HOST": "127.0.0.1",
            "WEBHOOK_PORT": "9090",
            "WEBHOOK_SECRET": "env-secret",
        },
    )
    assert cfg.webhook.enabled is True
    assert cfg.webhook.host == "127.0.0.1"
    assert cfg.webhook.port == 9090
    assert cfg.webhook.path == "/hooks/kometa"
    assert cfg.webhook.secret == "env-secret"
    assert cfg.webhook.run_on_start is True
    assert "env-secret" not in repr(cfg.webhook)

    bad_path = tmp_path / "bad.yml"
    bad_path.write_text(
        """
plex:
  url: http://plex:32400
  token: tok
radarr:
  url: http://radarr:7878
  api_key: key
webhook:
  path: no-leading-slash
""",
        encoding="utf-8",
    )
    with pytest.raises(ConfigError, match="leading|start with '/'"):
        load_config(bad_path, env={})
