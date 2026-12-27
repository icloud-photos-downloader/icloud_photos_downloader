"""Exercise XMP collisions after the final filename is resolved (#1569)."""

import base64
import io
import json
import logging
from collections.abc import Iterator
from copy import deepcopy
from pathlib import Path
from unittest import mock
from xml.etree import ElementTree

import pytest
from requests import Response
from requests.exceptions import (
    ChunkedEncodingError,
    ContentDecodingError,
    StreamConsumedError,
    UnrewindableBodyError,
)

from foundation import version_info
from icloudpd.autodelete_manifest import AutoDeleteManifest
from icloudpd.base import _process_all_users_once
from icloudpd.cli import parse
from icloudpd.prune import PruneSnapshot, file_record
from icloudpd.status import StatusExchange
from icloudpd.xmp_sidecar import SidecarTracker, generate_xmp_file
from pyicloud_ipd.exceptions import PyiCloudAPIResponseException, PyiCloudConnectionErrorException
from pyicloud_ipd.file_match import FileMatchPolicy
from pyicloud_ipd.services.photos import PhotoAsset
from pyicloud_ipd.version_size import AssetVersionSize
from tests.test_autodelete_integration import library
from tests.test_prune import album
from tests.test_shared_master_assets import FakeAlbum, make_library

LOGGER = logging.getLogger(__name__)


@pytest.fixture(autouse=True)
def media_writer() -> Iterator[mock.MagicMock]:
    def response(*_args: object) -> Response:
        result = Response()
        result.status_code = 200
        result.raw = io.BytesIO(b"photo")
        return result

    with (
        mock.patch.object(PhotoAsset, "download", side_effect=response) as download,
        mock.patch(
            "requests.Session.request", side_effect=AssertionError("unexpected network access")
        ),
    ):
        yield download


def shared(order: tuple[int, ...], page_size: int = 1) -> list[PhotoAsset]:
    records = make_library(3, {1: 0, 2: 0})
    for i, record in enumerate(records):
        record["fields"]["isFavorite"] = {"type": "INT64", "value": int(i == 0)}
        record["fields"]["assetDate"] = {"type": "TIMESTAMP", "value": 1683720000000}
    items = list(FakeAlbum([records[i] for i in order], page_size, masters_once=True).photos)
    for item in items:
        item._master_record["fields"] = {
            "filenameEnc": {"type": "STRING", "value": "test.jpg"},
            "itemType": {"value": "public.jpeg"},
            "resOriginalFileType": {"value": "public.jpeg"},
            "resOriginalRes": {
                "value": {
                    "size": 5,
                    "fileChecksum": "YWJjZA==",
                    "downloadURL": "https://example.invalid/photo",
                }
            },
        }
    return items


def sync(
    directory: Path,
    items: list[PhotoAsset],
    *flags: str,
    exchange: StatusExchange | None = None,
    listing: Iterator[PhotoAsset] | None = None,
    current: mock.MagicMock | None = None,
) -> int:
    global_config, users = parse(
        [
            "--username",
            "test@example.invalid",
            "--password",
            "unused",
            "--directory",
            str(directory),
            "--no-progress-bar",
            *flags,
        ]
    )
    client = mock.MagicMock()
    if current is None:
        current = library(*items)
    if listing is not None:
        current.all.__iter__.side_effect = lambda: listing
    if users[0].prune_orphans:
        current.library_type = "shared"
    client.photos.private_libraries = {users[0].library: current}
    with mock.patch("icloudpd.base.authenticator", return_value=client):
        return _process_all_users_once(global_config, users, LOGGER, exchange or StatusExchange())


@pytest.mark.parametrize(
    "delete", [("--delete-after-download",), ("--keep-icloud-recent-days", "30")]
)
def test_sidecar_is_on_disk_before_icloud_delete_and_survives_cancel(
    tmp_path: Path, delete: tuple[str, ...]
) -> None:
    exchange = StatusExchange()

    def cancel_after_delete(*_args: object) -> bool:
        (target,) = tmp_path.rglob("*.xmp")
        assert ElementTree.parse(target).findtext(".//{*}Rating") == "5"
        exchange.get_progress().cancel = True
        return True

    with mock.patch("icloudpd.base.delete_photo", side_effect=cancel_after_delete) as remove:
        assert sync(tmp_path, shared((0,)), "--xmp-sidecar", *delete, exchange=exchange) == 0
    remove.assert_called_once()
    assert len(list(tmp_path.rglob("*.xmp"))) == 1


@pytest.mark.parametrize(
    "delete", [("--delete-after-download",), ("--keep-icloud-recent-days", "30")]
)
@pytest.mark.parametrize(
    "failure", ["icloudpd.xmp_sidecar.generate_xml", "pathlib.Path.write_bytes"]
)
def test_missing_sidecar_after_write_failure_prevents_icloud_delete(
    tmp_path: Path, delete: tuple[str, ...], failure: str
) -> None:
    with (
        mock.patch(failure, side_effect=OSError("disk full")) as fail,
        mock.patch("icloudpd.base.delete_photo") as remove,
    ):
        assert sync(tmp_path, shared((0,)), "--xmp-sidecar", *delete) == 0
    fail.assert_called_once()
    remove.assert_not_called()
    assert list(tmp_path.rglob("*.JPG"))
    assert not list(tmp_path.rglob("*.xmp"))


@pytest.mark.parametrize("mode", ["--xmp-sidecar", "--xmp-sidecar-only"])
def test_interrupted_listing_keeps_completed_sidecars(tmp_path: Path, mode: str) -> None:
    items = shared((0, 1))

    def interrupted() -> Iterator[PhotoAsset]:
        yield items[0]
        raise KeyboardInterrupt

    with pytest.raises(KeyboardInterrupt):
        sync(tmp_path, items, mode, listing=interrupted())
    (target,) = tmp_path.rglob("*.xmp")
    assert ElementTree.parse(target).findtext(".//{*}Rating") == "5"


@pytest.mark.parametrize(
    "delete", [("--delete-after-download",), ("--keep-icloud-recent-days", "30")]
)
def test_later_entry_cannot_overwrite_the_xmp_of_a_deleted_asset(
    tmp_path: Path, delete: tuple[str, ...]
) -> None:
    items = shared((1, 0))
    with mock.patch("icloudpd.base.delete_photo", return_value=True) as remove:
        assert sync(tmp_path, items, "--xmp-sidecar", *delete) == 0
    remove.assert_called_once()
    assert remove.call_args.args[2] is items[0]
    (target,) = tmp_path.rglob("*.xmp")
    assert ElementTree.parse(target).findtext(".//{*}Rating") is None
    # Only the surviving entry is listed on the next run.
    assert sync(tmp_path, items[1:], "--xmp-sidecar") == 0
    assert ElementTree.parse(target).findtext(".//{*}Rating") == "5"


@pytest.mark.parametrize(
    "delete", [("--delete-after-download",), ("--keep-icloud-recent-days", "30")]
)
@pytest.mark.parametrize("order", [(0, 1), (1, 0)])
@pytest.mark.parametrize("policy", list(FileMatchPolicy))
def test_retry_after_confirmed_delete_preserves_the_first_xmp(
    tmp_path: Path,
    delete: tuple[str, ...],
    order: tuple[int, int],
    policy: FileMatchPolicy,
    caplog: pytest.LogCaptureFixture,
) -> None:
    items = shared(order)
    current = library(*items)

    def interrupted() -> Iterator[PhotoAsset]:
        yield items[0]
        # The next listing no longer includes the successfully deleted asset.
        current.all.__len__.return_value = 1
        raise ChunkedEncodingError("next page interrupted")

    current.all.__iter__.side_effect = [interrupted(), iter(items[1:])]
    with mock.patch("icloudpd.base.delete_photo", return_value=True) as remove:
        assert (
            sync(
                tmp_path,
                items,
                "--xmp-sidecar",
                "--file-match-policy",
                policy.value,
                *delete,
                current=current,
            )
            == 0
        )
    assert current.all.__iter__.call_count == 2
    remove.assert_called_once()
    assert remove.call_args.args[2] is items[0]
    assert caplog.text.count("Conflicting XMP") == 1
    (target,) = tmp_path.rglob("*.xmp")
    assert ElementTree.parse(target).findtext(".//{*}Rating") == ("5" if order[0] == 0 else None)


