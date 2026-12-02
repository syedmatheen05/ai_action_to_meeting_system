import calendar as pycal
from collections import defaultdict
from datetime import date, datetime, time, timedelta

from flask import Blueprint, render_template, request
from flask_login import current_user, login_required

from app.constants import ACTIVE_TASK_STATUSES
from app.extensions import db
from app.models import Meeting, Task
from app.utils.timeutil import localnow, today

bp = Blueprint("calendar", __name__, url_prefix="/calendar")


def _parse_day(raw):
    try:
        return datetime.strptime(raw or "", "%Y-%m-%d").date()
    except ValueError:
        return today()


def _month_add(day, delta):
    index = day.year * 12 + day.month - 1 + delta
    return date(index // 12, index % 12 + 1, 1)


@bp.get("/")
@login_required
def index():
    view = request.args.get("view", "month")
    if view not in ("month", "week", "day"):
        view = "month"
    anchor = _parse_day(request.args.get("date"))
    if view == "month":
        weeks = pycal.Calendar(firstweekday=0).monthdatescalendar(anchor.year, anchor.month)
        first, last = weeks[0][0], weeks[-1][-1]
        prev_day, next_day = _month_add(anchor, -1), _month_add(anchor, 1)
        title = anchor.strftime("%B %Y")
    elif view == "week":
        first = anchor - timedelta(days=anchor.weekday())
        last = first + timedelta(days=6)
        weeks = [[first + timedelta(days=i) for i in range(7)]]
        prev_day, next_day = anchor - timedelta(days=7), anchor + timedelta(days=7)
        title = f"{first:%d %b} – {last:%d %b %Y}"
    else:
        first = last = anchor
        weeks = [[anchor]]
        prev_day, next_day = anchor - timedelta(days=1), anchor + timedelta(days=1)
        title = anchor.strftime("%A, %d %B %Y")

    meetings = db.session.execute(
        db.select(Meeting).where(Meeting.user_id == current_user.id, Meeting.is_archived.is_(False),
                                 Meeting.meeting_date >= datetime.combine(first, time.min),
                                 Meeting.meeting_date <= datetime.combine(last, time.max))
        .order_by(Meeting.meeting_date)).scalars().all()
    tasks = db.session.execute(
        db.select(Task).join(Meeting, Task.meeting_id == Meeting.id)
        .where(Meeting.user_id == current_user.id, Task.status.in_(ACTIVE_TASK_STATUSES),
               Task.deadline >= datetime.combine(first, time.min), Task.deadline <= datetime.combine(last, time.max))
        .order_by(Task.deadline)).scalars().all()
    by_day_meetings, by_day_tasks = defaultdict(list), defaultdict(list)
    for m in meetings:
        by_day_meetings[m.meeting_date.date()].append(m)
    for t in tasks:
        by_day_tasks[t.deadline.date()].append(t)
    now = localnow()
    upcoming = db.session.execute(
        db.select(Meeting).where(Meeting.user_id == current_user.id, Meeting.status == "Scheduled",
                                 Meeting.is_archived.is_(False), Meeting.meeting_date >= now)
        .order_by(Meeting.meeting_date).limit(6)).scalars().all()
    return render_template("calendar/index.html", view=view, anchor=anchor, weeks=weeks, title=title,
                           prev_day=prev_day, next_day=next_day, by_day_meetings=by_day_meetings,
                           by_day_tasks=by_day_tasks, upcoming=upcoming, today=today(), now=now)
