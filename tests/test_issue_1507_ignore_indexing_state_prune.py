"""Test for issue #1507: `--ignore-indexing-state` combined with `--prune-orphans`

https://github.com/icloud-photos-downloader/icloud_photos_downloader/issues/1507
"""

import logging
from pathlib import Path
from unittest import TestCase, mock

from icloudpd.prune import PruneSnapshot
from tests.helpers import run_main
from tests.test_prune import downloader_for, library, photo, run_shared_download


class Issue1507CliTest(TestCase):
    USER = ["-d", "/tmp", "--username", "user@example.com"]

    def test_allows_prune_orphans_with_ignore_indexing_state(self) -> None:
        with mock.patch("icloudpd.cli.run_with_configs", return_value=0) as run_with_configs:
            result = run_main(
                [
                    *self.USER,
                    "--ignore-indexing-state",
                    "--prune-orphans",
                    "--library",
                    "SharedSync-test",
                    "--dry-run",
                ]
            )
        self.assertEqual(result.exit_code, 0, result.output)
        run_with_configs.assert_called_once()
        config = run_with_configs.call_args.args[1][0]
        self.assertTrue(config.ignore_indexing_state)
        self.assertTrue(config.prune_orphans)


def test_skips_pruning_with_warning_when_running(tmp_path: Path) -> None:
    download = downloader_for(tmp_path)
    assert run_shared_download(tmp_path, library(photo("removed"), photo("kept")), download) == 0
    assert (tmp_path / "removed.JPG").exists()

    running_library = library(photo("kept"), photo("new"))
    running_library.indexing_state_ignored = True
    running_library.indexing_check_failed_on_missing_index = False

    with mock.patch.object(logging.getLogger("icloudpd-prune-test"), "warning") as warn_mock:
        exit_code = run_shared_download(
            tmp_path,
            running_library,
            download,
            extra=["--ignore-indexing-state"],
        )

    assert exit_code == 0
    warn_messages = [call.args[0] for call in warn_mock.call_args_list]
    assert "Skipping orphan pruning: iCloud is still indexing the library" in warn_messages
    assert (tmp_path / "removed.JPG").exists()
    assert (tmp_path / "new.JPG").exists()
    assert not (tmp_path / PruneSnapshot.quarantine).exists()


def test_runs_pruning_when_failed_on_missing_index(tmp_path: Path) -> None:
    download = downloader_for(tmp_path)
    assert run_shared_download(tmp_path, library(photo("removed"), photo("kept")), download) == 0
    assert (tmp_path / "removed.JPG").exists()

    missing_index_library = library(photo("kept"), photo("new"))
    missing_index_library.indexing_state_ignored = True
    missing_index_library.indexing_check_failed_on_missing_index = True

    with mock.patch.object(logging.getLogger("icloudpd-prune-test"), "warning") as warn_mock:
        exit_code = run_shared_download(
            tmp_path,
            missing_index_library,
            download,
            extra=["--ignore-indexing-state"],
        )

    assert exit_code == 0
    warn_messages = [call.args[0] for call in warn_mock.call_args_list]
    assert "Skipping orphan pruning: iCloud is still indexing the library" not in warn_messages
    assert not (tmp_path / "removed.JPG").exists()
    assert (tmp_path / "new.JPG").exists()
    assert list((tmp_path / PruneSnapshot.quarantine).glob("*/removed.JPG"))


def test_later_normal_run_prunes_against_unchanged_baseline(tmp_path: Path) -> None:
    download = downloader_for(tmp_path)
    assert run_shared_download(tmp_path, library(photo("removed"), photo("kept")), download) == 0
    snapshot_path = tmp_path / PruneSnapshot.filename
    before = snapshot_path.read_bytes()

    running_library = library(photo("kept"), photo("new"))
    running_library.indexing_state_ignored = True
    running_library.indexing_check_failed_on_missing_index = False
    assert (
        run_shared_download(
            tmp_path,
            running_library,
            download,
            extra=["--ignore-indexing-state"],
        )
        == 0
    )
    assert snapshot_path.read_bytes() == before
    assert (tmp_path / "removed.JPG").exists()
    assert (tmp_path / "new.JPG").exists()
    assert not (tmp_path / PruneSnapshot.quarantine).exists()

    assert run_shared_download(tmp_path, library(photo("kept"), photo("new")), download) == 0
    assert not (tmp_path / "removed.JPG").exists()
    assert (tmp_path / "kept.JPG").exists()
    assert (tmp_path / "new.JPG").exists()
    assert list((tmp_path / PruneSnapshot.quarantine).glob("*/removed.JPG"))
