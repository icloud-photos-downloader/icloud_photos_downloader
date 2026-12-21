import base64
import copy
import json
import logging
import re
import time
import typing
from collections import Counter
from datetime import UTC, datetime, timedelta
from typing import Any, Callable, Dict, Generator, List, Mapping, Sequence, Tuple, cast
from urllib.parse import urlencode

import pytz
from requests import Response, Session
from tzlocal import get_localzone

from foundation import bytes_decode, wrap_param_in_exception
from foundation.core import compose, identity
from foundation.core.optional import fromMaybe
from icloudpd.paths import clean_filename
from pyicloud_ipd.asset_version import (
    ITEM_TYPE_EXTENSIONS,
    AssetVersion,
    add_suffix_to_filename,
)
from pyicloud_ipd.exceptions import (
    PyiCloudAPIResponseException,
    PyiCloudServiceNotActivatedException,
)
from pyicloud_ipd.file_match import FileMatchPolicy
from pyicloud_ipd.item_type import AssetItemType
from pyicloud_ipd.raw_policy import RawTreatmentPolicy
from pyicloud_ipd.session import PyiCloudSession
from pyicloud_ipd.version_size import AssetVersionSize, LivePhotoVersionSize, VersionSize


def apply_file_match_policy(
    file_match_policy: FileMatchPolicy, asset_id: str
) -> Callable[[str], str]:
    """
    Create a function that applies the specified file match policy to a filename.

    Args:
        file_match_policy: The file match policy to apply
        asset_id: The asset ID used for generating unique suffixes

    Returns:
        A function that transforms filenames according to the policy
    """

    def transform_filename(filename: str) -> str:
        if file_match_policy == FileMatchPolicy.NAME_ID7:
            # Generate 7-character base64 suffix from asset ID
            id_suffix = base64.b64encode(asset_id.encode("utf-8")).decode("ascii")[0:7]
            return add_suffix_to_filename(f"_{id_suffix}", filename)
        else:
            # For NAME_SIZE_DEDUP_WITH_SUFFIX and other policies, return filename as-is
            # (the deduplication logic is handled elsewhere in the download process)
            return filename

    return transform_filename


def apply_filename_cleaner(filename_cleaner: Callable[[str], str]) -> Callable[[str], str]:
    """
    Create a function that applies filename cleaning to a raw filename.

    Args:
        filename_cleaner: The filename cleaner function to apply (e.g., unicode handling)

    Returns:
        A function that cleans filenames by composing basic cleaning with additional cleaning
    """

    def clean_filename_transform(raw_filename: str) -> str:
        # Apply basic filesystem character cleaning first, then additional cleaning
        return compose(filename_cleaner, clean_filename)(raw_filename)

    return clean_filename_transform


def generate_fingerprint_filename(asset_id: str, item_type_extension: str) -> str:
    """
    Generate a filename based on asset fingerprint when filenameEnc is not available.

    Args:
        asset_id: The asset ID to use for generating the fingerprint
        item_type_extension: The file extension based on item type

    Returns:
        A filename based on truncated fingerprint hash with proper extension
    """
    # Use the truncated fingerprint (hash) plus the correct extension
    fingerprint = re.sub("[^0-9a-zA-Z]", "_", asset_id)[0:12]
    return ".".join([fingerprint, item_type_extension])


def filename_with_fallback(asset_id: str, item_type_extension: str) -> Callable[[str | None], str]:
    """
    Create a function that extracts filename from Maybe, using fingerprint fallback as default.

    Args:
        asset_id: The asset ID for generating fingerprint fallback
        item_type_extension: The file extension for fingerprint fallback

    Returns:
        A function that takes an optional filename and returns a filename,
        falling back to fingerprint if the input is None
    """
    fallback = generate_fingerprint_filename(asset_id, item_type_extension)
    return fromMaybe(fallback)


logger = logging.getLogger(__name__)


def _record_kinds(records: Sequence[Mapping[str, Any]]) -> str:
    """Count records by type"""
    kinds = Counter(str(record.get("recordType")) for record in records)
    return ", ".join(f"{kind}: {count}" for kind, count in sorted(kinds.items())) or "none"


INDEXING_STATE_ATTEMPTS = 15
INDEXING_STATE_RETRY_DELAY_SECONDS = 4
# iCloud sometimes answers a single indexing check with this error instead of a state (#1387)
ATOMIC_ERROR = "ATOMIC_ERROR"

# iCloud can answer FAILED with errors like "CKCloudDBException:No index with requested name:
# CPLContainerRelationNotHiddenOrDeletedByAddedDate" (several joined with ", ") when its indexing
# job asks for a CPLContainerRelation* index the library doesn't have. The asset listing uses
# other indexes (CPLAssetAndMasterByAssetDateWithoutHiddenOrDeleted and its count), so the
# library still lists completely (#1361). Every part of the error must be exactly this
MISSING_CONTAINER_RELATION_INDEX = re.compile(
    r"CKCloudDBException:No index with requested name: CPLContainerRelation\w+"
)


def indexing_state_error(record: Dict[str, Any]) -> Any:
    """The raw error value of a CheckIndexingState record, or None"""
    fields = record.get("fields")
    error = fields.get("error") if isinstance(fields, dict) else None
    return error.get("value") if isinstance(error, dict) else None


def is_running_indexing_state(record: Dict[str, Any]) -> bool:
    return (
        record.get("recordType") == "CheckIndexingState"
        and record["fields"]["state"]["value"] == "RUNNING"
    )


def is_failed_on_missing_index(record: Dict[str, Any]) -> bool:
    error = indexing_state_error(record)
    return (
        record.get("recordType") == "CheckIndexingState"
        and record["fields"]["state"]["value"] == "FAILED"
        and isinstance(error, str)
        and all(MISSING_CONTAINER_RELATION_INDEX.fullmatch(part) for part in error.split(", "))
    )


# albumType of a folder in the album list; albums are 0
FOLDER_ALBUM_TYPE = 3


def download_asset(session: Session, url: str, start: int = 0) -> Response:
    """
    Download an asset from the given URL using the provided session.

    Args:
        session: The authenticated session to use for the download
        url: The URL to download from
        start: The byte offset to start downloading from (for resume capability)

    Returns:
        The HTTP response for the download request
    """
    headers = {"Range": f"bytes={start}-"}
    return session.get(url, headers=headers, stream=True)


