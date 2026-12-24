"""The count and the progress of a run with more than one --album"""

import re
import tempfile
from typing import Any, Generator, List, Tuple
from unittest import TestCase, mock

from icloudpd.base import run_with_configs
from icloudpd.cli import parse
from icloudpd.status import StatusExchange
from pyicloud_ipd.services.photos import PhotoAsset


def _photo(name: str) -> PhotoAsset:
    return PhotoAsset(
        {
            "recordName": name,
            "fields": {
                "filenameEnc": {"type": "STRING", "value": name},
                "itemType": {"value": "public.jpeg"},
            },
        },
        {"recordName": name, "fields": {"assetDate": {"value": 1533021744816}}},
    )


class AlbumProgressTestCase(TestCase):
    def _run(self, sizes: List[int], extra: List[str]) -> Tuple[List[str], List[str]]:
        """The counts in the log, and the progress when each album ends, for albums of these sizes"""
        exchange = StatusExchange()
        finished: List[str] = []

        def album(size: int) -> mock.MagicMock:
            def photos() -> Generator[PhotoAsset, None, None]:
                progress = exchange.get_progress()
                for number in range(size):
                    yield _photo(f"IMG_{number}.JPG")
                finished.append(
                    f"{progress.photos_counter}/{progress.photos_count} {progress.photos_percent}%"
                )

            result = mock.MagicMock()
            result.__len__.return_value = size
            result.__iter__.side_effect = photos
            return result

        library = mock.MagicMock()
        library.albums = {f"Album{index}": album(size) for index, size in enumerate(sizes)}
        library.all = album(sum(sizes))
        icloud = mock.MagicMock()
        icloud.photos.private_libraries = {"PrimarySync": library}

        def authenticator(*_: Any, **__: Any) -> mock.MagicMock:
            return icloud

        with (
            tempfile.TemporaryDirectory() as directory,
            mock.patch("icloudpd.base.authenticator", authenticator),
            mock.patch("icloudpd.base.StatusExchange", return_value=exchange),
            self.assertLogs("icloudpd", level="INFO") as logs,
        ):
            # nothing has to be downloaded to count the photos
            arguments = ["-d", directory, "-u", "u1", "--no-progress-bar", "--log-level", "info"]
            arguments += ["--exclude-filename", "*"]
            self.assertEqual(run_with_configs(*parse([*arguments, *extra])), 0)
        counts = [
            match.group(1)
            for record in logs.records
            if (match := re.match(r"Downloading (.+) original", record.getMessage()))
        ]
        return counts, finished

    def test_each_album_has_its_own_count(self) -> None:
        counts, finished = self._run([3, 0, 2], ["-a", "Album0", "-a", "Album1", "-a", "Album2"])
        self.assertEqual(counts, ["3", "0", "2"])
        self.assertEqual(finished, ["3/3 100%", "0/0 0%", "2/2 100%"])

    def test_whole_library_has_one_count(self) -> None:
        counts, finished = self._run([3, 2], [])
        self.assertEqual(counts, ["5"])
        self.assertEqual(finished, ["5/5 100%"])
