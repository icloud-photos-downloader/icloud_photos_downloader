"""Exercise download naming, complete scans and deletion together, without iCloud access."""

import base64
import datetime
import json
import logging
import multiprocessing
import os
from collections.abc import Callable, Iterator
from contextlib import nullcontext
from functools import partial
from pathlib import Path
from unittest import mock

import pytest
from requests.exceptions import ChunkedEncodingError

from foundation import version_info
from icloudpd.autodelete_manifest import AutoDeleteManifest
from icloudpd.base import _process_all_users_once, download_scope
from icloudpd.cli import parse
from icloudpd.prune import PruneSnapshot, file_record, lock_file
from icloudpd.status import StatusExchange
from icloudpd.xmp_sidecar import generate_xmp_file, render_xmp
from pyicloud_ipd.asset_version import AssetVersion
from pyicloud_ipd.base import PyiCloudService
from pyicloud_ipd.item_type import AssetItemType
from pyicloud_ipd.services.photos import PhotoAsset, PhotoLibrary
from pyicloud_ipd.version_size import AssetVersionSize, LivePhotoVersionSize, VersionSize
from tests.helpers import run_main
from tests.test_prune import album

LOGGER = logging.getLogger(__name__)


def photo(
    identifier: str,
    filename: str = "photo.JPG",
    heic: bool = False,
    *,
    screenshot: bool = False,
    movie: bool = False,
) -> mock.MagicMock:
    item = mock.MagicMock(spec=PhotoAsset)
    item.id = identifier
    item._asset_record = {"recordName": identifier, "fields": {}}
    item.calculate_filename.return_value = filename
    item.item_type_extension = "HEIC" if heic else "JPG"
    item.item_type = AssetItemType.MOVIE if movie else AssetItemType.IMAGE
    item.is_screenshot = screenshot
    item.created = datetime.datetime(2018, 7, 12, tzinfo=datetime.UTC)
    file_type = "com.apple.quicktime-movie" if movie else "public.heic" if heic else "public.jpeg"
    original = AssetVersion(5, "https://example.invalid/photo", file_type, "")
    item.versions_with_raw_policy.return_value = {
        AssetVersionSize.ORIGINAL: original,
        AssetVersionSize.MEDIUM: AssetVersion(
            5, "https://example.invalid/medium", "public.jpeg", ""
        ),
        AssetVersionSize.ADJUSTED: original,
        AssetVersionSize.ALTERNATIVE: original,
    }
    if not (movie or screenshot):
        item.versions_with_raw_policy.return_value.update(
            {
                size: AssetVersion(
                    5, "https://example.invalid/video", "com.apple.quicktime-movie", ""
                )
                for size in LivePhotoVersionSize
            }
        )
    return item


def library(*items: PhotoAsset, deleted: tuple[PhotoAsset, ...] = ()) -> mock.MagicMock:
    result = mock.MagicMock(spec=PhotoLibrary)
    result.all = album(*items)
    result.hidden = album()
    result.recently_deleted = album(*deleted)
    result.albums = {"Favorites": result.all}
    result.zone_id = {"zoneName": "PrimarySync"}
    result.library_type = "private"
    return result


@pytest.fixture
def media_writer() -> Iterator[mock.MagicMock]:
    def write_media(
        _logger: logging.Logger,
        dry_run: bool,
        _icloud: PyiCloudService,
        _photo: PhotoAsset,
        target: str,
        _version: AssetVersion,
        _size: VersionSize,
        _builder: Callable[[PhotoAsset], str],
        _temp_suffix: str,
    ) -> bool:
        if not dry_run:
            Path(target).parent.mkdir(parents=True, exist_ok=True)
            Path(target).write_bytes(b"photo")
        return True

    with (
        mock.patch("icloudpd.base.download.download_media", side_effect=write_media) as writer,
        mock.patch(
            "requests.Session.request", side_effect=AssertionError("unexpected network access")
        ),
    ):
        yield writer


def arguments(tmp_path: Path, extra: tuple[str, ...] = ()) -> list[str]:
    return [
        "--username",
        "test@example.com",
        "--password",
        "unused",
        "--directory",
        str(tmp_path / "data"),
        "--cookie-directory",
        str(tmp_path / "cookies"),
        "--auto-delete",
        "--no-progress-bar",
        *extra,
    ]


def run(
    tmp_path: Path,
    current: mock.MagicMock,
    extra: tuple[str, ...] = (),
    exchange: StatusExchange | None = None,
    username: str = "test@example.com",
) -> int:
    params = arguments(tmp_path, extra)
    params[1] = username
    global_config, configs = parse(params)
    icloud = mock.MagicMock()
    libraries = {configs[0].library: current}
    icloud.photos.private_libraries = {} if current.library_type == "shared" else libraries
    icloud.photos.shared_libraries = libraries if current.library_type == "shared" else {}
    with mock.patch("icloudpd.base.authenticator", return_value=icloud):
        return _process_all_users_once(global_config, configs, LOGGER, exchange or StatusExchange())


def manifest_path(tmp_path: Path) -> Path:
    return tmp_path / "data" / AutoDeleteManifest.filename


