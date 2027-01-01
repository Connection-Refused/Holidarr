"""HTTP clients for Plex and Radarr v3 APIs."""

from __future__ import annotations

import logging
from typing import Any

import requests

from app.config import PlexConfig, RadarrConfig

logger = logging.getLogger(__name__)


class ClientError(RuntimeError):
    """Base error for Plex and Radarr API interactions."""


class PlexClientError(ClientError):
    """Raised when a Plex API request fails or returns unexpected data."""


class RadarrClientError(ClientError):
    """Raised when a Radarr API request fails or returns unexpected data."""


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
        """Return configured section_id or look it up by library_name."""
        if self._config.section_id is not None:
            return self._config.section_id

        library_name = self._config.library_name
        if not library_name:
            raise PlexClientError("Neither plex.section_id nor plex.library_name is configured.")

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
                "Specify 'plex.section_id' explicitly."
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