def test_retry_does_not_delete_a_replayed_record_twice(tmp_path: Path) -> None:
    items = shared((0, 1))
    items[1]._asset_record["fields"]["assetDate"]["value"] += 86_400_000
    current = library(*items)

    def interrupted() -> Iterator[PhotoAsset]:
        yield items[0]
        raise ChunkedEncodingError("retry with a stale first page")

    current.all.__iter__.side_effect = [interrupted(), iter(items)]
    with mock.patch("icloudpd.base.delete_photo", return_value=True) as remove:
        assert (
            sync(
                tmp_path, items, "--xmp-sidecar", "--keep-icloud-recent-days", "30", current=current
            )
            == 0
        )
    assert [call.args[2] for call in remove.call_args_list] == items


@pytest.mark.parametrize("listing", ["albums", "retry"])
@pytest.mark.parametrize("change", ["removed", "edited"])
def test_repeated_asset_rechecks_its_xmp_before_deletion(
    tmp_path: Path, listing: str, change: str
) -> None:
    item = shared((1,))[0]
    item._asset_record["recordChangeTag"] = "first-revision"
    current = library(item)
    selection: tuple[str, ...]
    if listing == "albums":
        current.albums = {"First": album(item), "Second": album(item)}
        selection = ("--album", "First", "--album", "Second")
    else:

        def interrupted() -> Iterator[PhotoAsset]:
            yield item
            raise ChunkedEncodingError("listing interrupted after a refused deletion")

        current.all.__iter__.side_effect = [interrupted(), iter((item,))]
        selection = ()

    attempts = 0

    current.params = {}
    current.service_endpoint = "https://example.invalid"
    current.session = mock.MagicMock()

    def delete_after_xmp_change(*_args: object, **_kwargs: object) -> Response:
        nonlocal attempts
        attempts += 1
        if attempts == 1:
            (sidecar,) = tmp_path.rglob("*.xmp")
            if change == "removed":
                sidecar.unlink()
            else:
                sidecar.write_bytes(b"edited outside icloudpd")
            raise PyiCloudAPIResponseException("retry later", "TRY_AGAIN_LATER")
        (sidecar,) = tmp_path.rglob("*.xmp")
        assert sidecar.is_file()
        assert ElementTree.parse(sidecar).findtext(".//{*}Rating") is None
        return Response()

    current.session.post.side_effect = delete_after_xmp_change
    assert (
        sync(
            tmp_path,
            [item],
            "--xmp-sidecar",
            "--keep-icloud-recent-days",
            "1",
            *selection,
            current=current,
        )
        == 0
    )

    (sidecar,) = tmp_path.rglob("*.xmp")
    if change == "removed":
        assert current.session.post.call_count == 2
        assert ElementTree.parse(sidecar).findtext(".//{*}Rating") is None
    else:
        current.session.post.assert_called_once()
        assert sidecar.read_bytes() == b"edited outside icloudpd"


@pytest.mark.parametrize("change", ["missing", "replace-hardlink", "replace-symlink"])
def test_missing_or_replaced_xmp_before_deletion_keeps_asset(tmp_path: Path, change: str) -> None:
    if change != "missing":
        assert sync(tmp_path, shared((0,)), "--xmp-sidecar-only") == 0
        (target,) = tmp_path.rglob("*.xmp")
        link_sidecar(target, change == "replace-symlink")
    check = SidecarTracker.can_delete

    def remove_before_check(tracker: SidecarTracker, paths: tuple[str, ...]) -> bool:
        (sidecar,) = (Path(path) for path in paths if path.endswith(".xmp"))
        content = sidecar.read_bytes()
        sidecar.unlink()
        if change != "missing":
            # The export must still be linked, even if a replacement has the same bytes.
            sidecar.write_bytes(content)
        return check(tracker, paths)

    with (
        mock.patch.object(SidecarTracker, "can_delete", remove_before_check),
        mock.patch("icloudpd.base.delete_photo") as remove,
    ):
        assert sync(tmp_path, shared((1,)), "--xmp-sidecar", "--keep-icloud-recent-days", "1") == 0
    remove.assert_not_called()


def test_missing_xmp_after_confirmed_deletion_keeps_other_asset(tmp_path: Path) -> None:
    items = shared((1, 2))
    attempts = 0

    def delete_then_remove_xmp(*_args: object) -> bool:
        nonlocal attempts
        attempts += 1
        if attempts == 1:
            (sidecar,) = tmp_path.rglob("*.xmp")
            sidecar.unlink()
        return True

    with mock.patch("icloudpd.base.delete_photo", side_effect=delete_then_remove_xmp) as remove:
        assert sync(tmp_path, items, "--xmp-sidecar", "--keep-icloud-recent-days", "1") == 0
    remove.assert_called_once()


def test_recreated_identical_xmp_keeps_the_lowest_record_name(tmp_path: Path) -> None:
    items = shared((2, 0, 1), 2)
    assert [item._asset_record["recordName"] for item in items] == ["A2", "A0", "A1"]
    for item in items:
        item._asset_record["fields"]["isFavorite"]["value"] = int(
            item._asset_record["recordName"] == "A1"
        )

    def remove_first_export() -> Iterator[PhotoAsset]:
        yield items[0]
        (sidecar,) = tmp_path.rglob("*.xmp")
        sidecar.unlink()
        yield from items[1:]

    assert sync(tmp_path, items, "--xmp-sidecar", listing=remove_first_export()) == 0
    (sidecar,) = tmp_path.rglob("*.xmp")
    assert ElementTree.parse(sidecar).findtext(".//{*}Rating") is None


@pytest.mark.parametrize(
    "first_size,second_size,set_exif", [(5, 5, False), (5, 6, False), (6, 5, True)]
)
@pytest.mark.parametrize(
    "delete", [("--keep-icloud-recent-days", "1"), ("--delete-after-download",)]
)
def test_dry_run_projects_size_suffix_before_xmp_conflict_and_deletion(
    tmp_path: Path,
    caplog: pytest.LogCaptureFixture,
    first_size: int,
    second_size: int,
    set_exif: bool,
    delete: tuple[str, ...],
) -> None:
    items = shared((0, 1))
    second = items[1]
    second._master_record = dict(deepcopy(second._master_record), recordName="M1")
    second._asset_record["fields"]["masterRef"]["value"]["recordName"] = "M1"
    items[0]._master_record["fields"]["resOriginalRes"]["value"]["size"] = first_size
    second._master_record["fields"]["resOriginalRes"]["value"]["size"] = second_size
    second._master_record["fields"]["resOriginalRes"]["value"]["downloadURL"] = (
        "https://example.invalid/second"
    )

    def response(_session: object, url: str, _start: int = 0) -> Response:
        result = Response()
        result.status_code = 200
        size = second_size if url.endswith("/second") else first_size
        result.raw = io.BytesIO(b"photos" if size == 6 else b"photo")
        return result

    flags = (
        "--xmp-sidecar",
        "--file-match-policy",
        FileMatchPolicy.NAME_SIZE_DEDUP_WITH_SUFFIX.value,
        *delete,
        *(("--set-exif-datetime",) if set_exif else ()),
    )
    expected_count = 1 if first_size == second_size else 2
    media_names = (
        ["test.JPG"]
        if first_size == second_size
        else sorted((f"test-{second_size}.JPG", "test.JPG"))
    )
    preview = tmp_path / "preview"
    actual = tmp_path / "actual"
    with (
        caplog.at_level(logging.INFO),
        mock.patch.object(PhotoAsset, "download", side_effect=response),
    ):
        with mock.patch("icloudpd.base.delete_photo") as remove:
            assert sync(preview, items, *flags, "--dry-run") == 0
        remove.assert_not_called()
        preview_log = caplog.text
        assert not list(preview.rglob("*"))
        assert preview_log.count("[DRY RUN] Would download ") == expected_count
        assert preview_log.count("[DRY RUN] Would delete ") == expected_count
        assert (f"test-{second_size}.JPG" in preview_log) == (expected_count == 2)
        assert ("Conflicting XMP metadata" in preview_log) == (expected_count == 1)

        with mock.patch("icloudpd.base.delete_photo", return_value=True) as remove:
            assert sync(actual, items, *flags) == 0
        assert remove.call_count == expected_count

    assert sorted(path.name for path in actual.rglob("*.JPG")) == media_names
    assert sorted(path.name for path in actual.rglob("*.xmp")) == [
        name + ".xmp" for name in media_names
    ]