@pytest.mark.parametrize(
    "mode,extra,expected",
    [
        ("default", (), {"photo.JPG", "photo.MOV"}),
        (
            "name-id7",
            ("--file-match-policy", "name-id7"),
            {"photo_cmVtb3Z.JPG", "photo_cmVtb3Z.MOV"},
        ),
        ("unicode", (), {"phot.JPG", "phot.MOV"}),
        ("keep-unicode", ("--keep-unicode-in-filenames",), {"photé.JPG", "photé.MOV"}),
        ("flat", ("--folder-structure", "none"), {"photo.JPG", "photo.MOV"}),
        ("heic", (), {"photo.HEIC", "photo_HEVC.MOV"}),
        (
            "medium",
            ("--size", "original", "--size", "medium"),
            {"photo.JPG", "photo-medium.JPG", "photo.MOV"},
        ),
        ("live-medium", ("--live-photo-size", "medium"), {"photo.JPG", "photo-medium.MOV"}),
        ("live-thumb", ("--live-photo-size", "thumb"), {"photo.JPG", "photo-thumb.MOV"}),
        (
            "variants",
            (
                "--file-match-policy",
                "name-id7",
                "--size",
                "original",
                "--size",
                "adjusted",
                "--size",
                "alternative",
            ),
            {
                "photo_cmVtb3Z.JPG",
                "photo_cmVtb3Z-adjusted.JPG",
                "photo_cmVtb3Z-alternative.JPG",
                "photo_cmVtb3Z.MOV",
            },
        ),
        ("xmp", ("--xmp-sidecar",), {"photo.JPG", "photo.JPG.xmp", "photo.MOV"}),
    ],
)
def test_download_paths_survive_first_absence_then_delete(
    tmp_path: Path,
    media_writer: mock.MagicMock,
    mode: str,
    extra: tuple[str, ...],
    expected: set[str],
) -> None:
    filename = "photé.JPG" if "unicode" in mode else "photo.HEIC" if mode == "heic" else "photo.JPG"
    removed, kept = photo("removed", filename, mode == "heic"), photo("kept", "kept.JPG")
    assert run(tmp_path, library(removed, kept), extra) == 0
    root = tmp_path / "data"
    state = json.loads(manifest_path(tmp_path).read_text())
    tracked = {root / relative for relative in state["files"]["removed"]}
    assert {path.name for path in tracked} == expected
    assert all(path.exists() for path in tracked)
    assert all(path.parent == (root if mode == "flat" else root / "2018/07/12") for path in tracked)
    # Actual deletion must use recorded paths even if Apple changes the filename/date.
    removed.calculate_filename.return_value = "renamed.JPG"
    removed.created = datetime.datetime(2026, 1, 1, tzinfo=datetime.UTC)
    current = library(kept, deleted=(removed,))
    assert run(tmp_path, current, extra) == 0
    assert all(path.exists() for path in tracked)
    before = manifest_path(tmp_path).read_bytes()
    assert run(tmp_path, current, (*extra, "--dry-run")) == 0
    assert manifest_path(tmp_path).read_bytes() == before
    assert all(path.exists() for path in tracked)
    assert run(tmp_path, current, extra) == 0
    assert all(not path.exists() for path in tracked)
    assert "removed" not in json.loads(manifest_path(tmp_path).read_text())["files"]
    assert (
        (root / "2018/07/12/kept.JPG").exists()
        if mode != "flat" and "--file-match-policy" not in extra
        else list(root.rglob("kept*"))
    )


@pytest.mark.parametrize(
    "extra",
    [
        ("--recent", "1"),
        ("--recent", "0"),
        ("--until-found", "1"),
        ("--album", "Favorites"),
        ("--skip-created-before", "2010-01-01"),
        ("--skip-created-after", "2030-01-01"),
        ("--skip-photos",),
        ("--skip-videos",),
        ("--skip-screenshots",),
        ("--exclude-filename", "capture.*"),
        ("--only-print-filenames",),
    ],
)
def test_filtered_cli_runs_download_without_advancing_manifest(
    tmp_path: Path, media_writer: mock.MagicMock, extra: tuple[str, ...]
) -> None:
    removed, kept = photo("removed"), photo("kept", "kept.JPG")
    assert run(tmp_path, library(removed, kept)) == 0
    assert run(tmp_path, library(kept, deleted=(removed,))) == 0
    before = manifest_path(tmp_path).read_bytes()
    current = library(
        photo("new", "new.JPG"),
        kept,
        photo("screenshot", "capture.JPG", screenshot=True),
        deleted=(removed,),
    )
    icloud = mock.MagicMock()
    icloud.photos.private_libraries = {"PrimarySync": current}
    icloud.photos.shared_libraries = {}
    with mock.patch("icloudpd.base.authenticator", return_value=icloud):
        result = run_main(arguments(tmp_path, extra))
    assert result.exit_code == 0, result.output
    # Print-only mode suppresses logs to keep stdout machine-readable.
    if extra != ("--only-print-filenames",):
        assert "Skipping auto-delete: a complete unfiltered" in result.output
    assert manifest_path(tmp_path).read_bytes() == before
    assert (tmp_path / "data/2018/07/12/photo.JPG").exists()
    if extra not in [("--recent", "0"), ("--skip-photos",), ("--only-print-filenames",)]:
        assert (tmp_path / "data/2018/07/12/new.JPG").exists()
    if "--skip-screenshots" in extra or "--exclude-filename" in extra:
        assert not (tmp_path / "data/2018/07/12/capture.JPG").exists()


@pytest.mark.parametrize(
    "failure",
    [
        "cancel",
        "empty",
        "partial",
        "duplicate",
        "inventory",
        "changed-visible-inventory",
        "recently-deleted",
        "short-recently-deleted",
        "cancel-inventory",
        "cancel-deleted",
    ],
)
def test_incomplete_runs_never_delete_or_advance(
    tmp_path: Path, media_writer: mock.MagicMock, failure: str
) -> None:
    removed, kept = photo("removed"), photo("kept", "kept.JPG")
    assert run(tmp_path, library(removed, kept)) == 0
    assert run(tmp_path, library(kept, deleted=(removed,))) == 0
    before = manifest_path(tmp_path).read_bytes()
    current = library(kept, deleted=(removed,))
    exchange = StatusExchange()
    if failure == "cancel":
        exchange.get_progress().cancel = True
    elif failure == "empty":
        current.all = album()
    elif failure == "partial":
        current.all.__len__.return_value = 2
    elif failure == "duplicate":
        current.all = album(kept, kept)
    elif failure == "inventory":
        current.hidden.__iter__.side_effect = ValueError("incomplete hidden listing")
    elif failure == "changed-visible-inventory":
        current.all.__iter__.side_effect = [iter((kept,)), iter((photo("new"),))]
    elif failure == "recently-deleted":

        def interrupted() -> Iterator[PhotoAsset]:
            yield removed
            raise ValueError("incomplete Recently Deleted listing")

        current.recently_deleted.__iter__.side_effect = interrupted
    elif failure == "short-recently-deleted":
        current.recently_deleted.__len__.return_value = 2
    elif failure == "cancel-inventory":

        def cancel_inventory() -> Iterator[PhotoAsset]:
            exchange.get_progress().cancel = True
            return iter(())

        current.hidden.__iter__.side_effect = cancel_inventory
    elif failure == "cancel-deleted":

        def cancel_deleted() -> Iterator[PhotoAsset]:
            yield removed
            exchange.get_progress().cancel = True

        current.recently_deleted.__iter__.side_effect = cancel_deleted
    # asking again finds more, so a short Recently Deleted listing was interrupted
    with mock.patch("icloudpd.base._listing_ended_early", return_value=True):
        assert run(tmp_path, current, exchange=exchange) == (1 if failure == "partial" else 0)
    assert manifest_path(tmp_path).read_bytes() == before
    assert (tmp_path / "data/2018/07/12/photo.JPG").exists()


