import base64
import contextlib
import datetime
import io
import json
import os
import pathlib
import tempfile
from typing import Any, Generator, List
from unittest import TestCase, mock

from requests.exceptions import ConnectionError as RequestsConnectionError

from icloudpd.base import (
    DeleteEntry,
    PathEntry,
    _assets_around,
    _first_rank_at_or_before,
    _master_creation_date,
    delete_from_list,
    read_delete_list,
)
from icloudpd.cli import cli, parse
from icloudpd.prune import file_record
from pyicloud_ipd.exceptions import PyiCloudAPIResponseException
from pyicloud_ipd.file_match import FileMatchPolicy
from pyicloud_ipd.services.photos import PhotoAsset, apply_file_match_policy


def read_names(path: str, allow_undated: bool = False) -> List[DeleteEntry]:
    """read_delete_list for a list without path: lines."""
    entries = read_delete_list(path, allow_undated)
    assert all(isinstance(entry, DeleteEntry) for entry in entries)
    return [entry for entry in entries if isinstance(entry, DeleteEntry)]


UTC = datetime.UTC
BASE = datetime.datetime(2026, 1, 1, tzinfo=UTC)


class FakeAsset:
    def __init__(self, asset_id: str, filename: str, size: int, date: datetime.datetime) -> None:
        self.id = asset_id
        self._asset_record = {"recordName": asset_id}
        self.filename = filename
        self.size = size
        self.asset_date = date


class FakeAlbum:
    """Library ordered newest first, like iCloud. Counts how many assets were pulled."""

    def __init__(self, assets: List[FakeAsset]) -> None:
        self.assets = sorted(assets, key=lambda a: a.asset_date, reverse=True)
        self.offset = 0
        self.page_size = 100
        # shared with the copies that delete_from_list makes (copy.copy keeps this same list)
        self._requests = [0]

    @property
    def requests(self) -> int:
        return self._requests[0]

    def __len__(self) -> int:
        return len(self.assets)

    def __iter__(self) -> Generator[FakeAsset, Any, None]:
        return self.photos

    @property
    def photos(self) -> Generator[FakeAsset, Any, None]:
        self._requests[0] += 1
        yield from self.assets[self.offset :]


class UnsortedAlbum(FakeAlbum):
    """iCloud doesn't guarantee date order: this album keeps the order it is given."""

    def __init__(self, assets: List[FakeAsset]) -> None:
        super().__init__(assets)
        self.assets = list(assets)


class FakeLibrary:
    def __init__(self, album: FakeAlbum) -> None:
        self.all = album


def make_library(count: int = 500, extension: str = ".HEIC") -> FakeLibrary:
    # one asset per hour, IMG_0000 is the oldest
    assets = [
        FakeAsset(f"id{i}", f"IMG_{i:04d}{extension}", 1000 + i, BASE + datetime.timedelta(hours=i))
        for i in range(count)
    ]
    return FakeLibrary(FakeAlbum(assets))


def write_list(content: str) -> str:
    handle, path = tempfile.mkstemp(suffix=".txt")
    with os.fdopen(handle, "w", encoding="utf-8") as f:
        f.write(content)
    return path


def unix(i: int) -> int:
    return int((BASE + datetime.timedelta(hours=i)).timestamp())


class ReadDeleteListTestCase(TestCase):
    def test_parses_name_size_and_dates(self) -> None:
        path = write_list(
            "# comment\n\nimg_1.heic\t100\t1700000000\nIMG_2.HEIC\t200\t2026-01-02T03:04:05+00:00\nIMG_3.HEIC\t300\n"
        )
        entries = read_names(path, allow_undated=True)
        self.assertEqual(
            [(e.name, e.size, e.timestamp, e.line) for e in entries],
            [
                ("img_1.heic", 100, 1700000000.0, 3),
                (
                    "IMG_2.HEIC",
                    200,
                    datetime.datetime(2026, 1, 2, 3, 4, 5, tzinfo=UTC).timestamp(),
                    4,
                ),
                ("IMG_3.HEIC", 300, None, 5),
            ],
        )
        self.assertEqual(entries[0].key, "IMG_1.HEIC")

    def test_keeps_lines_with_the_same_name_and_size(self) -> None:
        # two photos can share name and size; none of the lines may overwrite another
        entries = read_names(
            write_list("IMG_1.HEIC\t100\t1700000010\nIMG_1.HEIC\t100\t1700003000\n")
        )
        self.assertEqual(
            [(e.line, e.timestamp) for e in entries], [(1, 1700000010.0), (2, 1700003000.0)]
        )

    def test_rejects_line_without_tab(self) -> None:
        with self.assertRaises(ValueError):
            read_delete_list(write_list("IMG_1.HEIC 100\n"))

    def test_rejects_non_numeric_size(self) -> None:
        with self.assertRaises(ValueError):
            read_delete_list(write_list("IMG_1.HEIC\tbig\n"))

    def test_rejects_invalid_date(self) -> None:
        with self.assertRaises(ValueError):
            read_delete_list(write_list("IMG_1.HEIC\t100\tyesterday\n"))

    def test_rejects_dates_that_are_easy_to_misread(self) -> None:
        for raw in (
            "20240101",  # a date, not a unix timestamp (1970)
            "nan",
            "inf",
            "-5",
            "1e300",  # finite, but no photo date and it overflows fromtimestamp
            "99999999999",  # year 5138
            "0001-01-01T00:00:00Z",  # before 2001, and very old ISO dates overflow in some places
            "9999-12-31T23:59:59Z",
            "2024-01-31T14:05:09",  # no UTC offset: local time or UTC, depending on the machine
            "2024-01-31",
        ):
            with self.subTest(raw=raw), self.assertRaises(ValueError):
                read_delete_list(write_list(f"IMG_1.HEIC\t100\t{raw}\n"))

    def test_accepts_dates_with_an_offset_or_z(self) -> None:
        entries = read_names(
            write_list("A.HEIC\t1\t2024-01-31T14:05:09Z\nB.HEIC\t2\t2024-01-31T15:05:09+01:00\n")
        )
        self.assertEqual(entries[0].timestamp, entries[1].timestamp)

    def test_a_line_without_a_date_needs_the_explicit_option(self) -> None:
        path = write_list("IMG_1.HEIC\t100\n")
        with self.assertRaises(ValueError) as caught:
            read_delete_list(path)
        self.assertIn("--delete-list-allow-undated", str(caught.exception))
        self.assertIsNone(read_names(path, allow_undated=True)[0].timestamp)

    def test_a_byte_order_mark_is_ignored(self) -> None:
        handle, path = tempfile.mkstemp(suffix=".txt")
        with os.fdopen(handle, "wb") as f:
            f.write(b"\xef\xbb\xbfIMG_1.HEIC\t100\t1700000000\n")
        self.assertEqual(read_names(path)[0].name, "IMG_1.HEIC")


