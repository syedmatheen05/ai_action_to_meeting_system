"""Input validation. Every validator returns (clean_value, error_message)."""
import re
from datetime import datetime

from email_validator import EmailNotValidError, validate_email

from app.constants import (MEETING_STATUSES, MEETING_TYPES, TASK_PRIORITIES, TASK_STATUSES)

MIN_PASSWORD_LENGTH = 8
MAX_PASSWORD_LENGTH = 128
MAX_NAME_LENGTH = 120
MAX_TITLE_LENGTH = 200


def validate_name(raw, label="name"):
    name = " ".join((raw or "").split())
    if not name:
        return None, f"Please enter your {label}."
    if len(name) > MAX_NAME_LENGTH:
        return None, f"The {label} must be at most {MAX_NAME_LENGTH} characters."
    return name, None


def validate_email_address(raw, required=True):
    candidate = (raw or "").strip().lower()
    if not candidate:
        return (None, "Please enter an email address.") if required else (None, None)
    try:
        result = validate_email(candidate, check_deliverability=False)
    except EmailNotValidError:
        return None, "Please enter a valid email address."
    email = result.normalized.lower()
    if len(email) > 255:
        return None, "Email address is too long."
    return email, None


def validate_password(raw):
    password = raw or ""
    if len(password) < MIN_PASSWORD_LENGTH:
        return None, f"Password must be at least {MIN_PASSWORD_LENGTH} characters."
    if len(password) > MAX_PASSWORD_LENGTH:
        return None, f"Password must be at most {MAX_PASSWORD_LENGTH} characters."
    if password.isdigit() or password.isalpha():
        return None, "Password must contain both letters and numbers (or symbols)."
    return password, None


def validate_title(raw, required=True):
    title = " ".join((raw or "").split())
    if not title:
        return (None, "Meeting title is required.") if required else ("", None)
    if len(title) > MAX_TITLE_LENGTH:
        return None, f"Meeting title must be at most {MAX_TITLE_LENGTH} characters."
    return title, None


def validate_text(raw, max_len, label, required=False):
    text = (raw or "").strip()
    if not text:
        return (None, f"{label} is required.") if required else ("", None)
    if len(text) > max_len:
        return None, f"{label} must be at most {max_len} characters."
    return text, None


def validate_transcript(raw, min_chars, max_chars):
    transcript = (raw or "").strip()
    if not transcript:
        return None, "Provide a transcript or audio recording."
    if len(transcript) < min_chars:
        return None, f"The transcript is too short to analyze (minimum {min_chars} characters)."
    if len(transcript) > max_chars:
        return None, f"The transcript is too long (maximum {max_chars:,} characters)."
    return transcript, None


def validate_choice(raw, choices, label, default=None):
    value = (raw or "").strip()
    if not value:
        if default is not None:
            return default, None
        return None, f"Please choose a {label}."
    for choice in choices:
        if value.lower() == choice.lower():
            return choice, None
    return None, f"Invalid {label}."


def validate_task_status(raw):
    return validate_choice(raw, TASK_STATUSES, "task status")


def validate_priority(raw, default="Medium"):
    return validate_choice(raw, TASK_PRIORITIES, "priority", default=default)


def validate_meeting_status(raw, default="Scheduled"):
    return validate_choice(raw, MEETING_STATUSES, "meeting status", default=default)


def validate_meeting_type(raw):
    return validate_choice(raw, MEETING_TYPES, "meeting type", default="Other")


def validate_chat_message(raw, max_chars):
    message = (raw or "").strip() if isinstance(raw, str) else ""
    if not message:
        return None, "Message is required."
    if len(message) > max_chars:
        return None, f"Message is too long (maximum {max_chars} characters)."
    return message, None


def parse_datetime(raw):
    """Parse an <input type=datetime-local> / date value. Returns (datetime|None, error)."""
    text = (raw or "").strip()
    if not text:
        return None, None
    for fmt in ("%Y-%m-%dT%H:%M", "%Y-%m-%dT%H:%M:%S", "%Y-%m-%d %H:%M", "%Y-%m-%d"):
        try:
            return datetime.strptime(text, fmt), None
        except ValueError:
            continue
    return None, "Please enter a valid date/time."


def parse_deadline(raw):
    """Deadlines are dates: stored at 00:00 and due until the end of that day."""
    text = (raw or "").strip() if isinstance(raw, str) else ""
    if not text:
        return None, None
    for fmt in ("%Y-%m-%d", "%d/%m/%Y", "%d-%m-%Y"):
        try:
            return datetime.strptime(text, fmt), None
        except ValueError:
            continue
    return None, "Please enter a valid date."


def validate_duration(raw):
    text = (raw or "").strip()
    if not text:
        return None, None
    try:
        minutes = int(text)
    except ValueError:
        return None, "Duration must be a whole number of minutes."
    if minutes < 0 or minutes > 24 * 60:
        return None, "Duration must be between 0 and 1440 minutes."
    return minutes, None


def validate_url(raw):
    text = (raw or "").strip()
    if not text:
        return "", None
    if len(text) > 500 or not re.match(r"^https?://[^\s]+$", text, re.IGNORECASE):
        return None, "Meeting link must be a valid http(s) URL."
    return text, None


def parse_tags(raw):
    seen, tags = set(), []
    for part in re.split(r"[,;\n]", raw or ""):
        tag = " ".join(part.split())[:30]
        if tag and tag.lower() not in seen:
            seen.add(tag.lower())
            tags.append(tag)
    return tags[:12]


def parse_participant_lines(raw):
    """Parse 'Name <email>', 'Name, email', 'email' or 'Name' lines -> [(name, email|None)]."""
    result, seen = [], set()
    for line in (raw or "").replace(";", "\n").splitlines():
        line = line.strip()
        if not line:
            continue
        name, email = line, None
        match = re.match(r"^(.*?)[\s,]*<([^>]+)>$", line) or re.match(r"^(.*?),\s*([^,\s]+@[^,\s]+)$", line)
        if match:
            name, email = match.group(1).strip(), match.group(2).strip()
        elif "@" in line and " " not in line:
            name, email = line.split("@")[0].replace(".", " ").title(), line
        email_clean, error = validate_email_address(email, required=False) if email else (None, None)
        if error:
            raise ValueError(f"Invalid participant email: {email}")
        name = " ".join(name.split())[:150]
        if not name:
            continue
        key = (email_clean or name).lower()
        if key in seen:
            continue
        seen.add(key)
        result.append((name, email_clean))
    return result[:50]