def test_count_with_items_icloud_does_not_list_never_deletes(
    tmp_path: Path, media_writer: mock.MagicMock, caplog: pytest.LogCaptureFixture
) -> None:
    """iCloud counts more than it lists and asking again returns no more (#1523): the run
    succeeds, but auto-delete is still skipped"""
    removed, kept = photo("removed"), photo("kept", "kept.JPG")
    assert run(tmp_path, library(removed, kept)) == 0
    assert run(tmp_path, library(kept, deleted=(removed,))) == 0
    before = manifest_path(tmp_path).read_bytes()
    current = library(kept, deleted=(removed,))
    current.all.__len__.return_value = 2
    with mock.patch("icloudpd.base._listing_ended_early", return_value=False):
        assert run(tmp_path, current) == 0
    assert manifest_path(tmp_path).read_bytes() == before
    assert (tmp_path / "data/2018/07/12/photo.JPG").exists()
    assert "--auto-delete skipped for this run" in caplog.text


def test_download_asks_again_with_the_first_listed_item(
    tmp_path: Path, media_writer: mock.MagicMock
) -> None:
    current = library(photo("first"), photo("second", "second.JPG"))
    current.all.__len__.return_value = 3
    with mock.patch("icloudpd.base._listing_ended_early", return_value=False) as ended_early:
        assert run(tmp_path, current) == 0
    assert ended_early.call_args.args[1:] == (current.all, 3, "first")


def test_recently_deleted_counting_items_it_never_lists_still_deletes(
    tmp_path: Path, media_writer: mock.MagicMock, caplog: pytest.LogCaptureFixture
) -> None:
    """iCloud counts 2 items in Recently Deleted but lists 1, and asking again where it stopped
    returns nothing new (#1562): the listed item's files are deleted"""
    removed, kept = photo("removed"), photo("kept", "kept.JPG")
    assert run(tmp_path, library(removed, kept)) == 0
    assert run(tmp_path, library(kept, deleted=(removed,))) == 0
    current = library(kept, deleted=(removed,))
    current.recently_deleted.__len__.return_value = 2
    with mock.patch("icloudpd.base._listing_ended_early", return_value=False) as ended_early:
        assert run(tmp_path, current) == 0
    assert not (tmp_path / "data/2018/07/12/photo.JPG").exists()
    assert (tmp_path / "data/2018/07/12/kept.JPG").exists()
    assert "counts 2 items in Recently Deleted but lists 1" in caplog.text
    # asked with the Recently Deleted album, its count and the first asset it listed
    album, size, first_listed = ended_early.call_args.args[1:]
    assert album is current.recently_deleted
    assert size == 2
    assert first_listed == "removed"


@pytest.mark.parametrize("failure", ["download", "force-size", "missing-original"])
def test_missing_local_asset_does_not_invalidate_a_complete_inventory(
    tmp_path: Path, media_writer: mock.MagicMock, failure: str
) -> None:
    removed, kept = photo("removed"), photo("kept", "kept.JPG")
    extra = ("--size", "medium", "--force-size") if failure == "force-size" else ()
    assert run(tmp_path, library(removed, kept), extra) == 0
    root = tmp_path / "data"
    files = json.loads(manifest_path(tmp_path).read_text())["files"]["removed"]
    assert run(tmp_path, library(kept, deleted=(removed,)), extra) == 0
    assert all((root / path).exists() for path in files)

    unavailable = photo("unavailable", "unavailable.JPG")
    if failure == "download":
        media_writer.side_effect = None
        media_writer.return_value = False
    elif failure == "force-size":
        versions = unavailable.versions_with_raw_policy.return_value
        unavailable.versions_with_raw_policy.return_value = {
            AssetVersionSize.ORIGINAL: versions[AssetVersionSize.ORIGINAL]
        }
    else:
        unavailable.versions_with_raw_policy.return_value.clear()
    assert run(tmp_path, library(unavailable, kept, deleted=(removed,)), extra) == 0
    state = json.loads(manifest_path(tmp_path).read_text())
    assert state["generation"] == 3
    assert state["previous_active_ids"] == ["kept", "unavailable"]
    assert not list(root.rglob("unavailable*"))
    assert all(not (root / path).exists() for path in files)