class DateSearchTestCase(TestCase):
    def test_first_rank_at_or_before(self) -> None:
        album = make_library(100).all
        # newest asset (i=99) is rank 0
        self.assertEqual(_first_rank_at_or_before(album, 100, unix(99)), 0)  # type: ignore[arg-type]
        self.assertEqual(_first_rank_at_or_before(album, 100, unix(50)), 49)  # type: ignore[arg-type]
        self.assertEqual(_first_rank_at_or_before(album, 100, unix(0)), 99)  # type: ignore[arg-type]
        # newer than everything -> rank 0, older than everything -> past the end
        self.assertEqual(_first_rank_at_or_before(album, 100, unix(1000)), 0)  # type: ignore[arg-type]
        self.assertEqual(_first_rank_at_or_before(album, 100, unix(0) - 10**6), 100)  # type: ignore[arg-type]

    def test_assets_around_returns_only_nearby_assets(self) -> None:
        album = make_library(200).all
        found = [a.filename for a in _assets_around(album, 200, unix(120))]  # type: ignore[arg-type]
        self.assertIn("IMG_0120.HEIC", found)
        # a handful of neighbours is fine, but nothing far from the date
        self.assertNotIn("IMG_0100.HEIC", found)
        self.assertNotIn("IMG_0140.HEIC", found)
        self.assertLess(len(found), 15)


