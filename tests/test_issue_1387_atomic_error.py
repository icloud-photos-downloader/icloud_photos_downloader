"""Test for issue #1387: ATOMIC_ERROR during the indexing check

https://github.com/icloud-photos-downloader/icloud_photos_downloader/issues/1387

iCloud sometimes answers a CheckIndexingState query with ATOMIC_ERROR instead of a state. That
used to end the run on the spot; now it uses up one attempt, like a RUNNING answer.
"""

import json
import os
from http.cookiejar import LWPCookieJar
from pathlib import Path
from types import SimpleNamespace
from typing import Any, Dict, List, Tuple, Type
from unittest import mock

import pytest
from requests import Response, Session

from pyicloud_ipd.exceptions import (
    PyiCloudAPIResponseException,
    PyiCloudServiceNotActivatedException,
)
from pyicloud_ipd.services import photos
from pyicloud_ipd.services.photos import PhotoLibrary
from pyicloud_ipd.session import PyiCloudSession
from tests.test_issue_1387_indexing_state_retry import indexing_state_response

ATTEMPTS = photos.INDEXING_STATE_ATTEMPTS
ATOMIC = PyiCloudAPIResponseException("Atomic failure", "ATOMIC_ERROR")
MISSING_INDEX = "CKCloudDBException:No index with requested name: CPLContainerRelationTest"


def state(value: str, error: str | None = None) -> mock.Mock:
    record: Dict[str, Any] = indexing_state_response(value)
    if error is not None:
        record["records"][0]["fields"]["error"] = {"value": error}
    return mock.Mock(**{"json.return_value": record})


def check(answers: List[Any], ignore: bool = False) -> Tuple[PhotoLibrary, mock.Mock, mock.Mock]:
    session = mock.Mock(**{"post.side_effect": answers})
    library = PhotoLibrary(
        "https://example.com/endpoint",
        {},
        session,
        zone_id={"zoneName": "PrimarySync"},
        library_type="private",
        ignore_indexing_state=ignore,
        check_indexing_state=False,
    )
    with mock.patch("pyicloud_ipd.services.photos.time.sleep") as sleep:
        library.ensure_indexing_checked()
    return library, session, sleep


def test_retries_after_an_atomic_error(caplog: pytest.LogCaptureFixture) -> None:
    library, session, sleep = check([state("RUNNING"), ATOMIC, state("FINISHED")])
    assert session.post.call_count == 3
    assert sleep.call_count == 2
    assert not library.indexing_state_ignored
    assert "failed with Atomic failure (ATOMIC_ERROR) (attempt 2/15), retrying" in caplog.text


def test_only_atomic_errors_end_with_that_error() -> None:
    with pytest.raises(PyiCloudAPIResponseException, match="ATOMIC_ERROR") as caught:
        check([ATOMIC] * ATTEMPTS, ignore=True)
    assert not isinstance(caught.value, PyiCloudServiceNotActivatedException)