@pytest.mark.parametrize(
    "change",
    [
        "version",
        "favorite",
        "external",
        "external-filtered",
        "missing",
        "write-error",
        "short-listing",
        "cancel",
        "external-after-cancel",
        "abrupt-stop",
    ],
)
def test_xmp_refresh_with_real_writer(
    tmp_path: Path, media_writer: mock.MagicMock, change: str
) -> None:
    removed, kept = photo("removed"), photo("kept", "kept.JPG")
    extra = ("--xmp-sidecar",)
    active = library(removed, kept)
    assert run(tmp_path, active, extra) == 0
    target = tmp_path / "data/2018/07/12/photo.JPG.xmp"
    before = target.read_bytes()
    original_record = file_record(target)
    edited = change in ("external", "external-filtered")
    interrupted = change in {"short-listing", "cancel", "external-after-cancel", "abrupt-stop"}
    if edited:
        # The toolkit still identifies icloudpd. The original writer would
        # otherwise overwrite this document during a metadata refresh.
        target.write_bytes(before + b"\n<!-- edited locally -->\n")
    elif change == "favorite":
        removed._asset_record["fields"]["isFavorite"] = {"value": 1}
    elif change == "missing":
        target.unlink()
    edit = target.read_bytes() if target.exists() else None
    manifest_before = manifest_path(tmp_path).read_bytes()
    with (
        mock.patch("icloudpd.xmp_sidecar.version_info", version_info._replace(version="999.0"))
        if change != "favorite"
        else nullcontext(),
        mock.patch(
            "icloudpd.xmp_sidecar.generate_xml", side_effect=OSError("simulated writer failure")
        )
        if change == "write-error"
        else nullcontext(),
        mock.patch("icloudpd.base._listing_ended_early", return_value=True),
    ):
        run_options = (*extra, "--recent", "2") if change == "external-filtered" else extra
        exchange = StatusExchange()
        if change == "short-listing":
            active.all.__len__.return_value = 3
        elif interrupted:

            def stop_inventory() -> Iterator[PhotoAsset]:
                if change == "abrupt-stop":
                    raise KeyboardInterrupt
                exchange.get_progress().cancel = True
                return iter(())

            active.hidden.__iter__.side_effect = stop_inventory

        if change == "abrupt-stop":
            with pytest.raises(KeyboardInterrupt):
                run(tmp_path, active, run_options, exchange)
        else:
            assert run(tmp_path, active, run_options, exchange) == (
                1 if change == "short-listing" else 0
            )
    if interrupted:
        assert manifest_path(tmp_path).read_bytes() == manifest_before
        assert target.read_bytes() != before
        if change == "external-after-cancel":
            target.write_bytes(target.read_bytes() + b"\n<!-- user edit after cancellation -->")
            edited = True
            edit = target.read_bytes()
        # A fresh manifest must recover even when the asset never appears active again.
        restored = AutoDeleteManifest.load(tmp_path / "data", json.loads(manifest_before)["scope"])
        assert restored.generation == 1

    if change == "external-filtered":
        assert manifest_path(tmp_path).read_bytes() == manifest_before
    relative = str(target.relative_to(tmp_path / "data"))
    state = json.loads(manifest_path(tmp_path).read_text())
    fingerprint = (restored.files if interrupted else state["files"])["removed"][relative]
    if edited or change == "write-error":
        assert target.read_bytes() == edit
        assert fingerprint == original_record
    else:
        assert target.read_bytes() != before
        assert fingerprint == file_record(target) != original_record
    if change == "short-listing":
        removed._asset_record["fields"]["isFavorite"] = {"value": 1}
        assert run(tmp_path, library(kept, removed), extra) == 0
        assert b"<xmp:Rating>5</xmp:Rating>" in target.read_bytes()
        assert json.loads(manifest_path(tmp_path).read_text())["files"]["removed"][
            relative
        ] == file_record(target)
    current = library(kept, deleted=(removed,))
    assert run(tmp_path, current, extra) == 0
    assert target.exists()
    assert run(tmp_path, current, extra) == 0
    assert target.exists() == edited
    assert (target.parent / "photo.JPG").exists() == edited


def _stop_during_xmp_write(media: Path, root: Path, scope: str, before_replace: bool) -> None:
    manifest = AutoDeleteManifest.open(root, scope, False, additional_roots=(), temp_suffix=".part")
    write = partial(
        generate_xmp_file,
        LOGGER,
        str(media),
        {"fields": {"isFavorite": {"value": 1}}},
        False,
        AssetVersionSize.ORIGINAL,
    )
    with (
        mock.patch("os.replace", side_effect=lambda *_: os._exit(19))
        if before_replace
        else nullcontext()
    ):
        assert manifest.rewrite_sidecar("removed", str(media) + ".xmp", write)
    os._exit(20)  # Skip all finally blocks and simulate losing the process.


@pytest.mark.parametrize("before_replace", [True, False])
def test_killed_xmp_writer_recovers_only_the_installed_version(
    tmp_path: Path, media_writer: mock.MagicMock, before_replace: bool
) -> None:
    removed, kept = photo("removed"), photo("kept", "kept.JPG")
    extra = ("--xmp-sidecar",)
    assert run(tmp_path, library(removed, kept), extra) == 0
    root = tmp_path / "data"
    media = root / "2018/07/12/photo.JPG"
    sidecar = media.with_suffix(".JPG.xmp")
    original = file_record(sidecar)
    before = manifest_path(tmp_path).read_bytes()
    scope = json.loads(before)["scope"]
    worker = multiprocessing.get_context("spawn").Process(
        target=_stop_during_xmp_write, args=(media, root, scope, before_replace)
    )
    worker.start()
    try:
        worker.join(30)
        assert worker.exitcode == (19 if before_replace else 20)
    finally:
        if worker.is_alive():
            worker.kill()
            worker.join()
        worker.close()
    assert manifest_path(tmp_path).read_bytes() == before
    assert (file_record(sidecar) == original) == before_replace
    recovered = AutoDeleteManifest.load(root, scope)
    assert recovered.matches_file("removed", str(sidecar))
    current = library(kept, deleted=(removed,))
    assert run(tmp_path, current, extra) == 0
    assert sidecar.exists()
    assert run(tmp_path, current, extra) == 0
    assert not sidecar.exists()


