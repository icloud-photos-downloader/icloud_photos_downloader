"""Assets that share one CPLMaster (e.g. created with Photos' "Duplicate") must each be yielded exactly once.

The fake server below follows what iCloud returns for CPLAssetAndMasterByAssetDate queries: a page holds up to
page_size CPLAsset records starting at startRank (which counts assets), plus each referenced CPLMaster once.
"""

from typing import Any, Dict, List
from unittest import TestCase

from pyicloud_ipd.services.photos import PhotoAlbum


def make_library(n_assets: int, shared: Dict[int, int]) -> List[Dict[str, Any]]:
    """n_assets assets in rank order; shared maps asset index -> index of the asset whose master it reuses"""
    assets = []
    for i in range(n_assets):
        master = f"M{shared.get(i, i)}"
        assets.append(
            {
                "recordType": "CPLAsset",
                "recordName": f"A{i}",
                "fields": {"masterRef": {"value": {"recordName": master}}},
            }
        )
    return assets


class FakeResponse:
    def __init__(self, payload: Dict[str, Any]) -> None:
        self.payload = payload

    def json(self) -> Dict[str, Any]:
        return self.payload


class FakeAlbum(PhotoAlbum):
    def __init__(
        self, assets: List[Dict[str, Any]], page_size: int, masters_once: bool = False
    ) -> None:
        self.assets = assets
        # the count iCloud gives before the listing
        self.last_count = len(assets)
        self.page_size = page_size
        self.offset = 0
        self.requests = 0
        # return each master only on the first page that references it, so an asset on a
        # later page that shares it depends on the master from the previous page
        self.masters_once = masters_once
        self.returned_masters: set[str] = set()

    def photos_request(self) -> Any:
        self.requests += 1
        page = self.assets[self.offset : self.offset + self.page_size]
        masters: List[Dict[str, Any]] = []
        seen = set()
        for a in page:
            m = a["fields"]["masterRef"]["value"]["recordName"]
            if m not in seen and not (self.masters_once and m in self.returned_masters):
                seen.add(m)
                self.returned_masters.add(m)
                masters.append({"recordType": "CPLMaster", "recordName": m, "fields": {}})
        return FakeResponse({"records": masters + page})


class SharedMasterAssetsTestCase(TestCase):
    def yielded(
        self, n: int, shared: Dict[int, int], page_size: int, masters_once: bool = False
    ) -> List[str]:
        album = FakeAlbum(make_library(n, shared), page_size, masters_once)
        return [p._asset_record["recordName"] for p in album.photos]

    def test_no_shared_masters(self) -> None:
        got = self.yielded(25, {}, 10)
        self.assertEqual(got, [f"A{i}" for i in range(25)])

    def test_shared_master_inside_page(self) -> None:
        got = self.yielded(25, {4: 3, 12: 11}, 10)
        self.assertEqual(got, [f"A{i}" for i in range(25)])

    def test_shared_master_across_page_boundary(self) -> None:
        # A10 starts page 2 but its master (M9) was returned only on page 1 (#1493)
        got = self.yielded(25, {10: 9}, 10, masters_once=True)
        self.assertEqual(got, [f"A{i}" for i in range(25)])

    def test_missing_master_is_skipped(self) -> None:
        album = FakeAlbum(make_library(25, {}), 10)
        original_request = album.photos_request

        def request_without_m7() -> Any:
            response = original_request()
            records = response.payload["records"]
            response.payload["records"] = [r for r in records if r["recordName"] != "M7"]
            return response

        album.photos_request = request_without_m7  # type: ignore[method-assign]
        with self.assertLogs("pyicloud_ipd.services.photos", level="WARNING") as logs:
            got = [p._asset_record["recordName"] for p in album.photos]
        self.assertEqual(got, [f"A{i}" for i in range(25) if i != 7])
        self.assertIn("Skipping asset A7: its master record M7 was not returned", logs.output[0])

    def test_three_assets_one_master(self) -> None:
        got = self.yielded(30, {5: 4, 6: 4, 20: 19}, 10)
        self.assertEqual(got, [f"A{i}" for i in range(30)])
        self.assertEqual(len(set(got)), 30)


class PageWithoutAssetsTestCase(TestCase):
    def test_log_says_what_the_last_page_held(self) -> None:
        # the listing stops at a page without CPLAsset records; the log says what that page held,
        # with record types only (#1562)
        class Album(FakeAlbum):
            def photos_request(self) -> Any:
                if self.offset < 2:
                    return super().photos_request()
                return FakeResponse(
                    {
                        "records": [
                            {"recordType": "CPLMaster", "recordName": "M9", "fields": {}},
                            {"recordType": "CPLMaster", "recordName": "M8", "fields": {}},
                        ]
                    }
                )

        album = Album(make_library(5, {}), page_size=2)
        with self.assertLogs("pyicloud_ipd.services.photos", level="DEBUG") as logs:
            got = [p._asset_record["recordName"] for p in album.photos]
        self.assertEqual(["A0", "A1"], got)
        self.assertEqual(
            [
                "Listing at position 2 returned no assets: 2 records (CPLMaster: 2)",
                # the look at the last counted position finds no asset either, so it ends there
                "Listing at position 4 returned no assets: 2 records (CPLMaster: 2)",
            ],
            [record.getMessage() for record in logs.records],
        )