class DeleteFromListTestCase(TestCase):
    def run_delete(
        self,
        library: FakeLibrary,
        content: str,
        dry_run: bool = False,
        max_entries: int = 50,
        allow_undated: bool = False,
    ) -> tuple[int, mock.Mock, mock.Mock]:
        with (
            mock.patch("icloudpd.base.delete_photo") as real,
            mock.patch("icloudpd.base.delete_photo_dry_run") as dry,
        ):
            status = delete_from_list(
                mock.Mock(),
                library,  # type: ignore[arg-type]
                write_list(content),
                max_entries,
                dry_run,
                lambda asset: asset.filename,
                allow_undated,
            )
        return status, real, dry

    def test_deletes_matching_asset_using_date_search(self) -> None:
        library = make_library(500)
        status, real, dry = self.run_delete(library, f"IMG_0250.HEIC\t1250\t{unix(250)}\n")
        self.assertEqual(status, 0)
        dry.assert_not_called()
        real.assert_called_once()
        self.assertEqual(real.call_args.args[2].id, "id250")
        # binary search + one page, far fewer requests than the 500 assets
        self.assertLess(library.all.requests, 30)

    def test_recent_entries_cost_a_single_request(self) -> None:
        library = make_library(500)
        # the two newest photos: found in the first page, no binary search at all
        content = f"IMG_0499.HEIC\t1499\t{unix(499)}\nIMG_0497.HEIC\t1497\t{unix(497)}\n"
        status, real, _ = self.run_delete(library, content)
        self.assertEqual(status, 0)
        self.assertEqual(real.call_count, 2)
        self.assertEqual(library.all.requests, 1)

    def test_old_entries_share_lookups(self) -> None:
        library = make_library(2000)
        content = f"IMG_0100.HEIC\t1100\t{unix(100)}\nIMG_0102.HEIC\t1102\t{unix(102)}\n"
        status, real, _ = self.run_delete(library, content)
        self.assertEqual(status, 0)
        self.assertEqual(real.call_count, 2)
        one = make_library(2000)
        self.run_delete(one, f"IMG_0100.HEIC\t1100\t{unix(100)}\n")
        # the second entry costs far less than the first because positions are remembered
        self.assertLess(library.all.requests, one.all.requests + 6)

    def test_a_different_photo_with_the_same_name_and_size_is_not_deleted(self) -> None:
        # the photo the line means is gone; the only one left was taken 400 hours later
        other = FakeAsset("other", "IMG_0001.HEIC", 1001, BASE + datetime.timedelta(hours=400))
        status, real, dry = self.run_delete(
            FakeLibrary(FakeAlbum([other])), f"IMG_0001.HEIC\t1001\t{unix(1)}\n"
        )
        self.assertEqual(status, 1)  # not found
        real.assert_not_called()
        dry.assert_not_called()

    def test_dates_tell_photos_with_the_same_name_and_size_apart(self) -> None:
        first = FakeAsset("first", "IMG_0001.HEIC", 1001, BASE + datetime.timedelta(hours=10))
        second = FakeAsset("second", "IMG_0001.HEIC", 1001, BASE + datetime.timedelta(hours=300))
        status, real, _ = self.run_delete(
            FakeLibrary(FakeAlbum([first, second])),
            f"IMG_0001.HEIC\t1001\t{unix(10)}\nIMG_0001.HEIC\t1001\t{unix(300)}\n",
        )
        self.assertEqual(status, 0)
        self.assertEqual(sorted(c.args[2].id for c in real.call_args_list), ["first", "second"])

    def test_date_has_a_tolerance(self) -> None:
        near = FakeAsset(
            "near", "IMG_0001.HEIC", 1001, BASE + datetime.timedelta(hours=5, seconds=100)
        )
        far = FakeAsset(
            "far", "IMG_0002.HEIC", 1002, BASE + datetime.timedelta(hours=6, seconds=300)
        )
        status, real, _ = self.run_delete(
            FakeLibrary(FakeAlbum([near, far])),
            f"IMG_0001.HEIC\t1001\t{unix(5)}\nIMG_0002.HEIC\t1002\t{unix(6)}\n",
        )
        self.assertEqual(status, 1)  # the second line is too far off: not found
        self.assertEqual([c.args[2].id for c in real.call_args_list], ["near"])

    def test_a_repeated_line_deletes_the_photo_once(self) -> None:
        library = make_library(20)
        line = f"IMG_0005.HEIC\t1005\t{unix(5)}\n"
        status, real, _ = self.run_delete(library, line + line)
        self.assertEqual(status, 0)
        self.assertEqual(real.call_count, 1)

    def run_with_logger(
        self, library: FakeLibrary, content: str
    ) -> tuple[int, mock.Mock, mock.Mock]:
        logger = mock.Mock()
        with (
            mock.patch("icloudpd.base.delete_photo") as real,
            mock.patch("icloudpd.base.delete_photo_dry_run"),
        ):
            status = delete_from_list(
                logger,
                library,  # type: ignore[arg-type]
                write_list(content),
                50,
                False,
                lambda asset: asset.filename,
            )
        return status, real, logger

    def test_asset_out_of_order_is_found_by_reading_the_whole_library(self) -> None:
        # iCloud does not have to list the library newest first by capture date: this photo (taken at +10 h)
        # sits in the middle of much newer ones, where neither the first page nor the search by date looks
        library = make_library(300)
        assets = library.all.assets
        target = next(a for a in assets if a.id == "id10")
        assets.remove(target)
        assets.insert(150, target)
        status, real, logger = self.run_with_logger(library, f"IMG_0010.HEIC\t1010\t{unix(10)}\n")
        self.assertEqual(status, 0)
        self.assertEqual([c.args[2].id for c in real.call_args_list], ["id10"])
        fallbacks = [c for c in logger.warning.call_args_list if "reading the whole" in c.args[0]]
        self.assertEqual(len(fallbacks), 1)

    def test_no_fallback_when_the_date_search_finds_the_asset(self) -> None:
        library = make_library(300)
        status, real, logger = self.run_with_logger(library, f"IMG_0250.HEIC\t1250\t{unix(250)}\n")
        self.assertEqual(status, 0)
        self.assertEqual(real.call_count, 1)
        self.assertFalse(
            [c for c in logger.warning.call_args_list if "reading the whole" in c.args[0]]
        )
        self.assertLess(library.all.requests, 30)

    def test_the_whole_library_is_read_once_for_several_missing_entries(self) -> None:
        library = make_library(300)
        content = f"NOPE_1.HEIC\t1\t{unix(10)}\nNOPE_2.HEIC\t2\t{unix(20)}\nIMG_0250.HEIC\t1250\t{unix(250)}\n"
        status, real, logger = self.run_with_logger(library, content)
        self.assertEqual(status, 1)  # two entries are not found
        self.assertEqual([c.args[2].id for c in real.call_args_list], ["id250"])
        fallbacks = [c for c in logger.warning.call_args_list if "reading the whole" in c.args[0]]
        self.assertEqual(len(fallbacks), 1)  # one warning and one scan, for both missing entries
        not_found = [
            c for c in logger.warning.call_args_list if c.args[0].startswith("Not found in iCloud")
        ]
        self.assertEqual(len(not_found), 2)

    def test_summary_and_exit_code(self) -> None:
        library = make_library(50)
        content = (
            f"IMG_0010.HEIC\t1010\t{unix(10)}\n"  # deleted
            f"IMG_0011.HEIC\t1011\t{unix(11)}\n"  # refused by iCloud
            f"IMG_9999.HEIC\t1\t{unix(12)}\n"  # not found
        )
        logger = mock.Mock()
        with (
            mock.patch("icloudpd.base.delete_photo", side_effect=[True, False]),
            mock.patch("icloudpd.base.delete_photo_dry_run"),
        ):
            status = delete_from_list(
                logger,
                library,  # type: ignore[arg-type]
                write_list(content),
                50,
                False,
                lambda asset: asset.filename,
            )
        self.assertEqual(status, 1)
        summary = logger.info.call_args_list[-1]
        self.assertEqual(summary.args[1:], ("deleted", 1, 1, 1, 0))
        self.assertIn("not_found=%d", summary.args[0])

    def test_a_refused_delete_is_a_failure(self) -> None:
        with (
            mock.patch("icloudpd.base.delete_photo", return_value=False),
            mock.patch("icloudpd.base.delete_photo_dry_run"),
        ):
            status = delete_from_list(
                mock.Mock(),
                make_library(50),  # type: ignore[arg-type]
                write_list(f"IMG_0010.HEIC\t1010\t{unix(10)}\n"),
                50,
                False,
                lambda asset: asset.filename,
            )
        self.assertEqual(status, 1)

    def test_another_error_is_counted_as_failed_and_the_run_goes_on(self) -> None:
        library = make_library(50)
        content = f"IMG_0010.HEIC\t1010\t{unix(10)}\nIMG_0011.HEIC\t1011\t{unix(11)}\nIMG_0012.HEIC\t1012\t{unix(12)}\n"
        logger = mock.Mock()
        errors = [
            PyiCloudAPIResponseException("boom", "SERVER_ERROR"),
            True,
            RequestsConnectionError("down"),
        ]
        with (
            mock.patch("icloudpd.base.delete_photo", side_effect=errors) as real,
            mock.patch("icloudpd.base.delete_photo_dry_run"),
        ):
            status = delete_from_list(
                logger,
                library,  # type: ignore[arg-type]
                write_list(content),
                50,
                False,
                lambda asset: asset.filename,
            )
        self.assertEqual(status, 1)
        self.assertEqual(real.call_count, 3)  # no entry was skipped because of an earlier error
        self.assertEqual(logger.info.call_args_list[-1].args[1:], ("deleted", 1, 0, 2, 0))

    def test_dry_run_does_not_delete(self) -> None:
        status, real, dry = self.run_delete(
            make_library(50), f"IMG_0010.HEIC\t1010\t{unix(10)}\n", dry_run=True
        )
        self.assertEqual(status, 0)
        real.assert_not_called()
        dry.assert_called_once()

    def near_match_warnings(
        self,
        content: str,
        dry_run: bool = True,
        library: FakeLibrary | None = None,
        allow_undated: bool = False,
    ) -> list[Any]:
        logger = mock.Mock()
        with (
            mock.patch("icloudpd.base.delete_photo") as real,
            mock.patch("icloudpd.base.delete_photo_dry_run") as dry,
        ):
            status = delete_from_list(
                logger,
                library or make_library(50, ".JPG"),  # type: ignore[arg-type]
                write_list(content),
                50,
                dry_run,
                lambda asset: asset.filename,
                allow_undated,
            )
        self.assertEqual(status, 1)  # not found: a near match is never deleted
        real.assert_not_called()
        dry.assert_not_called()
        return [
            call.args for call in logger.warning.call_args_list if "Similar photo" in call.args[0]
        ]

    def test_dry_run_reports_a_slightly_larger_line_as_near_match(self) -> None:
        # IMG_0010.JPG is 1010 bytes in iCloud; --set-exif-datetime made the download 116 bytes larger
        hints = self.near_match_warnings(f"IMG_0010.JPG\t1126\t{unix(10)}\n")
        self.assertEqual([hint[1:] for hint in hints], [(1, "IMG_0010.JPG", 1010, 116, 1010)])
        # it may be a different photo, so it must not be called a match
        self.assertIn("different photo", hints[0][0])
        # and say what changing SIZE would do, since iCloud doesn't show sizes in bytes
        self.assertIn("to %d deletes that photo", hints[0][0])
        self.assertNotIn("match", hints[0][0].lower())

    def test_no_near_match_hint_for_a_line_without_a_date(self) -> None:
        # without a date any IMG_0010.JPG would fit, of any year
        self.assertEqual(self.near_match_warnings("IMG_0010.JPG\t1126\n", allow_undated=True), [])

    def test_several_near_matches_are_reported_as_ambiguous(self) -> None:
        date = BASE + datetime.timedelta(hours=1)
        library = FakeLibrary(
            FakeAlbum(
                [FakeAsset("a", "IMG.JPG", 1000, date), FakeAsset("b", "IMG.JPG", 1050, date)]
            )
        )
        hints = self.near_match_warnings(
            f"IMG.JPG\t1100\t{int(date.timestamp())}\n", library=library
        )
        self.assertEqual(len(hints), 1)
        self.assertIn("can't tell which", hints[0][0])
        self.assertEqual(hints[0][1:3], (1, 2))
        self.assertEqual(sorted(hints[0][3].split(", ")), ["1000", "1050"])

    def test_no_near_match_hint_when_it_does_not_fit(self) -> None:
        for content, dry_run in (
            (f"IMG_0010.JPG\t1126\t{unix(10)}\n", False),  # only with --dry-run
            (f"IMG_0010.JPG\t1009\t{unix(10)}\n", True),  # smaller than in iCloud
            (f"IMG_0010.JPG\t{1010 + 1025}\t{unix(10)}\n", True),  # too much larger
            (f"IMG_0010.JPG\t1126\t{unix(20)}\n", True),  # another date
            (f"IMG_0099.JPG\t1126\t{unix(10)}\n", True),  # another name
        ):
            with self.subTest(content=content, dry_run=dry_run):
                self.assertEqual(self.near_match_warnings(content, dry_run), [])
        # --set-exif-datetime only changes JPEGs: no hint for a HEIC
        self.assertEqual(
            self.near_match_warnings(
                f"IMG_0010.HEIC\t1126\t{unix(10)}\n", library=make_library(50)
            ),
            [],
        )

    def test_name_or_size_mismatch_deletes_nothing(self) -> None:
        # wrong size, and wrong name for an existing size
        for content in (
            f"IMG_0010.HEIC\t9999\t{unix(10)}\n",
            f"IMG_9999.HEIC\t1010\t{unix(10)}\n",
        ):
            status, real, dry = self.run_delete(make_library(50), content)
            self.assertEqual(status, 1)  # not found
            real.assert_not_called()
            dry.assert_not_called()

    def test_entry_without_date_scans_whole_library(self) -> None:
        status, real, _ = self.run_delete(
            make_library(300), "img_0007.heic\t1007\n", allow_undated=True
        )
        self.assertEqual(status, 0)
        real.assert_called_once()
        self.assertEqual(real.call_args.args[2].id, "id7")

    def test_matches_name_id7_filenames(self) -> None:
        library = make_library(50)
        asset = library.all.assets[0]
        id7_name = apply_file_match_policy(FileMatchPolicy.NAME_ID7, asset.id)(asset.filename)
        status, real, _ = self.run_delete(
            library, f"{id7_name}\t{asset.size}\t{int(asset.asset_date.timestamp())}\n"
        )
        self.assertEqual(status, 0)
        real.assert_called_once()
        self.assertEqual(real.call_args.args[2].id, asset.id)

    def test_matches_size_suffixed_filenames(self) -> None:
        # name-size-dedup-with-suffix saved the second IMG_0010.HEIC as IMG_0010-1010.HEIC
        status, real, _ = self.run_delete(
            make_library(50), f"IMG_0010-1010.HEIC\t1010\t{unix(10)}\n"
        )
        self.assertEqual(status, 0)
        real.assert_called_once()
        self.assertEqual(real.call_args.args[2].id, "id10")

    def test_matches_size_suffixed_names_without_an_extension(self) -> None:
        # a name without a dot gets the size at the end: IMG_0001 becomes IMG_0001-100
        date = BASE + datetime.timedelta(hours=1)
        library = FakeLibrary(FakeAlbum([FakeAsset("a", "IMG_0001", 100, date)]))
        status, real, _ = self.run_delete(library, f"IMG_0001-100\t100\t{int(date.timestamp())}\n")
        self.assertEqual(status, 0)
        self.assertEqual(real.call_args.args[2].id, "a")

    def test_an_asset_really_named_like_a_suffixed_name_makes_the_line_ambiguous(self) -> None:
        date = BASE + datetime.timedelta(hours=1)
        library = FakeLibrary(
            FakeAlbum(
                [FakeAsset("a", "IMG.JPG", 100, date), FakeAsset("b", "IMG-100.JPG", 100, date)]
            )
        )
        status, real, logger = self.run_with_logger(
            library, f"IMG-100.JPG\t100\t{int(date.timestamp())}\n"
        )
        self.assertEqual(status, 1)
        real.assert_not_called()
        self.assertTrue(
            any(c.args[0].startswith("Ambiguous,") for c in logger.warning.call_args_list)
        )

    def test_a_suffixed_line_reads_the_whole_library_before_deleting(self) -> None:
        # the asset really named IMG-100.JPG is listed out of date order, far from the date search
        date = BASE + datetime.timedelta(hours=1000)
        library = make_library(300)
        library.all.assets.insert(0, FakeAsset("plain", "IMG.JPG", 100, date))
        library.all.assets.append(FakeAsset("named", "IMG-100.JPG", 100, date))
        library = FakeLibrary(UnsortedAlbum(library.all.assets))
        status, real, logger = self.run_with_logger(
            library, f"IMG-100.JPG\t100\t{int(date.timestamp())}\n"
        )
        self.assertEqual(status, 1)
        real.assert_not_called()
        self.assertTrue(
            any(c.args[0].startswith("Ambiguous,") for c in logger.warning.call_args_list)
        )

    def test_size_suffix_of_another_size_deletes_nothing(self) -> None:
        # two photos named IMG.JPG; each suffix belongs to the other one's size
        date = BASE + datetime.timedelta(hours=1)
        library = FakeLibrary(
            FakeAlbum([FakeAsset("a", "IMG.JPG", 100, date), FakeAsset("b", "IMG.JPG", 200, date)])
        )
        stamp = int(date.timestamp())
        for content in (f"IMG-200.JPG\t100\t{stamp}\n", f"IMG-100.JPG\t200\t{stamp}\n"):
            status, real, dry = self.run_delete(library, content)
            self.assertEqual(status, 1)  # not found
            real.assert_not_called()
            dry.assert_not_called()

    def test_ambiguous_match_is_skipped_and_reported(self) -> None:
        library = make_library(20)
        twin = FakeAsset(
            "twin", "IMG_0005.HEIC", 1005, BASE + datetime.timedelta(hours=5, seconds=30)
        )
        library.all.assets.append(twin)
        library.all.assets.sort(key=lambda a: a.asset_date, reverse=True)
        status, real, _ = self.run_delete(library, f"IMG_0005.HEIC\t1005\t{unix(5)}\n")
        self.assertEqual(status, 1)
        real.assert_not_called()

    def test_shared_master_duplicate_assets_are_treated_as_ambiguous(self) -> None:
        """Two CPLAssets sharing one CPLMaster (e.g. Photos' Duplicate) have the same asset.id
        but different CPLAsset recordNames; --delete-list must treat them as ambiguous."""
        ts_ms = int((BASE + datetime.timedelta(hours=5)).timestamp() * 1000)
        master_record: dict[str, Any] = {
            "recordName": "MASTER_SHARED_1",
            "fields": {
                "filenameEnc": {
                    "type": "ENCRYPTED_BYTES",
                    "value": base64.b64encode(b"IMG_DUP.HEIC").decode("ascii"),
                },
                "itemType": {"value": "public.heic"},
                "resOriginalRes": {"value": {"size": 2048}},
            },
        }
        asset_one = PhotoAsset(
            master_record,
            {
                "recordName": "ASSET_1",
                "recordChangeTag": "t1",
                "fields": {"assetDate": {"value": ts_ms}},
            },
        )
        asset_two = PhotoAsset(
            master_record,
            {
                "recordName": "ASSET_2",
                "recordChangeTag": "t2",
                "fields": {"assetDate": {"value": ts_ms + 10_000}},
            },
        )
        library = FakeLibrary(FakeAlbum([asset_one, asset_two]))  # type: ignore[list-item]
        status, real, logger = self.run_with_logger(library, f"IMG_DUP.HEIC\t2048\t{unix(5)}\n")
        self.assertEqual(status, 1)
        real.assert_not_called()
        ambiguous_logs = [
            c for c in logger.warning.call_args_list if c.args[0].startswith("Ambiguous,")
        ]
        self.assertEqual(len(ambiguous_logs), 1)
        self.assertEqual(ambiguous_logs[0].args[1], 2)
        self.assertEqual(logger.info.call_args_list[-1].args[1:], ("deleted", 0, 0, 0, 1))

    def test_shared_master_assets_with_distinct_dates_delete_both_lines(self) -> None:
        """Two CPLAssets sharing one CPLMaster with different dates are distinct assets."""
        ts1_ms = int((BASE + datetime.timedelta(hours=5)).timestamp() * 1000)
        ts2_ms = int((BASE + datetime.timedelta(hours=8)).timestamp() * 1000)
        master_record: dict[str, Any] = {
            "recordName": "MASTER_SHARED_2",
            "fields": {
                "filenameEnc": {
                    "type": "ENCRYPTED_BYTES",
                    "value": base64.b64encode(b"IMG_DUP2.HEIC").decode("ascii"),
                },
                "itemType": {"value": "public.heic"},
                "resOriginalRes": {"value": {"size": 2048}},
            },
        }
        asset_one = PhotoAsset(
            master_record,
            {
                "recordName": "ASSET_A",
                "recordChangeTag": "t1",
                "fields": {"assetDate": {"value": ts1_ms}},
            },
        )
        asset_two = PhotoAsset(
            master_record,
            {
                "recordName": "ASSET_B",
                "recordChangeTag": "t2",
                "fields": {"assetDate": {"value": ts2_ms}},
            },
        )
        library = FakeLibrary(FakeAlbum([asset_one, asset_two]))  # type: ignore[list-item]
        status, real, _ = self.run_delete(
            library,
            f"IMG_DUP2.HEIC\t2048\t{unix(5)}\nIMG_DUP2.HEIC\t2048\t{unix(8)}\n",
        )
        self.assertEqual(status, 0)
        self.assertEqual(real.call_count, 2)
        deleted_records = {call.args[2]._asset_record["recordName"] for call in real.call_args_list}
        self.assertEqual(deleted_records, {"ASSET_A", "ASSET_B"})

    def test_asset_missing_res_original_res_does_not_crash_delete_list(self) -> None:
        """Damaged assets without resOriginalRes must be skipped rather than crashing with KeyError."""
        ts_ms = int((BASE + datetime.timedelta(hours=5)).timestamp() * 1000)
        damaged = PhotoAsset(
            {
                "recordName": "MASTER_DAMAGED",
                "fields": {
                    "filenameEnc": {
                        "type": "ENCRYPTED_BYTES",
                        "value": base64.b64encode(b"IMG_BROKEN.HEIC").decode("ascii"),
                    },
                    "itemType": {"value": "public.heic"},
                },
            },
            {
                "recordName": "ASSET_DAMAGED",
                "recordChangeTag": "t0",
                "fields": {"assetDate": {"value": ts_ms + 60_000}},
            },
        )
        valid = PhotoAsset(
            {
                "recordName": "MASTER_VALID",
                "fields": {
                    "filenameEnc": {
                        "type": "ENCRYPTED_BYTES",
                        "value": base64.b64encode(b"IMG_OK.HEIC").decode("ascii"),
                    },
                    "itemType": {"value": "public.heic"},
                    "resOriginalRes": {"value": {"size": 4096}},
                },
            },
            {
                "recordName": "ASSET_VALID",
                "recordChangeTag": "t1",
                "fields": {"assetDate": {"value": ts_ms}},
            },
        )
        library = FakeLibrary(FakeAlbum([damaged, valid]))  # type: ignore[list-item]
        status, real, _ = self.run_delete(library, f"IMG_OK.HEIC\t4096\t{unix(5)}\n")
        self.assertEqual(status, 0)
        real.assert_called_once()
        self.assertEqual(real.call_args.args[2]._asset_record["recordName"], "ASSET_VALID")

    def test_damaged_asset_matching_entry_name_and_date_makes_line_ambiguous(self) -> None:
        """If a damaged asset without resOriginalRes matches a line's name and date,
        do not treat another intact asset as a unique match; log and report ambiguous."""
        ts_ms = int((BASE + datetime.timedelta(hours=5)).timestamp() * 1000)
        damaged = PhotoAsset(
            {
                "recordName": "MASTER_DAMAGED_SAME",
                "fields": {
                    "filenameEnc": {
                        "type": "ENCRYPTED_BYTES",
                        "value": base64.b64encode(b"IMG_SAME.HEIC").decode("ascii"),
                    },
                    "itemType": {"value": "public.heic"},
                },
            },
            {
                "recordName": "ASSET_DAMAGED_SAME",
                "recordChangeTag": "t0",
                "fields": {"assetDate": {"value": ts_ms}},
            },
        )
        valid = PhotoAsset(
            {
                "recordName": "MASTER_VALID_SAME",
                "fields": {
                    "filenameEnc": {
                        "type": "ENCRYPTED_BYTES",
                        "value": base64.b64encode(b"IMG_SAME.HEIC").decode("ascii"),
                    },
                    "itemType": {"value": "public.heic"},
                    "resOriginalRes": {"value": {"size": 4096}},
                },
            },
            {
                "recordName": "ASSET_VALID_SAME",
                "recordChangeTag": "t1",
                "fields": {"assetDate": {"value": ts_ms}},
            },
        )
        library = FakeLibrary(FakeAlbum([damaged, valid]))  # type: ignore[list-item]
        for line in ("IMG_SAME.HEIC", "IMG_SAME-4096.HEIC"):  # the suffixed name too
            with self.subTest(line=line):
                self.check_damaged_makes_ambiguous(library, line)

    def check_damaged_makes_ambiguous(self, library: FakeLibrary, name: str) -> None:
        status, real, logger = self.run_with_logger(library, f"{name}\t4096\t{unix(5)}\n")
        self.assertEqual(status, 1)
        real.assert_not_called()
        self.assertTrue(
            any("resOriginalRes" in c.args[0] for c in logger.warning.call_args_list),
            "expected warning about missing resOriginalRes",
        )
        self.assertTrue(
            any(c.args[0].startswith("Ambiguous,") for c in logger.warning.call_args_list),
            "expected Ambiguous warning",
        )
        self.assertEqual(logger.info.call_args_list[-1].args[1:], ("deleted", 0, 0, 0, 1))

    def test_refuses_list_longer_than_max(self) -> None:
        content = "".join(f"IMG_{i:04d}.HEIC\t{1000 + i}\t{unix(i)}\n" for i in range(3))
        status, real, dry = self.run_delete(make_library(10), content, max_entries=2)
        self.assertEqual(status, 1)
        real.assert_not_called()
        dry.assert_not_called()

    def test_empty_list_is_a_noop(self) -> None:
        status, real, dry = self.run_delete(make_library(10), "# nothing\n")
        self.assertEqual(status, 0)
        real.assert_not_called()
        dry.assert_not_called()


