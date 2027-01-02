"""HTTP clients for Plex and Radarr v3 APIs."""

from __future__ import annotations

import logging
from typing import Any

import requests

from app.config import PlexConfig, RadarrConfig, SeerrConfig

logger = logging.getLogger(__name__)


class ClientError(RuntimeError):
    """Base error for Plex and Radarr API interactions."""


class PlexClientError(ClientError):
    """Raised when a Plex API request fails or returns unexpected data."""


class RadarrClientError(ClientError):
    """Raised when a Radarr API request fails or returns unexpected data."""


class SeerrClientError(ClientError):
    """Raised when a Seerr API request fails or returns unexpected data."""


def _sanitize_error(exc: Exception, secret: str) -> str:
    message = str(exc)
    if secret:
        message = message.replace(secret, "[REDACTED]")
    return message


class PlexClient:
    """Minimal Plex API client using header-based token authentication."""

    def __init__(
        self,
        config: PlexConfig,
        timeout_seconds: float = 30.0,
        session: requests.Session | None = None,
    ) -> None:
        self._config = config
        self._timeout = timeout_seconds
        self._owns_session = session is None
        self._session = session or requests.Session()
        self._headers = {
            "X-Plex-Token": config.token,
            "Accept": "application/json",
        }

    def close(self) -> None:
        if self._owns_session:
            self._session.close()

    def __enter__(self) -> PlexClient:
        return self

    def __exit__(self, *_: object) -> None:
        self.close()

    def _get_json(self, path: str) -> dict[str, Any]:
        url = f"{self._config.url}{path}"
        try:
            response = self._session.get(
                url,
                headers=self._headers,
                timeout=self._timeout,
            )
            response.raise_for_status()
        except requests.RequestException as exc:
            raise PlexClientError(
                f"Plex request failed for {path}: {_sanitize_error(exc, self._config.token)}"
            ) from exc

        try:
            payload = response.json()
        except ValueError as exc:
            raise PlexClientError(
                f"Plex returned non-JSON response for {path} (status {response.status_code})."
            ) from exc

        if not isinstance(payload, dict) or not isinstance(payload.get("MediaContainer"), dict):
            raise PlexClientError(
                f"Plex returned unexpected JSON structure for {path}: missing 'MediaContainer'."
            )
        return payload

    def resolve_section_id(self) -> str:
        """Resolve the Plex library section ID by configured library_name."""
        library_name = self._config.library_name
        if not library_name or not library_name.strip():
            raise PlexClientError("plex.library_name is not configured.")

        payload = self._get_json("/library/sections")
        directories = payload["MediaContainer"].get("Directory") or []
        if not isinstance(directories, list):
            raise PlexClientError("Plex '/library/sections' response contained invalid 'Directory' data.")

        target = library_name.strip().casefold()
        matches = [
            entry
            for entry in directories
            if isinstance(entry, dict)
            and isinstance(entry.get("title"), str)
            and entry["title"].strip().casefold() == target
        ]

        if len(matches) > 1:
            movie_matches = [entry for entry in matches if entry.get("type") == "movie"]
            if len(movie_matches) == 1:
                matches = movie_matches

        if not matches:
            available = [
                entry.get("title", "<unknown>")
                for entry in directories
                if isinstance(entry, dict)
            ]
            raise PlexClientError(
                f"Plex library {library_name!r} not found. Available libraries: {available}"
            )

        if len(matches) > 1:
            keys = [str(entry.get("key")) for entry in matches]
            raise PlexClientError(
                f"Multiple Plex libraries match {library_name!r} (section IDs: {keys}). "
                "Ensure 'plex.library_name' uniquely identifies a single library."
            )

        key = matches[0].get("key")
        if key is None or not str(key).strip():
            raise PlexClientError(
                f"Matched Plex library {library_name!r} is missing a valid section 'key'."
            )

        section_id = str(key).strip()
        logger.info("Resolved Plex library %r to section_id=%s.", library_name, section_id)
        return section_id

    def get_collections(self) -> list[str]:
        """Fetch live collection titles for the configured Plex library section."""
        section_id = self.resolve_section_id()
        payload = self._get_json(f"/library/sections/{section_id}/collections")
        metadata = payload["MediaContainer"].get("Metadata") or []
        if not isinstance(metadata, list):
            raise PlexClientError(
                f"Plex collections response for section {section_id} contained invalid 'Metadata'."
            )

        titles = [
            item["title"].strip()
            for item in metadata
            if isinstance(item, dict)
            and isinstance(item.get("title"), str)
            and item["title"].strip()
        ]
        logger.info("Fetched %d live collection(s) from Plex section %s.", len(titles), section_id)
        return titles


