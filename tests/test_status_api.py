import logging
import os
import tempfile
from typing import Any, Tuple
from unittest import TestCase, mock

from icloudpd.activity import ActivityLog
from icloudpd.base import (
    MAX_WEBUI_ERROR_LENGTH,
    _run_pass,
    run_with_configs,
    show_failed_run_in_webui,
    update_auth_error_in_webui,
)
from icloudpd.cli import parse
from icloudpd.server import create_app
from icloudpd.status import Status, StatusExchange
from tests.helpers import path_from_project_root, run_icloudpd_test


def make_client(api: bool, with_config: bool = True) -> Tuple[StatusExchange, Any]:
    exchange = StatusExchange()
    if with_config:
        global_config, _ = parse((["--webui-api"] if api else []) + ["-d", "/x", "-u", "a@b.c"])
        exchange.set_global_config(global_config)
    return exchange, create_app(logging.getLogger("test"), exchange).test_client()


class FreshActivityLogTestCase(TestCase):
    """Every test gets its own activity log (the module level one is shared, so tests would depend on order)."""

    def setUp(self) -> None:
        self.activity_log = ActivityLog(enabled=False)
        for target in ("icloudpd.server.activity_log", "icloudpd.base.activity_log"):
            patcher = mock.patch(target, self.activity_log)
            patcher.start()
            self.addCleanup(patcher.stop)


class WebuiApiOptionTestCase(TestCase):
    def test_off_by_default(self) -> None:
        global_config, _ = parse(["-d", "/x", "-u", "a@b.c"])
        self.assertFalse(global_config.webui_api)

    def test_option_is_parsed(self) -> None:
        global_config, _ = parse(["--webui-api", "-d", "/x", "-u", "a@b.c"])
        self.assertTrue(global_config.webui_api)


