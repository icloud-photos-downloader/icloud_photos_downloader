"""Delete only unchanged files proven to belong exclusively to a deleted iCloud ID."""

import logging
import os
from typing import Callable

from icloudpd.autodelete_manifest import AutoDeleteManifest
from pyicloud_ipd.services.photos import PhotoLibrary


def delete_file(logger: logging.Logger, path: str) -> bool:
    os.remove(path)
    logger.info("Deleted %s", path)
    return True


def delete_file_dry_run(logger: logging.Logger, path: str) -> bool:
    logger.info("[DRY RUN] Would delete %s", path)
    return True


def autodelete_photos(
    logger: logging.Logger,
    dry_run: bool,
    library_object: PhotoLibrary,
    manifest: AutoDeleteManifest,
    *,
    cancelled: Callable[[], bool] | None = None,
) -> None:
    """Process unchanged, uniquely owned files after two complete absence observations."""
    manifest.validate_generation()
    if not manifest.has_previous_generation:
        logger.info("Skipping auto-delete: no previous complete active-library generation")
        return

    logger.info("Processing manifest-owned files found in 'Recently Deleted'...")
    # Finish reading Recently Deleted before acting: an interrupted listing must
    # not delete a prefix of the returned assets.
    album = library_object.recently_deleted
    expected_count = len(album)
    recently_deleted = list(iter(album))
    record_names = {media._asset_record["recordName"] for media in recently_deleted}
    # positions where iCloud returns nothing although its count includes them (#1562); their
    # items can't be matched to local files, so they only mean fewer files are deleted
    skipped = len(getattr(album, "skipped_positions", ()))  # tests also pass plain lists
    count_after = len(album)
    # Say which check failed and with which numbers (#1562): a count that changed points to
    # deletions during the run, a permanent difference to items iCloud counts but doesn't list
    if count_after != expected_count:
        raise ValueError(
            "incomplete or changing Recently Deleted listing: iCloud counted "
            f"{expected_count} items before listing it and {count_after} after"
        )
    if len(recently_deleted) + skipped != expected_count:
        raise ValueError(
            f"incomplete or changing Recently Deleted listing: iCloud counts {expected_count} "
            f"items but listed {len(recently_deleted)}"
            + (f" and returned nothing at {skipped} position(s)" if skipped else "")
        )
    if len(record_names) != len(recently_deleted):
        raise ValueError(
            f"incomplete or changing Recently Deleted listing: iCloud listed "
            f"{len(recently_deleted)} items but only {len(record_names)} different ones"
        )
    if skipped:
        logger.warning(
            "iCloud returned nothing for %d item(s) in Recently Deleted while it returned the "
            "items after them; their files are not deleted",
            skipped,
        )
    if cancelled is not None and cancelled():
        raise ValueError("auto-delete was cancelled")
    manifest.invalidate_ownership()
    manifest.reconcile_missing()
    plan: dict[str, list[str]] = {}
    for asset_id in dict.fromkeys(media.id for media in recently_deleted):
        paths = manifest.paths_for_deleted(asset_id)
        if not paths:
            logger.info("Skipping Recently Deleted asset %s: not safely eligible", asset_id)
            continue
        try:
            ordered_paths = sorted(paths)
            failed_path = next(
                (path for path in ordered_paths if not manifest.matches_file(asset_id, path)), None
            )
            if failed_path is not None:
                logger.warning(
                    "Keeping asset %s: changed or missing file %s", asset_id, failed_path
                )
                continue
        except (OSError, ValueError):
            logger.exception("Could not verify manifest files for %s", asset_id)
            continue
        plan[asset_id] = ordered_paths

    if cancelled is not None and cancelled():
        raise ValueError("auto-delete was cancelled")
    if not dry_run:
        manifest.mark_deletions_pending(plan)
    for asset_id, ordered_paths in plan.items():
        logger.info(
            "Auto-delete asset %s from manifest generation %s: %s eligible path(s)",
            asset_id,
            manifest.generation,
            len(ordered_paths),
        )
        for path in ordered_paths:
            if cancelled is not None and cancelled():
                raise ValueError("auto-delete was cancelled")
            try:
                if path not in manifest.paths_for_deleted(asset_id) or not manifest.matches_file(
                    asset_id, path
                ):
                    raise ValueError("manifest path is no longer safely eligible")
                if not (delete_file_dry_run if dry_run else delete_file)(logger, path):
                    break
                if not dry_run:
                    manifest.record_deleted_path(asset_id, path)
            except (OSError, ValueError):
                logger.exception("Could not process manifest path for %s: %s", asset_id, path)
                break
