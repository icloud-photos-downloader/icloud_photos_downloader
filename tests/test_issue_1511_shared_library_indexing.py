"""Test for issue #1511: shared-library runs must not be gated by PrimarySync indexing state.

https://github.com/icloud-photos-downloader/icloud_photos_downloader/issues/1511
"""

import json
import tempfile
from typing import Any, Dict, List, Set, cast
from unittest import TestCase, mock

from pyicloud_ipd.base import PyiCloudService
from pyicloud_ipd.exceptions import PyiCloudServiceNotActivatedException
from pyicloud_ipd.services.photos import PhotosService
from tests.helpers import run_main

ROOT = "https://example.com"


def zone(name: str) -> Dict[str, Any]:
    return {"zoneName": name, "ownerRecordName": "_owner", "zoneType": "REGULAR_CUSTOM_ZONE"}


def indexing_state(state: str) -> Dict[str, Any]:
    return {
        "records": [
            {
                "recordType": "CheckIndexingState",
                "fields": {"state": {"value": state, "type": "STRING"}},
            }
        ]
    }


def make_fake_icloud(
    private_zones: List[Dict[str, Any]],
    shared_zones: List[Dict[str, Any]],
    indexing_zones: List[str],
    albums: List[Dict[str, Any]] | None = None,
    *,
    ignore_indexing_state: bool = False,
    missing_zones: Set[str] | None = None,
) -> tuple[PyiCloudService, List[tuple[str, str]]]:
    """Build a PyiCloudService backed by a mock session recording CheckIndexingState calls."""
    recorded_checks: List[tuple[str, str]] = []
    missing = missing_zones or set()

    def post(url: str, data: str = "", **_: Any) -> Any:
        if url.endswith("/private/zones/list"):
            return mock.MagicMock(**{"json.return_value": {"zones": private_zones}})
        if url.endswith("/shared/zones/list"):
            return mock.MagicMock(**{"json.return_value": {"zones": shared_zones}})
        if "/internal/records/query/batch" in url:
            return mock.MagicMock(
                **{
                    "json.return_value": {
                        "batch": [{"records": [{"fields": {"itemCount": {"value": 0}}}]}]
                    }
                }
            )

        payload = json.loads(data) if data else {}
        record_type = payload.get("query", {}).get("recordType")
        if record_type == "CheckIndexingState":
            zone_name = payload["zoneID"]["zoneName"]
            recorded_checks.append((url, zone_name))
            if zone_name in missing:
                raise PyiCloudServiceNotActivatedException(
                    "Apple iCloud setup is not complete", "ZONE_NOT_FOUND"
                )
            state = "RUNNING" if zone_name in indexing_zones else "FINISHED"
            return mock.MagicMock(**{"json.return_value": indexing_state(state)})
        if record_type == "CPLAlbumByPositionLive":
            return mock.MagicMock(**{"json.return_value": {"records": albums or []}})
        return mock.MagicMock(**{"json.return_value": {"records": []}})

    service = object.__new__(PyiCloudService)
    service.apple_id = "user@example.com"
    service.ignore_indexing_state = ignore_indexing_state
    service._photos = None
    service._webservices = {"ckdatabasews": {"url": ROOT}}
    service.params = {"clientId": "test-client"}
    service.session = mock.MagicMock()
    service.session.post.side_effect = post
    return service, recorded_checks