def test_deletion_uses_recorded_live_photo_screenshot_and_video_destinations(
    tmp_path: Path, media_writer: mock.MagicMock
) -> None:
    removed = photo("removed")
    screenshot = photo("screen", "screen.JPG", screenshot=True)
    video = photo("video", "video.MOV", movie=True)
    kept = photo("kept", "kept.JPG")
    extra = (
        "--live-photo-directory",
        str(tmp_path / "live"),
        "--screenshot-directory",
        str(tmp_path / "screens"),
        "--video-directory",
        str(tmp_path / "videos"),
        "--live-photo-size",
        "thumb",
    )
    assert run(tmp_path, library(removed, screenshot, video, kept), extra) == 0
    paths = [
        tmp_path / directory / "2018/07/12" / filename
        for directory, filename in [
            ("data", "photo.JPG"),
            ("live", "photo-thumb.MOV"),
            ("screens", "screen.JPG"),
            ("videos", "video.MOV"),
        ]
    ]
    current = library(kept, deleted=(removed, screenshot, video))
    assert run(tmp_path, current, extra) == 0
    assert all(path.exists() for path in paths)
    assert run(tmp_path, current, extra) == 0
    assert not any(path.exists() for path in paths)
    assert (tmp_path / "live/2018/07/12/kept-thumb.MOV").exists()


def test_overlapping_run_leaves_destination_and_manifest_alone(
    tmp_path: Path, media_writer: mock.MagicMock, caplog: pytest.LogCaptureFixture
) -> None:
    kept, new = photo("kept", "kept.JPG"), photo("new", "new.JPG")
    assert run(tmp_path, library(kept)) == 0
    before = manifest_path(tmp_path).read_bytes()
    current = library(kept, new)
    with (tmp_path / "data" / AutoDeleteManifest.lock_filename).open("r+b") as handle:
        lock_file(handle)
        assert run(tmp_path, current) == 1
        assert manifest_path(tmp_path).read_bytes() == before
        assert not (tmp_path / "data/2018/07/12/new.JPG").exists()
    assert "Skipping overlapping auto-delete run" in caplog.text
    assert run(tmp_path, current) == 0
    assert (tmp_path / "data/2018/07/12/new.JPG").exists()


def test_retry_discards_incomplete_scan_state(tmp_path: Path, media_writer: mock.MagicMock) -> None:
    removed, kept = photo("removed"), photo("kept", "kept.JPG")
    assert run(tmp_path, library(removed, kept)) == 0
    current = library(kept, deleted=(removed,))

    def interrupted() -> Iterator[PhotoAsset]:
        yield removed
        raise ChunkedEncodingError("retry")

    current.all.__iter__.side_effect = [interrupted(), iter((kept,)), iter((kept,))]
    assert run(tmp_path, current) == 0
    state = json.loads(manifest_path(tmp_path).read_text())
    assert state["previous_active_ids"] == ["kept"]
    assert state["generation"] == 2
    assert (tmp_path / "data/2018/07/12/photo.JPG").exists()


def test_hidden_original_and_shared_paths_are_preserved(
    tmp_path: Path, media_writer: mock.MagicMock
) -> None:
    removed, kept = photo("removed"), photo("kept", "kept.JPG")
    shared = photo("other", "photo.JPG")
    assert run(tmp_path, library(removed, kept, shared)) == 0
    current = library(kept, deleted=(removed, shared))
    current.hidden = album(removed)
    assert run(tmp_path, current) == 0
    assert run(tmp_path, current) == 0
    assert (tmp_path / "data/2018/07/12/photo.JPG").exists()
    current.hidden = album()
    assert run(tmp_path, current) == 0
    assert run(tmp_path, current) == 0
    assert (tmp_path / "data/2018/07/12/photo.JPG").exists()


@pytest.mark.parametrize("change", ["account", "domain", "library", "timezone", "naming"])
def test_scope_changes_keep_downloading_without_touching_state(
    tmp_path: Path,
    media_writer: mock.MagicMock,
    change: str,
    caplog: pytest.LogCaptureFixture,
) -> None:
    removed, kept = photo("removed"), photo("kept", "kept.JPG")
    assert run(tmp_path, library(removed, kept)) == 0
    assert run(tmp_path, library(kept, deleted=(removed,))) == 0
    before = manifest_path(tmp_path).read_bytes()
    current = library(photo("new", "new.JPG"), kept, deleted=(removed,))
    extra: tuple[str, ...] = ()
    if change == "domain":
        extra = ("--domain", "cn")
    elif change == "library":
        current.zone_id = {"zoneName": "another-library"}
    elif change == "naming":
        extra = ("--file-match-policy", "name-id7")
    with (
        mock.patch(
            "icloudpd.base.get_localzone",
            return_value=datetime.timezone(datetime.timedelta(hours=1)),
        )
        if change == "timezone"
        else nullcontext()
    ):
        assert (
            run(
                tmp_path,
                current,
                extra,
                username="other@example.com" if change == "account" else "test@example.com",
            )
            == 0
        )
    assert "another account, library or configuration" in caplog.text
    assert "start a new baseline" in caplog.text
    assert manifest_path(tmp_path).read_bytes() == before
    assert (tmp_path / "data/2018/07/12/photo.JPG").exists()
    assert list((tmp_path / "data").rglob("new*"))


@pytest.mark.parametrize("edit_when", ["active", "absent"])
def test_local_edits_of_same_size_are_preserved_across_runs(
    tmp_path: Path,
    media_writer: mock.MagicMock,
    edit_when: str,
) -> None:
    removed, kept = photo("removed"), photo("kept", "kept.JPG")
    assert run(tmp_path, library(removed, kept)) == 0
    target = tmp_path / "data/2018/07/12/photo.JPG"
    relative = str(target.relative_to(tmp_path / "data"))
    target.write_bytes(b"local")  # same length as the original, so size alone is insufficient
    fingerprint = json.loads(manifest_path(tmp_path).read_text())["files"]["removed"][relative]
    if edit_when == "active":
        assert run(tmp_path, library(removed, kept)) == 0
    current = library(kept, deleted=(removed,))
    assert run(tmp_path, current) == 0
    assert run(tmp_path, current) == 0
    state = json.loads(manifest_path(tmp_path).read_text())
    assert state["files"]["removed"][relative] == fingerprint
    assert target.read_bytes() == b"local"
    assert (target.parent / "photo.MOV").exists()


