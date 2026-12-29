"""Send an email notification when 2SA is expired, or a password or confirmation is needed"""

import datetime
import logging
import smtplib
from email.utils import format_datetime
from typing import cast


def send_2sa_notification(
    logger: logging.Logger,
    username: str,
    smtp_email: str | None,
    smtp_password: str | None,
    smtp_host: str,
    smtp_port: int,
    smtp_no_tls: bool,
    to_addr: str | None,
    from_addr: str | None = None,
    webui: bool = False,
    password_needed: bool = False,
    webui_url: str | None = None,
    confirmation_needed: bool = False,
) -> None:
    """Send an email notification when 2SA is expired or the web UI waits for the password or Start"""
    to_addr = cast(str, to_addr if to_addr is not None else smtp_email)
    from_addr = (
        from_addr
        if from_addr is not None
        else (f"iCloud Photos Downloader <{smtp_email}>" if smtp_email else to_addr)
    )
    logger.info(
        "Sending '%s' notification via email...",
        "sign-in confirmation needed"
        if confirmation_needed
        else "password needed"
        if password_needed
        else "two-step expired",
    )
    smtp = smtplib.SMTP(smtp_host, smtp_port)
    smtp.set_debuglevel(0)
    # leaving explicit call of connect to not break unit tests, even though it is
    # called implicitly via constructor parameters
    smtp.connect(smtp_host, smtp_port)
    if not smtp_no_tls:
        smtp.starttls()

    if smtp_email is not None and smtp_password is not None:
        smtp.login(smtp_email, smtp_password)

    if confirmation_needed:
        subj = "icloud_photos_downloader: Sign-in confirmation needed"
        reason = f"The icloud_photos_downloader script needs to sign in to iCloud as {username}."
        action = (
            "Please press Start in the web UI when you are ready to approve the sign-in. "
            "The password or a two-factor authentication code may be needed too."
        )
    elif password_needed:
        subj = "icloud_photos_downloader: Password needed"
        reason = f"The icloud_photos_downloader script needs the iCloud password of {username}."
        action = (
            "Please enter it in the web UI. A two-factor authentication code may be needed too."
        )
    else:
        subj = "icloud_photos_downloader: Two step authentication has expired"
        reason = (
            f"{username}'s two-step authentication has expired "
            "for the icloud_photos_downloader script."
        )
        action = (
            "Please enter the two-factor authentication code in the web UI."
            if webui
            else "Please log in to your server and run the script manually "
            "to update two-step authentication."
        )
    # RFC 5322 date with a numeric zone; strftime would use the locale's day and month names
    date = format_datetime(datetime.datetime.now(datetime.UTC))

    message_text = f"Hello,\n\n{reason}\n{action}"
    url = (webui_url or "").strip()
    if webui and url:
        # on a line of its own, so that mail programs make exactly the address clickable
        message_text += f"\n\n{url}"

    msg = f"From: {from_addr}\n" + f"To: {to_addr}\nSubject: {subj}\nDate: {date}\n\n{message_text}"

    smtp.sendmail(from_addr, to_addr, msg)
    smtp.quit()
