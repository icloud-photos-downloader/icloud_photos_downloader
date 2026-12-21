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
    """`count` items as iCloud counts them. The items numbered in `holes` are never returned, as
    afharo saw on accounts A and B: a page stops before such an item, and a page that starts
    at one is empty, while the items after it are returned"""

    def __init__(
        self, count: int, holes: List[int], page_size: int = 100, listed: int | None = None
    ) -> None:
        self.name = "Recently Deleted"
        # the items iCloud has, in order; for #1523 it counts more than it has
        self.items = list(range(count if listed is None else listed))
        self.uncounted = count - len(self.items)
        self.holes = holes
        self.page_size = page_size
        self.offset = 0
        self.requests: List[int] = []
        self.count_fails = False

    def __len__(self) -> int:
        if self.count_fails:
            raise ConnectionError("no answer")
        return len(self.items) + self.uncounted

    def delete(self, name: str) -> None:
        self.items.remove(int(name[1:]))

    def photos_request(self) -> Any:
        self.requests.append(self.offset)
        records: List[Dict[str, Any]] = []
        for item in self.items[self.offset : self.offset + self.page_size]:
            if item in self.holes:
                break
            records.append({"recordType": "CPLMaster", "recordName": f"M{item}", "fields": {}})
            records.append(
                {
                    "recordType": "CPLAsset",
                    "recordName": f"A{item}",
                    "fields": {"masterRef": {"value": {"recordName": f"M{item}"}}},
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

    def test_failed_count_fails_the_listing(self) -> None:
        # like a failing page request; the run reports it instead of treating it as the end
        album = FakeAlbum(10, holes=[4])
        album.count_fails = True
        with self.assertRaises(ConnectionError):
            names(album)

    def test_count_from_before_the_listing_is_used(self) -> None:
        album = FakeAlbum(10, holes=[4])
        album.last_count = 10
        album.count_fails = True
        self.assertEqual(9, len(names(album)))

    def test_count_too_high_skips_nothing(self) -> None:
        # the count from before the listing still includes 2 items deleted elsewhere since:
        # nothing is returned at its last position, so the listing ends at the empty page
        album = FakeAlbum(10, holes=[4], listed=8)
        album.last_count = 10
        album.uncounted = 0
        self.assertEqual(["A0", "A1", "A2", "A3"], names(album))
        self.assertEqual([], list(album.skipped_positions))

    def test_masters_from_a_page_without_assets_are_kept(self) -> None:
        # a page that returns only the master of the next asset must not lose it
        class Album(FakeAlbum):
            def photos_request(self) -> Any:
                response = super().photos_request()
                if self.offset == 1:
                    master = {"recordType": "CPLMaster", "recordName": "M2", "fields": {}}
                    return FakeResponse({"records": [master]})
                if self.offset == 2:
                    # the asset comes without its master, which came on the page before
                    records = response.json()["records"]
                    return FakeResponse(
                        {"records": [r for r in records if r["recordType"] == "CPLAsset"]}
                    )
                return response

        album = Album(4, holes=[1], page_size=1)
        self.assertEqual(["A0", "A2", "A3"], names(album))
        self.assertEqual([1], list(album.skipped_positions))

    def test_count_lowered_by_deletes_still_skips(self) -> None:
        # a delete during the listing moves the later items up and lowers the count; the run
        # lowers the count it keeps with it, so the empty position is still skipped
        album = FakeAlbum(10, holes=[5], page_size=3)
        album.last_count = 10
        got: List[str] = []
        for photo in album.photos:
            name = photo._asset_record["recordName"]
            got.append(name)
            if name == "A1":
                album.delete("A1")
                album.increment_offset(-1)
                album.last_count -= 1
        self.assertEqual([f"A{i}" for i in range(10) if i != 5], got)
        self.assertEqual(1, len(album.skipped_positions))

    def test_inconsistent_answers_stop_at_the_count(self) -> None:
        # iCloud returns an asset at the last counted position when asked alone, but pages
        # that start there are empty: the listing skips up to the count and no further
        class Album(FakeAlbum):
            def _asset_at(self, position: int) -> bool:
                return True

        album = Album(5, holes=[2, 3, 4], page_size=2)
        self.assertEqual(["A0", "A1"], names(album))
        self.assertEqual([2, 3, 4], list(album.skipped_positions))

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
        """A run lists the items after the empty position and reports what it skipped as an
        error"""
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

        # the item at the empty position was not downloaded, so the run isn't complete
        self.assertEqual(1, result.exit_code)
        self.assertIn(
            "iCloud returned nothing for 1 item(s) in the library while it returned the items "
            "after them, so those were not downloaded; 2 items were listed",
            result.output,
        )
        self.assertNotIn("Run icloudpd again", result.output)
        self.assertNotIn("have been downloaded", result.output)
        self.assertNotIn("IMG_7408", result.output)
        self.assertIn("IMG_7407.JPG already exists", result.output)
        self.assertNotIn("the listing ended early", result.output)
        # 0, the empty 1, the look at the last counted position 2, then 2 and the end at 3
        self.assertEqual([0, 1, 2, 2, 3], requested_offsets)
