"""--only-print-filenames says why a run failed, on stderr; stdout only has the file names"""

import contextlib
import io
import tempfile
from typing import Any, Callable
from unittest import TestCase, mock

from icloudpd.base import create_logger, run_with_configs
from icloudpd.cli import parse
from pyicloud_ipd.exceptions import PyiCloudServiceNotActivatedException


class OnlyPrintFilenamesErrorsTestCase(TestCase):
    def run_pass(self, run: Callable[..., int], *options: str) -> tuple[int, str, str]:
        out, err = io.StringIO(), io.StringIO()
        with (
            tempfile.TemporaryDirectory() as directory,
            contextlib.redirect_stdout(out),
            contextlib.redirect_stderr(err),
            mock.patch("icloudpd.base._process_all_users_once", run),
        ):
            config = parse(["-u", "jdoe@example.com", "-d", directory, *options])
            # other tests shouldn't get this logger
            self.addCleanup(create_logger, parse(["-u", "a", "-d", directory])[0])
            result = run_with_configs(*config)
        return result, out.getvalue(), err.getvalue()

    @staticmethod
    def ends_with(result: int) -> Callable[..., int]:
        def run(_config: Any, _users: Any, logger: Any, _exchange: Any) -> int:
            logger.debug("a request with private data")
            logger.info("Processing user: jdoe@example.com")
            print("2026/01/01/IMG_1.JPG")
            logger.error("%s has not finished indexing yet", "PrimarySync")
            return result

        return run

    def test_failed_run_shows_the_errors_on_stderr(self) -> None:
        result, out, err = self.run_pass(self.ends_with(1), "--only-print-filenames")
        self.assertEqual((result, out), (1, "2026/01/01/IMG_1.JPG\n"))
        self.assertRegex(err, r"^\S+ \S+ ERROR    PrimarySync has not finished indexing yet\n$")

    def test_successful_run_shows_nothing_else(self) -> None:
        # e.g. one asset without an original doesn't make the run fail
        result, out, err = self.run_pass(self.ends_with(0), "--only-print-filenames")
        self.assertEqual((result, out, err), (0, "2026/01/01/IMG_1.JPG\n", ""))

    def test_only_the_last_errors_are_shown(self) -> None:
        def run(_config: Any, _users: Any, logger: Any, _exchange: Any) -> int:
            for number in range(50):
                logger.error("error %d", number)
            return 1

        _, out, err = self.run_pass(run, "--only-print-filenames")
        self.assertEqual(out, "")
        self.assertEqual(len(err.splitlines()), 20)
        self.assertIn("error 49", err)

    def test_indexing_error_of_a_real_run(self) -> None:
        # what the sign-in raises when iCloud keeps reporting the library as indexing (#1387)
        error = PyiCloudServiceNotActivatedException("The library has not finished indexing yet")
        out, err = io.StringIO(), io.StringIO()
        with (
            tempfile.TemporaryDirectory() as directory,
            contextlib.redirect_stdout(out),
            contextlib.redirect_stderr(err),
            mock.patch("icloudpd.base.authenticator", side_effect=error),
        ):
            options = ["-u", "jdoe@example.com", "-d", directory]
            self.addCleanup(create_logger, parse(options)[0])
            result = run_with_configs(*parse([*options, "--only-print-filenames"]))
        self.assertEqual((result, out.getvalue()), (1, ""))
        self.assertIn("The library has not finished indexing yet", err.getvalue())