def test_dry_run_does_not_create_manifest_or_download_root(
    tmp_path: Path,
    media_writer: mock.MagicMock,
) -> None:
    assert run(tmp_path, library(photo("new")), ("--dry-run",)) == 0
    assert not manifest_path(tmp_path).exists()
    assert not (tmp_path / "data").exists()


@pytest.mark.parametrize("error", ["corrupt", "fingerprint"])
def test_unreadable_state_or_file_disables_cleanup_without_stopping_downloads(
    tmp_path: Path,
    media_writer: mock.MagicMock,
    error: str,
) -> None:
    removed, kept = photo("removed"), photo("kept", "kept.JPG")
    assert run(tmp_path, library(removed, kept)) == 0
    assert run(tmp_path, library(kept, deleted=(removed,))) == 0
    if error == "corrupt":
        manifest_path(tmp_path).write_text("not json")
    before = manifest_path(tmp_path).read_bytes()
    current = library(photo("new", "new.JPG"), kept, deleted=(removed,))
    with mock.patch(
        "icloudpd.autodelete_manifest.file_record", side_effect=OSError("cannot read file")
    ):
        assert run(tmp_path, current) == 0
    assert manifest_path(tmp_path).read_bytes() == before
    assert (tmp_path / "data/2018/07/12/new.JPG").exists()
    assert (tmp_path / "data/2018/07/12/photo.JPG").exists()


@pytest.mark.parametrize("change", ["upgrade", "favorite"])
def test_unreadable_xmp_does_not_block_auto_delete_during_pruning(
    tmp_path: Path, media_writer: mock.MagicMock, caplog: pytest.LogCaptureFixture, change: str
) -> None:
    removed = photo("removed", "removed.JPG")
    kept = photo("kept", "kept.JPG")
    current = library(removed)
    current.library_type = "shared"
    current.zone_id = {"zoneName": "SharedSync-test"}
    flags = ("--library", "SharedSync-test", "--xmp-sidecar", "--skip-live-photos")
    assert run(tmp_path, current, flags) == 0

    # A filtered scan tracks the new sidecar in pruning only.
    cleanup = (*flags, "--prune-orphans")
    current.all = album(kept)
    assert run(tmp_path, current, (*cleanup, "--recent", "1")) == 0
    root = tmp_path / "data"
    target = root / "2018/07/12/kept.JPG.xmp"
    key = str(target.relative_to(root))
    original = file_record(target)
    damaged = target.read_bytes()[:40]
    target.write_bytes(damaged)
    current.recently_deleted = album(removed)
    if change == "favorite":
        kept._asset_record["fields"]["isFavorite"] = {"type": "INT64", "value": 1}

    with (
        mock.patch("icloudpd.xmp_sidecar.version_info", version_info._replace(version="999.0"))
        if change == "upgrade"
        else nullcontext()
    ):
        for generation in (2, 3):
            caplog.clear()
            assert run(tmp_path, current, cleanup) == 0
            assert json.loads(manifest_path(tmp_path).read_text())["generation"] == generation
            assert (target.parent / "removed.JPG").exists() == (generation == 2)
            assert target.read_bytes() == damaged
            snapshot = json.loads((root / PruneSnapshot.filename).read_text())
            assert snapshot["files"]["kept"][key] == original
            assert "Repair or remove the .xmp file" in caplog.text

        # Removing just the damaged sidecar lets the next export recreate it.
        target.unlink()
        assert run(tmp_path, current, cleanup) == 0
        assert target.read_bytes() == render_xmp(kept._asset_record, AssetVersionSize.ORIGINAL)
        for path in (manifest_path(tmp_path), root / PruneSnapshot.filename):
            assert json.loads(path.read_text())["files"]["kept"][key] == file_record(target)