class StatusApiTestCase(FreshActivityLogTestCase):
    def test_endpoints_do_not_exist_without_the_option(self) -> None:
        _, client = make_client(api=False)
        self.assertEqual(client.get("/api/status").status_code, 404)
        self.assertEqual(client.get("/api/activity").status_code, 404)

    def test_endpoints_do_not_exist_before_the_configuration_is_known(self) -> None:
        _, client = make_client(api=True, with_config=False)
        self.assertEqual(client.get("/api/status").status_code, 404)

    def test_the_web_ui_pages_are_not_affected(self) -> None:
        _, client = make_client(api=False)
        self.assertEqual(client.post("/resume").status_code, 200)

    def test_idle(self) -> None:
        _, client = make_client(api=True)
        answer = client.get("/api/status").get_json()
        self.assertEqual(answer["state"], "idle")
        self.assertEqual(answer["status"], "no_input_needed")
        self.assertEqual(
            set(answer["progress"]),
            {"photos_count", "photos_counter", "photos_percent", "last_message", "waiting_seconds"},
        )

    def test_syncing_reports_the_progress(self) -> None:
        exchange, client = make_client(api=True)
        progress = exchange.get_progress()
        progress.running = True
        progress.photos_count = 40
        progress.photos_counter = 10
        answer = client.get("/api/status").get_json()
        self.assertEqual(answer["state"], "syncing")
        self.assertEqual(answer["progress"]["photos_percent"], 25)
        self.assertEqual(answer["progress"]["photos_counter"], 10)

    def test_a_running_pass_is_syncing_even_without_a_photo_count(self) -> None:
        # sign-in, album listing and --until-found have no photos_count
        exchange, client = make_client(api=True)
        exchange.get_progress().running = True
        self.assertEqual(client.get("/api/status").get_json()["state"], "syncing")

    def test_a_pass_clears_the_wait_of_the_previous_interval(self) -> None:
        exchange = StatusExchange()
        exchange.get_progress().waiting = 1
        seen: list[Tuple[bool, int]] = []

        def fake_pass(*args: Any) -> int:
            seen.append((exchange.get_progress().running, exchange.get_progress().waiting))
            return 1

        global_config, user_configs = parse(["-d", "/x", "-u", "a@b.c"])
        with mock.patch("icloudpd.base._process_all_users_once", fake_pass):
            _run_pass(global_config, user_configs, logging.getLogger("test"), exchange)
        self.assertEqual(seen, [(True, 0)])
        self.assertFalse(exchange.get_progress().running)

    def test_a_late_cancel_does_not_cancel_the_next_pass(self) -> None:
        # the page shows the Cancel button for up to 5 seconds after a pass ended
        exchange, client = make_client(api=True)
        client.post("/cancel")
        seen: list[bool] = []

        def fake_pass(*args: Any) -> int:
            seen.append(exchange.get_progress().cancel)
            client.post("/cancel")
            seen.append(exchange.get_progress().cancel)
            return 0

        global_config, user_configs = parse(["-d", "/x", "-u", "a@b.c"])
        with mock.patch("icloudpd.base._process_all_users_once", fake_pass):
            _run_pass(global_config, user_configs, logging.getLogger("test"), exchange)
        self.assertEqual(seen, [False, True])

    def test_waiting_reports_the_time_to_the_next_run(self) -> None:
        exchange, client = make_client(api=True)
        exchange.get_progress().waiting = 3600
        answer = client.get("/api/status").get_json()
        self.assertEqual(answer["state"], "waiting")
        self.assertEqual(answer["progress"]["waiting_seconds"], 3600)

    def test_waiting_for_input(self) -> None:
        exchange, client = make_client(api=True)
        exchange.replace_status(Status.NO_INPUT_NEEDED, Status.NEED_MFA)
        self.assertEqual(client.get("/api/status").get_json()["state"], "need_mfa")

    def test_the_apple_id_is_not_part_of_the_answer(self) -> None:
        exchange, client = make_client(api=True)
        exchange.set_current_user("someone@example.com")
        answer = client.get("/api/status")
        self.assertNotIn(b"someone@example.com", answer.data)
        self.assertNotIn("current_user", answer.get_json())

    def test_the_apple_id_is_not_part_of_the_reason_of_a_failed_run(self) -> None:
        exchange = StatusExchange()
        with tempfile.TemporaryDirectory() as cookie_directory:
            global_config, user_configs = parse(
                ["--webui-api", "--mfa-provider", "webui", "--password-provider", "parameter"]
                + ["-u", "someone@example.com", "--auth-only"]
                + ["--cookie-directory", cookie_directory]
            )
            _run_pass(global_config, user_configs, logging.getLogger("test"), exchange)
        client = create_app(logging.getLogger("test"), exchange).test_client()
        message = client.get("/api/status").get_json()["progress"]["last_message"]
        self.assertTrue(message.startswith("Sync failed: Cannot log in as ***: "), message)

    def test_errors_are_masked_and_cut(self) -> None:
        exchange, client = make_client(api=True)
        exchange.set_current_user("someone@example.com")
        # the Apple ID is where the message is cut, so a part of it could be left
        filler = "x" * (MAX_WEBUI_ERROR_LENGTH - 10)
        for error in (f"{filler} Someone@Example.com refused", "<html>\n" + "y" * 5000):
            with self.subTest(error=error[-30:]):
                exchange.replace_status(Status.NO_INPUT_NEEDED, Status.CHECKING_PASSWORD)
                self.assertTrue(update_auth_error_in_webui(exchange, error))
                show_failed_run_in_webui(exchange, error)
                answer = client.get("/api/status").get_json()
                self.assertEqual(
                    answer["progress"]["last_message"], f"Sync failed: {answer['error']}"
                )
                self.assertNotIn("someone", answer["error"].lower())
                self.assertNotIn("\n", answer["error"])
                self.assertLessEqual(len(answer["error"]), MAX_WEBUI_ERROR_LENGTH)
                self.assertTrue(answer["error"].endswith("…"))

    def test_activity_lists_the_downloaded_files_newest_first(self) -> None:
        _, client = make_client(api=True)
        self.activity_log.enabled = True
        with tempfile.TemporaryDirectory() as directory:
            first = os.path.join(directory, "first.heic")
            second = os.path.join(directory, "second.heic")
            for path, size in ((first, 5), (second, 10)):
                with open(path, "wb") as f:
                    f.write(b"x" * size)
            self.activity_log.record_download(first)
            self.activity_log.record_download(second)
        answer = client.get("/api/activity").get_json()
        self.assertEqual(answer["total"], 2)
        self.assertEqual([f["name"] for f in answer["files"][:2]], ["second.heic", "first.heic"])
        self.assertEqual([f["size"] for f in answer["files"][:2]], [10, 5])
        self.assertEqual(client.get("/api/status").get_json()["downloaded_total"], 2)

    def test_activity_limit(self) -> None:
        _, client = make_client(api=True)
        self.activity_log.enabled = True
        for i in range(60):
            self.activity_log.record_download(f"/nonexistent/{i}.jpg")
        self.assertEqual(len(client.get("/api/activity").get_json()["files"]), 50)
        self.assertEqual(len(client.get("/api/activity?limit=7").get_json()["files"]), 7)
        self.assertEqual(len(client.get("/api/activity?limit=500").get_json()["files"]), 60)
        self.assertEqual(len(client.get("/api/activity?limit=x").get_json()["files"]), 50)
        self.assertEqual(client.get("/api/activity?limit=0").get_json()["files"], [])