class RadarrClient:
    """Minimal Radarr v3 API client using header-based API key authentication."""

    def __init__(
        self,
        config: RadarrConfig,
        timeout_seconds: float = 30.0,
        session: requests.Session | None = None,
    ) -> None:
        self._config = config
        self._timeout = timeout_seconds
        self._owns_session = session is None
        self._session = session or requests.Session()
        self._headers = {
            "X-Api-Key": config.api_key,
            "Accept": "application/json",
        }

    def close(self) -> None:
        if self._owns_session:
            self._session.close()

    def __enter__(self) -> RadarrClient:
        return self

    def __exit__(self, *_: object) -> None:
        self.close()

    def _get_json_list(self, path: str) -> list[dict[str, Any]]:
        url = f"{self._config.url}{path}"
        try:
            response = self._session.get(
                url,
                headers=self._headers,
                timeout=self._timeout,
            )
            response.raise_for_status()
        except requests.RequestException as exc:
            raise RadarrClientError(
                f"Radarr request failed for {path}: {_sanitize_error(exc, self._config.api_key)}"
            ) from exc

        try:
            payload = response.json()
        except ValueError as exc:
            raise RadarrClientError(
                f"Radarr returned non-JSON response for {path} (status {response.status_code})."
            ) from exc

        if not isinstance(payload, list):
            raise RadarrClientError(
                f"Radarr returned unexpected JSON structure for {path}: expected a list."
            )
        return [item for item in payload if isinstance(item, dict)]

    def get_tags(self) -> list[dict[str, Any]]:
        """Fetch all Radarr tags."""
        tags = self._get_json_list("/api/v3/tag")
        logger.info("Fetched %d tag(s) from Radarr.", len(tags))
        return tags

    def get_movies(self) -> list[dict[str, Any]]:
        """Fetch all Radarr movies."""
        movies = self._get_json_list("/api/v3/movie")
        logger.info("Fetched %d movie(s) from Radarr.", len(movies))
        return movies

    def delete_movie(
        self,
        movie_id: int,
        *,
        delete_files: bool = False,
        add_exclusion: bool = False,
    ) -> None:
        """Delete a movie from Radarr.

        Uses Radarr v3 query parameters `deleteFiles` and `addImportExclusion`.
        """
        path = f"/api/v3/movie/{movie_id}"
        url = f"{self._config.url}{path}"
        params = {
            "deleteFiles": "true" if delete_files else "false",
            "addImportExclusion": "true" if add_exclusion else "false",
        }
        try:
            response = self._session.delete(
                url,
                headers=self._headers,
                params=params,
                timeout=self._timeout,
            )
            response.raise_for_status()
        except requests.RequestException as exc:
            raise RadarrClientError(
                f"Radarr delete failed for movie_id={movie_id}: "
                f"{_sanitize_error(exc, self._config.api_key)}"
            ) from exc


# Seerr / Overseerr / Jellyseerr MediaRequestStatus enum value for declined requests.
_SEERR_REQUEST_STATUS_DECLINED = 3


class SeerrClient:
    """Minimal Seerr (Overseerr/Jellyseerr) v1 API client using header-based API key auth."""

    def __init__(
        self,
        config: SeerrConfig,
        timeout_seconds: float = 30.0,
        session: requests.Session | None = None,
    ) -> None:
        self._config = config
        self._timeout = timeout_seconds
        self._owns_session = session is None
        self._session = session or requests.Session()
        self._headers = {
            "X-Api-Key": config.api_key,
            "Accept": "application/json",
        }

    def close(self) -> None:
        if self._owns_session:
            self._session.close()

    def __enter__(self) -> SeerrClient:
        return self

    def __exit__(self, *_: object) -> None:
        self.close()

    def get_requested_movie_tmdb_ids(self, *, page_size: int = 100) -> set[int]:
        """Fetch TMDB IDs for all non-declined movie requests in Seerr."""
        if page_size <= 0:
            raise ValueError("page_size must be a positive integer.")

        path = "/api/v1/request"
        url = f"{self._config.url}{path}"
        tmdb_ids: set[int] = set()
        skip = 0

        while True:
            try:
                response = self._session.get(
                    url,
                    headers=self._headers,
                    params={"take": page_size, "skip": skip, "filter": "all"},
                    timeout=self._timeout,
                )
                response.raise_for_status()
            except requests.RequestException as exc:
                raise SeerrClientError(
                    f"Seerr request failed for {path}: {_sanitize_error(exc, self._config.api_key)}"
                ) from exc

            try:
                payload = response.json()
            except ValueError as exc:
                raise SeerrClientError(
                    f"Seerr returned non-JSON response for {path} (status {response.status_code})."
                ) from exc

            if not isinstance(payload, dict) or not isinstance(payload.get("results"), list):
                raise SeerrClientError(
                    f"Seerr returned unexpected JSON structure for {path}: missing 'results' list."
                )

            results = payload["results"]
            for entry in results:
                if not isinstance(entry, dict):
                    continue
                if entry.get("status") == _SEERR_REQUEST_STATUS_DECLINED:
                    continue
                media = entry.get("media")
                if not isinstance(media, dict):
                    continue
                media_type = media.get("mediaType") or entry.get("type")
                if media_type != "movie":
                    continue
                tmdb_id = media.get("tmdbId")
                if isinstance(tmdb_id, int) and not isinstance(tmdb_id, bool):
                    tmdb_ids.add(tmdb_id)

            page_info = payload.get("pageInfo")
            total_results = (
                page_info.get("results")
                if isinstance(page_info, dict)
                and isinstance(page_info.get("results"), int)
                and not isinstance(page_info.get("results"), bool)
                else None
            )

            skip += len(results)
            if not results or len(results) < page_size:
                break
            if total_results is not None and skip >= total_results:
                break

        logger.info("Fetched %d requested movie TMDB ID(s) from Seerr.", len(tmdb_ids))
        return tmdb_ids
