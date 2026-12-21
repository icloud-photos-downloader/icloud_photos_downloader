"""A listing that ends before the count iCloud reported is not a complete download (#1390)

The photo listing stops at the first empty page. When iCloud returned an empty page too
early, the run still ended with "All photos and videos have been downloaded". The run now
compares the number of listed items with the count iCloud gave for the album.

iCloud's count can also include assets that the listing never returns (#1523). A short listing
is only an error when iCloud still returns assets when asked again.
"""

import inspect
import logging
import os
from typing import Any, Generator, List, cast
from unittest import TestCase, mock

from icloudpd.base import _listing_ended_early
from pyicloud_ipd.services.photos import PhotoAlbum
from tests.helpers import path_from_project_root, run_icloudpd_test

# the shared library in listing_photos.yml holds one asset, and iCloud reports a count of 1
SHARED_LIBRARY = "SharedSync-00000000-1111-2222-3333-444444444444"


class IncompleteListingTestCase(TestCase):
    def setUp(self) -> None:
        self.root_path = path_from_project_root(__file__)
        self.fixtures_path = os.path.join(self.root_path, "fixtures")

    def run_shared_library(self, test_name: str, extra: List[str]) -> tuple[int, str]:
        _, result = run_icloudpd_test(
            self.assertEqual,
            self.root_path,
            os.path.join(self.fixtures_path, test_name),
            "listing_photos.yml",
            [],
            [],
            [
                "--username",
                "jdoe@gmail.com",
                "--password",
                "password1",
                "--library",
                SHARED_LIBRARY,
                "--dry-run",
                "--no-progress-bar",
                *extra,
            ],
        )
        return result.exit_code, result.output

    def test_complete_listing_is_reported_as_downloaded(self) -> None:
        exit_code, output = self.run_shared_library(inspect.stack()[0][3], [])
        self.assertEqual(0, exit_code)
        self.assertIn("All photos and videos have been downloaded", output)
        self.assertNotIn("iCloud listed only", output)

    def test_listing_that_ends_early_is_an_error(self) -> None:
        with (
            mock.patch.object(PhotoAlbum, "__len__", return_value=3),
            mock.patch("icloudpd.base._listing_ended_early", return_value=True) as ended_early,
        ):
            exit_code, output = self.run_shared_library(inspect.stack()[0][3], [])
        self.assertEqual(1, exit_code)
        self.assertIn(
            "iCloud listed only 1 of 3 items in the library; the listing ended early, so not everything "
            "was downloaded. Run icloudpd again to download the rest",
            output,
        )
        self.assertNotIn("have been downloaded", output)
        self.assertEqual(3, ended_early.call_args.args[2])

    def test_count_with_items_icloud_does_not_list_is_not_an_error(self) -> None:
        with (
            mock.patch.object(PhotoAlbum, "__len__", return_value=3),
            mock.patch("icloudpd.base._listing_ended_early", return_value=False),
        ):
            exit_code, output = self.run_shared_library(inspect.stack()[0][3], [])
        self.assertEqual(0, exit_code)
        self.assertIn(
            "iCloud counts 3 items in the library but listed 1. Asking again where the listing "
            "ended and at the last counted position returned nothing more, so the run goes on as "
            "complete, but the counts still don't match",
            output,
        )
        self.assertNotIn("skipped for this run", output)
        self.assertNotIn("iCloud listed only", output)
        self.assertIn("All photos and videos have been downloaded", output)

    def test_recent_lists_fewer_on_purpose(self) -> None:
        with mock.patch.object(PhotoAlbum, "__len__", return_value=3):
            exit_code, output = self.run_shared_library(inspect.stack()[0][3], ["--recent", "1"])
        self.assertEqual(0, exit_code)
        self.assertNotIn("iCloud listed only", output)


class FakeAsset:
    def __init__(self, position: int) -> None:
        self._asset_record = {"recordName": f"A{position}"}