class Issue1511SharedLibraryIndexingTest(TestCase):
    @mock.patch("pyicloud_ipd.services.photos.time.sleep")
    def test_owner_shared_library_runs_while_primary_is_indexing(
        self, _sleep: mock.MagicMock
    ) -> None:
        icloud, checks = make_fake_icloud(
            private_zones=[
                {"zoneID": zone("PrimarySync")},
                {"zoneID": zone("SharedSync-1234")},
                {"zoneID": zone("SharedSync-other")},
            ],
            shared_zones=[],
            indexing_zones=["PrimarySync", "SharedSync-other"],
        )

        with mock.patch("icloudpd.base.authenticator", return_value=icloud):
            result = run_main(
                [
                    "--username",
                    "user@example.com",
                    "--password",
                    "password1",
                    "--library",
                    "SharedSync-1234",
                    "--list-albums",
                    "--no-progress-bar",
                ]
            )

        self.assertEqual(result.exit_code, 0, result.output)
        checked_zones = [zone_name for _, zone_name in checks]
        self.assertEqual(checked_zones, ["SharedSync-1234"])

    @mock.patch("pyicloud_ipd.services.photos.time.sleep")
    def test_invited_shared_library_runs_while_primary_is_indexing(
        self, _sleep: mock.MagicMock
    ) -> None:
        icloud, checks = make_fake_icloud(
            private_zones=[{"zoneID": zone("PrimarySync")}],
            shared_zones=[{"zoneID": zone("SharedSync-invite")}],
            indexing_zones=["PrimarySync"],
        )

        with mock.patch("icloudpd.base.authenticator", return_value=icloud):
            result = run_main(
                [
                    "--username",
                    "user@example.com",
                    "--password",
                    "password1",
                    "--library",
                    "SharedSync-invite",
                    "--list-albums",
                    "--no-progress-bar",
                ]
            )

        self.assertEqual(result.exit_code, 0, result.output)
        checked_zones = [zone_name for _, zone_name in checks]
        self.assertEqual(checked_zones, ["SharedSync-invite"])

    @mock.patch("pyicloud_ipd.services.photos.time.sleep")
    def test_list_libraries_skips_indexing_checks(self, _sleep: mock.MagicMock) -> None:
        icloud, checks = make_fake_icloud(
            private_zones=[{"zoneID": zone("PrimarySync")}, {"zoneID": zone("SharedSync-1234")}],
            shared_zones=[{"zoneID": zone("SharedSync-invite")}],
            indexing_zones=["PrimarySync", "SharedSync-1234"],
        )

        with mock.patch("icloudpd.base.authenticator", return_value=icloud):
            result = run_main(
                [
                    "--username",
                    "user@example.com",
                    "--password",
                    "password1",
                    "--list-libraries",
                    "--no-progress-bar",
                ]
            )

        self.assertEqual(result.exit_code, 0, result.output)
        self.assertEqual(checks, [])
        self.assertFalse(
            any(
                "CheckIndexingState" in str(call)
                for call in cast(mock.MagicMock, icloud.session.post).call_args_list
            ),
            "--list-libraries must not send any CheckIndexingState request",
        )
        lines = result.output.splitlines()
        self.assertIn("PrimarySync", lines)
        self.assertIn("SharedSync-1234", lines)
        self.assertIn("SharedSync-invite", lines)

    @mock.patch("pyicloud_ipd.services.photos.time.sleep")
    def test_indexing_error_names_failing_shared_library(self, _sleep: mock.MagicMock) -> None:
        icloud, checks = make_fake_icloud(
            private_zones=[{"zoneID": zone("PrimarySync")}, {"zoneID": zone("SharedSync-1234")}],
            shared_zones=[],
            indexing_zones=["SharedSync-1234"],
        )

        with mock.patch("icloudpd.base.authenticator", return_value=icloud):
            result = run_main(
                [
                    "--username",
                    "user@example.com",
                    "--password",
                    "password1",
                    "--library",
                    "SharedSync-1234",
                    "--list-albums",
                    "--no-progress-bar",
                ]
            )

        self.assertEqual(result.exit_code, 1)
        self.assertIn("SharedSync-1234", result.output)
        self.assertIn("has not finished indexing yet", result.output)
        checked_zones = {zone_name for _, zone_name in checks}
        self.assertEqual(checked_zones, {"SharedSync-1234"})

    @mock.patch("pyicloud_ipd.services.photos.time.sleep")
    def test_direct_photos_service_still_checks_primary_by_default(
        self, _sleep: mock.MagicMock
    ) -> None:
        icloud, _ = make_fake_icloud(
            private_zones=[{"zoneID": zone("PrimarySync")}],
            shared_zones=[],
            indexing_zones=["PrimarySync"],
        )

        with self.assertRaises(PyiCloudServiceNotActivatedException) as raised:
            PhotosService(ROOT, icloud.session, {})

        self.assertIn("PrimarySync", str(raised.exception))
        self.assertIn("has not finished indexing yet", str(raised.exception))

    @mock.patch("pyicloud_ipd.services.photos.time.sleep")
    def test_default_run_checks_primary_and_names_it_when_running(
        self, _sleep: mock.MagicMock
    ) -> None:
        icloud, checks = make_fake_icloud(
            private_zones=[{"zoneID": zone("PrimarySync")}, {"zoneID": zone("SharedSync-1234")}],
            shared_zones=[],
            indexing_zones=["PrimarySync"],
        )

        with mock.patch("icloudpd.base.authenticator", return_value=icloud):
            result = run_main(
                [
                    "--username",
                    "user@example.com",
                    "--password",
                    "password1",
                    "--list-albums",
                    "--no-progress-bar",
                ]
            )

        self.assertEqual(result.exit_code, 1)
        self.assertIn("PrimarySync", result.output)
        self.assertIn("has not finished indexing yet", result.output)
        checked_zones = {zone_name for _, zone_name in checks}
        self.assertEqual(checked_zones, {"PrimarySync"})

    @mock.patch("pyicloud_ipd.services.photos.time.sleep")
    def test_default_run_ignore_indexing_state_reports_incomplete_end_of_run(
        self, _sleep: mock.MagicMock
    ) -> None:
        icloud, checks = make_fake_icloud(
            private_zones=[{"zoneID": zone("PrimarySync")}],
            shared_zones=[],
            indexing_zones=["PrimarySync"],
            ignore_indexing_state=True,
        )

        with (
            tempfile.TemporaryDirectory() as directory,
            mock.patch("icloudpd.base.authenticator", return_value=icloud),
        ):
            result = run_main(
                [
                    "--username",
                    "user@example.com",
                    "--password",
                    "password1",
                    "--directory",
                    directory,
                    "--recent",
                    "0",
                    "--ignore-indexing-state",
                    "--no-progress-bar",
                ]
            )

        self.assertEqual(result.exit_code, 0, result.output)
        self.assertEqual({zone_name for _, zone_name in checks}, {"PrimarySync"})
        self.assertIn(
            "All photos and videos that iCloud listed have been downloaded, but the listing "
            "may be incomplete",
            result.output,
        )
        self.assertNotIn("All photos and videos have been downloaded", result.output)

    @mock.patch("pyicloud_ipd.services.photos.time.sleep")
    def test_default_run_resolves_moved_primary_zone_on_deferred_path(
        self, _sleep: mock.MagicMock
    ) -> None:
        icloud, checks = make_fake_icloud(
            private_zones=[{"zoneID": zone("PrimarySync1")}],
            shared_zones=[],
            indexing_zones=[],
            missing_zones={"PrimarySync"},
        )

        with mock.patch("icloudpd.base.authenticator", return_value=icloud):
            result = run_main(
                [
                    "--username",
                    "user@example.com",
                    "--password",
                    "password1",
                    "--list-albums",
                    "--no-progress-bar",
                ]
            )

        self.assertEqual(result.exit_code, 0, result.output)
        self.assertEqual([zone_name for _, zone_name in checks], ["PrimarySync", "PrimarySync1"])

    @mock.patch("pyicloud_ipd.services.photos.time.sleep")
    def test_shared_library_ignore_indexing_state_reports_incomplete_end_of_run(
        self, _sleep: mock.MagicMock
    ) -> None:
        icloud, checks = make_fake_icloud(
            private_zones=[{"zoneID": zone("PrimarySync")}, {"zoneID": zone("SharedSync-1234")}],
            shared_zones=[],
            indexing_zones=["SharedSync-1234"],
            ignore_indexing_state=True,
        )

        with (
            tempfile.TemporaryDirectory() as directory,
            mock.patch("icloudpd.base.authenticator", return_value=icloud),
        ):
            result = run_main(
                [
                    "--username",
                    "user@example.com",
                    "--password",
                    "password1",
                    "--directory",
                    directory,
                    "--library",
                    "SharedSync-1234",
                    "--recent",
                    "0",
                    "--ignore-indexing-state",
                    "--no-progress-bar",
                ]
            )

        self.assertEqual(result.exit_code, 0, result.output)
        self.assertEqual({zone_name for _, zone_name in checks}, {"SharedSync-1234"})
        self.assertIn(
            "All photos and videos that iCloud listed have been downloaded, but the listing "
            "may be incomplete",
            result.output,
        )
        self.assertNotIn("All photos and videos have been downloaded", result.output)
