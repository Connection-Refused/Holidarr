"""Unit tests for configuration loading, defaults, overrides, and validation."""

from __future__ import annotations

from pathlib import Path

import pytest

from app.config import (
    DEFAULT_COLLECTIONS,
    ConfigError,
    load_config,
)


def _write_yaml(tmp_path: Path, content: str, name: str = "config.yml") -> Path:
    path = tmp_path / name
    path.write_text(content, encoding="utf-8")
    return path


def test_minimal_config_uses_defaults(tmp_path: Path) -> None:
    cfg_path = _write_yaml(
        tmp_path,
        """
plex:
  url: http://plex.local:32400/
  token: plex-secret-123
radarr:
  url: http://radarr.local:7878/
  api_key: radarr-secret-456
""",
    )

    cfg = load_config(cfg_path, env={})

    assert cfg.plex.url == "http://plex.local:32400"
    assert cfg.plex.token == "plex-secret-123"
    assert cfg.plex.library_name == "Movies"
    assert cfg.radarr.url == "http://radarr.local:7878"
    assert cfg.radarr.api_key == "radarr-secret-456"
    assert cfg.seerr is None
    assert cfg.collections == DEFAULT_COLLECTIONS
    assert cfg.settings.dry_run is True
    assert cfg.settings.run_once is True
    assert cfg.settings.interval_hours == 24.0
    assert cfg.settings.delete_files is False
    assert cfg.settings.add_exclusion is False
    assert cfg.settings.timeout_seconds == 30.0
    assert cfg.settings.abort_on_empty_plex_collections is True
    assert cfg.settings.log_file == "/config/logs/holidarr.log"
    assert cfg.settings.log_max_bytes == 5 * 1024 * 1024
    assert cfg.settings.log_backup_count == 3