@pytest.mark.parametrize(
    "error",
    [
        ChunkedEncodingError,
        ContentDecodingError,
        StreamConsumedError,
        UnrewindableBodyError,
        PyiCloudConnectionErrorException,
    ],
)
@pytest.mark.parametrize(
    "delete", [("--delete-after-download",), ("--keep-icloud-recent-days", "30")]
)
def test_unknown_delete_result_stops_without_retrying(
    tmp_path: Path,
    error: type[Exception],
    delete: tuple[str, ...],
    caplog: pytest.LogCaptureFixture,
) -> None:
    items = shared((1, 0))
    current = library(*items)
    with mock.patch(
        "icloudpd.base.delete_photo", side_effect=[error("response lost"), True, True]
    ) as remove:
        assert sync(tmp_path, items, "--xmp-sidecar", *delete, current=current) == 1
    remove.assert_called_once()
    current.all.__iter__.assert_called_once()
    assert "Cannot confirm iCloud deletion" in caplog.text
    (target,) = tmp_path.rglob("*.xmp")
    assert ElementTree.parse(target).findtext(".//{*}Rating") is None


def test_connection_error_without_xmp_uses_existing_error_handler(
    tmp_path: Path, caplog: pytest.LogCaptureFixture
) -> None:
    with (
        mock.patch(
            "icloudpd.base.delete_photo", side_effect=PyiCloudConnectionErrorException("offline")
        ) as remove,
        caplog.at_level(logging.INFO),
    ):
        assert sync(tmp_path, shared((0,)), "--keep-icloud-recent-days", "30") == 1
    remove.assert_called_once()
    assert "offline" in caplog.text
    assert "Cannot confirm iCloud deletion" not in caplog.text


@pytest.mark.parametrize("changed", [False, True])
def test_same_asset_in_two_albums_after_an_explicit_refusal(
    tmp_path: Path, changed: bool, caplog: pytest.LogCaptureFixture
) -> None:
    first, second = shared((1,))[0], shared((1,))[0]
    first._asset_record["recordChangeTag"] = "revision-1"
    second._asset_record["recordChangeTag"] = "revision-2"
    second._asset_record["fields"]["isFavorite"]["value"] = int(changed)
    current = library(first)
    current.albums = {"First": album(first), "Second": album(second)}
    current.params = {}
    current.service_endpoint = "https://example.invalid"
    current.session = mock.MagicMock()
    current.session.post.side_effect = [
        PyiCloudAPIResponseException("item changed", "TRY_AGAIN_LATER"),
        Response(),
    ]
    assert (
        sync(
            tmp_path,
            [first],
            "--xmp-sidecar",
            "--album",
            "First",
            "--album",
            "Second",
            "--keep-icloud-recent-days",
            "30",
            current=current,
        )
        == 0
    )
    (target,) = tmp_path.rglob("*.xmp")
    assert ElementTree.parse(target).findtext(".//{*}Rating") == ("5" if changed else None)
    assert current.session.post.call_count == (1 if changed else 2)
    assert ("XMP metadata changed" in caplog.text) == changed


@pytest.mark.parametrize(
    "delete", [("--delete-after-download",), ("--keep-icloud-recent-days", "30")]
)
@pytest.mark.parametrize("limit", [(), ("--recent", "1")])
def test_version_change_does_not_block_icloud_delete(
    tmp_path: Path, delete: tuple[str, ...], limit: tuple[str, ...]
) -> None:
    initial = "--xmp-sidecar-only" if "--delete-after-download" in delete else "--xmp-sidecar"
    with mock.patch("icloudpd.xmp_sidecar.version_info", version_info._replace(commit_sha="old")):
        assert sync(tmp_path, shared((0,)), initial) == 0
    (target,) = tmp_path.rglob("*.xmp")
    assert b"+old" in target.read_bytes()
    with mock.patch("icloudpd.base.delete_photo", return_value=True) as remove:
        assert sync(tmp_path, shared((0,)), "--xmp-sidecar", *delete, *limit) == 0
    remove.assert_called_once()
    assert b"+old" not in target.read_bytes()


@pytest.mark.parametrize(
    "delete", [("--delete-after-download",), ("--keep-icloud-recent-days", "30")]
)
def test_foreign_sidecar_is_preserved_without_blocking_icloud_delete(
    tmp_path: Path, delete: tuple[str, ...]
) -> None:
    assert sync(tmp_path, shared((1,)), "--xmp-sidecar-only") == 0
    (target,) = tmp_path.rglob("*.xmp")
    target.write_bytes(target.read_bytes().replace(b"icloudpd ", b"editor "))
    before = target.read_bytes(), target.stat().st_mtime_ns
    with mock.patch("icloudpd.base.delete_photo", return_value=True) as remove:
        assert sync(tmp_path, shared((0,)), "--xmp-sidecar", *delete) == 0
    remove.assert_called_once()
    assert (target.read_bytes(), target.stat().st_mtime_ns) == before


def link_sidecar(target: Path, symlink: bool) -> Path:
    backup = target.rename(target.with_suffix(".backup"))
    if symlink:
        target.symlink_to(backup)
    else:
        target.hardlink_to(backup)
    return backup


@pytest.mark.parametrize("dry_run", [False, True])
@pytest.mark.parametrize(
    "change", ["truncated", "removed", "empty", "dangling", "valid-edit", "stale", "current"]
)
def test_recheck_foreign_xmp_before_retry(
    tmp_path: Path, caplog: pytest.LogCaptureFixture, dry_run: bool, change: str
) -> None:
    item = shared((1,))[0]
    assert sync(tmp_path, [item], "--xmp-sidecar-only") == 0
    (target,) = tmp_path.rglob("*.xmp")
    original = target.read_bytes()
    if change == "stale":
        item._asset_record["fields"]["isFavorite"]["value"] = 1
    foreign = original.replace(b"icloudpd ", b"editor ")
    target.write_bytes(foreign)
    if change in ("empty", "dangling"):
        peer = link_sidecar(target, change == "dangling")
    current = library(item)
    current.albums = {"First": album(item), "Second": album(item)}
    flags: tuple[str, ...] = (
        "--xmp-sidecar",
        "--keep-icloud-recent-days",
        "1",
        "--album",
        "First",
        "--album",
        "Second",
    )
    if dry_run:
        flags += ("--dry-run",)

    def refuse_first_attempt(*_args: object) -> bool:
        if remove.call_count == 1:
            if change == "removed":
                target.unlink()
            elif change == "dangling":
                peer.unlink()
            elif change == "empty":
                peer.write_bytes(b"")
            elif change == "truncated":
                target.write_bytes(foreign[:40])
            elif change in ("stale", "current"):
                target.write_bytes(original)
            else:
                target.write_bytes(foreign + b"\n<!-- local edit -->")
            return False
        return True

    method = "delete_photo_dry_run" if dry_run else "delete_photo"
    with mock.patch(f"icloudpd.base.{method}", side_effect=refuse_first_attempt) as remove:
        assert sync(tmp_path, [item], *flags, current=current) == 0
    if change == "current":
        assert remove.call_count == 2
        assert target.read_bytes() == original
    elif change == "valid-edit":
        assert remove.call_count == 2
        assert target.read_bytes() == foreign + b"\n<!-- local edit -->"
    else:
        remove.assert_called_once()
        if change in ("truncated", "empty", "dangling"):
            assert any(
                str(target) in message and "Repair or remove the .xmp file" in message
                for message in caplog.messages
            )
        if change == "stale":
            assert target.read_bytes() == original


