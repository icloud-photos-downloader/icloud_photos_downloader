"""A listing goes on past a position where iCloud returns nothing, when more items follow (#1562)

On some accounts iCloud returns nothing for one item in Recently Deleted: a page that reaches
it stops just before it, and a page that starts at it is empty, while the items after it are
returned as usual. The listing used to end there, so everything after that item was missed and
`--auto-delete` never ran. It now skips that position when iCloud's count says more follow and
an asset is returned at the last counted position. A count that includes items iCloud never
returns, at the end (#1523), still ends the listing without skipping.
"""

import logging
from typing import Any, Dict, List
from unittest import TestCase

from pyicloud_ipd.services.photos import PhotoAlbum


class FakeResponse:
    def __init__(self, payload: Dict[str, Any]) -> None:
        self.payload = payload

    def json(self) -> Dict[str, Any]:
        return self.payload


class FakeAlbum(PhotoAlbum):
    """`count` items as iCloud counts them; positions in `holes` return nothing, as afharo saw
    on accounts A and B: a page stops before a hole, and a page that starts at one is empty"""

    def __init__(
        self, count: int, holes: List[int], page_size: int = 100, listed: int | None = None
    ) -> None:
        self.name = "Recently Deleted"
        self.count = count
        self.holes = holes
        # positions iCloud returns at all; fewer than counted for #1523
        self.listed = count if listed is None else listed
        self.page_size = page_size
        self.offset = 0
        self.requests: List[int] = []
        self.count_fails = False

    def __len__(self) -> int:
        if self.count_fails:
            raise ConnectionError("no answer")
        return self.count

    def photos_request(self) -> Any:
        self.requests.append(self.offset)
        records: List[Dict[str, Any]] = []
        for position in range(self.offset, min(self.offset + self.page_size, self.listed)):
            if position in self.holes:
                break
            records.append({"recordType": "CPLMaster", "recordName": f"M{position}", "fields": {}})
            records.append(
                {
                    "recordType": "CPLAsset",
                    "recordName": f"A{position}",
                    "fields": {"masterRef": {"value": {"recordName": f"M{position}"}}},
                }
            )
        return FakeResponse({"records": records})


def names(album: PhotoAlbum) -> List[str]:
    return [photo._asset_record["recordName"] for photo in album.photos]


class ListingSkipsEmptyPositionTestCase(TestCase):
    def test_one_empty_position_halfway(self) -> None:
        # account A: 183 counted, nothing at position 176, the 6 after it are returned
        album = FakeAlbum(183, holes=[176])
        with self.assertLogs("pyicloud_ipd.services.photos", level="WARNING") as logs:
            got = names(album)
        self.assertEqual([f"A{i}" for i in range(183) if i != 176], got)
        self.assertEqual([176], list(album.skipped_positions))
        self.assertEqual(
            [
                "iCloud returned nothing at position 176 of 183 in album Recently Deleted; "
                "skipping it"
            ],
            [record.getMessage() for record in logs.records],
        )

    def test_empty_position_inside_the_first_page(self) -> None:
        # account B: 82 counted, nothing at position 32; all would fit in one page
        album = FakeAlbum(82, holes=[32])
        got = names(album)
        self.assertEqual(81, len(got))
        self.assertNotIn("A32", got)
        self.assertEqual([32], list(album.skipped_positions))

    def test_empty_position_at_the_start(self) -> None:
        album = FakeAlbum(5, holes=[0], page_size=2)
        self.assertEqual(["A1", "A2", "A3", "A4"], names(album))
        self.assertEqual([0], list(album.skipped_positions))

    def test_several_empty_positions(self) -> None:
        album = FakeAlbum(20, holes=[3, 4, 11], page_size=5)
        self.assertEqual([f"A{i}" for i in range(20) if i not in (3, 4, 11)], names(album))
        self.assertEqual([3, 4, 11], list(album.skipped_positions))

    def test_complete_listing_skips_nothing(self) -> None:
        album = FakeAlbum(7, holes=[], page_size=3)
        self.assertEqual([f"A{i}" for i in range(7)], names(album))
        self.assertEqual([], list(album.skipped_positions))
        # pages at 0, 3, 6 and the empty one at 7 that ends the listing, as before
        self.assertEqual([0, 3, 6, 7], album.requests)

    def test_count_with_items_icloud_never_returns_skips_nothing(self) -> None:
        # #1523: 3,832 counted, only 3,817 returned, nothing at the last counted position
        album = FakeAlbum(3832, holes=[], listed=3817)
        got = names(album)
        self.assertEqual(3817, len(got))
        self.assertEqual([], list(album.skipped_positions))
        # one look at the last counted position, then the listing ends as before
        self.assertEqual(3831, album.requests[-1])

    def test_empty_positions_in_a_row_are_capped(self) -> None:
        album = FakeAlbum(30, holes=list(range(5, 25)), page_size=10)
        album.max_skipped_positions = 3
        self.assertEqual([f"A{i}" for i in range(5)], names(album))
        self.assertEqual([5, 6, 7], list(album.skipped_positions))

    def test_failed_count_ends_the_listing_as_before(self) -> None:
        album = FakeAlbum(10, holes=[4])
        album.count_fails = True
        with self.assertLogs("pyicloud_ipd.services.photos", level="DEBUG") as logs:
            got = names(album)
        self.assertEqual(["A0", "A1", "A2", "A3"], got)
        self.assertEqual([], list(album.skipped_positions))
        self.assertIn(
            "Looking past an empty page failed", [record.getMessage() for record in logs.records]
        )

    def test_each_listing_starts_without_skipped_positions(self) -> None:
        album = FakeAlbum(6, holes=[2], page_size=2)
        names(album)
        album.offset = 0
        album.holes = []
        names(album)
        self.assertEqual([], list(album.skipped_positions))

    def test_logging_name_for_a_listing_without_name(self) -> None:
        album = FakeAlbum(4, holes=[1])
        album.name = ""
        with self.assertLogs("pyicloud_ipd.services.photos", level=logging.WARNING) as logs:
            names(album)
        self.assertIn("in this listing; skipping it", logs.records[0].getMessage())


