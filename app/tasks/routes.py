from flask import Blueprint, abort, current_app, flash, redirect, render_template, request, url_for
from flask_login import current_user, login_required

from app.constants import ACTIVE_TASK_STATUSES, TASK_STATUSES
from app.extensions import db
from app.models import Meeting
from app.utils.security import is_safe_redirect, owned_meeting_or_404, owned_task_or_404
from app.utils.timeutil import start_of_today
from app.utils.validators import (parse_deadline, validate_priority, validate_task_status, validate_text)
from services import notification_service, task_service
from services.activity_service import log_activity

bp = Blueprint("tasks", __name__, url_prefix="/tasks")


def parse_task_form(form, partial=False):
    description, err = validate_text(form.get("description"), 700, "Task description", required=True)
    if err:
        return None, err
    details, err = validate_text(form.get("details"), 4000, "Details")
    if err:
        return None, err
    assignee, err = validate_text(form.get("assignee_name"), 150, "Assignee")
    if err:
        return None, err
    deadline, err = parse_deadline(form.get("deadline"))
    if err:
        return None, err
    priority, err = validate_priority(form.get("priority"))
    if err:
        return None, err
    status, err = validate_task_status(form.get("status") or "Pending")
    if err:
        return None, err
    category, err = validate_text(form.get("category"), 60, "Category")
    if err:
        return None, err
    return {"description": description, "details": details, "assignee_name": assignee or None, "deadline": deadline,
            "priority": priority, "status": status, "category": category or "General"}, None


def _back(default):
    ref = request.referrer
    return redirect(ref if ref and is_safe_redirect(ref) else default)


@bp.get("/")
@login_required
def index():
    a = request.args
    stmt = task_service.task_query(current_user.id, a)
    page = db.paginate(stmt, page=a.get("page", 1, type=int), per_page=current_app.config["ITEMS_PER_PAGE"],
                       error_out=False)
    assignees = [n for (n,) in db.session.execute(
        db.select(db.distinct(task_service.Task.assignee_name)).join(Meeting, task_service.Task.meeting_id == Meeting.id)
        .where(Meeting.user_id == current_user.id, task_service.Task.assignee_name.isnot(None))
        .order_by(task_service.Task.assignee_name)).all()]
    meetings = db.session.execute(db.select(Meeting).where(Meeting.user_id == current_user.id)
                                  .order_by(Meeting.meeting_date.desc()).limit(100)).scalars().all()
    return render_template("tasks/index.html", page=page, args=a, assignees=assignees, meetings=meetings,
                           today=start_of_today())


@bp.route("/new", methods=["GET", "POST"])
@login_required
def new():
    meetings = db.session.execute(db.select(Meeting).where(Meeting.user_id == current_user.id, Meeting.is_archived.is_(False))
                                  .order_by(Meeting.meeting_date.desc())).scalars().all()
    values = {"meeting_id": request.args.get("meeting_id", type=int) or "", "description": "", "details": "",
              "assignee_name": "", "deadline": "", "priority": "Medium", "status": "Pending", "category": "General"}
    if request.method == "POST":
        values.update({k: request.form.get(k, "") for k in values})
        meeting_id = request.form.get("meeting_id", type=int)
        data, error = parse_task_form(request.form)
        if not meeting_id:
            error = "Choose the meeting this task belongs to."
        if error:
            flash(error, "error")
        else:
            meeting = owned_meeting_or_404(meeting_id)
            task = task_service.create_task(meeting, data, current_user.id, source="manual")
            db.session.commit()
            notice = ""
            if task.assignee_id and task.assignee and task.assignee.email:
                notice = (" Assignment email sent." if notification_service.email_assignee(task)
                          else " (Assignment email could not be sent.)")
            flash("Task created." + notice, "success")
            return redirect(url_for("tasks.detail", task_id=task.id))
    return render_template("tasks/form.html", task=None, values=values, meetings=meetings, participants=[])


@bp.get("/<int:task_id>")
@login_required
def detail(task_id):
    task = owned_task_or_404(task_id)
    return render_template("tasks/detail.html", task=task, today=start_of_today())


@bp.route("/<int:task_id>/edit", methods=["GET", "POST"])
@login_required
def edit(task_id):
    task = owned_task_or_404(task_id)
    values = {"description": task.description, "details": task.details or "",
              "assignee_name": task.assignee_name if not task.is_unassigned else "",
              "deadline": task.deadline.strftime("%Y-%m-%d") if task.deadline else "", "priority": task.priority,
              "status": task.status, "category": task.category or "General"}
    if request.method == "POST":
        values.update({k: request.form.get(k, "") for k in values})
        data, error = parse_task_form(request.form)
        if error:
            flash(error, "error")
        else:
            previous = task.assignee_name
            task_service.update_task(task, data, current_user.id)
            db.session.commit()
            notice = ""
            if task.assignee_name != previous and task.assignee and task.assignee.email:
                notice = (" Assignment email sent." if notification_service.email_assignee(task)
                          else " (Assignment email could not be sent.)")
            flash("Task updated." + notice, "success")
            return redirect(url_for("tasks.detail", task_id=task.id))
    return render_template("tasks/form.html", task=task, values=values, meetings=[task.meeting],
                           participants=task.meeting.participants)


@bp.post("/<int:task_id>/status")
@login_required
def set_status(task_id):
    task = owned_task_or_404(task_id)
    status, error = validate_task_status(request.form.get("status"))
    if error:
        abort(400)
    task_service.change_status(task, status, current_user.id)
    db.session.commit()
    flash(f"Task marked {status.lower()}.", "success")
    return _back(url_for("tasks.detail", task_id=task.id))


@bp.post("/<int:task_id>/comment")
@login_required
def comment(task_id):
    task = owned_task_or_404(task_id)
    content, error = validate_text(request.form.get("content"), 2000, "Comment", required=True)
    if error:
        flash(error, "error")
    else:
        task_service.add_comment(task, current_user.id, content)
        db.session.commit()
        flash("Comment added.", "success")
    return redirect(url_for("tasks.detail", task_id=task.id) + "#comments")


@bp.post("/<int:task_id>/delete")
@login_required
def delete(task_id):
    task = owned_task_or_404(task_id)
    meeting_id = task.meeting_id
    log_activity("task.delete", "task", task.id, task.description[:120])
    db.session.delete(task)
    db.session.commit()
    flash("Task deleted.", "success")
    return redirect(url_for("meetings.detail", meeting_id=meeting_id) + "#tasks")