@pytest.mark.parametrize("symlink", [False, True])
@pytest.mark.parametrize("foreign", [False, True])
@pytest.mark.parametrize(
    "delete", [("--delete-after-download",), ("--keep-icloud-recent-days", "30")]
)
def test_refresh_only_icloudpd_links_before_icloud_delete(
    tmp_path: Path, symlink: bool, foreign: bool, delete: tuple[str, ...]
) -> None:
    assert sync(tmp_path, shared((1,)), "--xmp-sidecar-only") == 0
    (target,) = tmp_path.rglob("*.xmp")
    backup = link_sidecar(target, symlink)
    if foreign:
        backup.write_bytes(backup.read_bytes().replace(b"icloudpd ", b"editor "))
    before = backup.read_bytes(), backup.stat().st_mtime_ns
    inode = target.lstat().st_ino

    def check_export(*_args: object) -> bool:
        assert target.samefile(backup) and target.lstat().st_ino == inode
        assert target.is_symlink() == symlink
        if foreign:
            assert (backup.read_bytes(), backup.stat().st_mtime_ns) == before
        else:
            assert ElementTree.parse(backup).findtext(".//{*}Rating") == "5"
        return True

    with mock.patch("icloudpd.base.delete_photo", side_effect=check_export) as remove:
        assert sync(tmp_path, shared((0,)), "--xmp-sidecar", *delete) == 0
    remove.assert_called_once()


@pytest.mark.parametrize("symlink", [False, True])
def test_failed_linked_refresh_keeps_asset_in_icloud(tmp_path: Path, symlink: bool) -> None:
    assert sync(tmp_path, shared((1,)), "--xmp-sidecar-only") == 0
    (target,) = tmp_path.rglob("*.xmp")
    backup = link_sidecar(target, symlink)
    with (
        mock.patch.object(Path, "write_bytes", side_effect=PermissionError("read-only")) as write,
        mock.patch("icloudpd.base.delete_photo") as remove,
    ):
        assert sync(tmp_path, shared((0,)), "--xmp-sidecar", "--delete-after-download") == 0
    remove.assert_not_called()
    write.assert_called_once()
    assert target.samefile(backup)
    assert ElementTree.parse(backup).findtext(".//{*}Rating") is None


@pytest.mark.parametrize("kind", ["regular", "hardlink", "symlink"])
@pytest.mark.parametrize("cut", [0, 40])
def test_interrupted_xmp_refresh_before_next_icloud_delete(
    tmp_path: Path, kind: str, cut: int
) -> None:
    assert sync(tmp_path, shared((1,)), "--xmp-sidecar") == 0
    (target,) = tmp_path.rglob("*.xmp")
    backup = link_sidecar(target, kind == "symlink") if kind != "regular" else None
    inode = target.lstat().st_ino
    write = Path.write_bytes

    def interrupt(path: Path, content: bytes) -> int:
        assert path == target
        write(path, content[:cut])
        raise OSError("disk full")

    flags = ("--xmp-sidecar", "--keep-icloud-recent-days", "30")
    with mock.patch("icloudpd.base.delete_photo", return_value=True) as remove:
        with mock.patch.object(Path, "write_bytes", interrupt):
            assert sync(tmp_path, shared((0,)), *flags) == 0
        remove.assert_not_called()
        damaged = target.read_bytes()
        assert len(damaged) == cut
        assert sync(tmp_path, shared((0,)), *flags) == 0
    if cut == 0 and backup is None:
        # An empty ordinary file can be filled and verified on the next run.
        remove.assert_called_once()
        assert ElementTree.parse(target).findtext(".//{*}Rating") == "5"
    else:
        remove.assert_not_called()
        assert target.read_bytes() == damaged
        assert target.lstat().st_ino == inode
        if backup is not None:
            assert target.samefile(backup)


@pytest.mark.parametrize("kind", ["dangling", "empty-link", "truncated", "unknown-encoding"])
@pytest.mark.parametrize("dry_run", [False, True])
@pytest.mark.parametrize(
    "delete", [("--delete-after-download",), ("--keep-icloud-recent-days", "30")]
)
def test_unusable_sidecar_blocks_only_its_icloud_delete(
    tmp_path: Path,
    caplog: pytest.LogCaptureFixture,
    kind: str,
    dry_run: bool,
    delete: tuple[str, ...],
) -> None:
    assert sync(tmp_path, shared((1,)), "--xmp-sidecar-only") == 0
    (target,) = tmp_path.rglob("*.xmp")
    if kind == "dangling":
        target.unlink()
        target.symlink_to(tmp_path / "missing")
    elif kind == "empty-link":
        link_sidecar(target, True).write_bytes(b"")
    elif kind == "truncated":
        target.write_bytes(target.read_bytes()[:40])
    else:
        target.write_bytes(b'<?xml version="1.0" encoding="unknown-charset"?><x/>')
    before = target.read_bytes() if target.exists() else None
    items = shared((0, 1))
    items[1]._asset_record["fields"]["assetDate"]["value"] += 86_400_000
    flags = ("--dry-run",) if dry_run else ()
    with (
        mock.patch("icloudpd.base.delete_photo", return_value=True) as remove,
        mock.patch("icloudpd.base.delete_photo_dry_run", return_value=True) as preview,
    ):
        assert sync(tmp_path, items, "--xmp-sidecar", *delete, *flags) == 0
    expected, unused = (preview, remove) if dry_run else (remove, preview)
    unused.assert_not_called()
    expected.assert_called_once()
    assert expected.call_args.args[2] is items[1]
    hint = (
        "unsupported encoding" if kind == "unknown-encoding" else "Repair or remove the .xmp file"
    )
    assert any(str(target) in message and hint in message for message in caplog.messages)
    if before is None:
        assert target.is_symlink() and not target.exists()
    else:
        assert target.read_bytes() == before


@pytest.mark.parametrize("symlink", [False, True])
def test_direct_writer_preserves_empty_linked_sidecar(tmp_path: Path, symlink: bool) -> None:
    media = str(tmp_path / "test.jpg")
    target = Path(media + ".xmp")
    target.touch()
    backup = link_sidecar(target, symlink)
    record = shared((0,))[0]._asset_record
    with pytest.raises(ValueError, match="linked XMP"):
        generate_xmp_file(LOGGER, media, record, False, AssetVersionSize.ORIGINAL)
    assert target.samefile(backup) and backup.read_bytes() == b""


def test_directory_in_place_of_sidecar_still_blocks_delete(tmp_path: Path) -> None:
    assert sync(tmp_path, shared((0,)), "--xmp-sidecar") == 0
    (target,) = tmp_path.rglob("*.xmp")
    target.rename(tmp_path / "backup")
    target.mkdir()
    with mock.patch("icloudpd.base.delete_photo") as remove:
        assert sync(tmp_path, shared((0,)), "--xmp-sidecar", "--keep-icloud-recent-days", "30") == 0
    remove.assert_not_called()
    assert target.is_dir()


@pytest.mark.parametrize("old_favorite", [0, 1])
def test_sidecar_before_media_is_refreshed_before_the_only_delete_attempt(
    tmp_path: Path, old_favorite: int
) -> None:
    items = shared((0,))
    items[0]._asset_record["fields"]["isFavorite"]["value"] = old_favorite
    assert sync(tmp_path, items, "--xmp-sidecar-only") == 0
    (target,) = tmp_path.rglob("*.xmp")
    assert not list(tmp_path.rglob("*.JPG"))
    assert ElementTree.parse(target).findtext(".//{*}Rating") == ("5" if old_favorite else None)

    def check_on_delete(*_args: object) -> bool:
        assert ElementTree.parse(target).findtext(".//{*}Rating") == "5"
        return True

    with mock.patch("icloudpd.base.delete_photo", side_effect=check_on_delete) as remove:
        assert sync(tmp_path, shared((0,)), "--xmp-sidecar", "--delete-after-download") == 0
    remove.assert_called_once()


@pytest.mark.parametrize(
    "limit",
    [("--recent", "1"), ("--until-found", "1"), ("--album", "Favorites"), ("--skip-videos",)],
)
def test_filtered_run_refreshes_favorite_caption_and_keywords(
    tmp_path: Path, limit: tuple[str, ...]
) -> None:
    items = shared((1,))
    assert sync(tmp_path, items, "--xmp-sidecar") == 0
    fields = items[0]._asset_record["fields"]
    fields["isFavorite"]["value"] = 1
    fields["captionEnc"] = {"type": "ENCRYPTED_BYTES", "value": "VGl0bGUgSGVyZQ=="}
    fields["keywordsEnc"] = {
        "type": "ENCRYPTED_BYTES",
        "value": "YnBsaXN0MDChAVxzb21lIGtleXdvcmQICgAAAAAAAAEBAAAAAAAAAAIAAAAAAAAAAAAAAAAAAAAX",
    }
    assert sync(tmp_path, items, "--xmp-sidecar", *limit) == 0
    (target,) = tmp_path.rglob("*.xmp")
    xml = ElementTree.parse(target)
    assert xml.findtext(".//{*}Rating") == "5"
    assert xml.findtext(".//{*}title") == "Title Here"
    assert xml.findtext(".//{*}subject/{*}Seq/{*}li") == "some keyword"


