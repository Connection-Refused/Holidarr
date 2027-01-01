"""Unit tests for Plex and Radarr HTTP clients."""

from __future__ import annotations

from typing import Any
from unittest.mock import MagicMock

import pytest
import requests

from app.clients import PlexClient, PlexClientError, RadarrClient, RadarrClientError
from app.config import PlexConfig, RadarrConfig


def _mock_response(
    *,
    status_code: int = 200,
    json_data: Any = None,
    json_error: Exception | None = None,
    http_error: Exception | None = None,
) -> MagicMock:
    resp = MagicMock(spec=requests.Response)
    resp.status_code = status_code
    if http_error is not None:
        resp.raise_for_status.side_effect = http_error
    else:
        resp.raise_for_status.return_value = None
    if json_error is not None:
        resp.json.side_effect = json_error
    else:
        resp.json.return_value = json_data
    return resp


def test_plex_get_collections_resolves_library_and_headers() -> None:
    session = MagicMock(spec=requests.Session)
    session.get.side_effect = [
        _mock_response(
            json_data={
                "MediaContainer": {
                    "Directory": [
                        {"key": "1", "title": "TV Shows", "type": "show"},
                        {"key": "3", "title": "Movies", "type": "movie"},
                    ]
                }
            }
        ),
        _mock_response(
            json_data={
                "MediaContainer": {
                    "Metadata": [
                        {"title": "Christmas Movies"},
                        {"title": "  Halloween Movies  "},
                        {"title": ""},
                    ]
                }
            }
        ),
    ]

    client = PlexClient(
        PlexConfig(url="http://plex:32400", token="secret-plex-tok", library_name="Movies"),
        timeout_seconds=15,
        session=session,
    )
    collections = client.get_collections()

    assert collections == ["Christmas Movies", "Halloween Movies"]
    assert session.get.call_args_list[0].args[0] == "http://plex:32400/library/sections"
    session.get.assert_called_with(
        "http://plex:32400/library/sections/3/collections",
        headers={"X-Plex-Token": "secret-plex-tok", "Accept": "application/json"},
        timeout=15,
    )


def test_plex_get_collections_handles_missing_metadata_key() -> None:
    session = MagicMock(spec=requests.Session)
    session.get.side_effect = [
        _mock_response(
            json_data={"MediaContainer": {"Directory": [{"key": "1", "title": "Movies", "type": "movie"}]}}
        ),
        _mock_response(json_data={"MediaContainer": {"size": 0}}),
    ]

    client = PlexClient(
        PlexConfig(url="http://plex:32400", token="tok", library_name="Movies"),
        session=session,
    )
    assert client.get_collections() == []


def test_plex_get_collections_resolves_library_name_case_insensitively() -> None:
    session = MagicMock(spec=requests.Session)
    session.get.side_effect = [
        _mock_response(
            json_data={
                "MediaContainer": {
                    "Directory": [
                        {"key": "1", "title": "TV Shows", "type": "show"},
                        {"key": "5", "title": "Movies", "type": "movie"},
                    ]
                }
            }
        ),
        _mock_response(
            json_data={"MediaContainer": {"Metadata": [{"title": "Easter Movies"}]}}
        ),
    ]

    client = PlexClient(
        PlexConfig(url="http://plex:32400", token="tok", library_name="movies"),
        session=session,
    )
    assert client.get_collections() == ["Easter Movies"]
    assert session.get.call_args_list[0].args[0] == "http://plex:32400/library/sections"
    assert session.get.call_args_list[1].args[0] == "http://plex:32400/library/sections/5/collections"


def test_plex_library_name_prefers_movie_type_on_duplicate_title() -> None:
    session = MagicMock(spec=requests.Session)
    session.get.return_value = _mock_response(
        json_data={
            "MediaContainer": {
                "Directory": [
                    {"key": "2", "title": "Holiday", "type": "show"},
                    {"key": "7", "title": "Holiday", "type": "movie"},
                ]
            }
        }
    )

    client = PlexClient(
        PlexConfig(url="http://plex:32400", token="tok", library_name="Holiday"),
        session=session,
    )
    assert client.resolve_section_id() == "7"


