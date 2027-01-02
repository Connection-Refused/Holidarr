"""Core seasonal cleanup logic comparing live Plex collections against Radarr."""

from __future__ import annotations

import logging
from dataclasses import dataclass, field

from app.clients import PlexClient, RadarrClient, RadarrClientError, SeerrClient
from app.config import AppConfig

logger = logging.getLogger(__name__)


@dataclass(frozen=True)
class MovieCandidate:
    """An undownloaded Radarr movie eligible for removal."""

    movie_id: int
    title: str
    year: int | None
    matched_tags: tuple[str, ...]
    missing_collections: tuple[str, ...]

    @property
    def display_name(self) -> str:
        if self.year is not None:
            return f"{self.title} ({self.year})"
        return self.title


@dataclass(frozen=True)
class SkippedActiveMovie:
    """An undownloaded movie retained because it also belongs to an active collection."""

    movie_id: int
    title: str
    year: int | None
    inactive_tags: tuple[str, ...]
    active_tags: tuple[str, ...]


@dataclass(frozen=True)
class SkippedSeerrMovie:
    """An undownloaded movie retained because it is requested in Seerr."""

    movie_id: int
    tmdb_id: int
    title: str
    year: int | None
    inactive_tags: tuple[str, ...]


@dataclass(frozen=True)
class DeletionFailure:
    """Record of an individual Radarr deletion error."""

    movie_id: int
    title: str
    error: str


@dataclass
class CleanupResult:
    """Summary of a single cleanup run."""

    dry_run: bool
    plex_collection_count: int
    active_mappings: dict[str, str] = field(default_factory=dict)
    inactive_mappings: dict[str, str] = field(default_factory=dict)
    candidates: list[MovieCandidate] = field(default_factory=list)
    skipped_due_to_active_tag: list[SkippedActiveMovie] = field(default_factory=list)
    skipped_due_to_seerr: list[SkippedSeerrMovie] = field(default_factory=list)
    deleted: list[MovieCandidate] = field(default_factory=list)
    failed: list[DeletionFailure] = field(default_factory=list)
    aborted: bool = False
    abort_reason: str | None = None

    @property
    def has_failures(self) -> bool:
        return bool(self.failed)