class RunWithEmptyPositionTestCase(TestCase):
    def test_run_lists_past_the_empty_position(self) -> None:
        """A run lists the items after the empty position, says what it skipped, and doesn't
        report an early end"""
        import datetime
        import inspect
        import os
        from unittest import mock

        from tests.helpers import path_from_project_root, run_icloudpd_test
        from tests.test_dry_run_paging_1480 import LIVE_PHOTOS_ON_DISK, make_paged_photos_request

        root_path = path_from_project_root(__file__)
        base_dir = os.path.join(root_path, "fixtures", inspect.stack()[0][3])
        paged_request, requested_offsets, _ = make_paged_photos_request(
            page_size=1, n_assets=3, max_requests=8
        )

        def with_hole(album: PhotoAlbum) -> Any:
            # nothing at position 1, like the item afharo's accounts don't return
            response = paged_request(album)
            if album.offset == 1:
                return FakeResponse({"records": []})
            return response

        with (
            mock.patch("datetime.datetime", wraps=datetime.datetime) as dt_mock,
            mock.patch.object(PhotoAlbum, "photos_request", with_hole),
            mock.patch.object(PhotoAlbum, "__len__", return_value=3),
        ):
            dt_mock.now.return_value = datetime.datetime(2018, 8, 10, tzinfo=datetime.UTC)
            _, result = run_icloudpd_test(
                self.assertEqual,
                root_path,
                base_dir,
                "listing_photos_keep_icloud_recent_days.yml",
                LIVE_PHOTOS_ON_DISK,
                [],
                [
                    "--username",
                    "jdoe@gmail.com",
                    "--password",
                    "password1",
                    "--skip-videos",
                    "--no-progress-bar",
                    "--dry-run",
                ],
            )

        self.assertEqual(0, result.exit_code)
        self.assertIn(
            "iCloud returned nothing at 1 position(s) in the library and listed the other 2 "
            "items; the items at those positions were not downloaded",
            result.output,
        )
        self.assertIn(
            "All photos that iCloud listed have been downloaded; iCloud returned nothing at 1 "
            "position(s)",
            result.output,
        )
        self.assertNotIn("All photos have been downloaded", result.output)
        self.assertNotIn("IMG_7408", result.output)
        self.assertIn("IMG_7407.JPG already exists", result.output)
        self.assertNotIn("the listing ended early", result.output)
        self.assertNotIn("Asking again", result.output)
        # 0, the empty 1, the look at the last counted position 2, then 2 and the end at 3
        self.assertEqual([0, 1, 2, 2, 3], requested_offsets)
