"""Configuration loading and validation for Holidarr."""

from __future__ import annotations

import logging
import math
import os
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Mapping
from urllib.parse import urlparse

import yaml

from app.cron import parse_cron

logger = logging.getLogger(__name__)

DEFAULT_CONFIG_PATH = "/config/config.yml"
DEFAULT_LOG_FILE = "/config/logs/holidarr.log"

DEFAULT_COLLECTIONS: dict[str, str] = {
    "seasonal-newyears": "New Year's Day Movies",
    "seasonal-valentine": "Valentine's Day Movies",
    "seasonal-patrick": "St. Patrick's Day Movies",
    "seasonal-easter": "Easter Movies",
    "seasonal-mother": "Mother's Day Movies",
    "seasonal-memorial": "Memorial Day Movies",
    "seasonal-father": "Father's Day Movies",
    "seasonal-independence": "Independence Day Movies",
    "seasonal-labor": "Labor Day Movies",
    "seasonal-halloween": "Halloween Movies",
    "seasonal-veteran": "Veteran's Day Movies",
    "seasonal-thanksgiving": "Thanksgiving Movies",
    "seasonal-christmas": "Christmas Movies",
    "seasonal-aapi": "Asian American & Pacific Islander Heritage Month Movies",
    "seasonal-disabilities": "Day of Persons with Disabilities Movies",
    "seasonal-black-history": "Black History Month Movies",
    "seasonal-lgbtq": "LGBTQ+ Pride Month Movies",
    "seasonal-latinx": "Latinx Heritage Month Movies",
    "seasonal-women": "Women's History Month Movies",
}

_TRUTHY_ENV_VALUES = frozenset({"1", "true", "yes", "on"})
_FALSY_ENV_VALUES = frozenset({"0", "false", "no", "off"})


class ConfigError(ValueError):
    """Raised when configuration is missing or invalid."""


@dataclass(frozen=True)
class PlexConfig:
    """Plex server connection and library targeting configuration."""

    url: str
    token: str = field(repr=False)
    library_name: str = "Movies"


@dataclass(frozen=True)
class RadarrConfig:
    """Radarr server connection configuration."""

    url: str
    api_key: str = field(repr=False)


@dataclass(frozen=True)
class SeerrConfig:
    """Optional Seerr (Overseerr/Jellyseerr) connection configuration."""

    url: str
    api_key: str = field(repr=False)


@dataclass(frozen=True)
class SettingsConfig:
    """Runtime and safety behavior settings."""

    dry_run: bool = True
    run_once: bool = True
    interval_hours: float = 24.0
    cron: str | None = None
    delete_files: bool = False
    add_exclusion: bool = False
    timeout_seconds: float = 30.0
    abort_on_empty_plex_collections: bool = True
    log_file: str | None = DEFAULT_LOG_FILE
    log_max_bytes: int = 5 * 1024 * 1024
    log_backup_count: int = 3


@dataclass(frozen=True)
class WebhookConfig:
    """Optional HTTP webhook server configuration for Kometa run_end triggers."""

    enabled: bool = False
    host: str = "0.0.0.0"
    port: int = 9789
    path: str = "/webhook"
    secret: str | None = field(default=None, repr=False)
    run_on_start: bool = False


@dataclass(frozen=True)
class AppConfig:
    """Top-level validated application configuration."""

    plex: PlexConfig
    radarr: RadarrConfig
    collections: dict[str, str]
    settings: SettingsConfig
    webhook: WebhookConfig = field(default_factory=WebhookConfig)
    seerr: SeerrConfig | None = None


def _validate_url(value: Any, field_name: str) -> str:
    if not isinstance(value, str) or not value.strip():
        raise ConfigError(f"'{field_name}' must be a non-empty URL string.")
    cleaned = value.strip().rstrip("/")
    parsed = urlparse(cleaned)
    if parsed.scheme not in {"http", "https"} or not parsed.netloc:
        raise ConfigError(
            f"'{field_name}' must be a valid http:// or https:// URL (got {value!r})."
        )
    if parsed.query or parsed.fragment:
        raise ConfigError(
            f"'{field_name}' must be a base URL without query parameters or fragments."
        )
    return cleaned


