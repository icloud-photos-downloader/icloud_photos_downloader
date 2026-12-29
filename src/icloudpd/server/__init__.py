import os
import sys
from logging import Logger
from typing import Any, Dict, Mapping

import waitress
from flask import Flask, Response, jsonify, make_response, render_template, request

from icloudpd.activity import DEFAULT_LIMIT, MAX_ENTRIES, activity_log
from icloudpd.status import Status, StatusExchange


def without_secrets(config: Mapping[str, Any]) -> Dict[str, Any]:
    """Config fields to show on the status page, without passwords (e.g. password, smtp_password)"""
    return {key: value for key, value in config.items() if not key.endswith("password")}


def create_app(logger: Logger, _status_exchange: StatusExchange) -> Flask:
    app = Flask(__name__)
    app.logger = logger
    # for running in pyinstaller
    bundle_dir = getattr(sys, "_MEIPASS", None)
    if bundle_dir is not None:
        app.template_folder = os.path.join(bundle_dir, "templates")
        app.static_folder = os.path.join(bundle_dir, "static")

    @app.route("/")
    def index() -> Response | str:
        return render_template("index.html")

    @app.route("/status", methods=["GET"])
    def get_status() -> Response | str:
        _status = _status_exchange.get_status()
        _global_config = _status_exchange.get_global_config()
        _user_configs = _status_exchange.get_user_configs()
        _current_user = _status_exchange.get_current_user()
        _progress = _status_exchange.get_progress()
        _error = _status_exchange.get_error()

        if _status == Status.NO_INPUT_NEEDED:
            return render_template(
                "no_input.html",
                status=_status,
                error=_error,
                progress=_progress,
                global_config=without_secrets(vars(_global_config)) if _global_config else None,
                user_configs=[without_secrets(vars(uc)) for uc in _user_configs]
                if _user_configs
                else [],
                current_user=_current_user,
            )
        if _status == Status.NEED_MFA:
            return render_template("code.html", error=_error, current_user=_current_user)
        if _status == Status.NEED_PASSWORD:
            return render_template("password.html", error=_error, current_user=_current_user)
        return render_template("status.html", status=_status)

    def api_enabled() -> bool:
        config = _status_exchange.get_global_config()
        return config is not None and config.webui_api

    @app.route("/api/status", methods=["GET"])
    def get_api_status() -> Response:
        if not api_enabled():
            return make_response("Not found", 404)
        _status = _status_exchange.get_status()
        _progress = _status_exchange.get_progress()

        if _status != Status.NO_INPUT_NEEDED:
            state = _status.value
        elif _progress.running:
            state = "syncing"
        elif _progress.waiting != 0:
            state = "waiting"
        else:
            state = "idle"

        return jsonify(
            {
                "state": state,
                "status": _status.value,
                "error": _status_exchange.get_error(),
                "downloaded_total": activity_log.total,
                "progress": {
                    "photos_count": _progress.photos_count,
                    "photos_counter": _progress.photos_counter,
                    "photos_percent": _progress.photos_percent,
                    "last_message": _progress.photos_last_message,
                    "waiting_seconds": _progress.waiting,
                },
            }
        )

    @app.route("/api/activity", methods=["GET"])
    def get_api_activity() -> Response:
        if not api_enabled():
            return make_response("Not found", 404)
        limit = request.args.get("limit", default=DEFAULT_LIMIT, type=int)
        limit = DEFAULT_LIMIT if limit is None else max(0, min(limit, MAX_ENTRIES))
        return jsonify({"total": activity_log.total, "files": activity_log.snapshot(limit)})

    @app.route("/code", methods=["POST"])
    def set_code() -> Response | str:
        _current_user = _status_exchange.get_current_user()
        code = request.form.get("code")
        if code is not None:
            if _status_exchange.set_payload(code):
                return render_template("code_submitted.html", current_user=_current_user)
        else:
            logger.error(f"cannot find code in request {request.form}")
        return make_response(
            render_template(
                "auth_error.html",
                type="Two-Factor Code",
                current_user=_current_user,
            ),
            400,
        )  # incorrect code

    @app.route("/code/resend", methods=["POST"])
    def resend_code() -> str:
        result = _status_exchange.request_resend()
        if result == "requested":
            message = (
                "A new code was requested. It should reach your Apple devices in a few seconds; "
                "enter the newest one."
            )
        elif result == "wait":
            message = (
                "A code was requested a moment ago. Wait about 30 seconds before asking again."
            )
        else:
            message = "No code is needed right now."
        return render_template("code_resend.html", message=message)

    @app.route("/password", methods=["POST"])
    def set_password() -> Response | str:
        _current_user = _status_exchange.get_current_user()
        password = request.form.get("password")
        if password is not None:
            if _status_exchange.set_payload(password):
                return render_template("password_submitted.html", current_user=_current_user)
        else:
            logger.error(f"cannot find password in request {request.form}")
        return make_response(
            render_template("auth_error.html", type="password", current_user=_current_user),
            400,
        )  # incorrect code

    @app.route("/resume", methods=["POST"])
    def resume() -> Response | str:
        _status_exchange.get_progress().resume = True
        return make_response("Ok", 200)

    @app.route("/cancel", methods=["POST"])
    def cancel() -> Response | str:
        _status_exchange.get_progress().cancel = True
        return make_response("Ok", 200)

    return app


def serve_app(logger: Logger, _status_exchange: StatusExchange, host: str = "0.0.0.0") -> None:
    app = create_app(logger, _status_exchange)
    logger.debug("Starting web server...")
    return waitress.serve(app, host=host)