def apply_raw_policy(
    versions: Dict[VersionSize, AssetVersion], raw_policy: RawTreatmentPolicy
) -> Dict[VersionSize, AssetVersion]:
    """
    Apply raw treatment policy to asset versions, swapping original and alternative if needed.

    Args:
        versions: Dictionary of asset versions
        raw_policy: The raw treatment policy to apply

    Returns:
        Dictionary of versions with raw policy applied
    """
    # Make a copy to avoid modifying the original
    result_versions = dict(versions)

    # swap original & alternative according to raw_policy
    # an asset without an original has nothing to swap with; keep the
    # alternative as it is instead of raising KeyError
    if (
        AssetVersionSize.ALTERNATIVE in result_versions
        and AssetVersionSize.ORIGINAL in result_versions
        and (
            (
                "raw" in result_versions[AssetVersionSize.ALTERNATIVE].type
                and raw_policy == RawTreatmentPolicy.AS_ORIGINAL
            )
            or (
                "raw" in result_versions[AssetVersionSize.ORIGINAL].type
                and raw_policy == RawTreatmentPolicy.AS_ALTERNATIVE
            )
        )
    ):
        _a = copy.copy(result_versions[AssetVersionSize.ALTERNATIVE])
        _o = copy.copy(result_versions[AssetVersionSize.ORIGINAL])
        result_versions[AssetVersionSize.ALTERNATIVE] = _o
        result_versions[AssetVersionSize.ORIGINAL] = _a

    return result_versions