@pytest.mark.parametrize("collections_block", ["", "collections: null\n", "collections: {}\n", "collections: []\n"])
def test_collections_omitted_null_or_empty_uses_kometa_defaults(
    tmp_path: Path, collections_block: str
) -> None:
    cfg_path = _write_yaml(
        tmp_path,
        f"""
plex:
  url: http://plex:32400
  token: tok
radarr:
  url: http://radarr:7878
  api_key: key
{collections_block}
""",
    )

    cfg = load_config(cfg_path, env={})
    assert cfg.collections == {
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


def test_collections_dict_and_list_formats(tmp_path: Path) -> None:
    dict_cfg_path = _write_yaml(
        tmp_path,
        """
plex:
  url: http://plex:32400
  token: tok
radarr:
  url: http://radarr:7878
  api_key: key
collections:
  seasonal-xmas: Christmas Movies
  seasonal-spooky: Halloween Movies
""",
        name="dict.yml",
    )
    list_cfg_path = _write_yaml(
        tmp_path,
        """
plex:
  url: http://plex:32400
  token: tok
radarr:
  url: http://radarr:7878
  api_key: key
collections:
  - tag: seasonal-xmas
    collection: Christmas Movies
  - tag: seasonal-spooky
    collection: Halloween Movies
""",
        name="list.yml",
    )

    dict_cfg = load_config(dict_cfg_path, env={})
    list_cfg = load_config(list_cfg_path, env={})

    expected = {
        "seasonal-xmas": "Christmas Movies",
        "seasonal-spooky": "Halloween Movies",
    }
    assert dict_cfg.collections == expected
    assert list_cfg.collections == expected


@pytest.mark.parametrize(
    "bad_collections,match",
    [
        ("collections: Christmas Movies\n", "Invalid 'collections' format"),
        ("collections: 123\n", "Invalid 'collections' format"),
        ("collections:\n  - Christmas Movies\n", "expected an object"),
        ("collections:\n  - tag: seasonal-xmas\n", "both 'tag' and 'collection'"),
        ("collections:\n  - collection: Christmas Movies\n", "both 'tag' and 'collection'"),
        (
            "collections:\n  - tag: seasonal-xmas\n    collection: Christmas\n    extra: bad\n",
            "unexpected key",
        ),
        ("collections:\n  seasonal-xmas: ''\n", "non-empty string"),
        ("collections:\n  seasonal-xmas: 42\n", "non-empty string"),
        (
            "collections:\n  seasonal-xmas: Christmas\n  Seasonal-Xmas: Holiday\n",
            "Duplicate Radarr tag",
        ),
        (
            "collections:\n  - tag: seasonal-xmas\n    collection: A\n  - tag: SEASONAL-XMAS\n    collection: B\n",
            "Duplicate Radarr tag",
        ),
    ],
)
def test_invalid_collections_shapes_rejected(
    tmp_path: Path, bad_collections: str, match: str
) -> None:
    cfg_path = _write_yaml(
        tmp_path,
        f"""
plex:
  url: http://plex:32400
  token: tok
radarr:
  url: http://radarr:7878
  api_key: key
{bad_collections}
""",
    )
    with pytest.raises(ConfigError, match=match):
        load_config(cfg_path, env={})


def test_env_fallbacks_and_overrides(tmp_path: Path) -> None:
    cfg_path = _write_yaml(
        tmp_path,
        """
plex:
  url: ""
  token: ""
radarr: {}
settings:
  dry_run: true
  run_once: true
  interval_hours: 12
  delete_files: false
  add_exclusion: false
  timeout_seconds: 15
  abort_on_empty_plex_collections: false
""",
    )

    env = {
        "CONFIG_PATH": str(cfg_path),
        "PLEX_URL": "http://plex-env:32400/",
        "PLEX_TOKEN": "env-plex-token",
        "PLEX_LIBRARY_NAME": "Env Movies",
        "RADARR_URL": "http://radarr-env:7878/",
        "RADARR_API_KEY": "env-radarr-key",
        "DRY_RUN": "false",
        "RUN_ONCE": "0",
    }
    cfg = load_config(env=env)

    assert cfg.plex.url == "http://plex-env:32400"
    assert cfg.plex.token == "env-plex-token"
    assert cfg.plex.library_name == "Env Movies"
    assert cfg.radarr.url == "http://radarr-env:7878"
    assert cfg.radarr.api_key == "env-radarr-key"
    assert cfg.settings.dry_run is False
    assert cfg.settings.run_once is False
    assert cfg.settings.interval_hours == 12.0
    assert cfg.settings.timeout_seconds == 15.0
    assert cfg.settings.abort_on_empty_plex_collections is False


def test_yaml_values_take_precedence_over_env_fallbacks(tmp_path: Path) -> None:
    cfg_path = _write_yaml(
        tmp_path,
        """
plex:
  url: http://plex:32400
  token: yaml-plex-token
  library_name: YAML Movies
radarr:
  url: http://radarr:7878
  api_key: yaml-radarr-key
""",
    )
    cfg = load_config(
        cfg_path,
        env={
            "PLEX_URL": "http://plex-env:32400",
            "PLEX_TOKEN": "env-plex-token",
            "PLEX_LIBRARY_NAME": "Env Movies",
            "RADARR_URL": "http://radarr-env:7878",
            "RADARR_API_KEY": "env-radarr-key",
        },
    )
    assert cfg.plex.url == "http://plex:32400"
    assert cfg.plex.token == "yaml-plex-token"
    assert cfg.plex.library_name == "YAML Movies"
    assert cfg.radarr.url == "http://radarr:7878"
    assert cfg.radarr.api_key == "yaml-radarr-key"


def test_plex_library_name_handling(tmp_path: Path) -> None:
    lib_cfg = _write_yaml(
        tmp_path,
        """
plex:
  url: http://plex:32400
  token: tok
  library_name: Films
radarr:
  url: http://radarr:7878
  api_key: key
""",
        name="lib.yml",
    )
    cfg = load_config(lib_cfg, env={})
    assert cfg.plex.library_name == "Films"

    section_id_cfg = _write_yaml(
        tmp_path,
        """
plex:
  url: http://plex:32400
  token: tok
  section_id: "2"
radarr:
  url: http://radarr:7878
  api_key: key
""",
        name="sec.yml",
    )
    with pytest.raises(ConfigError, match="Unknown key\\(s\\) in 'plex'"):
        load_config(section_id_cfg, env={})


def test_validation_errors_for_missing_credentials_and_invalid_settings(tmp_path: Path) -> None:
    no_plex_url = _write_yaml(
        tmp_path,
        """
plex:
  token: tok
radarr:
  url: http://radarr:7878
  api_key: key
""",
        name="no_plex_url.yml",
    )
    with pytest.raises(ConfigError, match="PLEX_URL"):
        load_config(no_plex_url, env={})

    no_radarr_url = _write_yaml(
        tmp_path,
        """
plex:
  url: http://plex:32400
  token: tok
radarr:
  api_key: key
""",
        name="no_radarr_url.yml",
    )
    with pytest.raises(ConfigError, match="RADARR_URL"):
        load_config(no_radarr_url, env={})

    bad_env_url = _write_yaml(
        tmp_path,
        """
plex:
  token: tok
radarr:
  url: http://radarr:7878
  api_key: key
""",
        name="bad_env_url.yml",
    )
    with pytest.raises(ConfigError, match="plex.url"):
        load_config(bad_env_url, env={"PLEX_URL": "not-a-url"})

    no_plex_token = _write_yaml(
        tmp_path,
        """
plex:
  url: http://plex:32400
radarr:
  url: http://radarr:7878
  api_key: key
""",
        name="no_plex.yml",
    )
    with pytest.raises(ConfigError, match="PLEX_TOKEN"):
        load_config(no_plex_token, env={})

    no_radarr_key = _write_yaml(
        tmp_path,
        """
plex:
  url: http://plex:32400
  token: tok
radarr:
  url: http://radarr:7878
""",
        name="no_radarr.yml",
    )
    with pytest.raises(ConfigError, match="RADARR_API_KEY"):
        load_config(no_radarr_key, env={})

    bad_url = _write_yaml(
        tmp_path,
        """
plex:
  url: http://plex:32400?X-Plex-Token=leaked
  token: tok
radarr:
  url: http://radarr:7878
  api_key: key
""",
        name="bad_url.yml",
    )
    with pytest.raises(ConfigError, match="query parameters"):
        load_config(bad_url, env={})

    bad_env_bool = _write_yaml(
        tmp_path,
        """
plex:
  url: http://plex:32400
  token: tok
radarr:
  url: http://radarr:7878
  api_key: key
""",
        name="valid.yml",
    )
    with pytest.raises(ConfigError, match="DRY_RUN"):
        load_config(bad_env_bool, env={"DRY_RUN": "maybe"})

    bad_setting_type = _write_yaml(
        tmp_path,
        """
plex:
  url: http://plex:32400
  token: tok
radarr:
  url: http://radarr:7878
  api_key: key
settings:
  dry_run: "false"
""",
        name="bad_bool.yml",
    )
    with pytest.raises(ConfigError, match="settings.dry_run"):
        load_config(bad_setting_type, env={})

    unknown_setting = _write_yaml(
        tmp_path,
        """
plex:
  url: http://plex:32400
  token: tok
radarr:
  url: http://radarr:7878
  api_key: key
settings:
  dryrun: false
""",
        name="typo.yml",
    )
    with pytest.raises(ConfigError, match="Unknown key"):
        load_config(unknown_setting, env={})

    zero_interval = _write_yaml(
        tmp_path,
        """
plex:
  url: http://plex:32400
  token: tok
radarr:
  url: http://radarr:7878
  api_key: key
settings:
  interval_hours: 0
""",
        name="zero_interval.yml",
    )
    with pytest.raises(ConfigError, match="interval_hours"):
        load_config(zero_interval, env={})

    unknown_top = _write_yaml(
        tmp_path,
        """
plex:
  url: http://plex:32400
  token: tok
radarr:
  url: http://radarr:7878
  api_key: key
collection:
  seasonal-xmas: Christmas Movies
""",
        name="unknown_top.yml",
    )
    with pytest.raises(ConfigError, match="Unknown top-level key"):
        load_config(unknown_top, env={})

    unknown_plex = _write_yaml(
        tmp_path,
        """
plex:
  url: http://plex:32400
  token: tok
  sectionId: "2"
radarr:
  url: http://radarr:7878
  api_key: key
""",
        name="unknown_plex.yml",
    )
    with pytest.raises(ConfigError, match="Unknown key\\(s\\) in 'plex'"):
        load_config(unknown_plex, env={})


def test_missing_file_and_invalid_yaml_errors(tmp_path: Path) -> None:
    with pytest.raises(ConfigError, match="not found"):
        load_config(tmp_path / "does-not-exist.yml", env={})

    bad_yaml = _write_yaml(tmp_path, "plex: [unclosed", name="broken.yml")
    with pytest.raises(ConfigError, match="Failed to parse YAML"):
        load_config(bad_yaml, env={})

    scalar_yaml = _write_yaml(tmp_path, "just-a-string", name="scalar.yml")
    with pytest.raises(ConfigError, match="top-level YAML mapping"):
        load_config(scalar_yaml, env={})


def test_secrets_are_masked_from_repr(tmp_path: Path) -> None:
    cfg_path = _write_yaml(
        tmp_path,
        """
plex:
  url: http://plex:32400
  token: super-secret-plex-token
radarr:
  url: http://radarr:7878
  api_key: super-secret-radarr-key
""",
    )
    cfg = load_config(cfg_path, env={})
    rendered = repr(cfg)
    assert "super-secret-plex-token" not in rendered
    assert "super-secret-radarr-key" not in rendered


def test_log_file_can_be_explicitly_disabled(tmp_path: Path) -> None:
    for value in ('""', "null"):
        cfg_path = _write_yaml(
            tmp_path,
            f"""
plex:
  url: http://plex:32400
  token: tok
radarr:
  url: http://radarr:7878
  api_key: key
settings:
  log_file: {value}
""",
        )
        cfg = load_config(cfg_path, env={})
        assert cfg.settings.log_file is None


def test_config_example_yml_loads_cleanly_with_env_tokens() -> None:
    example_path = Path(__file__).resolve().parent.parent / "config.example.yml"
    cfg = load_config(
        example_path,
        env={"PLEX_TOKEN": "test-plex-tok", "RADARR_API_KEY": "test-radarr-key"},
    )
    assert cfg.collections == DEFAULT_COLLECTIONS
    assert cfg.settings.dry_run is True
    assert cfg.settings.delete_files is False
    assert cfg.settings.add_exclusion is False


def test_cron_config_and_env_override(tmp_path: Path) -> None:
    cfg_path = _write_yaml(
        tmp_path,
        """
plex:
  url: http://plex:32400
  token: tok
radarr:
  url: http://radarr:7878
  api_key: key
settings:
  run_once: false
  cron: "0 4 * * *"
""",
    )
    cfg = load_config(cfg_path, env={})
    assert cfg.settings.cron == "0 4 * * *"

    overridden = load_config(cfg_path, env={"CRON": "30 2 * * 0"})
    assert overridden.settings.cron == "30 2 * * 0"

    with pytest.raises(ConfigError, match="settings.cron"):
        load_config(cfg_path, env={"CRON": "invalid cron"})

    bad_yaml = _write_yaml(
        tmp_path,
        """
plex:
  url: http://plex:32400
  token: tok
radarr:
  url: http://radarr:7878
  api_key: key
settings:
  cron: "99 4 * * *"
""",
        name="bad_cron.yml",
    )
    with pytest.raises(ConfigError, match="settings.cron"):
        load_config(bad_yaml, env={})


def test_env_only_config_without_default_file(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(Path, "is_file", lambda self: False)

    env = {
        "CONFIG_PATH": "/config/config.yml",
        "PLEX_URL": "http://plex:32400/",
        "PLEX_TOKEN": "env-plex-token",
        "PLEX_LIBRARY_NAME": "Env Movies",
        "RADARR_URL": "http://radarr:7878/",
        "RADARR_API_KEY": "env-radarr-key",
        "DRY_RUN": "false",
        "RUN_ONCE": "false",
        "CRON": "0 4 * * *",
    }
    cfg = load_config(env=env)

    assert cfg.plex.url == "http://plex:32400"
    assert cfg.plex.token == "env-plex-token"
    assert cfg.plex.library_name == "Env Movies"
    assert cfg.radarr.url == "http://radarr:7878"
    assert cfg.radarr.api_key == "env-radarr-key"
    assert cfg.collections == DEFAULT_COLLECTIONS
    assert cfg.settings.dry_run is False
    assert cfg.settings.run_once is False
    assert cfg.settings.cron == "0 4 * * *"

    with pytest.raises(ConfigError, match="PLEX_URL"):
        load_config(env={})

    with pytest.raises(ConfigError, match="not found"):
        load_config(env={"CONFIG_PATH": "/custom/missing.yml"})


def test_seerr_config_from_yaml_and_env(tmp_path: Path) -> None:
    cfg_path = _write_yaml(
        tmp_path,
        """
plex:
  url: http://plex:32400
  token: plex-tok
radarr:
  url: http://radarr:7878
  api_key: radarr-key
seerr:
  url: http://seerr:5055/
  api_key: seerr-secret-key
""",
    )
    cfg = load_config(cfg_path, env={})
    assert cfg.seerr is not None
    assert cfg.seerr.url == "http://seerr:5055"
    assert cfg.seerr.api_key == "seerr-secret-key"
    assert "seerr-secret-key" not in repr(cfg.seerr)

    no_seerr_cfg = _write_yaml(
        tmp_path,
        """
plex:
  url: http://plex:32400
  token: plex-tok
radarr:
  url: http://radarr:7878
  api_key: radarr-key
""",
        name="no_seerr.yml",
    )
    env_cfg = load_config(
        no_seerr_cfg,
        env={"SEERR_URL": "http://seerr.env:5055/", "SEERR_API_KEY": "env-seerr-key"},
    )
    assert env_cfg.seerr is not None
    assert env_cfg.seerr.url == "http://seerr.env:5055"
    assert env_cfg.seerr.api_key == "env-seerr-key"


def test_seerr_config_validation_errors(tmp_path: Path) -> None:
    base = """
plex:
  url: http://plex:32400
  token: plex-tok
radarr:
  url: http://radarr:7878
  api_key: radarr-key
"""
    only_url = _write_yaml(tmp_path, base + "seerr:\n  url: http://seerr:5055\n", name="only_url.yml")
    with pytest.raises(ConfigError, match="Missing Seerr API key"):
        load_config(only_url, env={})

    only_key = _write_yaml(tmp_path, base + "seerr:\n  api_key: abc\n", name="only_key.yml")
    with pytest.raises(ConfigError, match="Missing Seerr URL"):
        load_config(only_key, env={})

    bad_key = _write_yaml(
        tmp_path,
        base + "seerr:\n  url: http://seerr:5055\n  api_key: abc\n  extra: 1\n",
        name="bad_key.yml",
    )
    with pytest.raises(ConfigError, match="Unknown key\\(s\\) in 'seerr'"):
        load_config(bad_key, env={})