def _parse_optional_non_empty_str(value: Any, field_name: str) -> str | None:
    if value is None:
        return None
    if not isinstance(value, str):
        raise ConfigError(f"'{field_name}' must be a string.")
    cleaned = value.strip()
    if not cleaned:
        return None
    return cleaned


def _parse_bool(value: Any, field_name: str) -> bool:
    if not isinstance(value, bool):
        raise ConfigError(f"'{field_name}' must be a boolean (true or false).")
    return value


def _parse_env_bool(raw_value: str, env_name: str) -> bool:
    normalized = raw_value.strip().lower()
    if normalized in _TRUTHY_ENV_VALUES:
        return True
    if normalized in _FALSY_ENV_VALUES:
        return False
    raise ConfigError(
        f"Environment variable '{env_name}' has invalid boolean value {raw_value!r}. "
        "Expected one of: true, false, 1, 0, yes, no, on, off."
    )


def _parse_positive_number(value: Any, field_name: str) -> float:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise ConfigError(f"'{field_name}' must be a positive number.")
    result = float(value)
    if not math.isfinite(result) or result <= 0:
        raise ConfigError(f"'{field_name}' must be a finite number greater than 0.")
    return result


def _parse_collections(raw: Any) -> dict[str, str]:
    """Parse and validate the optional collections mapping.

    Supports:
    - Omitted / None / empty dict / empty list -> built-in Kometa defaults.
    - Dict of {radarr_tag: plex_collection_title}.
    - List of {"tag": radarr_tag, "collection": plex_collection_title} objects.
    """
    if raw is None or raw == {} or raw == []:
        logger.info(
            "No custom 'collections' configured; using %d built-in Kometa seasonal defaults.",
            len(DEFAULT_COLLECTIONS),
        )
        return dict(DEFAULT_COLLECTIONS)

    parsed: dict[str, str] = {}
    seen_normalized_tags: dict[str, str] = {}

    if isinstance(raw, dict):
        for key, val in raw.items():
            if not isinstance(key, str) or not key.strip():
                raise ConfigError(
                    "Invalid 'collections' mapping: each key (Radarr tag) must be a non-empty string."
                )
            if not isinstance(val, str) or not val.strip():
                raise ConfigError(
                    f"Invalid 'collections' entry for tag {key!r}: "
                    "Plex collection title must be a non-empty string."
                )
            tag = key.strip()
            collection = val.strip()
            norm_tag = tag.casefold()
            if norm_tag in seen_normalized_tags:
                raise ConfigError(
                    f"Duplicate Radarr tag in 'collections' (case-insensitive): "
                    f"{seen_normalized_tags[norm_tag]!r} and {tag!r}."
                )
            seen_normalized_tags[norm_tag] = tag
            parsed[tag] = collection
        return parsed

    if isinstance(raw, list):
        allowed_keys = {"tag", "collection"}
        for idx, item in enumerate(raw):
            if not isinstance(item, dict):
                raise ConfigError(
                    f"Invalid 'collections[{idx}]': expected an object with 'tag' and 'collection' keys."
                )
            unknown_keys = set(item.keys()) - allowed_keys
            if unknown_keys:
                raise ConfigError(
                    f"Invalid 'collections[{idx}]': unexpected key(s) {sorted(unknown_keys)}. "
                    "Expected only 'tag' and 'collection'."
                )
            if "tag" not in item or "collection" not in item:
                raise ConfigError(
                    f"Invalid 'collections[{idx}]': each entry must define both 'tag' and 'collection'."
                )
            raw_tag = item["tag"]
            raw_collection = item["collection"]
            if not isinstance(raw_tag, str) or not raw_tag.strip():
                raise ConfigError(
                    f"Invalid 'collections[{idx}].tag': must be a non-empty string."
                )
            if not isinstance(raw_collection, str) or not raw_collection.strip():
                raise ConfigError(
                    f"Invalid 'collections[{idx}].collection': must be a non-empty string."
                )
            tag = raw_tag.strip()
            collection = raw_collection.strip()
            norm_tag = tag.casefold()
            if norm_tag in seen_normalized_tags:
                raise ConfigError(
                    f"Duplicate Radarr tag in 'collections' (case-insensitive): "
                    f"{seen_normalized_tags[norm_tag]!r} and {tag!r}."
                )
            seen_normalized_tags[norm_tag] = tag
            parsed[tag] = collection
        return parsed

    raise ConfigError(
        "Invalid 'collections' format: expected either a mapping of 'tag: collection_title' "
        "or a list of objects with 'tag' and 'collection' keys."
    )


