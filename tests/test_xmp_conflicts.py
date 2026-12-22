"""Exercise XMP collisions after the final filename is resolved (#1569)."""

import base64
import io
import json
import logging
from collections.abc import Iterator
from pathlib import Path
from unittest import mock
from xml.etree import ElementTree

import pytest
from requests import Response

from foundation import version_info
from icloudpd.autodelete_manifest import AutoDeleteManifest
from icloudpd.base import _process_all_users_once
from icloudpd.cli import parse
from icloudpd.prune import PruneSnapshot, file_record
from icloudpd.status import StatusExchange
from icloudpd.xmp_sidecar import SidecarTracker, generate_xmp_file
from pyicloud_ipd.file_match import FileMatchPolicy
from pyicloud_ipd.services.photos import PhotoAsset
from pyicloud_ipd.version_size import AssetVersionSize
from tests.test_autodelete_integration import library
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


@pytest.mark.parametrize("kind", ["hardlink", "foreign-hardlink", "symlink", "dangling"])
@pytest.mark.parametrize(
    "delete", [("--delete-after-download",), ("--keep-icloud-recent-days", "30")]
)
def test_linked_sidecar_is_preserved_without_blocking_icloud_delete(
    tmp_path: Path, kind: str, delete: tuple[str, ...]
) -> None:
    assert sync(tmp_path, shared((1,)), "--xmp-sidecar-only") == 0
    (target,) = tmp_path.rglob("*.xmp")
    backup = target.rename(tmp_path / "backup")
    if kind == "foreign-hardlink":
        backup.write_bytes(backup.read_bytes().replace(b"icloudpd ", b"editor "))
    if kind in ("symlink", "dangling"):
        target.symlink_to(backup if kind == "symlink" else tmp_path / "missing")
    else:
        target.hardlink_to(backup)
    before = backup.read_bytes(), backup.stat().st_mtime_ns, target.lstat().st_ino
    with mock.patch("icloudpd.base.delete_photo", return_value=True) as remove:
        assert sync(tmp_path, shared((0,)), "--xmp-sidecar", *delete) == 0
    remove.assert_called_once()
    assert (backup.read_bytes(), backup.stat().st_mtime_ns, target.lstat().st_ino) == before
    if kind == "dangling":
        assert target.is_symlink() and not target.exists()
    else:
        assert target.samefile(backup)


@pytest.mark.parametrize("symlink", [False, True])
def test_direct_writer_preserves_linked_sidecar(tmp_path: Path, symlink: bool) -> None:
    media = str(tmp_path / "test.jpg")
    target = Path(media + ".xmp")
    backup = tmp_path / "backup"
    backup.touch()
    if symlink:
        target.symlink_to(backup)
    else:
        target.hardlink_to(backup)
    record = shared((0,))[0]._asset_record
    assert generate_xmp_file(LOGGER, media, record, False, AssetVersionSize.ORIGINAL) is None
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


@pytest.mark.parametrize("kind", ["linked", "other-tool", "invalid"])
def test_refresh_does_not_replace_an_unsafe_or_foreign_xmp(tmp_path: Path, kind: str) -> None:
    assert sync(tmp_path, shared((1,)), "--xmp-sidecar-only") == 0
    (target,) = tmp_path.rglob("*.xmp")
    if kind == "linked":
        (tmp_path / "second-name").hardlink_to(target)
    elif kind == "other-tool":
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


def test_existing_xmp_is_refreshed_before_the_next_page(tmp_path: Path) -> None:
    assert sync(tmp_path, shared((0,)), "--xmp-sidecar") == 0
    (target,) = tmp_path.rglob("*.xmp")
    items = shared((1, 0))

    def second_page() -> Iterator[PhotoAsset]:
        yield items[0]
        assert ElementTree.parse(target).findtext(".//{*}Rating") is None
        yield items[1]

    assert sync(tmp_path, items, "--xmp-sidecar", listing=second_page()) == 0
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


@pytest.mark.parametrize("cleanup", ["--auto-delete", "--prune-orphans"])
def test_distinct_masters_are_both_tracked(tmp_path: Path, cleanup: str) -> None:
    items = shared((1, 0))
    items[0]._master_record = dict(items[0]._master_record, recordName="M1")
    items[0]._asset_record["fields"]["masterRef"]["value"]["recordName"] = "M1"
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
