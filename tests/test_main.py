"""Unit tests for CLI entrypoint, exit codes, scheduling, and secret redaction."""

from __future__ import annotations

import logging
from pathlib import Path
from unittest.mock import MagicMock, patch

import pytest

from app.cleanup import CleanupResult, DeletionFailure, MovieCandidate
from app.clients import PlexClientError
from app.main import SecretRedactingFilter, SecretRedactingFormatter, main


def _write_config(tmp_path: Path, *, run_once: bool = True, dry_run: bool = False) -> Path:
    cfg = tmp_path / "config.yml"
    cfg.write_text(
        f"""
plex:
  url: http://plex:32400
  token: plex-top-secret-token
radarr:
  url: http://radarr:7878
  api_key: radarr-top-secret-key
settings:
  dry_run: {"true" if dry_run else "false"}
  run_once: {"true" if run_once else "false"}
  interval_hours: 1
  log_file: ""
""",
        encoding="utf-8",
    )
    return cfg


def test_secret_redacting_filter_and_formatter() -> None:
    secrets = ("plex-secret-abc", "radarr-secret-xyz")
    filt = SecretRedactingFilter(secrets)
    formatter = SecretRedactingFormatter("%(message)s", secrets=secrets)

    record = logging.LogRecord(
        name="test",
        level=logging.ERROR,
        pathname=__file__,
        lineno=1,
        msg="Failed using %s and %s",
        args=("plex-secret-abc", "radarr-secret-xyz"),
        exc_info=None,
    )
    assert filt.filter(record) is True
    assert "plex-secret-abc" not in record.getMessage()
    assert "radarr-secret-xyz" not in record.getMessage()
    assert record.getMessage().count("[REDACTED]") == 2

    try:
        raise RuntimeError("boom plex-secret-abc radarr-secret-xyz")
    except RuntimeError:
        import sys

        exc_record = logging.LogRecord(
            name="test",
            level=logging.ERROR,
            pathname=__file__,
            lineno=1,
            msg="exception occurred",
            args=(),
            exc_info=sys.exc_info(),
        )
    formatted = formatter.format(exc_record)
    assert "plex-secret-abc" not in formatted
    assert "radarr-secret-xyz" not in formatted
    assert "[REDACTED]" in formatted


def test_main_returns_1_on_missing_config(tmp_path: Path) -> None:
    exit_code = main(["--config", str(tmp_path / "missing.yml")])
    assert exit_code == 1


def test_main_run_once_exit_codes(tmp_path: Path, caplog: pytest.LogCaptureFixture) -> None:
    cfg = _write_config(tmp_path, run_once=True, dry_run=False)

    # 1) Clean success -> exit 0
    with patch("app.main.run_cleanup") as mock_run:
        mock_run.return_value = CleanupResult(dry_run=False, plex_collection_count=2)
        with caplog.at_level(logging.INFO):
            assert main(["--config", str(cfg)]) == 0
    assert "plex-top-secret-token" not in caplog.text
    assert "radarr-top-secret-key" not in caplog.text

    # 2) Empty Plex safety abort -> exit 0
    with patch("app.main.run_cleanup") as mock_run:
        mock_run.return_value = CleanupResult(
            dry_run=False,
            plex_collection_count=0,
            aborted=True,
            abort_reason="empty plex",
        )
        assert main(["--config", str(cfg)]) == 0

    # 3) Partial delete failure -> exit 1
    with patch("app.main.run_cleanup") as mock_run:
        mock_run.return_value = CleanupResult(
            dry_run=False,
            plex_collection_count=1,
            candidates=[
                MovieCandidate(1, "Movie A", 2020, ("seasonal-halloween",), ("Halloween Movies",))
            ],
            failed=[DeletionFailure(1, "Movie A", "HTTP 500")],
        )
        assert main(["--config", str(cfg)]) == 1

    # 4) Fatal Plex/Radarr API fetch error -> exit 1
    with patch("app.main.run_cleanup", side_effect=PlexClientError("connection refused")):
        assert main(["--config", str(cfg)]) == 1


def test_main_scheduled_mode_loops_and_stops_on_signal_event(tmp_path: Path) -> None:
    cfg = _write_config(tmp_path, run_once=False, dry_run=True)

    call_count = 0

    def _fake_execute_once(_config: object) -> int:
        nonlocal call_count
        call_count += 1
        return 1 if call_count == 1 else 0  # First run fails transiently, second succeeds

    fake_event = MagicMock()
    # First loop: is_set() False -> wait() returns False (continue)
    # Second loop: is_set() False -> wait() returns True (stop signal received)
    fake_event.is_set.side_effect = [False, False]
    fake_event.wait.side_effect = [False, True]

    with (
        patch("app.main.execute_once", side_effect=_fake_execute_once),
        patch("app.main.threading.Event", return_value=fake_event),
        patch("app.main.signal.signal"),
    ):
        exit_code = main(["--config", str(cfg)])

    assert exit_code == 0
    assert call_count == 2
    assert fake_event.wait.call_count == 2
    fake_event.wait.assert_called_with(timeout=3600.0)


