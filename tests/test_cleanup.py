"""Unit tests for seasonal cleanup orchestration and safety guards."""

from __future__ import annotations

from unittest.mock import MagicMock

from app.cleanup import run_cleanup
from app.clients import PlexClient, RadarrClient, RadarrClientError, SeerrClient
from app.config import AppConfig, PlexConfig, RadarrConfig, SettingsConfig


def _make_config(
    *,
    collections: dict[str, str] | None = None,
    dry_run: bool = False,
    delete_files: bool = False,
    add_exclusion: bool = False,
    abort_on_empty_plex_collections: bool = True,
) -> AppConfig:
    return AppConfig(
        plex=PlexConfig(url="http://plex:32400", token="plex-tok", library_name="Movies"),
        radarr=RadarrConfig(url="http://radarr:7878", api_key="radarr-key"),
        collections=collections
        or {
            "seasonal-christmas": "Christmas Movies",
            "seasonal-halloween": "Halloween Movies",
            "seasonal-easter": "Easter Movies",
        },
        settings=SettingsConfig(
            dry_run=dry_run,
            run_once=True,
            delete_files=delete_files,
            add_exclusion=add_exclusion,
            abort_on_empty_plex_collections=abort_on_empty_plex_collections,
        ),
    )


def test_deletes_only_undownloaded_movies_for_missing_plex_collections() -> None:
    plex = MagicMock(spec=PlexClient)
    radarr = MagicMock(spec=RadarrClient)

    # Christmas is active in Plex (different casing); Halloween & Easter are absent.
    plex.get_collections.return_value = ["christmas movies", "Top 250"]
    radarr.get_tags.return_value = [
        {"id": 1, "label": "seasonal-christmas"},
        {"id": 2, "label": "Seasonal-Halloween"},
        {"id": 3, "label": "seasonal-easter"},
        {"id": 9, "label": "other-tag"},
    ]
    radarr.get_movies.return_value = [
        # Undownloaded + inactive Halloween -> DELETE
        {"id": 101, "title": "Hocus Pocus", "year": 1993, "hasFile": False, "tags": [2]},
        # Downloaded + inactive Halloween -> KEEP (hasFile=True)
        {"id": 102, "title": "Halloween", "year": 1978, "hasFile": True, "tags": [2]},
        # Missing hasFile field -> KEEP (defensive strict False check)
        {"id": 103, "title": "Unknown Status", "year": 2000, "tags": [2]},
        # Undownloaded + active Christmas -> KEEP
        {"id": 104, "title": "Elf", "year": 2003, "hasFile": False, "tags": [1]},
        # Undownloaded + BOTH inactive Halloween AND active Christmas -> KEEP (overlap protection)
        {
            "id": 105,
            "title": "The Nightmare Before Christmas",
            "year": 1993,
            "hasFile": False,
            "tags": [1, 2],
        },
        # Undownloaded + TWO inactive tags (Halloween + Easter) -> DELETE ONCE
        {"id": 106, "title": "Dual Inactive", "year": 2020, "hasFile": False, "tags": [2, 3]},
        # Undownloaded + unrelated tag -> KEEP
        {"id": 107, "title": "Unrelated Movie", "year": 2022, "hasFile": False, "tags": [9]},
    ]

    result = run_cleanup(_make_config(dry_run=False), plex, radarr)

    assert result.aborted is False
    assert result.has_failures is False
    assert [c.movie_id for c in result.candidates] == [106, 101]  # Sorted alphabetically
    assert [c.movie_id for c in result.deleted] == [106, 101]
    assert [s.movie_id for s in result.skipped_due_to_active_tag] == [105]
    assert radarr.delete_movie.call_count == 2
    radarr.delete_movie.assert_any_call(101, delete_files=False, add_exclusion=False)
    radarr.delete_movie.assert_any_call(106, delete_files=False, add_exclusion=False)


def test_dry_run_logs_candidates_without_deleting() -> None:
    plex = MagicMock(spec=PlexClient)
    radarr = MagicMock(spec=RadarrClient)

    plex.get_collections.return_value = ["Christmas Movies"]
    radarr.get_tags.return_value = [{"id": 2, "label": "seasonal-halloween"}]
    radarr.get_movies.return_value = [
        {"id": 201, "title": "Scream", "year": 1996, "hasFile": False, "tags": [2]},
    ]

    result = run_cleanup(_make_config(dry_run=True), plex, radarr)

    assert result.dry_run is True
    assert [c.movie_id for c in result.candidates] == [201]
    assert result.deleted == []
    assert result.failed == []
    radarr.delete_movie.assert_not_called()


def test_empty_plex_collections_aborts_when_guard_enabled() -> None:
    plex = MagicMock(spec=PlexClient)
    radarr = MagicMock(spec=RadarrClient)
    plex.get_collections.return_value = []

    result = run_cleanup(
        _make_config(dry_run=False, abort_on_empty_plex_collections=True),
        plex,
        radarr,
    )

    assert result.aborted is True
    assert result.abort_reason is not None
    assert result.plex_collection_count == 0
    radarr.get_tags.assert_not_called()
    radarr.get_movies.assert_not_called()
    radarr.delete_movie.assert_not_called()


