import time
from enum import Enum
from threading import Lock
from typing import Sequence

from icloudpd.config import GlobalConfig, UserConfig
from icloudpd.progress import Progress


class Status(Enum):
    NO_INPUT_NEEDED = "no_input_needed"
    NEED_MFA = "need_mfa"
    SUPPLIED_MFA = "supplied_mfa"
    CHECKING_MFA = "checking_mfa"
    NEED_PASSWORD = "need_password"
    SUPPLIED_PASSWORD = "supplied_password"
    CHECKING_PASSWORD = "checking_password"

    def __str__(self) -> str:
        return self.name


# a new code can be asked for at most this often (every request goes to Apple)
RESEND_COOLDOWN_SECONDS = 30


class StatusExchange:
    def __init__(self) -> None:
        self.lock = Lock()
        self._resend_requested = False
        self._last_resend: float | None = None
        self._status = Status.NO_INPUT_NEEDED
        self._payload: str | None = None
        self._error: str | None = None
        self._attended = False
        self._global_config: GlobalConfig | None = None
        self._user_configs: Sequence[UserConfig] = []
        self._current_user: str | None = None
        self._progress = Progress()

    def get_status(self) -> Status:
        with self.lock:
            return self._status

    def replace_status(self, expected_status: Status, new_status: Status) -> bool:
        with self.lock:
            if self._status == expected_status:
                self._status = new_status
                return True
            else:
                return False

    def restart_sign_in(self, error: str | None = None, attended: bool = False) -> None:
        """Forget what an earlier sign-in left behind: nobody is asked for anything yet. `error` is
        shown with the next question; `attended` means that somebody is at the web UI already."""
        with self.lock:
            self._status = Status.NO_INPUT_NEEDED
            self._payload = None
            self._error = error
            self._attended = attended

    def is_attended(self) -> bool:
        """Whether what was just entered in the web UI failed, so that nobody has to be called"""
        with self.lock:
            return self._attended

    def set_payload(self, payload: str) -> bool:
        if not payload:
            return False  # an empty form: keep waiting
        with self.lock:
            if self._status != Status.NEED_MFA and self._status != Status.NEED_PASSWORD:
                return False

            self._payload = payload
            self._status = (
                Status.SUPPLIED_MFA if self._status == Status.NEED_MFA else Status.SUPPLIED_PASSWORD
            )
            self._error = None
            self._attended = False
            # a request for a new code that the loop has not looked at yet is moot: the code was entered
            self._resend_requested = False
            return True

    def request_resend(self, now: float | None = None) -> str:
        """The user asks for a new two-factor code (the "Send a new code" button of the web UI).

        Returns "requested", "wait" (asked a moment ago) or "not_needed" (no code is wanted now)."""
        now = time.monotonic() if now is None else now
        with self.lock:
            if self._status != Status.NEED_MFA:
                return "not_needed"
            if self._last_resend is not None and now - self._last_resend < RESEND_COOLDOWN_SECONDS:
                return "wait"
            self._last_resend = now
            self._resend_requested = True
            return "requested"

    def take_resend(self) -> bool:
        """True once per request for a new code; the authentication loop sends it."""
        with self.lock:
            requested = self._resend_requested
            self._resend_requested = False
            return requested

    def get_payload(self) -> str | None:
        with self.lock:
            if self._status not in [
                Status.SUPPLIED_MFA,
                Status.CHECKING_MFA,
                Status.SUPPLIED_PASSWORD,
                Status.CHECKING_PASSWORD,
            ]:
                return None

            return self._payload

    def set_error(self, error: str) -> bool:
        with self.lock:
            if self._status != Status.CHECKING_MFA and self._status != Status.CHECKING_PASSWORD:
                return False

            self._error = error
            self._attended = True
            self._status = (
                Status.NO_INPUT_NEEDED
                if self._status == Status.CHECKING_PASSWORD
                else Status.NEED_MFA
            )
            return True

    def get_error(self) -> str | None:
        with self.lock:
            if self._status not in [
                Status.NO_INPUT_NEEDED,
                Status.NEED_PASSWORD,
                Status.NEED_MFA,
            ]:
                return None

            return self._error

    def get_progress(self) -> Progress:
        with self.lock:
            return self._progress

    def set_global_config(self, global_config: GlobalConfig) -> None:
        with self.lock:
            self._global_config = global_config

    def get_global_config(self) -> GlobalConfig | None:
        with self.lock:
            return self._global_config

    def set_user_configs(self, user_configs: Sequence[UserConfig]) -> None:
        with self.lock:
            self._user_configs = user_configs

    def get_user_configs(self) -> Sequence[UserConfig]:
        with self.lock:
            return self._user_configs

    def set_current_user(self, username: str) -> None:
        with self.lock:
            self._current_user = username

    def get_current_user(self) -> str | None:
        with self.lock:
            return self._current_user

    def clear_current_user(self) -> None:
        with self.lock:
            self._current_user = None