@pytest.mark.parametrize(
    "encoding,recovery",
    [
        ("truncated", None),
        ("shift_jis", None),
        ("unknown-charset", None),
        ("linked", None),
        ("linked-empty", None),
        ("legacy", None),
        ("legacy", "recreate"),
        ("truncated", "recreate"),
        ("shift_jis", "repair"),
    ],
)
def test_unreadable_xmp_never_authorizes_auto_delete(
    tmp_path: Path,
    media_writer: mock.MagicMock,
    caplog: pytest.LogCaptureFixture,
    encoding: str,
    recovery: str | None,
) -> None:
    active, other = photo("active", "active.JPG"), photo("other", "other.JPG")
    item = photo("item", "existing.JPG")
    current = library(active, other)
    current.library_type = "shared"
    current.zone_id = {"zoneName": "SharedSync-test"}
    flags = ("--library", "SharedSync-test", "--xmp-sidecar", "--skip-live-photos")
    assert run(tmp_path, current, flags) == 0

    # Only the XMP is new on the filtered scan. Pruning alone knows its fingerprint.
    media = tmp_path / "data/2018/07/12/existing.JPG"
    media.write_bytes(b"photo")
    target = media.with_suffix(".JPG.xmp")
    current.all = album(item, active, other)
    cleanup = (*flags, "--prune-orphans")
    assert run(tmp_path, current, (*cleanup, "--recent", "1")) == 0
    original = target.read_bytes()
    if encoding.startswith("linked"):
        (tmp_path / "linked.xmp").hardlink_to(target)
    if encoding in ("truncated", "linked", "linked-empty", "legacy"):
        edited = b"" if encoding == "linked-empty" else original[:40]
    else:
        caption = "旅行" if encoding == "shift_jis" else "image"
        edited = (
            f'<?xml version="1.0" encoding="{encoding}"?>'
            '<x:xmpmeta xmlns:x="adobe:ns:meta/" x:xmptk="other editor">'
            f"<caption>{caption}</caption></x:xmpmeta>"
        ).encode("shift_jis" if encoding == "shift_jis" else "ascii")
    target.write_bytes(edited)
    key = str(target.relative_to(tmp_path / "data"))
    if encoding == "legacy":
        # Reproduce the baseline saved by a version that accepted the damaged XMP.
        state = json.loads(manifest_path(tmp_path).read_text())
        state["files"]["item"] = {
            str(media.relative_to(tmp_path / "data")): file_record(media),
            key: file_record(target),
        }
        state["previous_active_ids"].append("item")
        manifest_path(tmp_path).write_text(json.dumps(state))
    item._asset_record["fields"]["isFavorite"] = {"type": "INT64", "value": 1}
    caplog.clear()
    assert run(tmp_path, current, cleanup) == 0
    assert target.read_bytes() == edited
    if encoding in ("shift_jis", "unknown-charset"):
        assert "unsupported encoding" in caplog.text
        assert "UTF-8" in caplog.text
        assert "Repair or remove" not in caplog.text
    else:
        assert "Repair or remove" in caplog.text

    state = json.loads(manifest_path(tmp_path).read_text())
    if encoding != "legacy":
        assert key not in state["files"]["item"]
    assert "item" in state["protected_ids"]

    if recovery:
        if recovery == "recreate":
            target.unlink()
        else:
            target.write_bytes(original)
        assert run(tmp_path, current, cleanup) == 0
        assert target.read_bytes() == render_xmp(item._asset_record, AssetVersionSize.ORIGINAL)
        state = json.loads(manifest_path(tmp_path).read_text())
        assert state["files"]["item"][key] == file_record(target)
        assert "item" not in state["protected_ids"]

    # Test eligibility without pruning first moving the repaired file to quarantine.
    current.all = album(active)
    current.recently_deleted = album(item, other)
    for scan in (1, 2):
        assert run(tmp_path, current, flags if recovery else cleanup) == 0
        assert media.with_name("other.JPG").exists() == (scan == 1)
        if recovery:
            assert media.exists() == target.exists() == (scan == 1)
        else:
            assert media.read_bytes() == b"photo"
            assert target.read_bytes() == edited


@pytest.mark.parametrize("prune", [False, True])
@pytest.mark.parametrize("linked", [False, True])
def test_failed_xmp_render_still_claims_hard_link_during_auto_delete(
    tmp_path: Path,
    media_writer: mock.MagicMock,
    caplog: pytest.LogCaptureFixture,
    prune: bool,
    linked: bool,
) -> None:
    active, old = photo("active", "active.JPG"), photo("old", "old.JPG")
    other, new = photo("other", "other.JPG"), photo("new", "new.JPG")
    current = library(active, old, other)
    current.library_type = "shared"
    current.zone_id = {"zoneName": "SharedSync-test"}
    flags = ("--library", "SharedSync-test", "--xmp-sidecar", "--skip-live-photos")
    assert run(tmp_path, current, flags) == 0
    cleanup = (*flags, "--prune-orphans") if prune else flags
    current.all = album(active)
    current.recently_deleted = album(old, other)
    assert run(tmp_path, current, cleanup) == 0

    # A new owner appears on the second absence. Only its XMP shares an inode.
    folder = tmp_path / "data/2018/07/12"
    source, target = folder / "old.JPG.xmp", folder / "new.JPG.xmp"
    original = source.read_bytes()
    if linked:
        target.hardlink_to(source)
    else:
        target.write_bytes(original)
    (folder / "new.JPG").write_bytes(b"fresh")
    new._asset_record["fields"]["keywordsEnc"] = {
        "type": "ENCRYPTED_BYTES",
        "value": base64.b64encode(b'<?xml version="1.0"?><plist><array>').decode("ascii"),
    }
    current.all = album(new, active)
    before = manifest_path(tmp_path).read_bytes()
    with mock.patch("icloudpd.autodelete.delete_file_dry_run", return_value=True) as preview:
        assert run(tmp_path, current, (*cleanup, "--dry-run")) == 0
    expected = {"other.JPG", "other.JPG.xmp"}
    if not linked:
        expected.update(("old.JPG", "old.JPG.xmp"))
    assert {Path(call.args[1]).name for call in preview.call_args_list} == expected
    assert manifest_path(tmp_path).read_bytes() == before

    caplog.clear()
    assert run(tmp_path, current, cleanup) == 0
    assert "Could not render XMP sidecar" in caplog.text
    assert (folder / "old.JPG").exists() == source.exists() == linked
    assert not (folder / "other.JPG").exists()
    assert not (folder / "other.JPG.xmp").exists()
    assert (folder / "new.JPG").read_bytes() == b"fresh"
    assert target.read_bytes() == original
    if linked:
        assert source.samefile(target)
    state = json.loads(manifest_path(tmp_path).read_text())
    assert str(target.relative_to(tmp_path / "data")) not in state["files"]["new"]


