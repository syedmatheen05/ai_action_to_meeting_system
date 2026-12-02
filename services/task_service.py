from sqlalchemy import case, or_

from app.constants import ACTIVE_TASK_STATUSES, DEFAULT_ASSIGNEE
from app.extensions import db
from app.models import Meeting, Task, TaskComment, TaskHistory
from app.utils.common import like_pattern
from app.utils.timeutil import start_of_today, utcnow
from services.activity_service import log_activity
from services.participant_service import resolve_assignee

TRACKED_FIELDS = ("description", "details", "assignee_name", "deadline", "priority", "status", "category")

PRIORITY_ORDER = case({"Urgent": 4, "High": 3, "Medium": 2, "Low": 1}, value=Task.priority, else_=0)


def _fmt(value):
    if value is None or value == "":
        return None
    if hasattr(value, "strftime"):
        return value.strftime("%Y-%m-%d")
    return str(value)[:700]


def record_history(task, user_id, field, old, new):
    if _fmt(old) != _fmt(new):
        task.history.append(TaskHistory(user_id=user_id, field=field, old_value=_fmt(old), new_value=_fmt(new)))


def create_task(meeting, data, user_id, source="manual"):
    """Create a task from a validated dict. Resolves the assignee against the meeting's participants."""
    name = (data.get("assignee_name") or DEFAULT_ASSIGNEE).strip() or DEFAULT_ASSIGNEE
    assignee = resolve_assignee(meeting, name)
    status = data.get("status") or "Pending"
    task = Task(description=data["description"][:700], details=data.get("details") or None,
                assignee_name=assignee.name if assignee else name, assignee_id=assignee.id if assignee else None,
                deadline=data.get("deadline"), priority=data.get("priority") or "Medium",
                category=data.get("category") or "General", status=status, source=source,
                completed_at=utcnow() if status == "Completed" else None)
    meeting.tasks.append(task)
    db.session.flush()
    task.history.append(TaskHistory(user_id=user_id, field="created", old_value=None,
                                    new_value=f"{source} task created"))
    log_activity("task.create", "task", task.id, task.description[:120], user_id=user_id)
    return task


def update_task(task, data, user_id):
    """Apply changes from a validated dict and write one history row per changed field."""
    if "assignee_name" in data:
        name = (data["assignee_name"] or DEFAULT_ASSIGNEE).strip() or DEFAULT_ASSIGNEE
        person = resolve_assignee(task.meeting, name)
        data = {**data, "assignee_name": person.name if person else name}
        task.assignee_id = person.id if person else None
    for field in TRACKED_FIELDS:
        if field in data:
            old = getattr(task, field)
            new = data[field]
            if field in ("details",):
                new = new or None
            if _fmt(old) != _fmt(new):
                record_history(task, user_id, field, old, new)
                setattr(task, field, new)
                task.is_edited = True
                if field == "status":
                    task.completed_at = utcnow() if new == "Completed" else None
                    if new in ACTIVE_TASK_STATUSES:
                        task.reminder_sent = False
                        task.overdue_notified = False
                if field == "deadline":
                    task.reminder_sent = False
                    task.overdue_notified = False
    log_activity("task.update", "task", task.id, task.description[:120], user_id=user_id)
    return task


def change_status(task, status, user_id):
    old = task.status
    update_task(task, {"status": status}, user_id)
    if old != status:
        log_activity("task.status", "task", task.id, f"{old} -> {status}", user_id=user_id)
    return task


def add_comment(task, user_id, content):
    comment = TaskComment(user_id=user_id, content=content)
    task.comments.append(comment)
    log_activity("task.comment", "task", task.id, None, user_id=user_id)
    return comment


def task_query(user_id, args):
    """SELECT of the user's tasks filtered/sorted by request args (all values already user-controlled text)."""
    stmt = db.select(Task).join(Meeting, Task.meeting_id == Meeting.id).where(Meeting.user_id == user_id)
    q = (args.get("q") or "").strip()
    if q:
        pattern = like_pattern(q)
        stmt = stmt.where(or_(Task.description.ilike(pattern, escape="\\"), Task.details.ilike(pattern, escape="\\"),
                              Task.assignee_name.ilike(pattern, escape="\\")))
    if args.get("status"):
        stmt = stmt.where(Task.status == args["status"])
    if args.get("priority"):
        stmt = stmt.where(Task.priority == args["priority"])
    if args.get("category"):
        stmt = stmt.where(Task.category == args["category"])
    if args.get("assignee"):
        stmt = stmt.where(Task.assignee_name == args["assignee"])
    meeting_id = args.get("meeting_id", type=int)
    if meeting_id:
        stmt = stmt.where(Task.meeting_id == meeting_id)
    if args.get("overdue") == "1":
        stmt = stmt.where(Task.status.in_(ACTIVE_TASK_STATUSES), Task.deadline.isnot(None),
                          Task.deadline < start_of_today())
    sort = args.get("sort") or "newest"
    order = {
        "deadline": [Task.deadline.is_(None), Task.deadline.asc()],
        "priority": [PRIORITY_ORDER.desc(), Task.deadline.asc()],
        "status": [Task.status.asc(), Task.id.desc()],
        "oldest": [Task.id.asc()],
    }.get(sort, [Task.created_at.desc(), Task.id.desc()])
    return stmt.order_by(*order)
