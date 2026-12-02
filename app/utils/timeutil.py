"""Time helpers.

created_at style audit columns are naive UTC (as in the original app). Meeting times and task deadlines are
"wall clock" times in APP_TIMEZONE, so reminders and overdue checks compare against localnow().
"""
from datetime import datetime, time, timezone

from flask import current_app

try:
    from zoneinfo import ZoneInfo
except ImportError:  # pragma: no cover
    ZoneInfo = None


def utcnow():
    return datetime.now(timezone.utc).replace(tzinfo=None)


def app_tz():
    name = current_app.config.get("APP_TIMEZONE", "UTC") if current_app else "UTC"
    if ZoneInfo is not None:
        try:
            return ZoneInfo(name)
        except Exception:  # noqa: BLE001 - unknown zone or tzdata missing -> fall back to UTC
            pass
    return timezone.utc


def localnow():
    return datetime.now(app_tz()).replace(tzinfo=None)


def today():
    return localnow().date()


def start_of_today():
    return datetime.combine(today(), time.min)


def utc_to_local(value):
    if value is None:
        return None
    return value.replace(tzinfo=timezone.utc).astimezone(app_tz()).replace(tzinfo=None)


def fmt_dt(value, pattern="%d %b %Y, %I:%M %p"):
    return value.strftime(pattern) if value else "—"


def fmt_date(value):
    return value.strftime("%d %b %Y") if value else "—"


def fmt_audit(value):
    """Format a UTC audit timestamp in the configured timezone."""
    return fmt_dt(utc_to_local(value))
