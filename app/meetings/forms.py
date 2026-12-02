"""Parsing/validation of the meeting create/edit form (shared by meetings and the calendar)."""
import secrets

from flask import session

from app.constants import MEETING_STATUSES, MEETING_TYPES
from app.extensions import db
from app.models import MeetingCategory
from app.utils.timeutil import localnow
from app.utils.validators import (parse_datetime, parse_participant_lines, parse_tags, validate_duration,
                                  validate_meeting_status, validate_meeting_type, validate_text, validate_title,
                                  validate_url)


def issue_form_token():
    """One-time token that makes a double click / re-POST of the same form harmless."""
    tokens = session.get("form_tokens", [])
    token = secrets.token_urlsafe(16)
    session["form_tokens"] = (tokens + [token])[-20:]
    return token


def consume_form_token(token):
    tokens = session.get("form_tokens", [])
    if token and token in tokens:
        tokens.remove(token)
        session["form_tokens"] = tokens
        return True
    return False


def parse_meeting_form(form, require_title=True):
    """Returns (data, error). `data` holds clean values; on error the raw text is still usable for re-rendering."""
    title, err = validate_title(form.get("title"), required=require_title)
    if err:
        return None, err
    description, err = validate_text(form.get("description"), 4000, "Description")
    if err:
        return None, err
    when, err = parse_datetime(form.get("meeting_date"))
    if err:
        return None, err
    duration, err = validate_duration(form.get("duration_minutes"))
    if err:
        return None, err
    location, err = validate_text(form.get("location"), 255, "Location")
    if err:
        return None, err
    link, err = validate_url(form.get("meeting_link"))
    if err:
        return None, err
    mtype, err = validate_meeting_type(form.get("meeting_type"))
    if err:
        return None, err
    status, err = validate_meeting_status(form.get("status"))
    if err:
        return None, err
    category_id = form.get("category_id", type=int) if hasattr(form, "get") else None
    if category_id and not db.session.get(MeetingCategory, category_id):
        return None, "Unknown category."
    try:
        participants = parse_participant_lines(form.get("participants"))
    except ValueError as exc:
        return None, str(exc)
    return {"title": title, "description": description or None, "meeting_date": when, "duration_minutes": duration,
            "location": location or None, "meeting_link": link or None, "meeting_type": mtype, "status": status,
            "category_id": category_id or None, "tags": ", ".join(parse_tags(form.get("tags"))),
            "participants": participants}, None


def blank_form_values(date_hint=None):
    now = date_hint or localnow().replace(second=0, microsecond=0)
    return {"title": "", "description": "", "meeting_date": now.strftime("%Y-%m-%dT%H:%M"), "duration_minutes": "",
            "location": "", "meeting_link": "", "meeting_type": "Other", "status": "Scheduled", "category_id": "",
            "tags": "", "participants": "", "transcript": ""}
