"""CLI and container entrypoint for Holidarr."""

from __future__ import annotations

import argparse
from contextlib import ExitStack
from datetime import datetime
import logging
from logging.handlers import RotatingFileHandler
import os
from pathlib import Path
import signal
import sys
import threading
from typing import Sequence

from app.cleanup import run_cleanup
from app.clients import ClientError, PlexClient, RadarrClient, SeerrClient
from app.config import AppConfig, ConfigError, load_config
from app.cron import parse_cron
from app.webhook import run_webhook_server

logger = logging.getLogger(__name__)


class SecretRedactingFilter(logging.Filter):
    """Logging filter that redacts configured secrets before log output."""

    def __init__(self, secrets: Sequence[str]) -> None:
        super().__init__()
        self._secrets = tuple(s for s in secrets if s)

    def _redact(self, text: str) -> str:
        redacted = text
        for secret in self._secrets:
            redacted = redacted.replace(secret, "[REDACTED]")
        return redacted

    def filter(self, record: logging.LogRecord) -> bool:
        if not self._secrets:
            return True
        try:
            rendered = record.getMessage()
        except Exception:
            return True
        redacted = self._redact(rendered)
        if redacted != rendered:
            record.msg = redacted
            record.args = None
        if record.exc_text:
            record.exc_text = self._redact(record.exc_text)
        return True


class SecretRedactingFormatter(logging.Formatter):
    """Formatter that ensures secrets are redacted even in formatted tracebacks."""

    def __init__(self, fmt: str, secrets: Sequence[str] = ()) -> None:
        super().__init__(fmt)
        self._secrets = tuple(s for s in secrets if s)

    def format(self, record: logging.LogRecord) -> str:
        formatted = super().format(record)
        for secret in self._secrets:
            formatted = formatted.replace(secret, "[REDACTED]")
        return formatted


def configure_logging(
    level_name: str | None = None,
    secrets: Sequence[str] = (),
    log_file: str | None = None,
    log_max_bytes: int = 5 * 1024 * 1024,
    log_backup_count: int = 3,
) -> None:
    """Configure root stdout logging, optional rotating log file, and secret redaction."""
    raw_level = (level_name or os.environ.get("LOG_LEVEL") or "INFO").strip().upper()
    numeric_level = getattr(logging, raw_level, None)
    if not isinstance(numeric_level, int):
        numeric_level = logging.INFO

    root = logging.getLogger()
    root.setLevel(numeric_level)

    log_format = "%(asctime)s [%(levelname)s] %(name)s: %(message)s"
    if not root.handlers:
        handler = logging.StreamHandler(sys.stdout)
        handler.setFormatter(SecretRedactingFormatter(log_format, secrets=secrets))
        root.addHandler(handler)

    if log_file:
        target_path = Path(log_file)
        target_path.parent.mkdir(parents=True, exist_ok=True)
        resolved = str(target_path.resolve())
        existing_file_handlers = [
            h for h in root.handlers if isinstance(h, RotatingFileHandler)
        ]
        matching = [h for h in existing_file_handlers if h.baseFilename == resolved]
        if not matching:
            for old in existing_file_handlers:
                root.removeHandler(old)
                old.close()
            file_handler = RotatingFileHandler(
                target_path,
                maxBytes=log_max_bytes,
                backupCount=log_backup_count,
                encoding="utf-8",
            )
            file_handler.setFormatter(SecretRedactingFormatter(log_format, secrets=secrets))
            root.addHandler(file_handler)

    # Refresh formatters and redaction filters across all handlers.
    secret_filter = SecretRedactingFilter(secrets)
    for handler in root.handlers:
        if isinstance(handler.formatter, SecretRedactingFormatter):
            handler.setFormatter(SecretRedactingFormatter(log_format, secrets=secrets))
        handler.filters = [
            existing for existing in handler.filters if not isinstance(existing, SecretRedactingFilter)
        ]
        if secrets:
            handler.addFilter(secret_filter)


def execute_once(config: AppConfig) -> int:
    """Execute one cleanup cycle and return a process exit code."""
    try:
        with ExitStack() as stack:
            plex_client = stack.enter_context(
                PlexClient(config.plex, timeout_seconds=config.settings.timeout_seconds)
            )
            radarr_client = stack.enter_context(
                RadarrClient(config.radarr, timeout_seconds=config.settings.timeout_seconds)
            )
            seerr_client: SeerrClient | None = None
            if config.seerr is not None:
                seerr_client = stack.enter_context(
                    SeerrClient(config.seerr, timeout_seconds=config.settings.timeout_seconds)
                )
            result = run_cleanup(config, plex_client, radarr_client, seerr_client=seerr_client)
    except ClientError as exc:
        logger.error("Cleanup cycle failed: %s", exc)
        return 1

    if result.has_failures:
        logger.error(
            "Cleanup finished with %d deletion error(s) out of %d candidate(s).",
            len(result.failed),
            len(result.candidates),
        )
        return 1

    return 0


