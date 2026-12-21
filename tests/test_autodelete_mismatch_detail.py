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


def run(album: Album, ended_early: bool | None = None) -> mock.MagicMock:
    """Returns the stand-in for asking iCloud again; None runs without one"""
    library = mock.MagicMock(spec=PhotoLibrary)
    library.recently_deleted = album
    manifest = mock.MagicMock(spec=AutoDeleteManifest)
    manifest.has_previous_generation = True
    asked = mock.MagicMock(return_value=ended_early)
    # cancelling right after the checks stops before the manifest is used
    autodelete_photos(
        logging.getLogger(__name__),
        False,
        library,
        manifest,
        cancelled=lambda: True,
        listing_ended_early=None if ended_early is None else asked,
    )
    return asked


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


def test_count_with_items_icloud_never_lists_passes_the_checks(
    caplog: pytest.LogCaptureFixture,
) -> None:
    # account A: 183 counted, 176 listed, and asking again returns nothing new (#1562)
    items = [asset(f"a{i}") for i in range(176)]
    album = Album(items, [183, 183])
    asked = mock.MagicMock(return_value=False)
    library = mock.MagicMock(spec=PhotoLibrary)
    library.recently_deleted = album
    manifest = mock.MagicMock(spec=AutoDeleteManifest)
    manifest.has_previous_generation = True
    with pytest.raises(ValueError, match="auto-delete was cancelled"):
        autodelete_photos(
            logging.getLogger(__name__),
            False,
            library,
            manifest,
            cancelled=lambda: True,
            listing_ended_early=asked,
        )
    asked.assert_called_once_with(album, 183, {f"a{i}" for i in range(176)})
    assert "iCloud counts 183 items in Recently Deleted but lists 176" in caplog.text


def test_short_listing_that_ended_early_fails() -> None:
    with pytest.raises(ValueError) as error:
        run(Album([asset("a"), asset("b")], [3, 3]), ended_early=True)
    assert "iCloud counts 3 items but listed 2, and the listing ended early" in str(error.value)


def test_short_listing_without_asking_again_fails() -> None:
    with pytest.raises(ValueError, match="iCloud counts 3 items but listed 2"):
        run(Album([asset("a"), asset("b")], [3, 3]))


def test_short_listing_with_repeats_fails_before_asking_again() -> None:
    album = Album([asset("a"), asset("a")], [3, 3])
    asked = mock.MagicMock(return_value=False)
    library = mock.MagicMock(spec=PhotoLibrary)
    library.recently_deleted = album
    manifest = mock.MagicMock(spec=AutoDeleteManifest)
    manifest.has_previous_generation = True
    with pytest.raises(ValueError, match="iCloud listed 2 items but only 1 different ones"):
        autodelete_photos(
            logging.getLogger(__name__), False, library, manifest, listing_ended_early=asked
        )
    asked.assert_not_called()


def test_more_listed_than_counted_fails() -> None:
    with pytest.raises(ValueError, match="iCloud counts 1 items but listed 2"):
        run(Album([asset("a"), asset("b")], [1, 1]), ended_early=False)