class PhotoLibrary:
    """Represents a library in the user's photos.

    This provides access to all the albums as well as the photos.
    """

    WHOLE_COLLECTION: Dict[str, Any] = {
        "obj_type": "CPLAssetByAssetDateWithoutHiddenOrDeleted",
        "list_type": "CPLAssetAndMasterByAssetDateWithoutHiddenOrDeleted",
        "query_filter": None,
    }
    RECENTLY_DELETED: Dict[str, Any] = {
        "obj_type": "CPLAssetDeletedByExpungedDate",
        "list_type": "CPLAssetAndMasterDeletedByExpungedDate",
        "query_filter": None,
    }
    SMART_FOLDERS = {
        "Time-lapse": {
            "obj_type": "CPLAssetInSmartAlbumByAssetDate:Timelapse",
            "list_type": "CPLAssetAndMasterInSmartAlbumByAssetDate",
            "query_filter": [
                {
                    "fieldName": "smartAlbum",
                    "comparator": "EQUALS",
                    "fieldValue": {"type": "STRING", "value": "TIMELAPSE"},
                }
            ],
        },
        "Videos": {
            "obj_type": "CPLAssetInSmartAlbumByAssetDate:Video",
            "list_type": "CPLAssetAndMasterInSmartAlbumByAssetDate",
            "query_filter": [
                {
                    "fieldName": "smartAlbum",
                    "comparator": "EQUALS",
                    "fieldValue": {"type": "STRING", "value": "VIDEO"},
                }
            ],
        },
        "Slo-mo": {
            "obj_type": "CPLAssetInSmartAlbumByAssetDate:Slomo",
            "list_type": "CPLAssetAndMasterInSmartAlbumByAssetDate",
            "query_filter": [
                {
                    "fieldName": "smartAlbum",
                    "comparator": "EQUALS",
                    "fieldValue": {"type": "STRING", "value": "SLOMO"},
                }
            ],
        },
        "Bursts": {
            "obj_type": "CPLAssetBurstStackAssetByAssetDate",
            "list_type": "CPLBurstStackAssetAndMasterByAssetDate",
            "query_filter": None,
        },
        "Favorites": {
            "obj_type": "CPLAssetInSmartAlbumByAssetDate:Favorite",
            "list_type": "CPLAssetAndMasterInSmartAlbumByAssetDate",
            "query_filter": [
                {
                    "fieldName": "smartAlbum",
                    "comparator": "EQUALS",
                    "fieldValue": {"type": "STRING", "value": "FAVORITE"},
                }
            ],
        },
        "Panoramas": {
            "obj_type": "CPLAssetInSmartAlbumByAssetDate:Panorama",
            "list_type": "CPLAssetAndMasterInSmartAlbumByAssetDate",
            "query_filter": [
                {
                    "fieldName": "smartAlbum",
                    "comparator": "EQUALS",
                    "fieldValue": {"type": "STRING", "value": "PANORAMA"},
                }
            ],
        },
        "Screenshots": {
            "obj_type": "CPLAssetInSmartAlbumByAssetDate:Screenshot",
            "list_type": "CPLAssetAndMasterInSmartAlbumByAssetDate",
            "query_filter": [
                {
                    "fieldName": "smartAlbum",
                    "comparator": "EQUALS",
                    "fieldValue": {"type": "STRING", "value": "SCREENSHOT"},
                }
            ],
        },
        "Live": {
            "obj_type": "CPLAssetInSmartAlbumByAssetDate:Live",
            "list_type": "CPLAssetAndMasterInSmartAlbumByAssetDate",
            "query_filter": [
                {
                    "fieldName": "smartAlbum",
                    "comparator": "EQUALS",
                    "fieldValue": {"type": "STRING", "value": "LIVE"},
                }
            ],
        },
        "Recently Deleted": RECENTLY_DELETED,
        "Hidden": {
            "obj_type": "CPLAssetHiddenByAssetDate",
            "list_type": "CPLAssetAndMasterHiddenByAssetDate",
            "query_filter": None,
        },
    }

    def __init__(
        self,
        service_endpoint: str,
        params: Dict[str, Any],
        session: Session,
        zone_id: Dict[str, Any],
        library_type: str,
        ignore_indexing_state: bool = False,
        endpoint_type: str | None = None,
        check_indexing_state: bool = True,
    ):
        self.service_endpoint = service_endpoint
        self.params = params
        self.session = session
        self.zone_id = zone_id
        # library_type is the effective type used by --prune-orphans; endpoint_type is the
        # endpoint that served the zone. An owner's own shared library is served by the
        # private endpoint, so the two can differ.
        self.library_type = library_type
        self.endpoint_type = endpoint_type if endpoint_type is not None else library_type
        self.ignore_indexing_state = ignore_indexing_state
        # set when the run continued past a RUNNING state because of the option, so the
        # end of the run can say that the listing may be incomplete
        self.indexing_state_ignored = False
        # set when the option let the run continue past FAILED answers about a missing
        # CPLContainerRelation* index (#1361); the end of the run then says that the check keeps
        # failing and the option is needed on every run, rather than "may be incomplete"
        self.indexing_check_failed_on_missing_index = False
        self._indexing_checked = False

        if check_indexing_state:
            self.ensure_indexing_checked()

    def ensure_indexing_checked(self) -> None:
        """Verify CheckIndexingState for this library once, raising if still indexing."""
        if self._indexing_checked:
            return

        url = f"{self.service_endpoint}/records/query?{urlencode(self.params)}"
        json_data = json.dumps(
            {
                "query": {"recordType": "CheckIndexingState"},
                "zoneID": self.zone_id,
            }
        )

        # Apple may report RUNNING for a library that is ready, flipping to
        # FINISHED only on some calls, so re-check before giving up (#1387)
        all_running = True
        all_ignorable = True
        answers = 0
        for attempt in range(1, INDEXING_STATE_ATTEMPTS + 1):
            last = attempt == INDEXING_STATE_ATTEMPTS
            try:
                request = self.session.post(
                    url, data=json_data, headers={"Content-type": "text/plain"}
                )
            except PyiCloudAPIResponseException as api_error:
                # says nothing about the library, so it only uses up the attempt; any other
                # error, and no state on any attempt, still ends the run
                if api_error.code != ATOMIC_ERROR or (last and answers == 0):
                    raise
                logger.warning(
                    "Library indexing check failed with %s (attempt %d/%d)%s",
                    api_error,
                    attempt,
                    INDEXING_STATE_ATTEMPTS,
                    "" if last else f", retrying in {INDEXING_STATE_RETRY_DELAY_SECONDS}s",
                )
                if not last:
                    time.sleep(INDEXING_STATE_RETRY_DELAY_SECONDS)
                continue
            answers += 1
            response = request.json()
            record = response["records"][0]
            indexing_state = record["fields"]["state"]["value"]
            if indexing_state == "FINISHED":
                self._indexing_checked = True
                break
            running = is_running_indexing_state(record)
            if not running:
                all_running = False
            if not (running or is_failed_on_missing_index(record)):
                all_ignorable = False
            error = indexing_state_error(record)
            logger.debug(
                "Library indexing state is %s%s (attempt %d/%d)%s",
                indexing_state,
                f" ({error})" if error not in (None, "") else "",
                attempt,
                INDEXING_STATE_ATTEMPTS,
                "" if last else f", retrying in {INDEXING_STATE_RETRY_DELAY_SECONDS}s",
            )
            if not last:
                time.sleep(INDEXING_STATE_RETRY_DELAY_SECONDS)
        else:
            # iCloud may keep answering RUNNING for a library that lists normally (#1387), or
            # FAILED because its indexing job asks for a CPLContainerRelation* index the library
            # doesn't have (#1361); continue only on request, and only when every answer was
            # one of those records
            checks = (
                f"all {INDEXING_STATE_ATTEMPTS} checks"
                if answers == INDEXING_STATE_ATTEMPTS
                else f"every check that returned a state, {answers} of {INDEXING_STATE_ATTEMPTS}"
            )
            if self.ignore_indexing_state and all_ignorable:
                if all_running:
                    logger.warning(
                        "Library %s is still reported as indexing (RUNNING on %s), "
                        "continuing because of --ignore-indexing-state; "
                        "the listing may be incomplete",
                        self.zone_id.get("zoneName"),
                        checks,
                    )
                else:
                    logger.warning(
                        "Library %s: iCloud's indexing check keeps failing on a missing "
                        "CPLContainerRelation index, which the listing doesn't use (FAILED or "
                        "RUNNING on %s); continuing because of --ignore-indexing-state",
                        self.zone_id.get("zoneName"),
                        checks,
                    )
                    self.indexing_check_failed_on_missing_index = True
                self.indexing_state_ignored = True
                self._indexing_checked = True
            else:
                zone_name = self.zone_id.get("zoneName")
                message = (
                    f"Apple iCloud Photo Library ({zone_name}) has not finished indexing yet"
                    if zone_name
                    else "Apple iCloud Photo Library has not finished indexing yet"
                )
                raise PyiCloudServiceNotActivatedException(message, None)

    @property
    def albums(self) -> Dict[str, "PhotoAlbum"]:
        albums = {
            name: PhotoAlbum(
                self.params,
                self.session,
                self.service_endpoint,
                name,
                zone_id=self.zone_id,
                **props,
            )  # type: ignore[arg-type] # dynamically builing params
            for (name, props) in self.SMART_FOLDERS.items()
        }

        for album_path, record in self._fetch_folders():
            album_id = record["recordName"]
            album_obj_type = f"CPLContainerRelationNotDeletedByAssetDate:{album_id}"
            query_filter = [
                {
                    "fieldName": "parentId",
                    "comparator": "EQUALS",
                    "fieldValue": {"type": "STRING", "value": album_id},
                }
            ]

            album = PhotoAlbum(
                self.params,
                self.session,
                self.service_endpoint,
                album_path,
                "CPLContainerRelationLiveByAssetDate",
                album_obj_type,
                query_filter,
                zone_id=self.zone_id,
            )
            albums[album_path] = album

        return albums

    def _query_folders(self, parent_id: str | None) -> list[Dict[str, Any]]:
        """Album and folder records directly in the folder parent_id, or at the top level"""
        url = f"{self.service_endpoint}/records/query?{urlencode(self.params)}"
        query: Dict[str, Any] = {
            "query": {"recordType": "CPLAlbumByPositionLive"},
            "zoneID": self.zone_id,
        }
        if parent_id is not None:
            query["query"]["filterBy"] = [
                {
                    "fieldName": "parentId",
                    "comparator": "EQUALS",
                    "fieldValue": {"type": "STRING", "value": parent_id},
                }
            ]
        records: list[Dict[str, Any]] = []
        markers: set[str] = set()
        while True:
            request = self.session.post(
                url, data=json.dumps(query), headers={"Content-type": "text/plain"}
            )
            response = request.json()
            records.extend(response["records"])
            # iCloud returns the albums in pages; continuationMarker asks for the next one.
            # A marker seen before would only repeat the same page, so stop there.
            marker = response.get("continuationMarker")
            if not marker or marker in markers:
                break
            markers.add(marker)
            query["continuationMarker"] = marker

        return records

    def _fetch_folders(self) -> Sequence[Tuple[str, Dict[str, Any]]]:
        """Album records with their path, including albums in folders (#482, #1071).

        The album list only holds the top level. The content of a folder (albumType 3)
        comes from the same query filtered on the folder's id, so folders are walked one
        level at a time. An album in a folder gets the path "Folder/Subfolder/Album";
        folders themselves hold no photos and are not returned."""
        # Libraries you were invited to (served by the shared endpoint) expose no albums
        # through this query. An owner's own shared library is served by the private
        # endpoint, so it still lists albums.
        if self.endpoint_type == "shared":
            return []
        albums: list[Tuple[str, Dict[str, Any]]] = []
        visited: set[str] = set()
        pending: list[Tuple[str | None, str]] = [(None, "")]
        while pending:
            parent_id, prefix = pending.pop(0)
            for record in self._query_folders(parent_id):
                record_id = record["recordName"]
                fields = record["fields"]
                if record_id in ("----Root-Folder----", "----Project-Root-Folder----") or (
                    fields.get("isDeleted") and fields["isDeleted"]["value"]
                ):
                    continue
                name = base64.b64decode(fields["albumNameEnc"]["value"]).decode("utf-8")
                if fields.get("albumType", {}).get("value") == FOLDER_ALBUM_TYPE:
                    # a folder listed twice would otherwise be walked forever
                    if record_id not in visited:
                        visited.add(record_id)
                        pending.append((record_id, f"{prefix}{name}/"))
                else:
                    albums.append((f"{prefix}{name}", record))
        return albums

    @property
    def all(self) -> "PhotoAlbum":
        return PhotoAlbum(
            self.params,
            self.session,
            self.service_endpoint,
            "",
            self.WHOLE_COLLECTION["list_type"],
            self.WHOLE_COLLECTION["obj_type"],
            query_filter=self.WHOLE_COLLECTION["query_filter"],
            zone_id=self.zone_id,
        )

    @property
    def hidden(self) -> "PhotoAlbum":
        return PhotoAlbum(
            self.params,
            self.session,
            self.service_endpoint,
            "Hidden",
            "CPLAssetAndMasterHiddenByAssetDate",
            "CPLAssetHiddenByAssetDate",
            zone_id=self.zone_id,
        )

    @property
    def recently_deleted(self) -> "PhotoAlbum":
        return PhotoAlbum(
            self.params,
            self.session,
            self.service_endpoint,
            "",
            self.RECENTLY_DELETED["list_type"],
            self.RECENTLY_DELETED["obj_type"],
            query_filter=self.RECENTLY_DELETED["query_filter"],
            zone_id=self.zone_id,
        )