class DeleteListCliTestCase(TestCase):
    def test_defaults(self) -> None:
        _, users = parse(["-d", "/x", "-u", "a@b.c"])
        self.assertIsNone(users[0].delete_list)
        self.assertEqual(users[0].delete_list_max, 50)

    def test_options_are_parsed(self) -> None:
        _, users = parse(
            ["-d", "/x", "-u", "a@b.c", "--delete-list", "/tmp/l.txt", "--delete-list-max", "5"]
        )
        self.assertEqual(users[0].delete_list, pathlib.Path("/tmp/l.txt"))
        self.assertEqual(users[0].delete_list_max, 5)


class DeleteListValidationTestCase(TestCase):
    """The checks that run before anything is sent to iCloud (exit code 2)."""

    def run_cli(
        self, *args: str, content: str | None = "IMG_1.HEIC\t100\t1700000000\n"
    ) -> tuple[int, str]:
        path = write_list(content) if content is not None else "/nonexistent/list.txt"
        output = io.StringIO()
        with (
            mock.patch("sys.argv", ["icloudpd", "-u", "a@b.c", "--delete-list", path, *args]),
            mock.patch("icloudpd.cli.run_with_configs", return_value=0) as run,
            contextlib.redirect_stdout(output),
        ):
            code = cli()
        if code == 0:
            run.assert_called_once()
        else:
            run.assert_not_called()
        return code, output.getvalue()

    def test_a_valid_list_needs_no_directory(self) -> None:
        self.assertEqual(self.run_cli()[0], 0)

    def test_not_with_watch_mode(self) -> None:
        code, message = self.run_cli("--watch-with-interval", "60")
        self.assertEqual(code, 2)
        self.assertIn("--watch-with-interval", message)

    def test_options_that_would_be_ignored_are_rejected(self) -> None:
        for args in (
            ["--album", "Favorites"],
            ["--recent", "5"],
            ["--until-found", "3"],
            ["--skip-videos"],
            ["--skip-photos"],
            ["--skip-live-photos"],
            ["--auto-delete"],
            ["--delete-after-download"],
            ["--keep-icloud-recent-days", "30"],
            ["--skip-created-before", "2024-01-01"],
            ["--skip-created-after", "2024-01-01"],
            ["--skip-screenshots"],
            ["--exclude-filename", "IMG_1*"],
            ["--live-photo-directory", "/tmp/lp"],
            ["--xmp-sidecar-only"],
            ["--ignore-indexing-state"],
            ["--prune-orphans"],
            ["--only-print-filenames"],
            ["--auth-only"],
        ):
            with self.subTest(args=args):
                code, message = self.run_cli(*args)
                self.assertEqual(code, 2)
                self.assertIn(args[0], message)

    def test_a_missing_file_is_reported_without_a_traceback(self) -> None:
        code, message = self.run_cli(content=None)
        self.assertEqual(code, 2)
        self.assertIn("Cannot use --delete-list", message)

    def test_a_bad_line_is_reported_before_sign_in(self) -> None:
        code, message = self.run_cli(content="IMG_1.HEIC\t100\t20240101\n")
        self.assertEqual(code, 2)
        self.assertIn(":1:", message)

    def test_a_line_without_a_date_needs_the_option(self) -> None:
        self.assertEqual(self.run_cli(content="IMG_1.HEIC\t100\n")[0], 2)
        self.assertEqual(
            self.run_cli("--delete-list-allow-undated", content="IMG_1.HEIC\t100\n")[0], 0
        )

    def test_too_many_entries(self) -> None:
        code, message = self.run_cli(
            "--delete-list-max", "1", content="A.HEIC\t1\t1700000000\nB.HEIC\t2\t1700000001\n"
        )
        self.assertEqual(code, 2)
        self.assertIn("--delete-list-max", message)

    def test_path_lines_need_a_directory(self) -> None:
        code, message = self.run_cli(content="path:2026/01/IMG_1.HEIC\n")
        self.assertEqual(code, 2)
        self.assertIn("--directory", message)
        self.assertEqual(self.run_cli("--directory", "/tmp", content="path:IMG_1.HEIC\n")[0], 0)


