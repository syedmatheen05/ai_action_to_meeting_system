"""All dashboard/analytics numbers are computed from real rows (nothing is hard-coded or sampled)."""
from collections import Counter, defaultdict
from datetime import datetime, time, timedelta

from app.constants import ACTIVE_TASK_STATUSES, DEFAULT_ASSIGNEE, TASK_PRIORITIES, TASK_STATUSES
from app.extensions import db
from app.models import ActivityLog, Meeting, MeetingCategory, Task
from app.utils.timeutil import localnow, start_of_today


def _series(counter, order=None):
    labels = list(order) if order else sorted(counter)
    return {"labels": labels, "values": [counter.get(k, 0) for k in labels]}


def _month_key(value):
    return value.strftime("%Y-%m")


def _week_start(value):
    day = value.date() if isinstance(value, datetime) else value
    return day - timedelta(days=day.weekday())


def compute_stats(user_id, start=None, end=None):
    """Statistics for a user's meetings dated within [start, end] (dates, inclusive) and the tasks of those meetings."""
    now = localnow()
    meeting_stmt = db.select(Meeting).where(Meeting.user_id == user_id)
    if start:
        meeting_stmt = meeting_stmt.where(Meeting.meeting_date >= datetime.combine(start, time.min))
    if end:
        meeting_stmt = meeting_stmt.where(Meeting.meeting_date <= datetime.combine(end, time.max))
    meetings = db.session.execute(meeting_stmt).scalars().all()
    ids = [m.id for m in meetings]
    tasks = db.session.execute(db.select(Task).where(Task.meeting_id.in_(ids))).scalars().all() if ids else []

    by_status = Counter(t.status for t in tasks)
    today = start_of_today()
    overdue = [t for t in tasks if t.status in ACTIVE_TASK_STATUSES and t.deadline and t.deadline < today]
    actionable = len(tasks) - by_status.get("Cancelled", 0)
    completion = round(100 * by_status.get("Completed", 0) / actionable) if actionable else 0
    month_start = datetime(now.year, now.month, 1)
    this_month = db.session.execute(db.select(db.func.count(Meeting.id)).where(
        Meeting.user_id == user_id, Meeting.meeting_date >= month_start)).scalar_one()

    categories = {c.id: c.name for c in db.session.execute(db.select(MeetingCategory)).scalars()}
    by_month = Counter(_month_key(m.meeting_date) for m in meetings if m.meeting_date)
    by_category = Counter(categories.get(m.category_id, "Uncategorized") for m in meetings)
    by_type = Counter(m.meeting_type or "Other" for m in meetings)

    completed_weeks = Counter(_week_start(t.completed_at).isoformat() for t in tasks if t.completed_at)
    if completed_weeks:  # continuous weekly axis for a readable trend line
        first, last = min(completed_weeks), max(completed_weeks)
        cursor, weeks = datetime.fromisoformat(first).date(), []
        while cursor.isoformat() <= last:
            weeks.append(cursor.isoformat())
            cursor += timedelta(days=7)
        weekly = {"labels": weeks[-12:], "values": [completed_weeks.get(w, 0) for w in weeks[-12:]]}
    else:
        weekly = {"labels": [], "values": []}

    assignees = defaultdict(lambda: {"assigned": 0, "completed": 0, "overdue": 0})
    for t in tasks:
        name = t.assignee_name or DEFAULT_ASSIGNEE
        if name == DEFAULT_ASSIGNEE or t.status == "Cancelled":
            continue
        row = assignees[name]
        row["assigned"] += 1
        row["completed"] += t.status == "Completed"
        row["overdue"] += t in overdue
    assignee_rows = sorted(({"name": n, **v, "rate": round(100 * v["completed"] / v["assigned"])}
                            for n, v in assignees.items()), key=lambda r: (-r["assigned"], r["name"]))[:15]

    durations = [m.duration_minutes for m in meetings if m.duration_minutes]
    duration_by_month = defaultdict(list)
    for m in meetings:
        if m.duration_minutes and m.meeting_date:
            duration_by_month[_month_key(m.meeting_date)].append(m.duration_minutes)
    months = sorted(duration_by_month)

    return {
        "totals": {
            "meetings": len(meetings), "meetings_this_month": this_month, "tasks": len(tasks),
            "pending": by_status.get("Pending", 0), "in_progress": by_status.get("In Progress", 0),
            "completed": by_status.get("Completed", 0), "cancelled": by_status.get("Cancelled", 0),
            "overdue": len(overdue), "completion_pct": completion,
        },
        "by_status": _series(by_status, TASK_STATUSES),
        "by_priority": _series(Counter(t.priority or "Medium" for t in tasks), TASK_PRIORITIES),
        "meetings_by_month": _series(by_month),
        "by_category": _series(by_category),
        "by_type": _series(by_type),
        "completed_per_week": weekly,
        "assignees": assignee_rows,
        "duration": {
            "average": round(sum(durations) / len(durations)) if durations else 0,
            "total_hours": round(sum(durations) / 60, 1), "count": len(durations),
            "by_month": {"labels": months, "values": [round(sum(duration_by_month[k]) / len(duration_by_month[k]))
                                                     for k in months]},
        },
    }


def dashboard_data(user_id):
    now = localnow()
    stats = compute_stats(user_id)
    upcoming = db.session.execute(
        db.select(Meeting).where(Meeting.user_id == user_id, Meeting.status == "Scheduled",
                                 Meeting.is_archived.is_(False), Meeting.meeting_date >= now)
        .order_by(Meeting.meeting_date).limit(5)).scalars().all()
    recent = db.session.execute(
        db.select(Meeting).where(Meeting.user_id == user_id, Meeting.is_archived.is_(False))
        .order_by(Meeting.created_at.desc()).limit(6)).scalars().all()
    deadlines = db.session.execute(
        db.select(Task).join(Meeting, Task.meeting_id == Meeting.id)
        .where(Meeting.user_id == user_id, Task.status.in_(ACTIVE_TASK_STATUSES), Task.deadline.isnot(None))
        .order_by(Task.deadline).limit(6)).scalars().all()
    activity = db.session.execute(
        db.select(ActivityLog).where(ActivityLog.user_id == user_id).order_by(ActivityLog.id.desc()).limit(8)
    ).scalars().all()
    return {"stats": stats, "upcoming": upcoming, "recent": recent, "deadlines": deadlines, "activity": activity}


def stats_as_text(stats, period_label):
    t = stats["totals"]
    return (f"Period: {period_label}\nMeetings: {t['meetings']}\nTasks: {t['tasks']} (completed {t['completed']}, "
            f"in progress {t['in_progress']}, pending {t['pending']}, cancelled {t['cancelled']}, overdue "
            f"{t['overdue']})\nCompletion rate: {t['completion_pct']}%\n"
            f"Average meeting duration: {stats['duration']['average']} min\n"
            + "\n".join(f"{r['name']}: {r['completed']}/{r['assigned']} completed, {r['overdue']} overdue"
                        for r in stats["assignees"]))