class PhotosService(PhotoLibrary):
    """The 'Photos' iCloud service.

    This also acts as a way to access the user's primary library.
    """

    def __init__(
        self,
        service_root: str,
        session: PyiCloudSession,
        params: Dict[str, Any],
        ignore_indexing_state: bool = False,
        check_indexing_state: bool = True,
    ):
        self.session = session
        self.params = dict(params)
        self._service_root = service_root

        self._private_libraries: Dict[str, PhotoLibrary] | None = None
        self._shared_libraries: Dict[str, PhotoLibrary] | None = None
        self._eager_indexing = check_indexing_state
        self._primary_ready = False

        self.params.update({"remapEnums": True, "getCurrentSyncToken": True})

        # Initialize as primary library
        service_endpoint = self.get_service_endpoint("private")
        zone_id: Dict[str, Any] = {"zoneName": "PrimarySync"}
        super().__init__(
            service_endpoint,
            self.params,
            self.session,
            zone_id,
            "private",
            ignore_indexing_state=ignore_indexing_state,
            check_indexing_state=False,
        )
        if check_indexing_state:
            self.ensure_indexing_checked()

    def ensure_indexing_checked(self) -> None:
        """Verify the primary library indexing state, resolving moved zones if needed."""
        if self._primary_ready:
            return
        try:
            super().ensure_indexing_checked()
        except PyiCloudServiceNotActivatedException as error:
            # On some accounts Apple moved the library to another zone, such as PrimarySync1,
            # and PrimarySync no longer exists (#1361). Also list the zones (debug) when
            # PrimarySync exists but its indexing state check fails, to see whether the same
            # move is behind it
            if error.code not in ("ZONE_NOT_FOUND", None):
                raise
            zone_ids = self._listed_zone_ids()
            moved = (
                self._moved_primary_zone_id(zone_ids)
                if error.code == "ZONE_NOT_FOUND" and zone_ids is not None
                else None
            )
            if moved is None:
                raise
            logger.warning(
                "The ZONE_NOT_FOUND error above can be ignored: this account's photo library is "
                "in zone %s, not PrimarySync",
                moved["zoneName"],
            )
            self.zone_id = moved
            self._indexing_checked = False
            self.indexing_state_ignored = False
            self.indexing_check_failed_on_missing_index = False
            super().ensure_indexing_checked()
        self._primary_ready = True

        # TODO: Does syncToken ever change?
        # self.params.update({
        #     'syncToken': response['syncToken'],
        #     'clientInstanceId': self.params.pop('clientId')
        # })

        # self._photo_assets = {}

    @property
    def private_libraries(self) -> Dict[str, PhotoLibrary]:
        if not self._private_libraries:
            self._private_libraries = self._fetch_libraries("private")

        return self._private_libraries

    @property
    def shared_libraries(self) -> Dict[str, PhotoLibrary]:
        if not self._shared_libraries:
            self._shared_libraries = self._fetch_libraries("shared")

        return self._shared_libraries

    def _listed_zone_ids(self) -> Sequence[Dict[str, Any]] | None:
        """The private zones, logged at debug level; None when the list can't be read"""
        try:
            zone_ids = self._fetch_zone_ids("private")
        except Exception as error:
            logger.debug("Could not list the photo library zones: %s", error)
            return None
        logger.debug("Photo library zones: %s", ", ".join(str(z.get("zoneName")) for z in zone_ids))
        return zone_ids

    @staticmethod
    def _moved_primary_zone_id(zone_ids: Sequence[Dict[str, Any]]) -> Dict[str, Any] | None:
        """The zone the primary library moved to, when PrimarySync doesn't exist: the first
        listed zone whose name starts with PrimarySync"""
        candidates = [
            z
            for z in zone_ids
            if str(z.get("zoneName", "")).startswith("PrimarySync")
            and z.get("zoneName") != "PrimarySync"
        ]
        if len(candidates) > 1:
            logger.warning(
                "Several photo library zones could be the library (%s); using %s",
                ", ".join(str(z["zoneName"]) for z in candidates),
                candidates[0]["zoneName"],
            )
        return candidates[0] if candidates else None

    def _fetch_zone_ids(self, library_type: str) -> Sequence[Dict[str, Any]]:
        """IDs of the zones that exist: without deleted zones, and without entries that only
        carry an error (zones/list can return those next to the healthy ones)"""
        url = f"{self.get_service_endpoint(library_type)}/zones/list"
        request = self.session.post(url, data="{}", headers={"Content-type": "text/plain"})
        response = request.json()
        return [
            zone["zoneID"]
            for zone in response["zones"]
            if not zone.get("deleted")
            and "serverErrorCode" not in zone
            and "zoneID" in zone
            and zone["zoneID"].get("zoneName")
        ]

    def _fetch_libraries(self, library_type: str) -> Dict[str, PhotoLibrary]:
        try:
            libraries: Dict[str, PhotoLibrary] = {}
            service_endpoint = self.get_service_endpoint(library_type)
            for zone_id in self._fetch_zone_ids(library_type):
                # by name: zones/list adds fields such as ownerRecordName that the default
                # {"zoneName": "PrimarySync"} doesn't have
                if library_type == "private" and zone_id["zoneName"] == self.zone_id["zoneName"]:
                    # the primary library is this object; don't check its indexing state again
                    libraries[zone_id["zoneName"]] = self
                    continue
                # An owner's own shared library is served through the private endpoint's
                # zone list (the shared endpoint only lists libraries you were invited to),
                # so a SharedSync zone found here is still a shared library. The endpoint
                # type stays private, so its albums are still listed.
                effective_type = (
                    "shared" if zone_id["zoneName"].startswith("SharedSync-") else library_type
                )
                libraries[zone_id["zoneName"]] = PhotoLibrary(
                    service_endpoint,
                    self.params,
                    self.session,
                    zone_id=zone_id,
                    library_type=effective_type,
                    endpoint_type=library_type,
                    ignore_indexing_state=self.ignore_indexing_state,
                    check_indexing_state=self._eager_indexing,
                )
        except Exception as e:
            logger.error(f"library exception: {str(e)}")
        return libraries

    def get_service_endpoint(self, library_type: str) -> str:
        return f"{self._service_root}/database/1/com.apple.photos.cloud/production/{library_type}"


