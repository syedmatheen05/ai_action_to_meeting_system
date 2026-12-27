from sqlalchemy import func

from app.constants import DEFAULT_ASSIGNEE
from app.extensions import db
from app.models import MeetingParticipant, Participant


def find_or_create_participant(user_id, name, email=None):
    """Return the owner's participant for this name/email, creating it if needed (never crosses owners)."""
    if email:
        found = db.session.execute(db.select(Participant).where(
            Participant.user_id == user_id, Participant.email == email)).scalar_one_or_none()
        if found:
            return found
        by_name = db.session.execute(db.select(Participant).where(
            Participant.user_id == user_id, func.lower(Participant.name) == name.lower(),
            Participant.email.is_(None))).scalars().first()
        if by_name:  # upgrade a name-only participant with the email we now know
            by_name.email = email
            return by_name
    else:
        found = db.session.execute(db.select(Participant).where(
            Participant.user_id == user_id, func.lower(Participant.name) == name.lower())).scalars().first()
        if found:
            return found
    participant = Participant(user_id=user_id, name=name, email=email)
    db.session.add(participant)
    db.session.flush()
    return participant


def link_participants(meeting, pairs):
    """Attach [(name, email), ...] to the meeting (idempotent). Returns the Participant objects."""
    existing = {link.participant_id for link in meeting.links}
    result = []
    for name, email in pairs:
        participant = find_or_create_participant(meeting.user_id, name, email)
        result.append(participant)
        if participant.id not in existing:
            meeting.links.append(MeetingParticipant(participant=participant))
            existing.add(participant.id)
    return result


def resolve_assignee(meeting, name):
    """Match an assignee name to one of the meeting's participants (exact, then unique first-name match)."""
    name = (name or "").strip()
    if not name or name == DEFAULT_ASSIGNEE:
        return None
    people = meeting.participants
    exact = [p for p in people if p.name.lower() == name.lower()]
    if exact:
        return exact[0]
    # First-name matching only when one side is just a first name: "Ravi Kumar" is not "Ravi Sharma".
    words = name.lower().split()
    first = [p for p in people if p.name.lower().split()[0] == words[0]
             and (len(words) == 1 or len(p.name.split()) == 1)]
    return first[0] if len(first) == 1 else None