def test_failed_refresh_blocks_icloud_delete_even_if_old_bytes_match(tmp_path: Path) -> None:
    assert sync(tmp_path, shared((0,)), "--xmp-sidecar") == 0
    with (
        mock.patch("pathlib.Path.write_bytes", side_effect=OSError("disk full")) as fail,
        mock.patch("icloudpd.base.delete_photo") as remove,
    ):
        assert sync(tmp_path, shared((0,)), "--xmp-sidecar", "--keep-icloud-recent-days", "30") == 0
    fail.assert_called_once()
    remove.assert_not_called()


def test_known_conflict_blocks_delete_even_when_the_lower_name_wins(tmp_path: Path) -> None:
    items = shared((1, 0))
    with mock.patch("icloudpd.base.delete_photo", return_value=False) as remove:
        assert sync(tmp_path, items, "--xmp-sidecar", "--keep-icloud-recent-days", "30") == 0
    remove.assert_called_once()
    assert remove.call_args.args[2] is items[0]
    (target,) = tmp_path.rglob("*.xmp")
    assert ElementTree.parse(target).findtext(".//{*}Rating") == "5"


@pytest.mark.parametrize("existing", [False, True])
def test_edit_between_entries_survives_lower_record_name(tmp_path: Path, existing: bool) -> None:
    items = shared((1, 0))
    if existing:
        assert sync(tmp_path, items[:1], "--xmp-sidecar") == 0
    edited = b""

    def edit_after_first() -> Iterator[PhotoAsset]:
        nonlocal edited
        yield items[0]
        (target,) = tmp_path.rglob("*.xmp")
        edited = target.read_bytes() + b"\n<!-- local edit -->"
        target.write_bytes(edited)
        yield items[1]

    assert sync(tmp_path, items, "--xmp-sidecar", listing=edit_after_first()) == 0
    (target,) = tmp_path.rglob("*.xmp")
    assert target.read_bytes() == edited


def test_local_edit_after_refresh_survives_the_end_of_the_listing(tmp_path: Path) -> None:
    assert sync(tmp_path, shared((1,)), "--xmp-sidecar-only") == 0
    (target,) = tmp_path.rglob("*.xmp")
    edited = target.read_bytes() + b"\n<!-- changed during listing -->"
    items = shared((0,))

    def edit_after_listing() -> Iterator[PhotoAsset]:
        yield from items
        target.write_bytes(edited)

    assert sync(tmp_path, items, "--xmp-sidecar-only", listing=edit_after_listing()) == 0
    assert target.read_bytes() == edited


@pytest.mark.parametrize("kind", ["other-tool", "invalid"])
def test_refresh_does_not_replace_an_unsafe_or_foreign_xmp(tmp_path: Path, kind: str) -> None:
    assert sync(tmp_path, shared((1,)), "--xmp-sidecar-only") == 0
    (target,) = tmp_path.rglob("*.xmp")
    if kind == "other-tool":
        target.write_bytes(target.read_bytes().replace(b"icloudpd ", b"editor "))
    else:
        target.write_bytes(b"<incomplete")
    before = target.read_bytes(), target.stat().st_mtime_ns
    assert sync(tmp_path, shared((0,)), "--xmp-sidecar-only") == 0
    assert (target.read_bytes(), target.stat().st_mtime_ns) == before


@pytest.mark.parametrize("limit", [("--recent", "1"), ("--album", "Favorites")])
def test_filtered_sidecar_only_refreshes_the_entries_it_sees(
    tmp_path: Path, limit: tuple[str, ...]
) -> None:
    assert sync(tmp_path, shared((0, 1)), "--xmp-sidecar-only") == 0
    (target,) = tmp_path.rglob("*.xmp")
    assert ElementTree.parse(target).findtext(".//{*}Rating") == "5"
    assert sync(tmp_path, shared((1,)), "--xmp-sidecar-only", *limit) == 0
    assert ElementTree.parse(target).findtext(".//{*}Rating") is None
    assert sync(tmp_path, shared((1, 0)), "--xmp-sidecar-only") == 0
    assert ElementTree.parse(target).findtext(".//{*}Rating") == "5"


@pytest.mark.parametrize("kind", ["regular", "hardlink", "symlink"])
@pytest.mark.parametrize("mode", ["--xmp-sidecar", "--xmp-sidecar-only"])
def test_existing_xmp_is_refreshed_before_the_next_page(
    tmp_path: Path, kind: str, mode: str
) -> None:
    assert sync(tmp_path, shared((0,)), mode) == 0
    (target,) = tmp_path.rglob("*.xmp")
    if kind != "regular":
        link_sidecar(target, kind == "symlink")
    items = shared((1, 0))

    def second_page() -> Iterator[PhotoAsset]:
        yield items[0]
        assert ElementTree.parse(target).findtext(".//{*}Rating") is None
        yield items[1]

    assert sync(tmp_path, items, mode, listing=second_page()) == 0
    assert ElementTree.parse(target).findtext(".//{*}Rating") == "5"


@pytest.mark.parametrize("policy", list(FileMatchPolicy))
@pytest.mark.parametrize("order", [(0, 1), (1, 0)])
@pytest.mark.parametrize("mode", ["--xmp-sidecar", "--xmp-sidecar-only"])
def test_conflict(
    tmp_path: Path,
    media_writer: mock.MagicMock,
    caplog: pytest.LogCaptureFixture,
    policy: FileMatchPolicy,
    order: tuple[int, int],
    mode: str,
) -> None:
    flags = (mode, "--file-match-policy", policy.value)
    assert sync(tmp_path, shared(order), *flags) == 0
    (target,) = tmp_path.rglob("*.xmp")
    assert ElementTree.parse(target).findtext(".//{*}Rating") == "5"
    assert caplog.text.count("Conflicting XMP") == 1
    assert media_writer.call_count == int(mode == "--xmp-sidecar")
    # Refresh a previous icloudpd export even if the other entry is listed first.
    winner = target.read_bytes()
    target.write_bytes(winner.replace(b"<xmp:Rating>5</xmp:Rating>", b""))
    caplog.clear()
    assert sync(tmp_path, shared(order[::-1], 2), *flags) == 0
    assert caplog.text.count("Conflicting XMP") == 1
    assert target.read_bytes() == winner


def test_identical_and_repeated_entries_write_once(
    tmp_path: Path, caplog: pytest.LogCaptureFixture
) -> None:
    items = shared((1, 2))
    with mock.patch("icloudpd.base.generate_xmp_file", wraps=generate_xmp_file) as writer:
        assert sync(tmp_path, [*items, items[0]], "--xmp-sidecar") == 0
        writer.assert_called_once()
    assert "Conflicting XMP" not in caplog.text


def test_lowest_name_is_retained_even_when_the_first_two_exports_match(tmp_path: Path) -> None:
    items = shared((2, 0, 1), 2)
    # A2 and A0 agree. A1 must not displace A0 just because it sorts before A2.
    for item in items:
        item._asset_record["fields"]["isFavorite"]["value"] = int(
            item._asset_record["recordName"] == "A1"
        )
    assert sync(tmp_path, items, "--xmp-sidecar") == 0
    (target,) = tmp_path.rglob("*.xmp")
    assert ElementTree.parse(target).findtext(".//{*}Rating") is None


def test_dry_run_chooses_once_without_writing(
    tmp_path: Path, caplog: pytest.LogCaptureFixture
) -> None:
    assert sync(tmp_path, shared((2, 1, 0), 2), "--xmp-sidecar-only", "--dry-run") == 0
    assert caplog.text.count("Conflicting XMP") == 1
    assert not list(tmp_path.iterdir())