def _parse_plex(raw: Any, env: Mapping[str, str]) -> PlexConfig:
    if raw is None:
        raw = {}
    if not isinstance(raw, dict):
        raise ConfigError("Missing or invalid 'plex' section in configuration.")

    allowed_plex = {"url", "token", "library_name"}
    unknown_plex = set(raw.keys()) - allowed_plex
    if unknown_plex:
        raise ConfigError(
            f"Unknown key(s) in 'plex': {sorted(unknown_plex)}. "
            f"Valid plex keys: {sorted(allowed_plex)}."
        )

    url = _parse_optional_non_empty_str(raw.get("url"), "plex.url")
    if url is None:
        env_url = env.get("PLEX_URL", "").strip()
        url = env_url or None
    if url is None:
        raise ConfigError(
            "Missing Plex URL: set 'plex.url' in config.yml or the PLEX_URL environment variable."
        )
    url = _validate_url(url, "plex.url")
    token = _parse_optional_non_empty_str(raw.get("token"), "plex.token")
    if token is None:
        env_token = env.get("PLEX_TOKEN", "").strip()
        token = env_token or None
    if token is None:
        raise ConfigError(
            "Missing Plex token: set 'plex.token' in config.yml or the PLEX_TOKEN environment variable."
        )

    library_name = _parse_optional_non_empty_str(raw.get("library_name"), "plex.library_name")
    if library_name is None:
        env_library_name = env.get("PLEX_LIBRARY_NAME", "").strip()
        library_name = env_library_name or None
    if library_name is None:
        library_name = PlexConfig(url=url, token=token).library_name

    return PlexConfig(
        url=url,
        token=token,
        library_name=library_name,
    )


def _parse_radarr(raw: Any, env: Mapping[str, str]) -> RadarrConfig:
    if raw is None:
        raw = {}
    if not isinstance(raw, dict):
        raise ConfigError("Missing or invalid 'radarr' section in configuration.")

    allowed_radarr = {"url", "api_key"}
    unknown_radarr = set(raw.keys()) - allowed_radarr
    if unknown_radarr:
        raise ConfigError(
            f"Unknown key(s) in 'radarr': {sorted(unknown_radarr)}. "
            f"Valid radarr keys: {sorted(allowed_radarr)}."
        )

    url = _parse_optional_non_empty_str(raw.get("url"), "radarr.url")
    if url is None:
        env_url = env.get("RADARR_URL", "").strip()
        url = env_url or None
    if url is None:
        raise ConfigError(
            "Missing Radarr URL: set 'radarr.url' in config.yml or the RADARR_URL environment variable."
        )
    url = _validate_url(url, "radarr.url")
    api_key = _parse_optional_non_empty_str(raw.get("api_key"), "radarr.api_key")
    if api_key is None:
        env_key = env.get("RADARR_API_KEY", "").strip()
        api_key = env_key or None
    if api_key is None:
        raise ConfigError(
            "Missing Radarr API key: set 'radarr.api_key' in config.yml or the RADARR_API_KEY environment variable."
        )

    return RadarrConfig(url=url, api_key=api_key)