def test_main_cron_mode_waits_for_next_run_and_stops(tmp_path: Path) -> None:
    from datetime import datetime

    cfg = tmp_path / "config.yml"
    cfg.write_text(
        """
plex:
  url: http://plex:32400
  token: plex-top-secret-token
radarr:
  url: http://radarr:7878
  api_key: radarr-top-secret-key
settings:
  dry_run: true
  run_once: false
  cron: "0 4 * * *"
  log_file: ""
""",
        encoding="utf-8",
    )

    fake_now = datetime(2027, 1, 1, 3, 50, 0).astimezone()
    fake_event = MagicMock()
    # Iteration 1: wait() returns False -> executes once
    # Iteration 2: wait() returns True -> exits without executing a second time
    fake_event.is_set.side_effect = [False, False]
    fake_event.wait.side_effect = [False, True]

    with (
        patch("app.main.datetime") as mock_dt,
        patch("app.main.execute_once", return_value=0) as mock_exec,
        patch("app.main.threading.Event", return_value=fake_event),
        patch("app.main.signal.signal"),
    ):
        mock_dt.now.return_value = fake_now
        exit_code = main(["--config", str(cfg)])

    assert exit_code == 0
    assert mock_exec.call_count == 1
    assert fake_event.wait.call_count == 2
    # 03:50 -> 04:00 = 600 seconds
    fake_event.wait.assert_called_with(timeout=600.0)


def test_main_warns_when_cron_ignored_in_run_once_mode(
    tmp_path: Path, caplog: pytest.LogCaptureFixture
) -> None:
    cfg = tmp_path / "config.yml"
    cfg.write_text(
        """
plex:
  url: http://plex:32400
  token: plex-top-secret-token
radarr:
  url: http://radarr:7878
  api_key: radarr-top-secret-key
settings:
  dry_run: true
  run_once: true
  cron: "0 4 * * *"
  log_file: ""
""",
        encoding="utf-8",
    )

    with (
        patch("app.main.execute_once", return_value=0) as mock_exec,
        caplog.at_level(logging.WARNING),
    ):
        exit_code = main(["--config", str(cfg)])

    assert exit_code == 0
    mock_exec.assert_called_once()
    assert "ignored while run_once is true" in caplog.text


def test_log_file_output_redacts_secrets_and_avoids_duplicate_handlers(tmp_path: Path) -> None:
    from logging.handlers import RotatingFileHandler

    from app.config import load_config
    from app.main import configure_logging

    log_path = tmp_path / "logs" / "holidarr.log"
    cfg = tmp_path / "config.yml"
    cfg.write_text(
        f"""
plex:
  url: http://plex:32400
  token: plex-file-secret
radarr:
  url: http://radarr:7878
  api_key: radarr-file-secret
settings:
  log_file: "{log_path.as_posix()}"
  log_max_bytes: 1024
  log_backup_count: 2
""",
        encoding="utf-8",
    )

    loaded = load_config(cfg, env={})
    assert loaded.settings.log_file == log_path.as_posix()
    assert loaded.settings.log_max_bytes == 1024
    assert loaded.settings.log_backup_count == 2

    # Env override takes precedence over YAML.
    overridden = load_config(cfg, env={"LOG_FILE": "/tmp/override.log"})
    assert overridden.settings.log_file == "/tmp/override.log"

    root = logging.getLogger()
    try:
        configure_logging(
            secrets=("plex-file-secret", "radarr-file-secret"),
            log_file=str(log_path),
            log_max_bytes=1024,
            log_backup_count=2,
        )
        # Re-configuring with the same path must not add a second RotatingFileHandler.
        configure_logging(
            secrets=("plex-file-secret", "radarr-file-secret"),
            log_file=str(log_path),
            log_max_bytes=1024,
            log_backup_count=2,
        )
        file_handlers = [h for h in root.handlers if isinstance(h, RotatingFileHandler)]
        assert len(file_handlers) == 1

        logging.getLogger("test.logfile").info(
            "Check redaction: plex-file-secret radarr-file-secret"
        )
        file_handlers[0].flush()

        content = log_path.read_text(encoding="utf-8")
        assert "plex-file-secret" not in content
        assert "radarr-file-secret" not in content
        assert content.count("[REDACTED]") == 2
        assert content.count("Check redaction:") == 1
    finally:
        for h in list(root.handlers):
            if isinstance(h, RotatingFileHandler):
                root.removeHandler(h)
                h.close()


def test_main_wires_seerr_client_and_redacts_api_key(
    tmp_path: Path, caplog: pytest.LogCaptureFixture
) -> None:
    from app.clients import SeerrClientError

    cfg = tmp_path / "config.yml"
    cfg.write_text(
        """
plex:
  url: http://plex:32400
  token: plex-top-secret-token
radarr:
  url: http://radarr:7878
  api_key: radarr-top-secret-key
seerr:
  url: http://seerr:5055
  api_key: seerr-top-secret-key
settings:
  dry_run: true
  run_once: true
  log_file: ""
""",
        encoding="utf-8",
    )

    with patch("app.main.run_cleanup") as mock_run:
        mock_run.return_value = CleanupResult(dry_run=True, plex_collection_count=1)
        with caplog.at_level(logging.INFO):
            assert main(["--config", str(cfg)]) == 0
        assert mock_run.call_args.kwargs["seerr_client"] is not None
    assert "seerr-top-secret-key" not in caplog.text

    with patch("app.main.run_cleanup", side_effect=SeerrClientError("seerr down")):
        assert main(["--config", str(cfg)]) == 1