SCOPE = '{"account": "a@b.c"}'


class PathLinesTestCase(TestCase):
    """`path:` lines: the auto-delete record says which asset a local file is (#1556)."""

    def setUp(self) -> None:
        self.directory = tempfile.mkdtemp()
        self.files: dict[str, dict[str, Any]] = {}

    def downloaded(self, relative: str, master: str, content: bytes = b"photo") -> None:
        """A file an --auto-delete run downloaded and recorded for this master."""
        local = pathlib.Path(self.directory, relative)
        local.parent.mkdir(parents=True, exist_ok=True)
        local.write_bytes(content)
        # the record keeps the operating system's separators, as AutoDeleteManifest._relative writes them
        self.files.setdefault(master, {})[str(pathlib.Path(relative))] = file_record(local)

    def write_record(self, scope: str = SCOPE) -> None:
        manifest = {
            "version": 2,
            "scope": scope,
            "files": self.files,
            "generation": 1,
            "previous_active_ids": sorted(self.files),
            "absent_since": {},
            "protected_ids": [],
            "pending_deletions": [],
        }
        pathlib.Path(self.directory, ".icloudpd-autodelete.json").write_text(json.dumps(manifest))

    def run_paths(
        self, library: FakeLibrary, content: str, dates: dict[str, float | None]
    ) -> tuple[int, mock.Mock, mock.Mock]:
        """`dates`: master -> its originalCreationDate in iCloud (None: no date); absent: gone."""
        logger = mock.Mock()
        with (
            mock.patch("icloudpd.base.delete_photo") as real,
            mock.patch("icloudpd.base.delete_photo_dry_run"),
            mock.patch(
                "icloudpd.base._master_creation_date",
                side_effect=lambda _library, master: (master in dates, dates.get(master)),
            ),
        ):
            status = delete_from_list(
                logger,
                library,  # type: ignore[arg-type]
                write_list(content),
                50,
                False,
                lambda asset: asset.filename,
                False,
                self.directory,
                SCOPE,
            )
        return status, real, logger

    def warnings(self, logger: mock.Mock) -> str:
        return "\n".join(str(call.args) for call in logger.warning.call_args_list)

    def test_reads_path_lines(self) -> None:
        entries = read_delete_list(
            write_list("path:2026/01/IMG_1.HEIC\nIMG_2.HEIC\t100\t1700000000\n")
        )
        self.assertEqual(entries[0], PathEntry("2026/01/IMG_1.HEIC", 1))
        self.assertIsInstance(entries[1], DeleteEntry)
        with self.assertRaises(ValueError):
            read_delete_list(write_list("path:\n"))

    def test_deletes_the_recorded_asset_whatever_its_name_and_size(self) -> None:
        # the local file was renamed and changed size on download; only the record ties it to id250
        self.downloaded("2026/IMG_0250-edited.JPG", "id250")
        self.write_record()
        library = make_library(500)
        status, real, _ = self.run_paths(
            library, "path:2026/IMG_0250-edited.JPG\n", {"id250": unix(250)}
        )
        self.assertEqual(status, 0)
        real.assert_called_once()
        self.assertEqual(real.call_args.args[2].id, "id250")
        self.assertLess(library.all.requests, 30)  # found by its date, not by reading everything

    def test_a_file_the_record_cannot_vouch_for_is_skipped(self) -> None:
        self.downloaded("kept.JPG", "id10")
        self.downloaded("changed.JPG", "id11")
        self.downloaded("missing.JPG", "id12")
        self.write_record()
        pathlib.Path(self.directory, "changed.JPG").write_bytes(b"edited")
        pathlib.Path(self.directory, "missing.JPG").unlink()
        pathlib.Path(self.directory, "never-recorded.JPG").write_bytes(b"photo")
        content = "path:changed.JPG\npath:missing.JPG\npath:never-recorded.JPG\n"
        status, real, logger = self.run_paths(
            make_library(50), content, {m: unix(int(m[2:])) for m in ("id10", "id11", "id12")}
        )
        self.assertEqual(status, 1)
        real.assert_not_called()
        said = self.warnings(logger)
        self.assertIn("changed since", said)
        self.assertIn("missing", said)
        self.assertIn("not in the auto-delete record", said)
        self.assertEqual(logger.info.call_args_list[-1].args[1:], ("deleted", 0, 3, 0, 0))

    def test_no_record_or_a_record_of_another_configuration_deletes_nothing(self) -> None:
        self.downloaded("a.JPG", "id10")
        for scope, expected in (
            (None, "no auto-delete record"),
            ('{"other": 1}', "another account"),
        ):
            with self.subTest(scope=scope):
                if scope is not None:
                    self.write_record(scope)
                status, real, logger = self.run_paths(
                    make_library(50), "path:a.JPG\n", {"id10": unix(10)}
                )
                self.assertEqual(status, 1)
                real.assert_not_called()
                self.assertIn(expected, self.warnings(logger))

    def test_an_asset_gone_from_icloud_is_not_found_without_reading_the_library(self) -> None:
        self.downloaded("a.JPG", "id10")
        self.write_record()
        library = make_library(500)
        status, real, logger = self.run_paths(library, "path:a.JPG\n", {})
        self.assertEqual(status, 1)
        real.assert_not_called()
        self.assertIn("no longer in iCloud", self.warnings(logger))
        self.assertEqual(library.all.requests, 0)

    def test_an_asset_away_from_its_date_is_found_by_reading_the_whole_library(self) -> None:
        self.downloaded("a.JPG", "id10")
        self.write_record()
        # iCloud says the photo was taken at +400 h, but the library lists it at +10 h
        status, real, _ = self.run_paths(make_library(500), "path:a.JPG\n", {"id10": unix(400)})
        self.assertEqual(status, 0)
        self.assertEqual(real.call_args.args[2].id, "id10")

    def test_two_assets_sharing_the_master_are_ambiguous(self) -> None:
        self.downloaded("a.JPG", "shared")
        self.write_record()
        date = BASE + datetime.timedelta(hours=1)
        first, second = FakeAsset("shared", "A.JPG", 1, date), FakeAsset("shared", "A.JPG", 1, date)
        first._asset_record["recordName"], second._asset_record["recordName"] = "asset1", "asset2"
        status, real, logger = self.run_paths(
            FakeLibrary(FakeAlbum([first, second])), "path:a.JPG\n", {"shared": date.timestamp()}
        )
        self.assertEqual(status, 1)
        real.assert_not_called()
        self.assertIn("Ambiguous", self.warnings(logger))

    def test_master_creation_date_reads_the_lookup_answer(self) -> None:
        # shapes of a real records/lookup answer: a found master, and one iCloud no longer has
        found = {
            "records": [
                {
                    "recordName": "m",
                    "recordType": "CPLMaster",
                    "fields": {"originalCreationDate": {"value": 1700000000123}},
                }
            ]
        }
        gone = {"records": [{"recordName": "m", "serverErrorCode": "NOT_FOUND"}]}
        for answer, expected in ((found, (True, 1700000000.123)), (gone, (False, None))):
            with self.subTest(answer=answer):
                library = mock.Mock(
                    service_endpoint="https://x", params={}, zone_id={"zoneName": "PrimarySync"}
                )
                library.session.post.return_value.json.return_value = answer
                self.assertEqual(_master_creation_date(library, "m"), expected)
                self.assertIn("/records/lookup?", library.session.post.call_args.args[0])