def _parse_seerr(raw: Any, env: Mapping[str, str]) -> SeerrConfig | None:
    if raw is None:
        raw_dict: dict[str, Any] = {}
    elif isinstance(raw, dict):
        raw_dict = raw
    else:
        raise ConfigError("Invalid 'seerr' section: expected a mapping.")

    allowed_seerr = {"url", "api_key"}
    unknown_seerr = set(raw_dict.keys()) - allowed_seerr
    if unknown_seerr:
        raise ConfigError(
            f"Unknown key(s) in 'seerr': {sorted(unknown_seerr)}. "
            f"Valid seerr keys: {sorted(allowed_seerr)}."
        )

    url = _parse_optional_non_empty_str(raw_dict.get("url"), "seerr.url")
    if url is None:
        env_url = env.get("SEERR_URL", "").strip()
        url = env_url or None

    api_key = _parse_optional_non_empty_str(raw_dict.get("api_key"), "seerr.api_key")
    if api_key is None:
        env_key = env.get("SEERR_API_KEY", "").strip()
        api_key = env_key or None

    if url is None and api_key is None:
        return None
    if url is None:
        raise ConfigError(
            "Missing Seerr URL: set 'seerr.url' in config.yml or the SEERR_URL environment variable."
        )
    if api_key is None:
        raise ConfigError(
            "Missing Seerr API key: set 'seerr.api_key' in config.yml or the SEERR_API_KEY environment variable."
        )

    url = _validate_url(url, "seerr.url")
    return SeerrConfig(url=url, api_key=api_key)


def _parse_settings(raw: Any, env: Mapping[str, str]) -> SettingsConfig:
    if raw is None:
        raw_dict: dict[str, Any] = {}
    elif isinstance(raw, dict):
        raw_dict = raw
    else:
        raise ConfigError("Invalid 'settings' section: expected a mapping.")

    allowed_settings = {
        "dry_run",
        "run_once",
        "interval_hours",
        "cron",
        "delete_files",
        "add_exclusion",
        "timeout_seconds",
        "abort_on_empty_plex_collections",
        "log_file",
        "log_max_bytes",
        "log_backup_count",
    }
    unknown_settings = set(raw_dict.keys()) - allowed_settings
    if unknown_settings:
        raise ConfigError(
            f"Unknown key(s) in 'settings': {sorted(unknown_settings)}. "
            f"Valid settings keys: {sorted(allowed_settings)}."
        )

    defaults = SettingsConfig()

    dry_run = (
        _parse_bool(raw_dict["dry_run"], "settings.dry_run")
        if "dry_run" in raw_dict and raw_dict["dry_run"] is not None
        else defaults.dry_run
    )
    run_once = (
        _parse_bool(raw_dict["run_once"], "settings.run_once")
        if "run_once" in raw_dict and raw_dict["run_once"] is not None
        else defaults.run_once
    )
    interval_hours = (
        _parse_positive_number(raw_dict["interval_hours"], "settings.interval_hours")
        if "interval_hours" in raw_dict and raw_dict["interval_hours"] is not None
        else defaults.interval_hours
    )
    cron = (
        _parse_optional_non_empty_str(raw_dict["cron"], "settings.cron")
        if "cron" in raw_dict
        else defaults.cron
    )
    delete_files = (
        _parse_bool(raw_dict["delete_files"], "settings.delete_files")
        if "delete_files" in raw_dict and raw_dict["delete_files"] is not None
        else defaults.delete_files
    )
    add_exclusion = (
        _parse_bool(raw_dict["add_exclusion"], "settings.add_exclusion")
        if "add_exclusion" in raw_dict and raw_dict["add_exclusion"] is not None
        else defaults.add_exclusion
    )
    timeout_seconds = (
        _parse_positive_number(raw_dict["timeout_seconds"], "settings.timeout_seconds")
        if "timeout_seconds" in raw_dict and raw_dict["timeout_seconds"] is not None
        else defaults.timeout_seconds
    )
    abort_on_empty = (
        _parse_bool(
            raw_dict["abort_on_empty_plex_collections"],
            "settings.abort_on_empty_plex_collections",
        )
        if "abort_on_empty_plex_collections" in raw_dict
        and raw_dict["abort_on_empty_plex_collections"] is not None
        else defaults.abort_on_empty_plex_collections
    )
    log_file = (
        _parse_optional_non_empty_str(raw_dict["log_file"], "settings.log_file")
        if "log_file" in raw_dict
        else defaults.log_file
    )

    raw_max_bytes = raw_dict.get("log_max_bytes")
    if raw_max_bytes is None:
        log_max_bytes = defaults.log_max_bytes
    elif isinstance(raw_max_bytes, bool) or not isinstance(raw_max_bytes, int) or raw_max_bytes < 0:
        raise ConfigError("'settings.log_max_bytes' must be a non-negative integer.")
    else:
        log_max_bytes = raw_max_bytes

    raw_backup_count = raw_dict.get("log_backup_count")
    if raw_backup_count is None:
        log_backup_count = defaults.log_backup_count
    elif (
        isinstance(raw_backup_count, bool)
        or not isinstance(raw_backup_count, int)
        or raw_backup_count < 0
    ):
        raise ConfigError("'settings.log_backup_count' must be a non-negative integer.")
    else:
        log_backup_count = raw_backup_count

    env_dry_run = env.get("DRY_RUN", "").strip()
    if env_dry_run:
        dry_run = _parse_env_bool(env_dry_run, "DRY_RUN")

    env_run_once = env.get("RUN_ONCE", "").strip()
    if env_run_once:
        run_once = _parse_env_bool(env_run_once, "RUN_ONCE")

    env_cron = env.get("CRON", "").strip()
    if env_cron:
        cron = env_cron

    if cron is not None:
        try:
            parse_cron(cron)
        except ValueError as exc:
            raise ConfigError(f"Invalid 'settings.cron': {exc}") from exc

    env_log_file = env.get("LOG_FILE", "").strip()
    if env_log_file:
        log_file = env_log_file

    return SettingsConfig(
        dry_run=dry_run,
        run_once=run_once,
        interval_hours=interval_hours,
        cron=cron,
        delete_files=delete_files,
        add_exclusion=add_exclusion,
        timeout_seconds=timeout_seconds,
        abort_on_empty_plex_collections=abort_on_empty,
        log_file=log_file,
        log_max_bytes=log_max_bytes,
        log_backup_count=log_backup_count,
    )


