import hashlib
import logging
import secrets
from datetime import timedelta

from flask import current_app, url_for

from app.extensions import db
from app.models import PasswordResetToken
from app.utils.timeutil import utcnow
from services.email_service import mail_is_configured, send_email

logger = logging.getLogger(__name__)


def _hash(raw):
    return hashlib.sha256(raw.encode()).hexdigest()


def external_url(endpoint, **values):
    """Absolute link built from APP_BASE_URL when set (the request's Host header can be forged)."""
    base = current_app.config.get("APP_BASE_URL")
    if base:
        return base + url_for(endpoint, **values)
    return url_for(endpoint, _external=True, **values)


def links_can_be_emailed():
    """In production, emailed links require APP_BASE_URL."""
    return mail_is_configured() and bool(current_app.config.get("APP_BASE_URL")
                                         or not current_app.config["IS_PRODUCTION"])


def issue_token(user, purpose, hours):
    """Create a single-use token (only its hash is stored) and invalidate older unused ones of that purpose."""
    for old in db.session.execute(db.select(PasswordResetToken).where(
            PasswordResetToken.user_id == user.id, PasswordResetToken.purpose == purpose,
            PasswordResetToken.used_at.is_(None))).scalars():
        old.used_at = utcnow()
    raw = secrets.token_urlsafe(32)
    db.session.add(PasswordResetToken(user_id=user.id, token_hash=_hash(raw), purpose=purpose,
                                      expires_at=utcnow() + timedelta(hours=hours)))
    db.session.flush()
    return raw


def find_valid_token(raw, purpose):
    if not raw:
        return None
    token = db.session.execute(db.select(PasswordResetToken).where(
        PasswordResetToken.token_hash == _hash(raw), PasswordResetToken.purpose == purpose)).scalar_one_or_none()
    if token is None or token.used_at is not None or token.expires_at < utcnow():
        return None
    return token


def send_reset_email(user):
    """Returns 'sent', 'failed' or 'unconfigured' (the caller must be honest about which)."""
    raw = issue_token(user, "reset", current_app.config["RESET_TOKEN_HOURS"])
    link = external_url("auth.reset_password", token=raw)
    db.session.commit()
    if not links_can_be_emailed():
        if not current_app.config["IS_PRODUCTION"]:
            logger.warning("Mail is not configured. Password reset link for %s: %s", user.email, link)
        return "unconfigured"
    ok = send_email(user.email, "Reset your NEXUS password",
                    f"Hi {user.name},\n\nUse this link to choose a new password (valid for "
                    f"{current_app.config['RESET_TOKEN_HOURS']} hours):\n{link}\n\nIf you did not request this, ignore this email.")
    return "sent" if ok else "failed"


def send_verification_email(user):
    raw = issue_token(user, "verify", 48)
    link = external_url("auth.verify_email", token=raw)
    db.session.commit()
    if not links_can_be_emailed():
        return "unconfigured"
    ok = send_email(user.email, "Verify your NEXUS account",
                    f"Hi {user.name},\n\nConfirm your email address:\n{link}\n")
    return "sent" if ok else "failed"


def admin_reset_link(user):
    """Reset link for an administrator to hand over manually (used when email is not configured)."""
    raw = issue_token(user, "reset", current_app.config["RESET_TOKEN_HOURS"])
    db.session.commit()
    return external_url("auth.reset_password", token=raw)
