import logging

from flask import current_app

logger = logging.getLogger(__name__)


def mail_is_configured():
    cfg = current_app.config
    if cfg.get("MAIL_BACKEND") == "locmem":  # in-memory backend used by the tests
        return True
    return bool(cfg.get("MAIL_SERVER") and cfg.get("MAIL_DEFAULT_SENDER"))


def send_email(to, subject, body):
    """Send a plain-text email. Returns True only if the message was really handed to the mail backend."""
    if not mail_is_configured():
        logger.info("Email not sent (mail is not configured): %s", subject)
        return False
    try:
        from flask_mailman import EmailMessage
        sender = current_app.config.get("MAIL_DEFAULT_SENDER") or "nexus@localhost"
        EmailMessage(subject=subject, body=body, from_email=sender, to=[to] if isinstance(to, str) else list(to)).send()
        return True
    except Exception:  # noqa: BLE001 - never crash the caller because of mail
        logger.exception("Could not send email '%s'", subject)
        return False