class PhotoAlbum:
    # how many empty positions in a row the listing skips while iCloud's count says more follow
    max_skipped_positions = 10
    # positions the last listing skipped because iCloud returned nothing there (#1562)
    skipped_positions: Sequence[int] = ()
    # the count iCloud gave last, so a listing can look past an empty page without asking again
    last_count: int | None = None

    def __init__(
        self,
        params: Dict[str, Any],
        session: Session,
        service_endpoint: str,
        name: str,
        list_type: str,
        obj_type: str,
        query_filter: Sequence[Dict[str, Any]] | None = None,
        page_size: int = 100,
        zone_id: Dict[str, Any] | None = None,
    ):
        self.name = name
        self.params = params
        self.session = session
        self.service_endpoint = service_endpoint
        self.list_type = list_type
        self.obj_type = obj_type
        self.offset = 0
        self.query_filter = query_filter
        self.page_size = page_size

        if zone_id:
            self._zone_id: Dict[str, Any] = zone_id
        else:
            self._zone_id = {"zoneName": "PrimarySync"}

    @property
    def title(self) -> str:
        return self.name

    def __iter__(self) -> Generator["PhotoAsset", Any, None]:
        return self.photos

    def __len__(self) -> int:
        url = f"{self.service_endpoint}/internal/records/query/batch?{urlencode(self.params)}"
        request = self.session.post(
            url,
            data=json.dumps(self._count_query_gen(self.obj_type)),
            headers={"Content-type": "text/plain"},
        )
        response = request.json()

        count = int(response["batch"][0]["records"][0]["fields"]["itemCount"]["value"])
        self.last_count = count
        return count

    # Perform the request in a separate method so that we
    # can mock it to test session errors.
    def photos_request(self) -> Response:
        url = (f"{self.service_endpoint}/records/query?") + urlencode(self.params)
        return self.session.post(
            url,
            data=json.dumps(self._list_query_gen(self.offset, self.list_type, self.query_filter)),
            headers={"Content-type": "text/plain"},
        )

    @property
    def photos(self) -> Generator["PhotoAsset", Any, None]:
        previous_master_records: Dict[str, Any] = {}
        skipped: List[int] = []
        self.skipped_positions = skipped
        skipped_in_a_row = 0
        count = 0
        while True:
            request = self.photos_request()

            #            url = ('%s/records/query?' % self.service_endpoint) + \
            #                urlencode(self.service.params)
            #            request = self.service.session.post(
            #                url,
            #                data=json.dumps(self._list_query_gen(
            #                    offset, self.list_type, self.direction,
            #                    self.query_filter)),
            #                headers={'Content-type': 'text/plain'}
            #            )

            response = request.json()

            # Iterate per CPLAsset, not per CPLMaster: several assets can share one master (e.g. Photos'
            # "Duplicate", which copies the asset but not the original file). Apple then returns the master
            # once and each asset separately, and startRank counts assets. Keying assets by master id kept only
            # the last asset of such a group (the others were never yielded), and advancing the offset by the
            # number of masters made the next page start inside this one (one asset yielded twice).
            asset_records = []
            master_records: Dict[str, Any] = {}
            for rec in response["records"]:
                if rec["recordType"] == "CPLAsset":
                    asset_records.append(rec)
                elif rec["recordType"] == "CPLMaster":
                    master_records[rec["recordName"]] = rec

            if not asset_records:
                # A page without assets ends the listing, or is skipped (below). Say what it held,
                # so an empty page can be told apart from one with other records (#1562): record
                # types only
                logger.debug(
                    "Listing at position %d returned no assets: %d records (%s)",
                    self.offset,
                    len(response["records"]),
                    _record_kinds(response["records"]),
                )
                if skipped_in_a_row >= self.max_skipped_positions:
                    break
                # iCloud can return nothing for a page that starts at one particular item and
                # still return the items after it (#1562). Look past it only while the count says
                # more should follow and iCloud returns an asset at the last counted position;
                # otherwise this is the end, or a count with items iCloud never lists (#1523)
                if skipped_in_a_row == 0:
                    # the count from before the listing; after deletes it can be too high, and
                    # then nothing is returned at its last position, so nothing is skipped. A
                    # failing request here fails the listing, like any other page request
                    count = self.last_count if self.last_count is not None else len(self)
                    if self.offset >= count or not self._asset_at(count - 1):
                        break
                elif self.offset >= count:
                    break
                logger.warning(
                    "iCloud returned nothing at position %d of %d in %s; skipping it",
                    self.offset,
                    count,
                    f"album {self.name}" if self.name else "this listing",
                )
                skipped.append(self.offset)
                skipped_in_a_row += 1
                # keep masters a page without assets returned, for the assets after it
                previous_master_records = {**previous_master_records, **master_records}
                self.increment_offset(1)
                continue
            skipped_in_a_row = 0
            for asset_record in asset_records:
                master_id = asset_record["fields"]["masterRef"]["value"]["recordName"]
                master_record = master_records.get(master_id) or previous_master_records.get(
                    master_id
                )
                if master_record is None:
                    logger.warning(
                        "Skipping asset %s: its master record %s was not returned",
                        asset_record.get("recordName"),
                        master_id,
                    )
                else:
                    yield PhotoAsset(master_record, asset_record)
                self.increment_offset(1)
            previous_master_records = master_records

    def _asset_at(self, position: int) -> bool:
        """Whether iCloud returns an asset at exactly this position"""
        page = copy.copy(self)
        page.offset = position
        page.page_size = 1
        page.max_skipped_positions = 0
        return next(page.photos, None) is not None

    def increment_offset(self, value: int) -> None:
        self.offset += value

    def _count_query_gen(self, obj_type: str) -> Dict[str, Any]:
        query = {
            "batch": [
                {
                    "resultsLimit": 1,
                    "query": {
                        "filterBy": {
                            "fieldName": "indexCountID",
                            "fieldValue": {"type": "STRING_LIST", "value": [obj_type]},
                            "comparator": "IN",
                        },
                        "recordType": "HyperionIndexCountLookup",
                    },
                    "zoneWide": True,
                    "zoneID": self._zone_id,
                }
            ]
        }

        return query

    def _list_query_gen(
        self, offset: int, list_type: str, query_filter: Sequence[Dict[str, None]] | None = None
    ) -> Dict[str, Any]:
        query: Dict[str, Any] = {
            "query": {
                "filterBy": [
                    {
                        "fieldName": "startRank",
                        "fieldValue": {"type": "INT64", "value": offset},
                        "comparator": "EQUALS",
                    },
                    {
                        "fieldName": "direction",
                        "fieldValue": {"type": "STRING", "value": "ASCENDING"},
                        "comparator": "EQUALS",
                    },
                ],
                "recordType": list_type,
            },
            "resultsLimit": self.page_size * 2,
            "desiredKeys": [
                "resJPEGFullWidth",
                "resJPEGFullHeight",
                "resJPEGFullFileType",
                "resJPEGFullFingerprint",
                "resJPEGFullRes",
                "resJPEGLargeWidth",
                "resJPEGLargeHeight",
                "resJPEGLargeFileType",
                "resJPEGLargeFingerprint",
                "resJPEGLargeRes",
                "resJPEGMedWidth",
                "resJPEGMedHeight",
                "resJPEGMedFileType",
                "resJPEGMedFingerprint",
                "resJPEGMedRes",
                "resJPEGThumbWidth",
                "resJPEGThumbHeight",
                "resJPEGThumbFileType",
                "resJPEGThumbFingerprint",
                "resJPEGThumbRes",
                "resVidFullWidth",
                "resVidFullHeight",
                "resVidFullFileType",
                "resVidFullFingerprint",
                "resVidFullRes",
                "resVidMedWidth",
                "resVidMedHeight",
                "resVidMedFileType",
                "resVidMedFingerprint",
                "resVidMedRes",
                "resVidSmallWidth",
                "resVidSmallHeight",
                "resVidSmallFileType",
                "resVidSmallFingerprint",
                "resVidSmallRes",
                "resSidecarWidth",
                "resSidecarHeight",
                "resSidecarFileType",
                "resSidecarFingerprint",
                "resSidecarRes",
                "itemType",
                "dataClassType",
                "filenameEnc",
                "originalOrientation",
                "resOriginalWidth",
                "resOriginalHeight",
                "resOriginalFileType",
                "resOriginalFingerprint",
                "resOriginalRes",
                "resOriginalAltWidth",
                "resOriginalAltHeight",
                "resOriginalAltFileType",
                "resOriginalAltFingerprint",
                "resOriginalAltRes",
                "resOriginalVidComplWidth",
                "resOriginalVidComplHeight",
                "resOriginalVidComplFileType",
                "resOriginalVidComplFingerprint",
                "resOriginalVidComplRes",
                "isDeleted",
                "isExpunged",
                "dateExpunged",
                "remappedRef",
                "recordName",
                "recordType",
                "recordChangeTag",
                "masterRef",
                "adjustmentRenderType",
                "assetDate",
                "addedDate",
                "isFavorite",
                "isHidden",
                "orientation",
                "duration",
                "assetSubtype",
                "assetSubtypeV2",
                "assetHDRType",
                "burstFlags",
                "burstFlagsExt",
                "burstId",
                "captionEnc",
                "locationEnc",
                "locationV2Enc",
                "locationLatitude",
                "locationLongitude",
                "adjustmentType",
                "timeZoneOffset",
                "vidComplDurValue",
                "vidComplDurScale",
                "vidComplDispValue",
                "vidComplDispScale",
                "keywordsEnc",
                "extendedDescEnc",
                "adjustedMediaMetaDataEnc",
                "adjustmentSimpleDataEnc",
                "vidComplVisibilityState",
                "customRenderedValue",
                "containerId",
                "itemId",
                "position",
                "isKeyAsset",
            ],
            "zoneID": self._zone_id,
        }

        if query_filter:
            query["query"]["filterBy"].extend(query_filter)

        return query

    def __unicode__(self) -> str:
        return self.title

    def __str__(self) -> str:
        as_unicode = self.__unicode__()
        return as_unicode

    def __repr__(self) -> str:
        return f"<{type(self).__name__}: '{self}'>"