def test_empty_plex_collections_proceeds_when_guard_disabled() -> None:
    plex = MagicMock(spec=PlexClient)
    radarr = MagicMock(spec=RadarrClient)
    plex.get_collections.return_value = []
    radarr.get_tags.return_value = [{"id": 2, "label": "seasonal-halloween"}]
    radarr.get_movies.return_value = [
        {"id": 301, "title": "Ghostbusters", "year": 1984, "hasFile": False, "tags": [2]},
    ]

    result = run_cleanup(
        _make_config(
            dry_run=False,
            delete_files=True,
            add_exclusion=True,
            abort_on_empty_plex_collections=False,
        ),
        plex,
        radarr,
    )

    assert result.aborted is False
    assert [c.movie_id for c in result.deleted] == [301]
    radarr.delete_movie.assert_called_once_with(301, delete_files=True, add_exclusion=True)


def test_per_movie_delete_error_continues_remaining_movies() -> None:
    plex = MagicMock(spec=PlexClient)
    radarr = MagicMock(spec=RadarrClient)

    plex.get_collections.return_value = ["Christmas Movies"]
    radarr.get_tags.return_value = [{"id": 2, "label": "seasonal-halloween"}]
    radarr.get_movies.return_value = [
        {"id": 1, "title": "Alpha Horror", "year": 2001, "hasFile": False, "tags": [2]},
        {"id": 2, "title": "Beta Horror", "year": 2002, "hasFile": False, "tags": [2]},
        {"id": 3, "title": "Gamma Horror", "year": 2003, "hasFile": False, "tags": [2]},
    ]
    radarr.delete_movie.side_effect = [
        None,
        RadarrClientError("HTTP 500 deleting movie 2"),
        None,
    ]

    result = run_cleanup(_make_config(dry_run=False), plex, radarr)

    assert result.has_failures is True
    assert [c.movie_id for c in result.deleted] == [1, 3]
    assert len(result.failed) == 1
    assert result.failed[0].movie_id == 2
    assert "HTTP 500" in result.failed[0].error


def test_all_collections_active_skips_radarr_calls() -> None:
    plex = MagicMock(spec=PlexClient)
    radarr = MagicMock(spec=RadarrClient)
    plex.get_collections.return_value = [
        "Christmas Movies",
        "Halloween Movies",
        "Easter Movies",
    ]

    result = run_cleanup(_make_config(dry_run=False), plex, radarr)

    assert result.inactive_mappings == {}
    assert len(result.active_mappings) == 3
    radarr.get_tags.assert_not_called()
    radarr.get_movies.assert_not_called()


def test_missing_radarr_tags_skips_fetching_movies() -> None:
    plex = MagicMock(spec=PlexClient)
    radarr = MagicMock(spec=RadarrClient)
    plex.get_collections.return_value = ["Christmas Movies"]
    radarr.get_tags.return_value = [{"id": 1, "label": "unrelated-tag"}]

    result = run_cleanup(_make_config(dry_run=False), plex, radarr)

    assert result.candidates == []
    radarr.get_movies.assert_not_called()
    radarr.delete_movie.assert_not_called()


def test_skips_undownloaded_movies_requested_in_seerr() -> None:
    plex = MagicMock(spec=PlexClient)
    radarr = MagicMock(spec=RadarrClient)
    seerr = MagicMock(spec=SeerrClient)

    plex.get_collections.return_value = ["Halloween Movies"]
    radarr.get_tags.return_value = [{"id": 1, "label": "seasonal-christmas"}]
    radarr.get_movies.return_value = [
        # Requested in Seerr -> KEEP
        {
            "id": 5696,
            "tmdbId": 11111,
            "title": "Christmas Snow",
            "year": 1986,
            "hasFile": False,
            "tags": [1],
        },
        # Not requested in Seerr -> DELETE
        {
            "id": 9999,
            "tmdbId": 22222,
            "title": "Unrequested Holiday Movie",
            "year": 2020,
            "hasFile": False,
            "tags": [1],
        },
    ]
    seerr.get_requested_movie_tmdb_ids.return_value = {11111}

    result = run_cleanup(_make_config(dry_run=False), plex, radarr, seerr_client=seerr)

    assert [c.movie_id for c in result.candidates] == [9999]
    assert [c.movie_id for c in result.deleted] == [9999]
    assert [s.movie_id for s in result.skipped_due_to_seerr] == [5696]
    assert result.skipped_due_to_seerr[0].tmdb_id == 11111
    radarr.delete_movie.assert_called_once_with(9999, delete_files=False, add_exclusion=False)


def test_skips_seerr_call_when_no_inactive_radarr_tags() -> None:
    plex = MagicMock(spec=PlexClient)
    radarr = MagicMock(spec=RadarrClient)
    seerr = MagicMock(spec=SeerrClient)

    plex.get_collections.return_value = ["Christmas Movies"]
    radarr.get_tags.return_value = [{"id": 99, "label": "unrelated"}]

    result = run_cleanup(_make_config(dry_run=False), plex, radarr, seerr_client=seerr)

    assert result.candidates == []
    seerr.get_requested_movie_tmdb_ids.assert_not_called()
