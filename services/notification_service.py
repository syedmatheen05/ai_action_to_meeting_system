import logging
from collections import defaultdict
from datetime import timedelta


from app.constants import ACTIVE_TASK_STATUSES
from app.extensions import db
from app.models import Meeting, Notification, Task, User, UserPreference
from app.utils.timeutil import localnow, start_of_today
from services.email_service import mail_is_configured, send_email

logger = logging.getLogger(__name__)
MAX_EMAIL_ATTEMPTS = 3

PREF_FOR_KIND = {
    "meeting_reminder": "notify_meeting_reminders",
    "task_due": "notify_task_deadlines",
    "task_overdue": "notify_task_deadlines",
    "task_assigned": "notify_task_assignments",
    "meeting_completed": "notify_meeting_completed",
}


def get_preferences(user):
    prefs = user.preferences
    if prefs is None:
        prefs = UserPreference(user_id=user.id)
        db.session.add(prefs)
        db.session.flush()
        db.session.refresh(user)
    return prefs


def create_notification(user, kind, title, message=None, link=None, dedupe_key=None, email=False):
    """Create an in-app notification (None if the user disabled this kind or it is a duplicate).

    With email=True and email enabled in the user's preferences the notification is queued for the next
    email digest (flush_pending_emails). Nothing is ever reported as emailed unless it really was.
    """
    prefs = get_preferences(user)
    flag = PREF_FOR_KIND.get(kind)
    if flag and not getattr(prefs, flag):
        return None
    if dedupe_key and db.session.execute(db.select(Notification.id).where(
            Notification.user_id == user.id, Notification.dedupe_key == dedupe_key)).first():
        return None
    note = Notification(user_id=user.id, kind=kind, title=title[:200], message=(message or "")[:600] or None,
                        link=link, dedupe_key=dedupe_key,
                        email_status="pending" if (email and prefs.email_notifications and mail_is_configured())
                        else "none")
    db.session.add(note)
    db.session.flush()  # the (user_id, dedupe_key) unique constraint is the last line of defence
    return note


def flush_pending_emails():
    """Send one digest email per user for notifications waiting in 'pending'. Returns emails sent."""
    if not mail_is_configured():
        return 0
    pending = db.session.execute(db.select(Notification).where(Notification.email_status == "pending")
                                 .order_by(Notification.id)).scalars().all()
    by_user = defaultdict(list)
    for note in pending:
        by_user[note.user_id].append(note)
    sent = 0
    for user_id, notes in by_user.items():
        user = db.session.get(User, user_id)
        if user is None or not user.is_active:
            for n in notes:
                n.email_status = "failed"
            continue
        lines = [f"Hi {user.name},", ""]
        for n in notes:
            lines.append(f"- {n.title}" + (f": {n.message}" if n.message else ""))
        lines += ["", "Open NEXUS to see details."]
        subject = notes[0].title if len(notes) == 1 else f"NEXUS: {len(notes)} new notifications"
        if send_email(user.email, subject, "\n".join(lines)):
            for n in notes:
                n.email_status = "sent"
            sent += 1
        else:
            for n in notes:
                n.email_attempts = (n.email_attempts or 0) + 1
                if n.email_attempts >= MAX_EMAIL_ATTEMPTS:
                    n.email_status = "failed"
    db.session.commit()
    return sent


def notify_tasks_created(meeting, count):
    if count <= 0:
        return None
    return create_notification(
        meeting.owner, "task_assigned", f"{count} action item(s) created",
        f"From the meeting '{meeting.title}'. Review owners and deadlines.", link=f"/meetings/{meeting.id}#tasks",
        email=True)


def email_assignee(task):
    """Email the task's assignee (a participant with an email). Returns True only if actually sent."""
    person = task.assignee
    owner = task.meeting.owner
    if person is None or not person.email or not get_preferences(owner).notify_task_assignments:
        return False
    due = task.deadline.strftime("%d %b %Y") if task.deadline else "no deadline"
    body = (f"Hi {person.name},\n\n{owner.name} assigned you an action item from the meeting "
            f"'{task.meeting.title}':\n\n- {task.description}\n- Due: {due}\n- Priority: {task.priority}\n")
    return send_email(person.email, f"Action item assigned: {task.description[:60]}", body)


def run_reminders(app=None):
    """Create meeting/task reminder notifications (once each) and send queued digests. Safe to call repeatedly."""
    created = 0
    now = localnow()
    today = start_of_today()

    meetings = db.session.execute(
        db.select(Meeting).where(Meeting.status == "Scheduled", Meeting.is_archived.is_(False),
                                 Meeting.meeting_date >= now, Meeting.meeting_date <= now + timedelta(days=2))
    ).scalars().all()
    for meeting in meetings:
        prefs = get_preferences(meeting.owner)
        if meeting.meeting_date - now <= timedelta(minutes=prefs.reminder_minutes):
            note = create_notification(
                meeting.owner, "meeting_reminder", f"Upcoming meeting: {meeting.title}",
                f"Starts {meeting.meeting_date:%d %b %Y, %I:%M %p}.", link=f"/meetings/{meeting.id}",
                dedupe_key=f"meeting:{meeting.id}:{meeting.meeting_date:%Y%m%d%H%M}", email=True)
            created += 1 if note else 0

    tasks = db.session.execute(
        db.select(Task).where(Task.status.in_(ACTIVE_TASK_STATUSES), Task.deadline.isnot(None),
                              Task.deadline <= now + timedelta(days=7))
    ).scalars().all()
    for task in tasks:
        owner = task.meeting.owner
        prefs = get_preferences(owner)
        key_day = task.deadline.strftime("%Y%m%d")
        if task.deadline < today:
            note = create_notification(
                owner, "task_overdue", "Task overdue", f"{task.description[:120]} (due {task.deadline:%d %b %Y})",
                link=f"/tasks/{task.id}", dedupe_key=f"overdue:{task.id}:{key_day}", email=True)
            task.overdue_notified = True
        elif task.deadline <= now + timedelta(hours=prefs.deadline_reminder_hours):
            note = create_notification(
                owner, "task_due", "Task due soon", f"{task.description[:120]} (due {task.deadline:%d %b %Y})",
                link=f"/tasks/{task.id}", dedupe_key=f"due:{task.id}:{key_day}", email=True)
            task.reminder_sent = True
        else:
            note = None
        created += 1 if note else 0
    db.session.commit()
    flush_pending_emails()
    return created