class FakeAlbum:
    """Answers like the listing: an asset at each position in `listed`, nothing elsewhere. With
    `wraps_to_first`, a position from the end of `listed` up to `counted` returns the first
    asset again, as afharo measured on two accounts (#1562)"""

    def __init__(
        self,
        listed: range,
        stopped_at: int,
        error: bool = False,
        wraps_to_first: bool = False,
        counted: int = 0,
    ) -> None:
        self.listed = listed
        self.offset = stopped_at
        self.page_size = 100
        self.error = error
        self.wraps_to_first = wraps_to_first
        self.counted = counted
        self.asked: List[int] = []

    def __copy__(self) -> "FakeAlbum":
        page = FakeAlbum(self.listed, self.offset, self.error, self.wraps_to_first, self.counted)
        page.asked = self.asked
        return page

    @property
    def photos(self) -> Generator[Any, None, None]:
        self.asked.append(self.offset)
        if self.error:
            raise ConnectionError("no answer")
        if self.offset in self.listed:
            yield FakeAsset(self.offset)
        elif self.wraps_to_first and self.listed.stop < self.offset < self.counted:
            yield FakeAsset(self.listed.start)


class ListingEndedEarlyTestCase(TestCase):
    def check(self, album: FakeAlbum, size: int) -> bool:
        listed = {f"A{position}" for position in range(album.offset) if position in album.listed}
        with self.assertLogs("icloudpd.test", level="DEBUG") as logs:
            result = _listing_ended_early(
                logging.getLogger("icloudpd.test"), cast(PhotoAlbum, album), size, listed
            )
        self.messages = [record.getMessage() for record in logs.records]
        return result

    def test_nothing_more_when_asked_again(self) -> None:
        # 3,817 listed of 3,832 counted (#1523)
        album = FakeAlbum(range(3817), stopped_at=3817)
        self.assertFalse(self.check(album, 3832))
        self.assertEqual([3817, 3831], album.asked)
        self.assertEqual(3817, album.offset)

    def test_first_asset_again_past_the_end_is_nothing_more(self) -> None:
        # account A: 176 listed of 183 counted; position 176 returns nothing, 177 to 182 the
        # first asset again (#1562)
        album = FakeAlbum(range(176), stopped_at=176, wraps_to_first=True, counted=183)
        self.assertFalse(self.check(album, 183))
        self.assertEqual([176, 182], album.asked)
        self.assertEqual(
            [
                "Asking iCloud again at position 182 returned an asset that was already listed",
                "Asking iCloud again at positions 176 and 182 returned no new asset",
            ],
            self.messages,
        )

    def test_page_where_it_stopped_has_assets_now(self) -> None:
        album = FakeAlbum(range(3832), stopped_at=1500)
        self.assertTrue(self.check(album, 3832))
        self.assertEqual([1500], album.asked)

    def test_assets_at_the_end_after_an_empty_stretch(self) -> None:
        album = FakeAlbum(range(3000, 3832), stopped_at=1500)
        self.assertTrue(self.check(album, 3832))
        self.assertEqual([1500, 3831], album.asked)

    def test_failed_request_counts_as_ended_early(self) -> None:
        self.assertTrue(self.check(FakeAlbum(range(0), stopped_at=10, error=True), 20))

    def test_log_says_what_asking_again_returned(self) -> None:
        # the log tells an asset found again apart from a failed request (#1562)
        self.check(FakeAlbum(range(3000, 3832), stopped_at=1500), 3832)
        self.assertEqual(["Asking iCloud again at position 3831 returned an asset"], self.messages)
        self.check(FakeAlbum(range(0), stopped_at=10, error=True), 20)
        self.assertEqual(
            ["Asking iCloud again at position 10 failed: ConnectionError('no answer')"],
            self.messages,
        )
        self.check(FakeAlbum(range(3817), stopped_at=3817), 3832)
        self.assertEqual(
            ["Asking iCloud again at positions 3817 and 3831 returned no new asset"], self.messages
        )