@pytest.mark.parametrize("position", [0, ATTEMPTS // 2, ATTEMPTS - 1])
def test_without_the_option_the_library_is_still_indexing(position: int) -> None:
    answers: List[Any] = [state("RUNNING")] * ATTEMPTS
    answers[position] = ATOMIC
    with pytest.raises(PyiCloudServiceNotActivatedException, match="has not finished indexing"):
        check(answers)


@pytest.mark.parametrize("position", [0, ATTEMPTS // 2, ATTEMPTS - 1])
def test_option_continues_on_the_other_answers(
    position: int, caplog: pytest.LogCaptureFixture
) -> None:
    answers: List[Any] = [state("RUNNING")] * ATTEMPTS
    answers[position] = ATOMIC
    library, session, sleep = check(answers, ignore=True)
    assert session.post.call_count == ATTEMPTS
    assert sleep.call_count == ATTEMPTS - 1
    assert library.indexing_state_ignored
    # still RUNNING as far as known, so --prune-orphans stays skipped
    assert not library.indexing_check_failed_on_missing_index
    assert "RUNNING on every check that returned a state, 14 of 15" in caplog.text


def test_option_continues_on_the_missing_index_answer() -> None:
    answers = [ATOMIC] + [state("FAILED", MISSING_INDEX)] * (ATTEMPTS - 1)
    library, _, _ = check(answers, ignore=True)
    assert library.indexing_check_failed_on_missing_index


def test_option_does_not_accept_another_failure() -> None:
    """Also not when the ATOMIC_ERROR and only RUNNING answers come after it"""
    other_failure = state("FAILED", "something else")
    for answers in (
        [ATOMIC] + [other_failure] * (ATTEMPTS - 1),
        [other_failure, ATOMIC] + [state("RUNNING")] * (ATTEMPTS - 2),
    ):
        with pytest.raises(PyiCloudServiceNotActivatedException):
            check(answers, ignore=True)


@pytest.mark.parametrize(
    ("answer", "missing_index"),
    [(state("RUNNING"), False), (state("FAILED", MISSING_INDEX), True)],
)
def test_option_needs_only_one_answer(answer: mock.Mock, missing_index: bool) -> None:
    library, _, _ = check([ATOMIC] * (ATTEMPTS - 1) + [answer], ignore=True)
    assert library.indexing_state_ignored
    assert library.indexing_check_failed_on_missing_index == missing_index


def test_finished_on_the_last_attempt() -> None:
    library, session, _ = check([ATOMIC] * (ATTEMPTS - 1) + [state("FINISHED")])
    assert session.post.call_count == ATTEMPTS
    assert not library.indexing_state_ignored


@pytest.mark.parametrize(
    ("error_type", "code"),
    [
        (PyiCloudServiceNotActivatedException, "AUTHENTICATION_FAILED"),
        (PyiCloudServiceNotActivatedException, "ZONE_NOT_FOUND"),
        (PyiCloudAPIResponseException, "ACCESS_DENIED"),
        (PyiCloudAPIResponseException, "421"),
    ],
)
def test_other_errors_end_the_run_at_once(
    error_type: Type[PyiCloudAPIResponseException], code: str
) -> None:
    with (
        mock.patch("pyicloud_ipd.services.photos.logger.warning") as warning,
        pytest.raises(error_type, match=code),
    ):
        check([state("RUNNING"), error_type("refused", code), state("FINISHED")], ignore=True)
    warning.assert_not_called()


def test_error_as_the_session_raises_it(tmp_path: Path) -> None:
    """Through the real session, which turns the answer into the exception"""

    def answer(status_code: int, body: Dict[str, Any]) -> Response:
        response = Response()
        response.status_code = status_code
        response.headers["Content-Type"] = "application/json; charset=UTF-8"
        response._content = json.dumps(body).encode()
        return response

    service = SimpleNamespace(
        password_filter=None,
        http_timeout=30.0,
        session_data={},
        session_path=os.path.join(tmp_path, "session"),
        cookiejar_path=os.path.join(tmp_path, "cookies"),
        requires_2sa=False,
    )
    session = PyiCloudSession(service)
    session.cookies = LWPCookieJar(filename=service.cookiejar_path)  # type: ignore[assignment]
    answers = [
        answer(400, {"serverErrorCode": "ATOMIC_ERROR", "reason": "Atomic failure"}),
        answer(200, indexing_state_response("FINISHED")),
    ]
    library = PhotoLibrary(
        "https://example.com/endpoint",
        {},
        session,
        zone_id={"zoneName": "PrimarySync"},
        library_type="private",
        check_indexing_state=False,
    )
    with (
        mock.patch.object(Session, "request", side_effect=answers) as request,
        mock.patch("pyicloud_ipd.services.photos.time.sleep"),
    ):
        library.ensure_indexing_checked()
    assert request.call_count == 2