def test_same_master_different_folders(tmp_path: Path, caplog: pytest.LogCaptureFixture) -> None:
    items = shared((0, 1))
    items[1]._asset_record["fields"]["assetDate"]["value"] += 86_400_000
    assert sync(tmp_path, items, "--xmp-sidecar-only") == 0
    ratings = [
        ElementTree.parse(p).findtext(".//{*}Rating") for p in sorted(tmp_path.rglob("*.xmp"))
    ]
    assert ratings == ["5", None]
    assert "Conflicting XMP" not in caplog.text


@pytest.mark.parametrize("cleanup", ["--auto-delete", "--prune-orphans"])
def test_track_actual_sidecar(tmp_path: Path, cleanup: str) -> None:
    flags = ("--xmp-sidecar", "--library", "SharedSync-test", cleanup)
    assert sync(tmp_path, shared((1, 0)), *flags) == 0
    (target,) = tmp_path.rglob("*.xmp")
    assert ElementTree.parse(target).findtext(".//{*}Rating") == "5"
    state = AutoDeleteManifest.filename if cleanup == "--auto-delete" else PruneSnapshot.filename
    key = str(target.relative_to(tmp_path))
    recorded = file_record(target)
    assert json.loads((tmp_path / state).read_text())["files"]["M0"][key] == recorded
    # Refresh the tracked sidecar and its fingerprint when the conflict disappears.
    assert sync(tmp_path, shared((1,)), *flags) == 0
    assert ElementTree.parse(target).findtext(".//{*}Rating") is None
    assert file_record(target) != recorded
    recorded = file_record(target)
    assert json.loads((tmp_path / state).read_text())["files"]["M0"][key] == recorded
    # Auto-delete protects local edits. Both modes leave another tool's exports alone.
    edited = target.read_bytes() + b"\n<!-- local edit -->"
    if cleanup == "--prune-orphans":
        edited = edited.replace(b"icloudpd ", b"editor ")
    target.write_bytes(edited)
    assert sync(tmp_path, shared((0, 1)), *flags) == 0
    assert target.read_bytes() == edited
    saved = json.loads((tmp_path / state).read_text())
    assert saved["files"]["M0"][key] == recorded
    if cleanup == "--auto-delete":
        assert saved["generation"] == 3


@pytest.mark.parametrize("interrupted", [False, True])
def test_prune_refreshes_sidecar_with_stale_fingerprint(tmp_path: Path, interrupted: bool) -> None:
    flags = ("--xmp-sidecar", "--library", "SharedSync-test", "--prune-orphans")
    items = shared((1,))
    assert sync(tmp_path, items, *flags) == 0
    (target,) = tmp_path.rglob("*.xmp")
    snapshot = tmp_path / PruneSnapshot.filename
    original = snapshot.read_bytes()
    fields = items[0]._asset_record["fields"]
    fields["isFavorite"]["value"] = 1

    def stop_after_refresh() -> Iterator[PhotoAsset]:
        yield from items
        raise KeyboardInterrupt

    if interrupted:
        with pytest.raises(KeyboardInterrupt):
            sync(tmp_path, items, *flags, listing=stop_after_refresh())
    else:
        # Older versions refreshed the XMP without updating the pruning snapshot.
        assert sync(tmp_path, items, "--xmp-sidecar") == 0
    assert snapshot.read_bytes() == original
    assert ElementTree.parse(target).findtext(".//{*}Rating") == "5"

    fields["captionEnc"] = {"type": "ENCRYPTED_BYTES", "value": "VGl0bGUgSGVyZQ=="}
    assert sync(tmp_path, items, *flags) == 0
    assert ElementTree.parse(target).findtext(".//{*}title") == "Title Here"
    key = str(target.relative_to(tmp_path))
    assert json.loads(snapshot.read_text())["files"]["M0"][key] == file_record(target)


def test_prune_rejects_a_different_writer_for_a_new_sidecar(tmp_path: Path) -> None:
    snapshot = PruneSnapshot(str(tmp_path), "test", dry_run=True)
    target = tmp_path / "image.JPG.xmp"
    target.write_bytes(b"other writer")
    with pytest.raises(ValueError, match="Unexpected XMP writer"):
        snapshot.record("M0", (str(target),), verify_sidecar=lambda _: ("M1", file_record(target)))
    assert not snapshot.files


@pytest.mark.parametrize("auto_delete", [False, True])
def test_prune_skips_only_the_failed_sidecar(
    tmp_path: Path, caplog: pytest.LogCaptureFixture, auto_delete: bool
) -> None:
    flags = (
        "--xmp-sidecar",
        "--library",
        "SharedSync-test",
        "--prune-orphans",
        *(("--auto-delete",) if auto_delete else ()),
    )
    removed = shared((2,))[0]
    removed._master_record = dict(removed._master_record, recordName="M2")
    removed._asset_record["fields"]["masterRef"]["value"]["recordName"] = "M2"
    removed._asset_record["fields"]["assetDate"]["value"] += 86_400_000
    assert sync(tmp_path, [*shared((1,)), removed], *flags) == 0
    snapshot = tmp_path / PruneSnapshot.filename
    before = json.loads(snapshot.read_text())["files"]
    key = next(path for path in before["M0"] if path.endswith(".xmp"))
    target = tmp_path / key
    with mock.patch("icloudpd.base.generate_xmp_file", side_effect=PermissionError("read-only")):
        assert sync(tmp_path, shared((0,)), *flags) == 0
    assert "Could not write XMP sidecar" in caplog.text
    assert "Repair or remove" not in caplog.text
    if auto_delete:
        assert "Skipping auto-delete: active-library scan did not complete" in caplog.text
    assert file_record(target) == before["M0"][key]
    assert json.loads(snapshot.read_text())["files"] == {"M0": before["M0"]}
    (batch,) = (tmp_path / PruneSnapshot.quarantine).iterdir()
    for path, record in before["M2"].items():
        assert not (tmp_path / path).exists()
        assert file_record(batch / path) == record

    # Once writable again the sidecar and its tracked fingerprint both advance.
    assert sync(tmp_path, shared((0,)), *flags) == 0
    assert file_record(target) != before["M0"][key]
    assert json.loads(snapshot.read_text())["files"]["M0"][key] == file_record(target)


def test_prune_rejects_an_edit_before_the_first_fingerprint(
    tmp_path: Path, caplog: pytest.LogCaptureFixture
) -> None:
    write_bytes = Path.write_bytes

    def edit_after_write(target: Path, data: bytes) -> int:
        written = write_bytes(target, data)
        if target.suffix == ".xmp":
            write_bytes(target, data + b"\n<!-- external edit -->")
        return written

    with mock.patch.object(Path, "write_bytes", edit_after_write):
        assert (
            sync(
                tmp_path,
                shared((1,)),
                "--xmp-sidecar",
                "--library",
                "SharedSync-test",
                "--prune-orphans",
            )
            == 0
        )
    (target,) = tmp_path.rglob("*.xmp")
    assert target.read_bytes().endswith(b"<!-- external edit -->")
    assert not (tmp_path / PruneSnapshot.filename).exists()
    assert "XMP changed during the scan" in caplog.text


def test_prune_does_not_adopt_an_edit_after_verification(
    tmp_path: Path, caplog: pytest.LogCaptureFixture
) -> None:
    flags = ("--xmp-sidecar", "--library", "SharedSync-test", "--prune-orphans")
    assert sync(tmp_path, shared((1,)), *flags) == 0
    (target,) = tmp_path.rglob("*.xmp")
    verify = SidecarTracker.verified_writer
    verified = []

    def edit_after_verification(tracker: SidecarTracker, path: str) -> object:
        result = verify(tracker, path)
        verified.append(file_record(target))
        target.write_bytes(target.read_bytes() + b"\n<!-- external edit -->")
        return result

    with mock.patch.object(SidecarTracker, "verified_writer", edit_after_verification):
        assert sync(tmp_path, shared((0,)), *flags) == 0
    edited = target.read_bytes()
    assert edited.endswith(b"<!-- external edit -->")
    key = str(target.relative_to(tmp_path))
    saved = json.loads((tmp_path / PruneSnapshot.filename).read_text())
    assert [saved["files"]["M0"][key]] == verified

    # Drop M0 from a non-empty inventory. Only its untouched media can move.
    other = shared((2,))[0]
    other._master_record = dict(other._master_record, recordName="M2")
    other._asset_record["fields"]["masterRef"]["value"]["recordName"] = "M2"
    other._asset_record["fields"]["assetDate"]["value"] += 86_400_000
    assert sync(tmp_path, [other], *flags) == 0
    assert target.read_bytes() == edited
    assert "Keeping changed file" in caplog.text
    assert list((tmp_path / PruneSnapshot.quarantine).rglob("*.JPG"))