class PhotoAsset:
    def __init__(self, master_record: Dict[str, Any], asset_record: Dict[str, Any]) -> None:
        self._master_record = master_record
        self._asset_record = asset_record

        self._versions: Dict[VersionSize, AssetVersion] | None = None

    ITEM_TYPES = {
        "public.heic": AssetItemType.IMAGE,
        "public.heif": AssetItemType.IMAGE,
        "public.jpeg": AssetItemType.IMAGE,
        "public.png": AssetItemType.IMAGE,
        "public.jpeg-xl": AssetItemType.IMAGE,
        "com.apple.quicktime-movie": AssetItemType.MOVIE,
        "com.adobe.raw-image": AssetItemType.IMAGE,
        "com.canon.cr2-raw-image": AssetItemType.IMAGE,
        "com.canon.crw-raw-image": AssetItemType.IMAGE,
        "com.sony.arw-raw-image": AssetItemType.IMAGE,
        "com.fuji.raw-image": AssetItemType.IMAGE,
        "com.panasonic.rw2-raw-image": AssetItemType.IMAGE,
        "com.nikon.nrw-raw-image": AssetItemType.IMAGE,
        "com.pentax.raw-image": AssetItemType.IMAGE,
        "com.nikon.raw-image": AssetItemType.IMAGE,
        "com.olympus.raw-image": AssetItemType.IMAGE,
        "com.canon.cr3-raw-image": AssetItemType.IMAGE,
        "com.olympus.or-raw-image": AssetItemType.IMAGE,
    }

    PHOTO_VERSION_LOOKUP: Dict[VersionSize, str] = {
        AssetVersionSize.ORIGINAL: "resOriginal",
        AssetVersionSize.ALTERNATIVE: "resOriginalAlt",
        AssetVersionSize.MEDIUM: "resJPEGMed",
        AssetVersionSize.THUMB: "resJPEGThumb",
        AssetVersionSize.ADJUSTED: "resJPEGFull",
        LivePhotoVersionSize.ORIGINAL: "resOriginalVidCompl",
        LivePhotoVersionSize.MEDIUM: "resVidMed",
        LivePhotoVersionSize.THUMB: "resVidSmall",
    }

    VIDEO_VERSION_LOOKUP: Dict[VersionSize, str] = {
        AssetVersionSize.ORIGINAL: "resOriginal",
        AssetVersionSize.MEDIUM: "resVidMed",
        AssetVersionSize.THUMB: "resVidSmall",
    }

    @property
    def id(self) -> str:
        return typing.cast(str, self._master_record["recordName"])

    def calculate_filename(self) -> str | None:
        """
        Calculate the raw filename for this asset from filenameEnc if present.
        Returns None if filenameEnc is not available.

        Filename cleaning should be applied by composing this with apply_filename_cleaner().
        File match policy transformations should be applied by composing this with apply_file_match_policy().
        Fallback to fingerprint filename should be handled by filename_with_fallback().
        """
        fields = self._master_record["fields"]
        if "filenameEnc" in fields:
            filename_enc: Dict[str, Any] = fields["filenameEnc"]

            def _get_value(input: Dict[str, Any]) -> str:
                return cast(str, input["value"])

            def _get_type(input: Dict[str, Any]) -> str:
                return cast(str, input["type"])

            def _match_type(
                string_parser: Callable[[str], str], base64_parser: Callable[[str], str]
            ) -> Callable[[str], Callable[[str], str]]:
                def _internal(type: str) -> Callable[[str], str]:
                    if type == "STRING":
                        return string_parser
                    elif type == "ENCRYPTED_BYTES":
                        return base64_parser
                    else:
                        raise ValueError(f"Unsupported filename encoding {type}")

                return _internal

            parse_base64_value = compose(
                bytes_decode("utf-8"),
                base64.b64decode,
            )

            parser_selector = compose(_match_type(identity, parse_base64_value), _get_type)

            type_parser = wrap_param_in_exception("Parsing filenameEnc type", parser_selector)

            _value_parser = type_parser(filename_enc)

            # Just extract and parse the raw value, no cleaning applied
            extract_value_and_parse = compose(
                _value_parser,
                _get_value,
            )
            parser = wrap_param_in_exception("Parsing filenameEnc", extract_value_and_parse)

            return parser(filename_enc)
        else:
            # No filenameEnc available, return None - caller should use fallback
            return None

    @property
    def filename(self) -> str:
        """Backward compatibility property - use calculate_filename() with explicit parameters"""
        # Use default file match policy for backward compatibility and compose with calculate_filename
        from pyicloud_ipd.file_match import FileMatchPolicy

        # Use fromMaybe to extract filename with fallback, then apply cleaning and file match policy
        extract_with_fallback = filename_with_fallback(self.id, self.item_type_extension)
        raw_filename = extract_with_fallback(self.calculate_filename())
        filename_cleaner_transformer = apply_filename_cleaner(identity)
        cleaned_filename = filename_cleaner_transformer(raw_filename)
        policy_transformer = apply_file_match_policy(
            FileMatchPolicy.NAME_SIZE_DEDUP_WITH_SUFFIX, self.id
        )
        return policy_transformer(cleaned_filename)

    @property
    def size(self) -> int:
        return typing.cast(int, self._master_record["fields"]["resOriginalRes"]["value"]["size"])

    @property
    def created(self) -> datetime:
        try:
            created_date = self.asset_date.astimezone(get_localzone())
        except (ValueError, OSError):
            logger.error(
                "Could not convert photo created date to local timezone (%s)", self.asset_date
            )
            created_date = self.asset_date

        return created_date

    @property
    def _asset_datetime(self) -> datetime | None:
        """The creation date from assetDate (unix milliseconds), or None when
        iCloud gave no usable one. Epoch plus timedelta instead of
        fromtimestamp, whose range is platform dependent: on Windows it
        raises OSError for dates before 1970 (a scanned photo), which
        neither asset_date nor has_asset_date caught."""
        try:
            return datetime(1970, 1, 1, tzinfo=UTC) + timedelta(
                milliseconds=self._asset_record["fields"]["assetDate"]["value"]
            )
        except (KeyError, TypeError, ValueError, OverflowError):
            return None

    @property
    def asset_date(self) -> datetime:
        dt = self._asset_datetime
        return dt if dt is not None else datetime.fromtimestamp(0)

    @property
    def has_asset_date(self) -> bool:
        """False when iCloud gave no usable creation date and asset_date fell back to 1970"""
        return self._asset_datetime is not None

    @property
    def added_date(self) -> datetime:
        dt = datetime.fromtimestamp(
            self._asset_record["fields"]["addedDate"]["value"] / 1000.0, tz=pytz.utc
        )
        return dt

    @property
    def dimensions(self) -> Tuple[int, int]:
        return (
            self._master_record["fields"]["resOriginalWidth"]["value"],
            self._master_record["fields"]["resOriginalHeight"]["value"],
        )

    @property
    def is_screenshot(self) -> bool:
        """Whether iCloud marks the asset as a screenshot"""
        subtype = self._asset_record.get("fields", {}).get("assetSubtypeV2", {}).get("value")
        try:
            return subtype is not None and int(subtype) == 3
        except (TypeError, ValueError):
            return False

    @property
    def item_type(self) -> AssetItemType | None:
        fields = self._master_record["fields"]
        if "itemType" not in fields:
            # raise ValueError(f"Cannot find itemType in {fields!r}")
            return None
        item_type_field = fields["itemType"]
        if "value" not in item_type_field:
            # raise ValueError(f"Cannot find value in itemType {item_type_field!r}")
            return None
        item_type = item_type_field["value"]
        if item_type in self.ITEM_TYPES:
            return self.ITEM_TYPES[item_type]
        from foundation.core import compose
        from foundation.string_utils import endswith, lower

        is_image_ext = compose(
            endswith(
                (
                    ".heic",
                    ".heif",
                    ".png",
                    ".jpg",
                    ".jpeg",
                    ".jxl",
                    ".webp",
                    ".gif",
                    ".tif",
                    ".tiff",
                    ".avif",
                    ".bmp",
                    ".dng",
                )
            ),
            lower,
        )

        if is_image_ext(self.filename):
            return AssetItemType.IMAGE
        return AssetItemType.MOVIE

    @property
    def item_type_extension(self) -> str:
        fields = self._master_record["fields"]
        if "itemType" not in fields or "value" not in fields["itemType"]:
            return "unknown"
        item_type = self._master_record["fields"]["itemType"]["value"]
        if item_type in ITEM_TYPE_EXTENSIONS:
            return ITEM_TYPE_EXTENSIONS[item_type]
        return "unknown"

    @property
    def versions(self) -> Dict[VersionSize, AssetVersion]:
        if not self._versions:
            _versions: Dict[VersionSize, AssetVersion] = {}
            if self.item_type == AssetItemType.MOVIE:
                typed_version_lookup: Dict[VersionSize, str] = self.VIDEO_VERSION_LOOKUP
            else:
                typed_version_lookup = self.PHOTO_VERSION_LOOKUP

            # self._master_record["dummy"] ## to trigger dump

            for key, prefix in typed_version_lookup.items():
                f: Dict[str, Any] | None = None
                if f"{prefix}Res" in self._asset_record["fields"]:
                    f = self._asset_record["fields"]
                if not f and f"{prefix}Res" in self._master_record["fields"]:
                    f = self._master_record["fields"]
                if f:
                    size_entry = f.get(f"{prefix}Res")
                    if size_entry:
                        size = size_entry["value"]["size"]
                        url = size_entry["value"]["downloadURL"]
                        checksum = size_entry["value"]["fileChecksum"]
                    else:
                        raise ValueError(f"Expected {prefix}Res, but missing it")

                    type_entry = f.get(f"{prefix}FileType")
                    if type_entry:
                        asset_type = type_entry["value"]
                    else:
                        raise ValueError(f"Expected {prefix}FileType, but missing it")

                    _versions[key] = AssetVersion(size, url, asset_type, checksum)

            if self.item_type != AssetItemType.MOVIE:
                medium_prefix = self.PHOTO_VERSION_LOOKUP[LivePhotoVersionSize.MEDIUM]
                edited_video = (
                    LivePhotoVersionSize.MEDIUM
                    if f"{medium_prefix}Res" in self._asset_record["fields"]
                    else LivePhotoVersionSize.ORIGINAL
                )
                if edited_video in _versions:
                    _versions[LivePhotoVersionSize.ADJUSTED] = _versions[edited_video]

            self._versions = _versions

        return self._versions

    def versions_with_raw_policy(
        self, raw_policy: RawTreatmentPolicy
    ) -> Dict[VersionSize, AssetVersion]:
        """
        Get asset versions with the specified raw policy applied.

        Args:
            raw_policy: The raw treatment policy to apply

        Returns:
            Dictionary of versions with raw policy applied
        """
        return apply_raw_policy(self.versions, raw_policy)

    def download(self, session: Session, url: str, start: int = 0) -> Response:
        """Download this asset using the provided session."""
        return download_asset(session, url, start)

    def __repr__(self) -> str:
        return f"<{type(self).__name__}: id={self.id}>"