@pytest.mark.parametrize("change", ["upgrade", "favorite"])
def test_tracked_hard_link_does_not_block_auto_delete_during_pruning(
    tmp_path: Path, media_writer: mock.MagicMock, caplog: pytest.LogCaptureFixture, change: str
) -> None:
    removed = photo("removed", "removed.JPG")
    kept = photo("kept", "kept.JPG")
    orphan = photo("orphan", "orphan.JPG")
    current = library(removed)
    current.library_type = "shared"
    current.zone_id = {"zoneName": "SharedSync-test"}
    flags = ("--library", "SharedSync-test", "--xmp-sidecar", "--skip-live-photos")
    # Only auto-delete tracks the first asset. Pruning tracks the next two.
    assert run(tmp_path, current, flags) == 0
    cleanup = (*flags, "--prune-orphans")
    current.all = album(removed, kept, orphan)
    assert run(tmp_path, current, cleanup) == 0
    root = tmp_path / "data"
    target = root / "2018/07/12/kept.JPG.xmp"
    key = str(target.relative_to(root))
    backup = tmp_path / "backup.xmp"
    backup.hardlink_to(target)
    before = file_record(target)
    modified = target.stat().st_mtime_ns
    snapshot = root / PruneSnapshot.filename

    current.all = album(kept)
    current.recently_deleted = album(removed)
    if change == "favorite":
        kept._asset_record["fields"]["isFavorite"] = {"type": "INT64", "value": 1}
    with (
        mock.patch("icloudpd.xmp_sidecar.version_info", version_info._replace(version="999.0"))
        if change == "upgrade"
        else nullcontext()
    ):
        for generation in (3, 4):
            assert run(tmp_path, current, cleanup) == 0
            state = json.loads(manifest_path(tmp_path).read_text())
            assert state["generation"] == generation
            assert state["files"]["kept"][key] == before
            assert json.loads(snapshot.read_text())["files"]["kept"][key] == before
            assert target.samefile(backup) and file_record(target) == before
            assert target.stat().st_mtime_ns == modified
            assert (target.parent / "removed.JPG").exists() == (generation == 3)
            assert (target.parent / "removed.JPG.xmp").exists() == (generation == 3)
        assert "Could not write XMP sidecar" not in caplog.text
        assert "Skipping auto-delete: active-library scan did not complete" not in caplog.text
        assert len(list((root / PruneSnapshot.quarantine).rglob("orphan.JPG.xmp"))) == 1

        # A later run can refresh the original once the backup no longer shares it.
        backup.unlink()
        assert run(tmp_path, current, cleanup) == 0
        assert file_record(target) != before
        for path in (manifest_path(tmp_path), snapshot):
            assert json.loads(path.read_text())["files"]["kept"][key] == file_record(target)


def test_pruning_and_autodelete_keep_independent_states_and_existing_prune_behavior(
    tmp_path: Path,
    media_writer: mock.MagicMock,
) -> None:
    removed, kept = photo("removed"), photo("kept", "kept.JPG")
    current = library(removed, kept)
    current.library_type = "shared"
    current.zone_id = {"zoneName": "SharedSync-test"}
    extra = ("--library", "SharedSync-test", "--prune-orphans")
    assert run(tmp_path, current, extra) == 0
    root = tmp_path / "data"
    prune_path = root / PruneSnapshot.filename
    prune_state = json.loads(prune_path.read_text())
    auto_state = json.loads(manifest_path(tmp_path).read_text())
    assert prune_state["scope"] == auto_state["scope"]
    assert prune_state["files"] == auto_state["files"]
    global_config, configs = parse(arguments(tmp_path, extra))
    assert prune_state["scope"] == download_scope(global_config, configs[0], current)
    before = prune_path.read_bytes()
    assert run(tmp_path, current, ("--library", "SharedSync-test")) == 0
    assert prune_path.read_bytes() == before
    current.all = album(kept)
    current.recently_deleted = album(removed)
    assert run(tmp_path, current, extra) == 0
    assert run(tmp_path, current, extra) == 0
    # Prune still quarantines on the first absence; auto-delete does not touch its archive.
    copies = list((root / ".icloudpd-pruned").rglob("photo.JPG"))
    assert len(copies) == 1 and copies[0].read_bytes() == b"photo"
    assert "removed" not in json.loads(prune_path.read_text())["files"]
    assert (root / "2018/07/12/kept.JPG").exists()


@pytest.mark.parametrize(
    "first_option,second_option,relation",
    [
        ("--directory", "--directory", "same"),
        ("--directory", "--directory", "future-case"),
        ("--directory", "--video-directory", "alias-parent"),
        ("--directory", "--video-directory", "parent"),
        ("--screenshot-directory", "--directory", "child"),
        ("--live-photo-directory", "--live-photo-directory", "same"),
        ("--video-directory", "--screenshot-directory", "alias"),
    ],
)
@pytest.mark.parametrize("sync_first", [True, False])
def test_cli_rejects_shared_sync_destinations_before_download(
    tmp_path: Path, first_option: str, second_option: str, relation: str, sync_first: bool
) -> None:
    common = tmp_path / "common"
    common.mkdir()
    first = common / "nested" if relation == "child" else common
    second = common / "nested" if relation == "parent" else common
    if relation == "future-case":
        first = common / "Family"
        second = common / "FAMILY" / "nested"
    if relation == "alias-parent":
        real = tmp_path / "elsewhere" / "child"
        real.mkdir(parents=True)
        alias = tmp_path / "alias"
        alias.symlink_to(real, target_is_directory=True)
        second = alias / ".." / common.name
    if relation == "alias":
        second = tmp_path / "alias"
        second.symlink_to(common, target_is_directory=True)
    args: list[str] = []
    for user, option, path, sync in (
        ("one", first_option, first, sync_first),
        ("two", second_option, second, not sync_first),
    ):
        args.extend(["--username", user + "@example.com"])
        if option != "--directory":
            args.extend(["--directory", str(tmp_path / user)])
        args.extend([option, str(path)])
        if sync:
            args.append("--auto-delete")
    with mock.patch("icloudpd.cli.run_with_configs") as start:
        result = run_main(args)
    assert result.exit_code == 2
    assert "non-overlapping destinations" in result.output
    start.assert_not_called()


@pytest.mark.parametrize("sync", [True, False])
def test_cli_accepts_independent_sync_roots_and_shared_copy_roots(
    tmp_path: Path, sync: bool
) -> None:
    first = tmp_path / "one"
    second = tmp_path / "two" if sync else first
    args = [
        "--username",
        "one@example.com",
        "--directory",
        str(first),
        "--live-photo-directory",
        str(first / "live"),
    ]
    if sync:
        args.append("--auto-delete")
    args.extend(["--username", "two@example.com", "--directory", str(second)])
    with mock.patch("icloudpd.cli.run_with_configs", return_value=0) as start:
        assert run_main(args).exit_code == 0
    start.assert_called_once()