def test_foreign_sidecar_does_not_interrupt_auto_delete_tracking(tmp_path: Path) -> None:
    assert sync(tmp_path, shared((0,)), "--xmp-sidecar-only") == 0
    (target,) = tmp_path.rglob("*.xmp")
    foreign = target.read_bytes().replace(b"icloudpd ", b"editor ")
    target.write_bytes(foreign)
    assert sync(tmp_path, shared((1, 0)), "--xmp-sidecar", "--auto-delete") == 0
    assert target.read_bytes() == foreign
    assert json.loads((tmp_path / AutoDeleteManifest.filename).read_text())["generation"] == 1


@pytest.mark.parametrize("cleanup", ["--auto-delete", "--prune-orphans"])
@pytest.mark.parametrize("change", ["edit", "hardlink", "symlink", "missing"])
def test_change_after_conflict_is_never_recorded_as_our_write(
    tmp_path: Path, cleanup: str, change: str, caplog: pytest.LogCaptureFixture
) -> None:
    flags = ("--xmp-sidecar", "--library", "SharedSync-test", cleanup)
    assert sync(tmp_path, shared((0,)), *flags) == 0
    (target,) = tmp_path.rglob("*.xmp")
    state = tmp_path / (
        AutoDeleteManifest.filename if cleanup == "--auto-delete" else PruneSnapshot.filename
    )
    original = state.read_bytes()
    items = shared((1, 0))

    backup = tmp_path / "backup"

    def change_after_both() -> Iterator[PhotoAsset]:
        yield from items
        if change == "edit":
            target.write_bytes(b"edited externally")
        elif change == "hardlink":
            backup.hardlink_to(target)
        else:
            target.rename(backup)
            if change == "symlink":
                target.symlink_to(backup)

    assert sync(tmp_path, items, *flags, listing=change_after_both()) == 0
    assert state.read_bytes() == original
    if change == "edit":
        assert target.read_bytes() == b"edited externally"
        assert "XMP changed during the scan" in caplog.text
    else:
        assert "cannot verify XMP sidecar" in caplog.text
        assert ElementTree.parse(backup).findtext(".//{*}Rating") == "5"
        if change == "missing":
            assert not target.exists()
        else:
            assert target.samefile(backup)
            assert target.is_symlink() == (change == "symlink")


def test_filtered_prune_refreshes_but_does_not_adopt_an_existing_export(tmp_path: Path) -> None:
    assert sync(tmp_path, shared((1,)), "--xmp-sidecar-only") == 0
    (target,) = tmp_path.rglob("*.xmp")
    flags = ("--xmp-sidecar", "--library", "SharedSync-test", "--prune-orphans", "--recent", "2")
    assert sync(tmp_path, shared((1, 0)), *flags) == 0
    assert ElementTree.parse(target).findtext(".//{*}Rating") == "5"
    state = json.loads((tmp_path / PruneSnapshot.filename).read_text())
    assert str(target.relative_to(tmp_path)) not in state["files"]["M0"]


@pytest.mark.parametrize("reason", ["inactive", "other-writer", "edited", "media"])
def test_shared_fingerprint_requires_an_active_writer_and_unchanged_xmp(
    tmp_path: Path, reason: str
) -> None:
    target = tmp_path / ("image.jpg" if reason == "media" else "image.jpg.xmp")
    target.write_bytes(b"written")
    manifest = AutoDeleteManifest(tmp_path, "test")
    manifest.record_active("M0", (str(target),))
    if reason != "inactive":
        manifest.record_active("M1", ())
    if reason == "edited":
        target.write_bytes(b"edited")
    owners = {"M1"} if reason == "other-writer" else {"M0", "M1"}
    with pytest.raises(ValueError, match="unverified shared XMP"):
        manifest.record_shared_sidecar("M0", str(target), owners)
    assert "M1" not in manifest.files


def test_filtered_auto_delete_and_later_unambiguous_run(tmp_path: Path) -> None:
    flags = ("--xmp-sidecar", "--auto-delete")
    assert sync(tmp_path, shared((1, 0)), *flags, "--recent", "2") == 0
    (target,) = tmp_path.rglob("*.xmp")
    assert ElementTree.parse(target).findtext(".//{*}Rating") == "5"
    assert not (tmp_path / AutoDeleteManifest.filename).exists()
    # With no manifest auto-delete cannot authorize a refresh of an existing file.
    assert sync(tmp_path, shared((1,)), *flags, "--recent", "1") == 0
    assert ElementTree.parse(target).findtext(".//{*}Rating") == "5"
    assert sync(tmp_path, shared((1,)), *flags) == 0
    assert ElementTree.parse(target).findtext(".//{*}Rating") is None


def distinct_masters(order: tuple[int, ...] = (1, 0)) -> list[PhotoAsset]:
    items = shared(order, page_size=len(order))
    for index, item in zip(order, items, strict=True):
        master = f"M{index}"
        item._master_record = dict(item._master_record, recordName=master)
        item._asset_record["fields"]["masterRef"]["value"]["recordName"] = master
    return items


@pytest.mark.parametrize("first", ["original", "new", "new-only"])
@pytest.mark.parametrize("edited", [False, True])
def test_new_master_inherits_tracked_hardlink_without_refresh(
    tmp_path: Path, first: str, edited: bool
) -> None:
    old, new = distinct_masters()
    flags = ("--library", "SharedSync-test", "--xmp-sidecar", "--auto-delete", "--prune-orphans")
    assert sync(tmp_path, [old], *flags) == 0
    (target,) = tmp_path.rglob("*.xmp")
    original = file_record(target)
    key = str(target.relative_to(tmp_path))
    peer = link_sidecar(target, False)
    if edited:
        peer.write_bytes(peer.read_bytes() + b"\n<!-- local edit -->")
    before = peer.read_bytes(), peer.stat().st_mtime_ns
    both = {"original": [old, new], "new": [new, old], "new-only": [new]}[first]
    for generation, items in enumerate((both, [new]), start=2):
        assert sync(tmp_path, items, *flags) == 0
        assert (peer.read_bytes(), peer.stat().st_mtime_ns) == before
        assert target.samefile(peer)
        manifest = json.loads((tmp_path / AutoDeleteManifest.filename).read_text())
        snapshot = json.loads((tmp_path / PruneSnapshot.filename).read_text())
        assert manifest["generation"] == generation
        assert manifest["files"]["M0"][key] == snapshot["files"]["M0"][key] == original


@pytest.mark.parametrize("reverse_ids", [False, True])
@pytest.mark.parametrize("restore", [False, True])
def test_linked_xmp_inherits_the_last_active_owners_fingerprint(
    tmp_path: Path, reverse_ids: bool, restore: bool
) -> None:
    old, active, newcomer = distinct_masters((0, 1, 2) if reverse_ids else (1, 0, 2))
    for item in (old, active):
        item._asset_record["fields"]["isFavorite"]["value"] = 0
    flags = ("--library", "SharedSync-test", "--xmp-sidecar", "--auto-delete", "--prune-orphans")
    assert sync(tmp_path, [old, active], *flags) == 0
    (target,) = tmp_path.rglob("*.xmp")
    original = target.read_bytes()
    active._asset_record["fields"]["isFavorite"]["value"] = 1
    assert sync(tmp_path, [active], *flags) == 0
    latest = file_record(target)
    assert target.read_bytes() != original
    peer = link_sidecar(target, False)
    if restore:
        peer.write_bytes(original)
    newcomer._asset_record["fields"]["captionEnc"] = {"type": "ENCRYPTED_BYTES", "value": "TmV3"}
    assert sync(tmp_path, [newcomer], *flags) == 0
    assert target.samefile(peer)
    for name in (AutoDeleteManifest.filename, PruneSnapshot.filename):
        state = json.loads((tmp_path / name).read_text())
        assert state["files"]["M2"][str(target.relative_to(tmp_path))] == latest
    peer.unlink()
    assert sync(tmp_path, [newcomer], *flags) == 0
    if restore:
        assert target.read_bytes() == original
    else:
        assert ElementTree.parse(target).findtext(".//{*}title") == "New"


