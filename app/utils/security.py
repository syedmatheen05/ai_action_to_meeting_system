import time
from collections import defaultdict, deque
from functools import wraps
from threading import Lock
from urllib.parse import urljoin, urlparse

from flask import abort, current_app, request
from flask_login import current_user, login_required

from app.extensions import db


def is_safe_redirect(target):
    """True when `target` points to this same site (prevents open redirects)."""
    # Browsers treat "\\" like "/" and "//host" as another site, so refuse both outright.
    if not target or "\\" in target or target.startswith("//") or any(ord(ch) < 32 for ch in target):
        return False
    host_url = urlparse(request.host_url)
    redirect_url = urlparse(urljoin(request.host_url, target))
    return redirect_url.scheme in {"http", "https"} and host_url.netloc == redirect_url.netloc


def client_ip():
    return request.remote_addr or "unknown"


def admin_required(view):
    """Authentication + administrator role, enforced on the server for every request."""
    @wraps(view)
    @login_required
    def wrapped(*args, **kwargs):
        if not current_user.is_admin:
            abort(403)
        return view(*args, **kwargs)
    return wrapped


_hits = defaultdict(deque)
_lock = Lock()


def reset_rate_limits():
    with _lock:
        _hits.clear()


def rate_limit(limit, window_seconds, scope=None, per_user=False):
    """Simple in-memory sliding-window limiter (per process). Returns HTTP 429 when exceeded."""
    def decorator(view):
        @wraps(view)
        def wrapped(*args, **kwargs):
            # Only actions are limited: merely viewing or reloading a form must not lock anyone out.
            if request.method not in ("GET", "HEAD", "OPTIONS") and current_app.config.get("RATELIMIT_ENABLED", True):
                who = current_user.get_id() if (per_user and current_user.is_authenticated) else client_ip()
                key = (scope or request.endpoint, who)
                now = time.monotonic()
                with _lock:
                    bucket = _hits[key]
                    while bucket and now - bucket[0] > window_seconds:
                        bucket.popleft()
                    if len(bucket) >= limit:
                        abort(429)
                    bucket.append(now)
            return view(*args, **kwargs)
        return wrapped
    return decorator


def owned_meeting_or_404(meeting_id, user=None):
    from app.models import Meeting
    user = user or current_user
    return db.first_or_404(db.select(Meeting).where(Meeting.id == meeting_id, Meeting.user_id == user.id))


def owned_task_or_404(task_id, user=None):
    from app.models import Meeting, Task
    user = user or current_user
    return db.first_or_404(
        db.select(Task).join(Meeting, Task.meeting_id == Meeting.id)
        .where(Task.id == task_id, Meeting.user_id == user.id))