def run_cleanup(
    config: AppConfig,
    plex_client: PlexClient,
    radarr_client: RadarrClient,
    seerr_client: SeerrClient | None = None,
) -> CleanupResult:
    """Run one seasonal cleanup cycle."""
    settings = config.settings
    live_collections = plex_client.get_collections()

    if len(live_collections) == 0 and settings.abort_on_empty_plex_collections:
        reason = (
            "Plex returned 0 collections and abort_on_empty_plex_collections is enabled. "
            "Aborting cleanup without modifying Radarr. Verify plex.library_name "
            "or set abort_on_empty_plex_collections: false if expected."
        )
        logger.warning(reason)
        return CleanupResult(
            dry_run=settings.dry_run,
            plex_collection_count=0,
            aborted=True,
            abort_reason=reason,
        )

    live_collection_keys = {title.strip().casefold() for title in live_collections}

    active_mappings: dict[str, str] = {}
    inactive_mappings: dict[str, str] = {}
    for tag, collection_title in config.collections.items():
        if collection_title.strip().casefold() in live_collection_keys:
            active_mappings[tag] = collection_title
        else:
            inactive_mappings[tag] = collection_title

    logger.info(
        "Seasonal collections status: %d active in Plex, %d absent from Plex.",
        len(active_mappings),
        len(inactive_mappings),
    )

    result = CleanupResult(
        dry_run=settings.dry_run,
        plex_collection_count=len(live_collections),
        active_mappings=active_mappings,
        inactive_mappings=inactive_mappings,
    )

    if not inactive_mappings:
        logger.info("All configured seasonal collections are currently present in Plex; nothing to clean.")
        return result

    tags = radarr_client.get_tags()
    tag_label_to_id: dict[str, int] = {}
    for tag_obj in tags:
        label = tag_obj.get("label")
        tag_id = tag_obj.get("id")
        if isinstance(label, str) and isinstance(tag_id, int) and not isinstance(tag_id, bool):
            tag_label_to_id[label.strip().casefold()] = tag_id

    inactive_id_to_tag: dict[int, str] = {}
    for tag in inactive_mappings:
        tag_id = tag_label_to_id.get(tag.strip().casefold())
        if tag_id is not None:
            inactive_id_to_tag[tag_id] = tag
        else:
            logger.debug("Configured inactive tag %r does not exist in Radarr; skipping.", tag)

    if not inactive_id_to_tag:
        logger.info("None of the inactive seasonal tags exist in Radarr; nothing to clean.")
        return result

    active_id_to_tag: dict[int, str] = {}
    for tag in active_mappings:
        tag_id = tag_label_to_id.get(tag.strip().casefold())
        if tag_id is not None:
            active_id_to_tag[tag_id] = tag

    seerr_requested_tmdb_ids: set[int] = set()
    if seerr_client is not None:
        seerr_requested_tmdb_ids = seerr_client.get_requested_movie_tmdb_ids()

    movies = radarr_client.get_movies()
    candidates: list[MovieCandidate] = []
    skipped_active: list[SkippedActiveMovie] = []
    skipped_seerr: list[SkippedSeerrMovie] = []

    for movie in movies:
        # Strict check: only target movies explicitly lacking a downloaded file.
        if movie.get("hasFile") is not False:
            continue

        movie_id = movie.get("id")
        if not isinstance(movie_id, int) or isinstance(movie_id, bool):
            continue

        raw_tags = movie.get("tags")
        if not isinstance(raw_tags, list):
            continue
        movie_tag_ids = {t for t in raw_tags if isinstance(t, int) and not isinstance(t, bool)}

        matched_inactive_tags = sorted(
            inactive_id_to_tag[tid] for tid in movie_tag_ids if tid in inactive_id_to_tag
        )
        if not matched_inactive_tags:
            continue

        title = str(movie.get("title") or f"Movie #{movie_id}")
        raw_year = movie.get("year")
        year = raw_year if isinstance(raw_year, int) and not isinstance(raw_year, bool) else None

        matched_active_tags = sorted(
            active_id_to_tag[tid] for tid in movie_tag_ids if tid in active_id_to_tag
        )
        if matched_active_tags:
            logger.info(
                "Keeping undownloaded movie %s (id=%d): matched inactive tag(s) %s, "
                "but still belongs to active seasonal tag(s) %s.",
                f"{title} ({year})" if year is not None else title,
                movie_id,
                matched_inactive_tags,
                matched_active_tags,
            )
            skipped_active.append(
                SkippedActiveMovie(
                    movie_id=movie_id,
                    title=title,
                    year=year,
                    inactive_tags=tuple(matched_inactive_tags),
                    active_tags=tuple(matched_active_tags),
                )
            )
            continue

        tmdb_id = movie.get("tmdbId")
        if (
            seerr_requested_tmdb_ids
            and isinstance(tmdb_id, int)
            and not isinstance(tmdb_id, bool)
            and tmdb_id in seerr_requested_tmdb_ids
        ):
            logger.info(
                "Keeping undownloaded movie %s (id=%d, tmdbId=%d): matched inactive tag(s) %s, "
                "but movie is requested in Seerr.",
                f"{title} ({year})" if year is not None else title,
                movie_id,
                tmdb_id,
                matched_inactive_tags,
            )
            skipped_seerr.append(
                SkippedSeerrMovie(
                    movie_id=movie_id,
                    tmdb_id=tmdb_id,
                    title=title,
                    year=year,
                    inactive_tags=tuple(matched_inactive_tags),
                )
            )
            continue

        missing_collections = tuple(inactive_mappings[tag] for tag in matched_inactive_tags)
        candidates.append(
            MovieCandidate(
                movie_id=movie_id,
                title=title,
                year=year,
                matched_tags=tuple(matched_inactive_tags),
                missing_collections=missing_collections,
            )
        )

    candidates.sort(key=lambda c: (c.title.casefold(), c.movie_id))
    result.candidates = candidates
    result.skipped_due_to_active_tag = skipped_active
    result.skipped_due_to_seerr = skipped_seerr

    if not candidates:
        logger.info("No undownloaded Radarr movies matched inactive seasonal collections.")
        return result

    if settings.dry_run:
        logger.info(
            "[DRY RUN] Would remove %d undownloaded movie(s) from Radarr "
            "(deleteFiles=%s, addImportExclusion=%s):",
            len(candidates),
            settings.delete_files,
            settings.add_exclusion,
        )
        for candidate in candidates:
            logger.info(
                "[DRY RUN]   - %s (id=%d) | tags=%s | missing Plex collection(s)=%s",
                candidate.display_name,
                candidate.movie_id,
                list(candidate.matched_tags),
                list(candidate.missing_collections),
            )
        return result

    for candidate in candidates:
        try:
            radarr_client.delete_movie(
                candidate.movie_id,
                delete_files=settings.delete_files,
                add_exclusion=settings.add_exclusion,
            )
        except RadarrClientError as exc:
            logger.error(
                "Failed to remove %s (id=%d) from Radarr: %s",
                candidate.display_name,
                candidate.movie_id,
                exc,
            )
            result.failed.append(
                DeletionFailure(
                    movie_id=candidate.movie_id,
                    title=candidate.title,
                    error=str(exc),
                )
            )
        else:
            logger.info(
                "Removed %s (id=%d) from Radarr | tags=%s | missing Plex collection(s)=%s "
                "(deleteFiles=%s, addImportExclusion=%s)",
                candidate.display_name,
                candidate.movie_id,
                list(candidate.matched_tags),
                list(candidate.missing_collections),
                settings.delete_files,
                settings.add_exclusion,
            )
            result.deleted.append(candidate)

    logger.info(
        "Cleanup complete: %d candidate(s), %d removed, %d failed, "
        "%d kept via active seasonal tag, %d kept via Seerr request.",
        len(result.candidates),
        len(result.deleted),
        len(result.failed),
        len(result.skipped_due_to_active_tag),
        len(result.skipped_due_to_seerr),
    )
    return result
