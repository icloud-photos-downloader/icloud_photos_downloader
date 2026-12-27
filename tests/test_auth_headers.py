from unittest import TestCase, mock

from pyicloud_ipd.base import PyiCloudService


class AuthHeadersTestCase(TestCase):
    def test_frame_id_is_sent_with_the_oauth_state(self) -> None:
        # Apple answers signin/init with 503 when X-Apple-Frame-Id is missing (#1557)
        service = mock.Mock(spec=PyiCloudService)
        service.client_id = "auth-0b3e2c1a-0000-4000-8000-000000000000"
        service.domain = "com"
        service.session_data = {}
        headers = PyiCloudService._get_auth_headers(service)
        self.assertEqual(headers["X-Apple-Frame-Id"], service.client_id)
        self.assertEqual(headers["X-Apple-OAuth-State"], service.client_id)

    def test_frame_id_is_kept_with_overrides(self) -> None:
        service = mock.Mock(spec=PyiCloudService)
        service.client_id = "auth-0b3e2c1a-0000-4000-8000-000000000000"
        service.domain = "cn"
        service.session_data = {"scnt": "s", "session_id": "i"}
        headers = PyiCloudService._get_auth_headers(service, {"Accept": "application/json"})
        self.assertEqual(headers["X-Apple-Frame-Id"], service.client_id)
        self.assertEqual(headers["Accept"], "application/json")
