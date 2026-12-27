"""Builds Minutes of Meeting from data that is already stored (summary, decisions, tasks). No AI call is made here,
so the generated draft can only contain what the meeting data contains; the user then edits it."""
from app.extensions import db
from app.models import MeetingMinutes


def _bullets(items):
    return "\n".join(f"• {i}" for i in items)


def build_minutes_from_meeting(meeting):
    rec = meeting.summary_record
    objectives = _bullets(rec.lst("objectives")) if rec else ""
    agenda = _bullets(rec.lst("agenda") or rec.lst("topics")) if rec else ""
    discussion = (meeting.summary or "").strip()
    if rec and rec.lst("discussion_points"):
        discussion += ("\n\n" if discussion else "") + _bullets(rec.lst("discussion_points"))
    next_bits = []
    if rec:
        next_bits += rec.lst("next_steps") + [f"Agenda suggestion: {a}" for a in rec.lst("next_agenda")]
    return {"objectives": objectives, "agenda": agenda, "discussion": discussion,
            "decisions": _bullets(meeting.decisions), "action_items": "", "next_meeting": _bullets(next_bits)}


def get_or_create_minutes(meeting):
    minutes = meeting.minutes
    if minutes is None:
        minutes = MeetingMinutes(**build_minutes_from_meeting(meeting), generated_from_data=True)
        meeting.minutes = minutes
        db.session.flush()
    elif minutes.generated_from_data:  # never edited by hand: keep it in step with the latest analysis
        _fill(minutes, meeting)
    return minutes


def _fill(minutes, meeting):
    for key, value in build_minutes_from_meeting(meeting).items():
        if getattr(minutes, key) != value:
            setattr(minutes, key, value)


def regenerate_minutes(meeting):
    minutes = get_or_create_minutes(meeting)
    _fill(minutes, meeting)
    minutes.generated_from_data = True
    return minutes
