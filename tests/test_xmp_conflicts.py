"""Exercise XMP collisions after the final filename is resolved (#1569)."""

import io
import json
import logging
from collections.abc import Iterator
from pathlib import Path
from unittest import mock
from xml.etree import ElementTree

import pytest
from requests import Response

from icloudpd.autodelete_manifest import AutoDeleteManifest
from icloudpd.base import _process_all_users_once
from icloudpd.cli import parse
from icloudpd.prune import PruneSnapshot, file_record
from icloudpd.status import StatusExchange
from icloudpd.xmp_sidecar import generate_xmp_file
from pyicloud_ipd.file_match import FileMatchPolicy
from pyicloud_ipd.services.photos import PhotoAsset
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


def sync(directory: Path, items: list[PhotoAsset], *flags: str) -> int:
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
    if users[0].prune_orphans:
        current.library_type = "shared"
    client.photos.private_libraries = {users[0].library: current}
    with mock.patch("icloudpd.base.authenticator", return_value=client):
        return _process_all_users_once(global_config, users, LOGGER, StatusExchange())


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
    # Keep even an icloudpd-authored sidecar with the other entry's rating.
    existing = target.read_bytes().replace(b"<xmp:Rating>5</xmp:Rating>", b"")
    target.write_bytes(existing)
    before = target.stat().st_mtime_ns
    caplog.clear()
    assert sync(tmp_path, shared(order[::-1], 2), *flags) == 0
    assert caplog.text.count("Conflicting XMP") == 1
    assert target.read_bytes() == existing and target.stat().st_mtime_ns == before


def test_identical_and_repeated_entries_write_once(
    tmp_path: Path, caplog: pytest.LogCaptureFixture
) -> None:
    items = shared((1, 2))
    with mock.patch("icloudpd.base.generate_xmp_file", wraps=generate_xmp_file) as writer:
        assert sync(tmp_path, [*items, items[0]], "--xmp-sidecar") == 0
        writer.assert_called_once()
    assert "Conflicting XMP" not in caplog.text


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
    target.write_bytes(target.read_bytes() + b"\n<!-- local edit -->")
    assert sync(tmp_path, shared((0, 1)), *flags) == 0
    assert target.read_bytes().endswith(b"<!-- local edit -->")
    assert json.loads((tmp_path / state).read_text())["files"]["M0"][key] == recorded


def test_filtered_auto_delete_and_later_unambiguous_run(tmp_path: Path) -> None:
    flags = ("--xmp-sidecar", "--auto-delete")
    assert sync(tmp_path, shared((1, 0)), *flags, "--recent", "2") == 0
    (target,) = tmp_path.rglob("*.xmp")
    assert ElementTree.parse(target).findtext(".//{*}Rating") == "5"
    assert not (tmp_path / AutoDeleteManifest.filename).exists()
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


def test_invalid_record_never_overwrites_a_candidate(tmp_path: Path) -> None:
    items = shared((0, 1, 2), 2)
    items[1]._asset_record.pop("recordName")
    assert sync(tmp_path, items, "--xmp-sidecar-only") == 0
    assert not list(tmp_path.rglob("*.xmp"))
