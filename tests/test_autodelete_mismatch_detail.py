"""#1562: the warning for a Recently Deleted listing that doesn't match its count says why"""

import logging
from typing import Iterator, List
from unittest import mock

import pytest

from icloudpd.autodelete import autodelete_photos
from icloudpd.autodelete_manifest import AutoDeleteManifest
from pyicloud_ipd.services.photos import PhotoAsset, PhotoLibrary
from tests.test_listing_skips_empty_position import FakeAlbum


def asset(key: str) -> PhotoAsset:
    return PhotoAsset({"recordName": key}, {"recordName": key})


class Album:
    """A Recently Deleted album with its own counts, before and after the listing"""

    def __init__(
        self, items: List[PhotoAsset], counts: List[int], skipped_positions: List[int] | None = None
    ) -> None:
        self.items = items
        self.counts = counts
        # positions where iCloud returned nothing and the listing went on (#1562)
        self.skipped_positions = skipped_positions or []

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


def test_skipped_positions_make_up_the_count() -> None:
    # account A: 183 counted, 182 listed, nothing at one position; the checks pass, and only
    # the listed items can be matched to local files
    items = [asset(f"a{i}") for i in range(182)]
    with (
        mock.patch.object(logging.getLogger(__name__), "warning") as warning,
        pytest.raises(ValueError, match="auto-delete was cancelled"),
    ):
        run(Album(items, [183, 183], skipped_positions=[176]))
    warning.assert_called_once()
    assert "returned nothing for 1 item(s) in Recently Deleted" in (
        warning.call_args.args[0] % warning.call_args.args[1:]
    )


def test_items_missing_beyond_the_skipped_positions_still_fail() -> None:
    items = [asset(f"a{i}") for i in range(180)]
    with pytest.raises(ValueError) as error:
        run(Album(items, [183, 183], skipped_positions=[176]))
    assert "iCloud counts 183 items but listed 180 and returned nothing at 1 position(s)" in str(
        error.value
    )


def test_duplicates_still_fail_with_skipped_positions() -> None:
    items = [asset("a"), asset("a")]
    with pytest.raises(ValueError) as error:
        run(Album(items, [3, 3], skipped_positions=[1]))
    assert "iCloud listed 2 items but only 1 different ones" in str(error.value)


def test_listing_with_an_empty_position_passes_the_checks() -> None:
    # a real listing of account A: 183 counted, nothing returned at position 176
    album = FakeAlbum(183, holes=[176])
    album.last_count = None
    with pytest.raises(ValueError, match="auto-delete was cancelled"):
        run(album)  # type: ignore[arg-type]
    assert list(album.skipped_positions) == [176]


def test_listing_that_ends_early_still_fails() -> None:
    # #1523 count with nothing at the last counted position: no skip, so the counts differ
    album = FakeAlbum(10, holes=[], listed=8)
    with pytest.raises(ValueError) as error:
        run(album)  # type: ignore[arg-type]
    assert "iCloud counts 10 items but listed 8" in str(error.value)
