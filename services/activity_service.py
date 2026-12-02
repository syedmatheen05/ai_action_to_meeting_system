import logging

from flask import has_request_context, request
from flask_login import current_user

from app.extensions import db
from app.models import ActivityLog

logger = logging.getLogger(__name__)


def log_activity(action, entity_type=None, entity_id=None, details=None, user_id=None, commit=False):
    """Add an audit record to the session (committed together with the caller's change unless commit=True)."""
    if user_id is None and has_request_context() and current_user.is_authenticated:
        user_id = current_user.id
    ip = request.remote_addr if has_request_context() else None
    db.session.add(ActivityLog(user_id=user_id, action=action, entity_type=entity_type, entity_id=entity_id,
                               details=(details or "")[:500] or None, ip_address=ip))
    if commit:
        try:
            db.session.commit()
        except Exception:  # noqa: BLE001
            db.session.rollback()
            logger.exception("Could not write activity log %s", action)