class ActivityLogTestCase(TestCase):
    def test_does_not_record_when_disabled(self) -> None:
        log = ActivityLog(enabled=False)
        log.record_download("/nonexistent/x.jpg")
        self.assertEqual(log.total, 0)
        self.assertEqual(log.snapshot(), [])

    def test_records_newest_first_with_size(self) -> None:
        log = ActivityLog()
        with tempfile.TemporaryDirectory() as directory:
            first = os.path.join(directory, "a.heic")
            second = os.path.join(directory, "b.mov")
            with open(first, "wb") as f:
                f.write(b"12345")
            with open(second, "wb") as f:
                f.write(b"1234567890")
            log.record_download(first)
            log.record_download(second)
        files = log.snapshot()
        self.assertEqual([f["name"] for f in files], ["b.mov", "a.heic"])
        self.assertEqual([f["size"] for f in files], [10, 5])
        self.assertEqual(log.total, 2)

    def test_missing_file_has_no_size(self) -> None:
        log = ActivityLog()
        log.record_download("/nonexistent/x.jpg")
        self.assertIsNone(log.snapshot()[0]["size"])

    def test_keeps_only_the_newest_entries_but_counts_all(self) -> None:
        log = ActivityLog(maxlen=3)
        for i in range(5):
            log.record_download(f"/nonexistent/{i}.jpg")
        self.assertEqual([f["name"] for f in log.snapshot()], ["4.jpg", "3.jpg", "2.jpg"])
        self.assertEqual(log.total, 5)

    def test_snapshot_limit(self) -> None:
        log = ActivityLog()
        for i in range(10):
            log.record_download(f"/nonexistent/{i}.jpg")
        self.assertEqual(len(log.snapshot(limit=4)), 4)


class DownloadIsRecordedTestCase(FreshActivityLogTestCase):
    def test_a_real_download_ends_up_in_the_activity_log_only_with_the_option(self) -> None:
        cases = (
            (["--webui-api", "--mfa-provider", "webui"], True),
            (["--mfa-provider", "webui"], False),  # server runs, API is off
            (["--webui-api"], False),  # no server, so the API cannot be used
        )
        for extra, expected in cases:
            with self.subTest(extra=extra):
                before = self.activity_log.total  # the log is shared by the cases of this test
                root_path = path_from_project_root(__file__)
                base_dir = os.path.join(
                    root_path, "fixtures", f"status_api_download_{expected}_{len(extra)}"
                )
                with mock.patch("icloudpd.base.serve_app"):  # do not open port 8080 in a test
                    _, result = run_icloudpd_test(
                        self.assertEqual,
                        root_path,
                        base_dir,
                        "listing_photos.yml",
                        [
                            ("2018/07/30", "IMG_7408.JPG", 1151066),
                            ("2018/07/30", "IMG_7407.JPG", 656257),
                        ],
                        [("2018/07/31", "IMG_7409.JPG")],
                        [
                            "--username",
                            "jdoe@gmail.com",
                            "--password",
                            "password1",
                            "--recent",
                            "5",
                            "--skip-videos",
                            "--skip-live-photos",
                            "--no-progress-bar",
                            "--threads-num",
                            "1",
                        ]
                        + extra,
                    )
                self.assertEqual(result.exit_code, 0)
                names = [f["name"] for f in self.activity_log.snapshot()]
                if expected:
                    self.assertEqual(self.activity_log.total, before + 1)
                    self.assertEqual(names[0], "IMG_7409.JPG")
                else:
                    self.assertEqual(self.activity_log.total, before)


class WebuiApiWithoutServerTestCase(FreshActivityLogTestCase):
    def test_a_warning_says_that_the_option_has_no_effect(self) -> None:
        for extra, warned in (
            ([], False),
            (["--webui-api"], True),
            (["--webui-api", "--mfa-provider", "webui"], False),
            (["--webui-api", "--password-provider", "webui"], False),
            (["--webui-api", "--login-confirmation", "webui"], False),
        ):
            with self.subTest(extra=extra):
                global_config, user_configs = parse(["-d", "/x", "-u", "a@b.c", *extra])
                logger = mock.Mock()
                with (
                    mock.patch("icloudpd.base.create_logger", return_value=logger),
                    mock.patch("icloudpd.base.serve_app"),
                    mock.patch("icloudpd.base._process_all_users_once", return_value=0),
                ):
                    run_with_configs(global_config, user_configs)
                messages = [c.args[0] for c in logger.warning.call_args_list]
                self.assertEqual(any("--webui-api has no effect" in m for m in messages), warned)


class WatchIntervalTestCase(FreshActivityLogTestCase):
    def test_watch_waits_the_full_interval(self) -> None:
        # range(1, interval) waited interval - 1 seconds, so an interval
        # of 1 ran back to back with no wait at all.
        for interval in (1, 3):
            with self.subTest(interval=interval):
                global_config, user_configs = parse(
                    [
                        "--watch-with-interval",
                        str(interval),
                        "--no-progress-bar",
                        "-d",
                        "/x",
                        "-u",
                        "a@b.c",
                    ]
                )
                with (
                    mock.patch("icloudpd.base.create_logger"),
                    mock.patch(
                        "icloudpd.base._run_pass", side_effect=[1, KeyboardInterrupt]
                    ),
                    mock.patch("icloudpd.base.time.sleep") as sleep,
                    self.assertRaises(KeyboardInterrupt),
                ):
                    run_with_configs(global_config, user_configs)
                self.assertEqual(sleep.call_count, interval)