def test_plex_library_name_not_found_and_ambiguous_errors() -> None:
    session = MagicMock(spec=requests.Session)
    session.get.return_value = _mock_response(
        json_data={"MediaContainer": {"Directory": [{"key": "1", "title": "Films", "type": "movie"}]}}
    )
    client = PlexClient(
        PlexConfig(url="http://plex:32400", token="tok", library_name="Movies"),
        session=session,
    )
    with pytest.raises(PlexClientError, match="Available libraries"):
        client.resolve_section_id()

    session.get.return_value = _mock_response(
        json_data={
            "MediaContainer": {
                "Directory": [
                    {"key": "1", "title": "Movies", "type": "movie"},
                    {"key": "2", "title": "Movies", "type": "movie"},
                ]
            }
        }
    )
    with pytest.raises(PlexClientError, match="Multiple Plex libraries match"):
        client.resolve_section_id()


def test_plex_error_redacts_token_and_validates_json() -> None:
    session = MagicMock(spec=requests.Session)
    secret = "plex-super-secret-value"
    session.get.side_effect = requests.ConnectionError(f"failed with token={secret}")

    client = PlexClient(
        PlexConfig(url="http://plex:32400", token=secret, library_name="Movies"),
        session=session,
    )
    with pytest.raises(PlexClientError) as exc_info:
        client.get_collections()
    assert secret not in str(exc_info.value)
    assert "[REDACTED]" in str(exc_info.value)

    session.get.side_effect = None
    session.get.return_value = _mock_response(json_data={"unexpected": True})
    with pytest.raises(PlexClientError, match="MediaContainer"):
        client.get_collections()


def test_radarr_get_tags_and_movies_with_url_base() -> None:
    session = MagicMock(spec=requests.Session)
    session.get.side_effect = [
        _mock_response(json_data=[{"id": 1, "label": "seasonal-christmas"}]),
        _mock_response(json_data=[{"id": 10, "title": "Elf", "hasFile": False, "tags": [1]}]),
    ]

    client = RadarrClient(
        RadarrConfig(url="http://radarr:7878/radarr", api_key="secret-radarr-key"),
        timeout_seconds=20,
        session=session,
    )

    assert client.get_tags() == [{"id": 1, "label": "seasonal-christmas"}]
    assert client.get_movies() == [{"id": 10, "title": "Elf", "hasFile": False, "tags": [1]}]

    assert session.get.call_args_list[0].args[0] == "http://radarr:7878/radarr/api/v3/tag"
    assert session.get.call_args_list[0].kwargs["headers"] == {
        "X-Api-Key": "secret-radarr-key",
        "Accept": "application/json",
    }
    assert session.get.call_args_list[1].args[0] == "http://radarr:7878/radarr/api/v3/movie"


def test_radarr_delete_movie_params_and_error_redaction() -> None:
    session = MagicMock(spec=requests.Session)
    session.delete.return_value = _mock_response(status_code=200)

    secret = "radarr-secret-xyz"
    client = RadarrClient(
        RadarrConfig(url="http://radarr:7878", api_key=secret),
        timeout_seconds=10,
        session=session,
    )

    client.delete_movie(42)
    session.delete.assert_called_with(
        "http://radarr:7878/api/v3/movie/42",
        headers={"X-Api-Key": secret, "Accept": "application/json"},
        params={"deleteFiles": "false", "addImportExclusion": "false"},
        timeout=10,
    )

    client.delete_movie(99, delete_files=True, add_exclusion=True)
    session.delete.assert_called_with(
        "http://radarr:7878/api/v3/movie/99",
        headers={"X-Api-Key": secret, "Accept": "application/json"},
        params={"deleteFiles": "true", "addImportExclusion": "true"},
        timeout=10,
    )

    session.delete.side_effect = requests.HTTPError(f"500 Server Error apikey={secret}")
    with pytest.raises(RadarrClientError) as exc_info:
        client.delete_movie(55)
    assert secret not in str(exc_info.value)
    assert "[REDACTED]" in str(exc_info.value)


def test_radarr_rejects_non_list_payload() -> None:
    session = MagicMock(spec=requests.Session)
    session.get.return_value = _mock_response(json_data={"error": "not a list"})
    client = RadarrClient(RadarrConfig(url="http://radarr:7878", api_key="key"), session=session)

    with pytest.raises(RadarrClientError, match="expected a list"):
        client.get_movies()