def _parse_webhook(raw: Any, env: Mapping[str, str]) -> WebhookConfig:
    if raw is None:
        raw_dict: dict[str, Any] = {}
    elif isinstance(raw, dict):
        raw_dict = raw
    else:
        raise ConfigError("Invalid 'webhook' section: expected a mapping.")

    allowed_webhook = {"enabled", "host", "port", "path", "secret", "run_on_start"}
    unknown_webhook = set(raw_dict.keys()) - allowed_webhook
    if unknown_webhook:
        raise ConfigError(
            f"Unknown key(s) in 'webhook': {sorted(unknown_webhook)}. "
            f"Valid webhook keys: {sorted(allowed_webhook)}."
        )

    defaults = WebhookConfig()

    enabled = (
        _parse_bool(raw_dict["enabled"], "webhook.enabled")
        if "enabled" in raw_dict and raw_dict["enabled"] is not None
        else defaults.enabled
    )
    host = (
        _parse_optional_non_empty_str(raw_dict["host"], "webhook.host") or defaults.host
        if "host" in raw_dict
        else defaults.host
    )
    raw_port = raw_dict.get("port")
    if raw_port is None:
        port = defaults.port
    elif isinstance(raw_port, bool) or not isinstance(raw_port, int) or not (1 <= raw_port <= 65535):
        raise ConfigError("'webhook.port' must be an integer between 1 and 65535.")
    else:
        port = raw_port

    raw_path = _parse_optional_non_empty_str(raw_dict.get("path"), "webhook.path")
    if raw_path is None:
        path = defaults.path
    else:
        if not raw_path.startswith("/"):
            raise ConfigError("'webhook.path' must start with '/'.")
        path = raw_path.rstrip("/") or "/"

    secret = _parse_optional_non_empty_str(raw_dict.get("secret"), "webhook.secret")
    if secret is None:
        env_secret = env.get("WEBHOOK_SECRET", "").strip()
        secret = env_secret or None

    run_on_start = (
        _parse_bool(raw_dict["run_on_start"], "webhook.run_on_start")
        if "run_on_start" in raw_dict and raw_dict["run_on_start"] is not None
        else defaults.run_on_start
    )

    env_enabled = env.get("WEBHOOK_ENABLED", "").strip()
    if env_enabled:
        enabled = _parse_env_bool(env_enabled, "WEBHOOK_ENABLED")

    env_host = env.get("WEBHOOK_HOST", "").strip()
    if env_host:
        host = env_host

    env_port = env.get("WEBHOOK_PORT", "").strip()
    if env_port:
        try:
            parsed_port = int(env_port)
        except ValueError as exc:
            raise ConfigError(
                f"Invalid integer for environment variable WEBHOOK_PORT: {env_port!r}."
            ) from exc
        if not (1 <= parsed_port <= 65535):
            raise ConfigError("Environment variable WEBHOOK_PORT must be between 1 and 65535.")
        port = parsed_port

    return WebhookConfig(
        enabled=enabled,
        host=host,
        port=port,
        path=path,
        secret=secret,
        run_on_start=run_on_start,
    )


