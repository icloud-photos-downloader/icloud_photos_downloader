"""Auto-delete on accounts where iCloud counts more items than it lists (#1562)

The real listing, the real check for an early end and auto-delete's checks run together, with
answers as measured on two accounts: the position after the last item is empty, and every
position after that, up to the count, returns the album from the first item again.
"""

import logging
from typing import Any, Dict, Iterable, List
from unittest import mock

import pytest

from icloudpd.autodelete import autodelete_photos
from icloudpd.autodelete_manifest import AutoDeleteManifest
from icloudpd.base import _listing_ended_early
from pyicloud_ipd.services.photos import PhotoAlbum, PhotoLibrary

LOGGER = logging.getLogger(__name__)


class FakeResponse:
    def __init__(self, records: List[Dict[str, Any]]) -> None:
        self.records = records

    def json(self) -> Dict[str, Any]:
        return {"records": self.records}


class RecentlyDeleted(PhotoAlbum):
    """`items` exist and `count` are counted. Pages stop before a position in `empty`. With
    `wraps`, positions after the end and up to the count return the first page again"""

    def __init__(self, items: int, count: int, wraps: bool, empty: Iterable[int] = ()) -> None:
        self.items = items
        self.count = count
        self.wraps = wraps
        self.empty = set(empty)
        self.offset = 0
        self.page_size = 100

    def __len__(self) -> int:
        return self.count

    def photos_request(self) -> Any:
        start = self.offset
        if self.wraps and self.items < start <= self.count:
            start = 0
        records: List[Dict[str, Any]] = []
        for i in range(start, min(start + self.page_size, self.items)):
            if i in self.empty:
                break
            master = {"value": {"recordName": f"M{i}"}}
            records.append({"recordType": "CPLMaster", "recordName": f"M{i}", "fields": {}})
            records.append(
                {"recordType": "CPLAsset", "recordName": f"A{i}", "fields": {"masterRef": master}}
            )
        return FakeResponse(records)


def looked_up(album: RecentlyDeleted) -> List[str]:
    """The IDs auto-delete looks up local files for"""
    library = mock.MagicMock(spec=PhotoLibrary)
    library.recently_deleted = album
    manifest = mock.MagicMock(spec=AutoDeleteManifest)
    manifest.has_previous_generation = True
    manifest.paths_for_deleted.return_value = set()
    autodelete_photos(
        LOGGER,
        True,
        library,
        manifest,
        listing_ended_early=lambda listing, count, first: _listing_ended_early(
            LOGGER, listing, count, first
        ),
    )
    return [call.args[0] for call in manifest.paths_for_deleted.call_args_list]


@pytest.mark.parametrize(
    ("items", "count", "wraps"),
    [
        pytest.param(176, 183, True, id="account-A"),
        pytest.param(34, 84, True, id="account-B"),
        pytest.param(176, 177, True, id="count-1-too-high"),
        pytest.param(176, 178, True, id="count-2-too-high"),
        pytest.param(176, 179, True, id="count-3-too-high"),
        pytest.param(176, 183, False, id="nothing-past-the-end"),
        pytest.param(415, 415, False, id="count-matches"),
    ],
)
def test_every_listed_item_is_looked_up_once(items: int, count: int, wraps: bool) -> None:
    assert looked_up(RecentlyDeleted(items, count, wraps)) == [f"M{i}" for i in range(items)]


@pytest.mark.parametrize("empty", [1, 2, 50])
def test_a_listing_that_stops_early_is_refused(empty: int) -> None:
    album = RecentlyDeleted(176, 183, True, empty=range(100, 100 + empty))
    with pytest.raises(
        ValueError, match="counts 183 items but listed 100, .* may have ended early"
    ):
        looked_up(album)
