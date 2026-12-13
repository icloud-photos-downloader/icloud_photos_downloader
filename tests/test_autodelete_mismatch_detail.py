"""#1562: the warning for a Recently Deleted listing that doesn't match its count says why"""

import logging
from typing import Iterator, List
from unittest import mock

import pytest

from icloudpd.autodelete import autodelete_photos
from icloudpd.autodelete_manifest import AutoDeleteManifest
from pyicloud_ipd.services.photos import PhotoAsset, PhotoLibrary


def asset(key: str) -> PhotoAsset:
    return PhotoAsset({"recordName": key}, {"recordName": key})


class Album:
    """A Recently Deleted album with its own counts, before and after the listing"""

    def __init__(self, items: List[PhotoAsset], counts: List[int]) -> None:
        self.items = items
        self.counts = counts

    def __len__(self) -> int:
        return self.counts.pop(0)

    def __iter__(self) -> Iterator[PhotoAsset]:
        return iter(self.items)


def run(album: Album) -> None:
    library = mock.MagicMock(spec=PhotoLibrary)
    library.recently_deleted = album
    manifest = mock.MagicMock(spec=AutoDeleteManifest)
    manifest.has_previous_generation = True
    # cancelling right after the checks stops before the manifest is used
    autodelete_photos(logging.getLogger(__name__), False, library, manifest, cancelled=lambda: True)


@pytest.mark.parametrize(
    ("items", "counts", "message"),
    [
        (
            [asset("a"), asset("b")],
            [3, 3],
            "iCloud counts 3 items but listed 2",
        ),
        (
            [asset("a"), asset("b")],
            [2, 3],
            "iCloud counted 2 items before listing it and 3 after",
        ),
        (
            [asset("a"), asset("a")],
            [2, 2],
            "iCloud listed 2 items but only 1 different ones",
        ),
    ],
)
def test_mismatch_says_which_check_failed(
    items: List[PhotoAsset], counts: List[int], message: str
) -> None:
    with pytest.raises(
        ValueError, match="incomplete or changing Recently Deleted listing: "
    ) as error:
        run(Album(items, counts))
    assert message in str(error.value)


def test_matching_listing_passes_the_checks() -> None:
    with pytest.raises(ValueError, match="auto-delete was cancelled"):
        run(Album([asset("a"), asset("b")], [2, 2]))