@pytest.mark.parametrize("prune", [False, True])
def test_linked_xmp_with_two_conflicting_active_owners(
    tmp_path: Path, prune: bool, caplog: pytest.LogCaptureFixture
) -> None:
    hidden, visible, newcomer = distinct_masters((1, 0, 2))
    visible._asset_record["fields"]["isFavorite"]["value"] = 0
    flags = (
        "--library",
        "SharedSync-test",
        "--xmp-sidecar",
        "--auto-delete",
        *(("--prune-orphans",) if prune else ()),
    )
    assert sync(tmp_path, [hidden, visible], *flags) == 0
    (target,) = tmp_path.rglob("*.xmp")
    # A hidden owner still counts as active but misses the visible owner's refresh.
    visible._asset_record["fields"]["isFavorite"]["value"] = 1
    current = library(visible)
    current.hidden = album(hidden)
    assert sync(tmp_path, [visible], *flags, current=current) == 0
    peer = link_sidecar(target, False)
    before = target.read_bytes()
    key = str(target.relative_to(tmp_path))
    for generation in (3, 4):
        assert sync(tmp_path, [newcomer], *flags) == 0
        assert target.read_bytes() == before
        manifest = json.loads((tmp_path / AutoDeleteManifest.filename).read_text())
        assert manifest["generation"] == generation
        assert key not in manifest["files"]["M2"]
        if generation == 3:
            assert peer.samefile(target)
            peer.unlink()
    assert "conflicting saved XMP fingerprints" in caplog.text


@pytest.mark.parametrize("filtered", [False, True])
@pytest.mark.parametrize("linked", [False, True])
def test_render_failure_retains_the_new_owners_tracked_xmp(
    tmp_path: Path, filtered: bool, linked: bool
) -> None:
    old, new = distinct_masters()
    flags = ("--library", "SharedSync-test", "--xmp-sidecar", "--auto-delete", "--prune-orphans")
    assert sync(tmp_path, [old], *flags) == 0
    (target,) = tmp_path.rglob("*.xmp")
    original = file_record(target)
    if linked:
        peer = link_sidecar(target, False)
    new._asset_record["fields"]["keywordsEnc"] = {
        "type": "ENCRYPTED_BYTES",
        "value": base64.b64encode(b'<?xml version="1.0"?><plist><array>').decode("ascii"),
    }
    limit = ("--recent", "1") if filtered else ()
    assert sync(tmp_path, [new], *flags, *limit) == 0
    assert target.is_file() and file_record(target) == original
    if linked:
        assert target.samefile(peer)
    snapshot = json.loads((tmp_path / PruneSnapshot.filename).read_text())
    assert snapshot["files"]["M0"][str(target.relative_to(tmp_path))] == original


@pytest.mark.parametrize("baseline", ["--auto-delete", "--prune-orphans"])
@pytest.mark.parametrize("filtered", [False, True])
def test_linked_xmp_keeps_independent_cleanup_baselines(
    tmp_path: Path, baseline: str, filtered: bool
) -> None:
    old, new = distinct_masters()
    flags = ("--library", "SharedSync-test", "--xmp-sidecar")
    assert sync(tmp_path, [old], *flags, baseline) == 0
    (target,) = tmp_path.rglob("*.xmp")
    peer = link_sidecar(target, False)
    original = file_record(peer)
    manifest = tmp_path / AutoDeleteManifest.filename
    before = manifest.read_bytes() if manifest.exists() else None
    limit = ("--recent", "1") if filtered else ()
    assert sync(tmp_path, [new], *flags, "--auto-delete", "--prune-orphans", *limit) == 0
    assert target.samefile(peer) and file_record(peer) == original
    key = str(target.relative_to(tmp_path))
    snapshot = json.loads((tmp_path / PruneSnapshot.filename).read_text())
    tracked = snapshot["files"].get("M0", {}).get(key)
    assert tracked == (original if baseline == "--prune-orphans" else None)
    if filtered:
        assert (manifest.read_bytes() if manifest.exists() else None) == before
    else:
        assert json.loads(manifest.read_text())["files"]["M0"][key] == original


@pytest.mark.parametrize("cleanup", ["--auto-delete", "--prune-orphans"])
def test_distinct_masters_are_both_tracked(tmp_path: Path, cleanup: str) -> None:
    items = distinct_masters()
    assert sync(tmp_path, items, "--library", "SharedSync-test", "--xmp-sidecar", cleanup) == 0
    (target,) = tmp_path.rglob("*.xmp")
    state = AutoDeleteManifest.filename if cleanup == "--auto-delete" else PruneSnapshot.filename
    tracked = json.loads((tmp_path / state).read_text())["files"]
    key = str(target.relative_to(tmp_path))
    assert tracked["M0"][key] == tracked["M1"][key] == file_record(target)
    # Both owners must still refer to the final XMP after a metadata update.
    items[1]._asset_record["fields"]["isFavorite"]["value"] = 0
    assert (
        sync(tmp_path, items[::-1], "--library", "SharedSync-test", "--xmp-sidecar", cleanup) == 0
    )
    assert ElementTree.parse(target).findtext(".//{*}Rating") is None
    tracked = json.loads((tmp_path / state).read_text())["files"]
    assert tracked["M0"][key] == tracked["M1"][key] == file_record(target)


@pytest.mark.parametrize("field", ["keywordsEnc", "locationEnc"])
def test_malformed_plist_blocks_only_the_affected_delete(
    tmp_path: Path, field: str, caplog: pytest.LogCaptureFixture
) -> None:
    items = shared((0, 1))
    items[0]._asset_record["fields"][field] = {
        "type": "ENCRYPTED_BYTES",
        "value": base64.b64encode(b'<?xml version="1.0"?><plist><array>').decode("ascii"),
    }
    items[1]._asset_record["fields"]["assetDate"]["value"] += 86_400_000
    with mock.patch("icloudpd.base.delete_photo", return_value=True) as remove:
        assert sync(tmp_path, items, "--xmp-sidecar", "--keep-icloud-recent-days", "30") == 0
    remove.assert_called_once()
    assert remove.call_args.args[2] is items[1]
    assert caplog.text.count("Could not render XMP sidecar") == 1
    first, second = sorted(tmp_path.rglob("*.JPG"))
    assert not Path(str(first) + ".xmp").exists()
    assert Path(str(second) + ".xmp").is_file()


def test_unexpected_render_error_marks_path_as_failed(
    tmp_path: Path, caplog: pytest.LogCaptureFixture
) -> None:
    tracker = SidecarTracker(LOGGER, dry_run=False)
    path = str(tmp_path / "test.jpg")
    with mock.patch("icloudpd.xmp_sidecar.render_xmp", side_effect=RuntimeError("unexpected")):
        assert tracker.add(path, "M0", {"recordName": "A0"}, AssetVersionSize.ORIGINAL) is None
    assert "unexpected" in caplog.text
    assert not tracker.can_delete((path + ".xmp",))


def test_unexpected_error_outside_render_is_not_swallowed(tmp_path: Path) -> None:
    tracker = SidecarTracker(LOGGER, dry_run=False)
    with (
        mock.patch("icloudpd.xmp_sidecar.hashlib.sha256", side_effect=RuntimeError("unexpected")),
        pytest.raises(RuntimeError, match="unexpected"),
    ):
        tracker.add(
            str(tmp_path / "test.jpg"),
            "M0",
            shared((0,))[0]._asset_record,
            AssetVersionSize.ORIGINAL,
        )


@pytest.mark.parametrize("invalid", [0, 1])
def test_invalid_record_freezes_the_sidecar(tmp_path: Path, invalid: int) -> None:
    items = shared((2, 1, 0), 2)
    items[invalid]._asset_record.pop("recordName")
    assert sync(tmp_path, items, "--xmp-sidecar-only") == 0
    if invalid == 0:
        assert not list(tmp_path.rglob("*.xmp"))
    else:
        # A2 was already written. Neither the invalid record nor A0 can replace it.
        (target,) = tmp_path.rglob("*.xmp")
        assert ElementTree.parse(target).findtext(".//{*}Rating") is None