def load_config(
    config_path: str | Path | None = None,
    env: Mapping[str, str] | None = None,
) -> AppConfig:
    """Load, parse, and validate configuration from YAML and environment variables."""
    effective_env = os.environ if env is None else env
    env_config_path = effective_env.get("CONFIG_PATH", "").strip()
    if config_path is not None:
        resolved_path = Path(config_path)
        is_explicit_path = True
    elif env_config_path:
        resolved_path = Path(env_config_path)
        is_explicit_path = env_config_path != DEFAULT_CONFIG_PATH
    else:
        resolved_path = Path(DEFAULT_CONFIG_PATH)
        is_explicit_path = False

    if not resolved_path.is_file():
        if is_explicit_path:
            raise ConfigError(f"Configuration file not found: {resolved_path}")
        logger.info(
            "Configuration file %s not found; loading configuration from environment variables.",
            resolved_path,
        )
        data: dict[str, Any] = {}
    else:
        try:
            raw_text = resolved_path.read_text(encoding="utf-8")
        except OSError as exc:
            raise ConfigError(f"Unable to read configuration file {resolved_path}: {exc}") from exc

        try:
            data = yaml.safe_load(raw_text)
        except yaml.YAMLError as exc:
            raise ConfigError(f"Failed to parse YAML in {resolved_path}: {exc}") from exc

        if not isinstance(data, dict):
            raise ConfigError(
                f"Configuration file {resolved_path} must contain a top-level YAML mapping."
            )

    allowed_top_level = {"plex", "radarr", "seerr", "collections", "settings", "webhook"}
    unknown_top_level = set(data.keys()) - allowed_top_level
    if unknown_top_level:
        raise ConfigError(
            f"Unknown top-level key(s) in configuration: {sorted(unknown_top_level)}. "
            f"Valid top-level keys: {sorted(allowed_top_level)}."
        )

    plex = _parse_plex(data.get("plex"), effective_env)
    radarr = _parse_radarr(data.get("radarr"), effective_env)
    seerr = _parse_seerr(data.get("seerr"), effective_env)
    collections = _parse_collections(data.get("collections"))
    settings = _parse_settings(data.get("settings"), effective_env)
    webhook = _parse_webhook(data.get("webhook"), effective_env)

    return AppConfig(
        plex=plex,
        radarr=radarr,
        collections=collections,
        settings=settings,
        webhook=webhook,
        seerr=seerr,
    )