def _build_arg_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="holidarr",
        description=(
            "Remove undownloaded Radarr movies whose seasonal collections "
            "are no longer present in Plex."
        ),
    )
    parser.add_argument(
        "--config",
        dest="config_path",
        default=None,
        help="Path to config.yml (overrides CONFIG_PATH env var and /config/config.yml).",
    )
    return parser


def main(argv: Sequence[str] | None = None) -> int:
    """Application entrypoint."""
    args = _build_arg_parser().parse_args(argv)
    configure_logging()

    try:
        config = load_config(config_path=args.config_path)
    except ConfigError as exc:
        logger.error("Configuration error: %s", exc)
        return 1

    secrets: list[str] = [config.plex.token, config.radarr.api_key]
    if config.seerr is not None:
        secrets.append(config.seerr.api_key)
    if config.webhook.secret:
        secrets.append(config.webhook.secret)
    try:
        configure_logging(
            secrets=tuple(secrets),
            log_file=config.settings.log_file,
            log_max_bytes=config.settings.log_max_bytes,
            log_backup_count=config.settings.log_backup_count,
        )
    except OSError as exc:
        logger.error("Unable to open log file '%s': %s", config.settings.log_file, exc)
        return 1

    logger.info(
        "Starting Holidarr (dry_run=%s, run_once=%s, interval_hours=%s, cron=%s, "
        "delete_files=%s, add_exclusion=%s, abort_on_empty_plex_collections=%s, "
        "seerr_enabled=%s, webhook_enabled=%s, log_file=%s, collections=%d).",
        config.settings.dry_run,
        config.settings.run_once,
        config.settings.interval_hours,
        config.settings.cron or "disabled",
        config.settings.delete_files,
        config.settings.add_exclusion,
        config.settings.abort_on_empty_plex_collections,
        config.seerr is not None,
        config.webhook.enabled,
        config.settings.log_file or "stdout-only",
        len(config.collections),
    )

    if config.webhook.enabled:
        if config.settings.cron:
            logger.warning(
                "settings.cron (%r) is ignored while webhook.enabled is true.",
                config.settings.cron,
            )
        stop_event = threading.Event()

        def _handle_webhook_shutdown(signum: int, _frame: object) -> None:
            logger.info("Received signal %d; shutting down webhook server.", signum)
            stop_event.set()

        signal.signal(signal.SIGTERM, _handle_webhook_shutdown)
        signal.signal(signal.SIGINT, _handle_webhook_shutdown)
        return run_webhook_server(config, execute_once, stop_event)

    if config.settings.run_once:
        if config.settings.cron:
            logger.warning(
                "settings.cron (%r) is ignored while run_once is true.",
                config.settings.cron,
            )
        return execute_once(config)

    stop_event = threading.Event()

    def _handle_shutdown(signum: int, _frame: object) -> None:
        logger.info("Received signal %d; shutting down.", signum)
        stop_event.set()

    signal.signal(signal.SIGTERM, _handle_shutdown)
    signal.signal(signal.SIGINT, _handle_shutdown)

    if config.settings.cron:
        schedule = parse_cron(config.settings.cron)
        while not stop_event.is_set():
            now = datetime.now().astimezone()
            next_run = schedule.next_run(now)
            wait_seconds = max(0.0, (next_run - now).total_seconds())
            logger.info(
                "Next cron-scheduled cleanup (%s) at %s (in %.0f second(s)).",
                schedule.expression,
                next_run.isoformat(timespec="seconds"),
                wait_seconds,
            )
            if stop_event.wait(timeout=wait_seconds):
                break
            execute_once(config)
    else:
        interval_seconds = config.settings.interval_hours * 3600.0
        while not stop_event.is_set():
            execute_once(config)
            logger.info(
                "Sleeping for %.2f hour(s) until next cleanup cycle.",
                config.settings.interval_hours,
            )
            if stop_event.wait(timeout=interval_seconds):
                break

    logger.info("Shutdown complete.")
    return 0


if __name__ == "__main__":
    sys.exit(main())
