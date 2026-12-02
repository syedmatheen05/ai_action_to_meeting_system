from sqlalchemy import or_

from app.constants import MEETING_STATUSES, TASK_STATUSES
from app.extensions import db
from app.models import (Meeting, MeetingDecision, MeetingMinutes, MeetingParticipant, Participant, Task)
from app.utils.common import like_pattern, snippet

LIMIT = 25
SCOPES = ("all", "meetings", "tasks", "decisions", "participants", "minutes", "transcripts")


def search_all(user_id, q, filters, scope="all"):
    """Search only the signed-in user's own data (every query is constrained by Meeting.user_id)."""
    q = (q or "").strip()
    pattern = like_pattern(q) if q else None
    results = {"meetings": [], "transcripts": [], "decisions": [], "tasks": [], "participants": [], "minutes": []}
    f = filters

    def like(col):
        return col.ilike(pattern, escape="\\")

    def meeting_filters(stmt):
        stmt = stmt.where(Meeting.user_id == user_id)
        if f.get("date_from"):
            stmt = stmt.where(Meeting.meeting_date >= f["date_from"])
        if f.get("date_to"):
            stmt = stmt.where(Meeting.meeting_date <= f["date_to"])
        if f.get("status") in MEETING_STATUSES:
            stmt = stmt.where(Meeting.status == f["status"])
        if f.get("category_id"):
            stmt = stmt.where(Meeting.category_id == f["category_id"])
        if f.get("meeting_type"):
            stmt = stmt.where(Meeting.meeting_type == f["meeting_type"])
        if f.get("participant_id"):
            stmt = stmt.where(Meeting.id.in_(db.select(MeetingParticipant.meeting_id).where(
                MeetingParticipant.participant_id == f["participant_id"])))
        return stmt

    want = lambda name: scope in ("all", name)  # noqa: E731
    task_only_filters = bool(f.get("priority"))

    if want("meetings") and not task_only_filters:
        stmt = meeting_filters(db.select(Meeting))
        if q:
            stmt = stmt.where(or_(like(Meeting.title), like(Meeting.description), like(Meeting.summary),
                                  like(Meeting.tags), like(Meeting.location)))
        for m in db.session.execute(stmt.order_by(Meeting.meeting_date.desc()).limit(LIMIT)).scalars():
            results["meetings"].append({"meeting": m, "snippet": snippet(m.summary or m.description, q)})

    if want("transcripts") and q and not task_only_filters:
        stmt = meeting_filters(db.select(Meeting)).where(like(Meeting.transcript))
        for m in db.session.execute(stmt.order_by(Meeting.meeting_date.desc()).limit(LIMIT)).scalars():
            results["transcripts"].append({"meeting": m, "snippet": snippet(m.transcript, q)})

    if want("decisions") and q and not task_only_filters:
        stmt = meeting_filters(db.select(MeetingDecision).join(Meeting, MeetingDecision.meeting_id == Meeting.id)
                               ).where(like(MeetingDecision.text))
        for d in db.session.execute(stmt.order_by(MeetingDecision.id.desc()).limit(LIMIT)).scalars():
            results["decisions"].append({"decision": d, "meeting": d.meeting})

    if want("tasks"):
        stmt = db.select(Task).join(Meeting, Task.meeting_id == Meeting.id).where(Meeting.user_id == user_id)
        if q:
            stmt = stmt.where(or_(like(Task.description), like(Task.details), like(Task.assignee_name)))
        if f.get("status") in TASK_STATUSES:
            stmt = stmt.where(Task.status == f["status"])
        if f.get("priority"):
            stmt = stmt.where(Task.priority == f["priority"])
        if f.get("category_id"):
            stmt = stmt.where(Meeting.category_id == f["category_id"])
        if f.get("meeting_type"):
            stmt = stmt.where(Meeting.meeting_type == f["meeting_type"])
        if f.get("participant_id"):
            stmt = stmt.where(Task.assignee_id == f["participant_id"])
        if f.get("date_from"):
            stmt = stmt.where(Meeting.meeting_date >= f["date_from"])
        if f.get("date_to"):
            stmt = stmt.where(Meeting.meeting_date <= f["date_to"])
        for t in db.session.execute(stmt.order_by(Task.id.desc()).limit(LIMIT)).scalars():
            results["tasks"].append({"task": t, "meeting": t.meeting})

    if want("participants") and q and not (task_only_filters or f.get("status")):
        stmt = db.select(Participant).where(Participant.user_id == user_id, or_(like(Participant.name),
                                                                               like(Participant.email)))
        results["participants"] = [{"participant": p} for p in db.session.execute(stmt.limit(LIMIT)).scalars()]

    if want("minutes") and q and not task_only_filters:
        stmt = meeting_filters(db.select(MeetingMinutes).join(Meeting, MeetingMinutes.meeting_id == Meeting.id)).where(
            or_(like(MeetingMinutes.objectives), like(MeetingMinutes.agenda), like(MeetingMinutes.discussion),
                like(MeetingMinutes.decisions), like(MeetingMinutes.action_items), like(MeetingMinutes.next_meeting)))
        for mm in db.session.execute(stmt.limit(LIMIT)).scalars():
            results["minutes"].append({"minutes": mm, "meeting": mm.meeting,
                                       "snippet": snippet(" ".join(filter(None, [mm.discussion, mm.decisions,
                                                                                 mm.objectives])), q)})
    return results
