"""Administrator panel. Every route is guarded by the blueprint-level before_request (server-side), not by hidden UI."""
import os

from flask import Blueprint, abort, current_app, flash, redirect, render_template, request, url_for
from flask_login import current_user, login_required
from sqlalchemy import or_

from app.constants import ISSUE_STATUSES, ROLES
from app.extensions import db
from app.models import (ActivityLog, AIOperation, Document, IssueReport, Meeting, MeetingCategory, Notification, Task,
                        User)
from app.utils.common import like_pattern
from app.utils.security import is_safe_redirect
from app.utils.timeutil import utcnow
from app.utils.validators import validate_text
from services import auth_service
from services.activity_service import log_activity

bp = Blueprint("admin", __name__, url_prefix="/admin")


@bp.before_request
@login_required
def require_admin():
    if not current_user.is_admin:
        abort(403)


def _count(model, *where):
    return db.session.execute(db.select(db.func.count(model.id)).where(*where)).scalar_one()


@bp.get("/")
def index():
    from datetime import timedelta
    day_ago = utcnow() - timedelta(days=1)
    total_ops = _count(AIOperation)
    failed_ops = _count(AIOperation, AIOperation.status == "failed")
    stats = {
        "users": _count(User), "active_users": _count(User, User.is_active_account.is_(True)),
        "admins": _count(User, User.role == "admin"), "meetings": _count(Meeting), "tasks": _count(Task),
        "documents": _count(Document), "storage_mb": round((db.session.execute(
            db.select(db.func.coalesce(db.func.sum(Document.size_bytes), 0))).scalar_one() or 0) / 1048576, 1),
        "ai_total": total_ops, "ai_failed": failed_ops,
        "ai_failure_rate": round(100 * failed_ops / total_ops) if total_ops else 0,
        "ai_failed_24h": _count(AIOperation, AIOperation.status == "failed", AIOperation.created_at >= day_ago),
        "open_issues": _count(IssueReport, IssueReport.status != "Resolved"),
        "events_24h": _count(ActivityLog, ActivityLog.created_at >= day_ago),
    }
    recent = db.session.execute(db.select(ActivityLog).order_by(ActivityLog.id.desc()).limit(10)).scalars().all()
    return render_template("admin/index.html", stats=stats, recent=recent)


@bp.get("/users")
def users():
    q = (request.args.get("q") or "").strip()
    stmt = db.select(User)
    if q:
        stmt = stmt.where(or_(User.name.ilike(like_pattern(q), escape="\\"), User.email.ilike(like_pattern(q), escape="\\")))
    page = db.paginate(stmt.order_by(User.id), page=request.args.get("page", 1, type=int), per_page=25, error_out=False)
    counts = dict(db.session.execute(db.select(Meeting.user_id, db.func.count(Meeting.id)).group_by(Meeting.user_id)).all())
    return render_template("admin/users.html", page=page, q=q, counts=counts, roles=ROLES, reset_link=None)


def _target(user_id):
    return db.get_or_404(User, user_id)


@bp.post("/users/<int:user_id>/toggle")
def toggle_user(user_id):
    user = _target(user_id)
    if user.id == current_user.id:
        flash("You cannot deactivate your own account.", "error")
    else:
        user.is_active_account = not user.is_active
        log_activity("admin.user_active", "user", user.id, f"active={user.is_active}")
        db.session.commit()
        flash(f"{user.email} {'activated' if user.is_active else 'deactivated'}.", "success")
    back = request.referrer
    return redirect(back if is_safe_redirect(back) else url_for("admin.users"))


@bp.post("/users/<int:user_id>/role")
def set_role(user_id):
    user = _target(user_id)
    role = request.form.get("role")
    if role not in ROLES:
        abort(400)
    if user.id == current_user.id and role != "admin":
        flash("You cannot remove your own administrator role.", "error")
    else:
        user.role = role
        log_activity("admin.user_role", "user", user.id, role)
        db.session.commit()
        flash(f"{user.email} is now '{role}'.", "success")
    return redirect(url_for("admin.users"))


@bp.post("/users/<int:user_id>/reset-link")
def reset_link(user_id):
    user = _target(user_id)
    link = auth_service.admin_reset_link(user)
    log_activity("admin.reset_link", "user", user.id, commit=True)
    page = db.paginate(db.select(User).order_by(User.id), per_page=25, error_out=False)
    counts = dict(db.session.execute(db.select(Meeting.user_id, db.func.count(Meeting.id)).group_by(Meeting.user_id)).all())
    return render_template("admin/users.html", page=page, q="", counts=counts, roles=ROLES,
                           reset_link=(user.email, link))


@bp.get("/meetings")
def meetings():
    q = (request.args.get("q") or "").strip()
    stmt = db.select(Meeting)
    if q:
        stmt = stmt.where(Meeting.title.ilike(like_pattern(q), escape="\\"))
    page = db.paginate(stmt.order_by(Meeting.id.desc()), page=request.args.get("page", 1, type=int), per_page=25,
                       error_out=False)
    return render_template("admin/meetings.html", page=page, q=q)


@bp.route("/categories", methods=["GET", "POST"])
def categories():
    if request.method == "POST":
        action = request.form.get("action")
        if action == "add":
            name, error = validate_text(request.form.get("name"), 80, "Category name", required=True)
            color = (request.form.get("color") or "#7f8ba2").strip()
            if not error and (len(color) != 7 or not color.startswith("#")):
                error = "Choose a valid color."
            if not error and db.session.execute(db.select(MeetingCategory.id).where(
                    db.func.lower(MeetingCategory.name) == name.lower())).first():
                error = "That category already exists."
            if error:
                flash(error, "error")
            else:
                db.session.add(MeetingCategory(name=name, color=color))
                log_activity("admin.category_add", "category", None, name)
                db.session.commit()
                flash("Category added.", "success")
        elif action in ("toggle", "rename"):
            category = db.get_or_404(MeetingCategory, request.form.get("id", type=int) or 0)
            if action == "toggle":
                category.is_active = not category.is_active
            else:
                name, error = validate_text(request.form.get("name"), 80, "Category name", required=True)
                if error:
                    flash(error, "error")
                    return redirect(url_for("admin.categories"))
                category.name = name
            log_activity("admin.category_update", "category", category.id)
            db.session.commit()
            flash("Category updated.", "success")
        return redirect(url_for("admin.categories"))
    usage = dict(db.session.execute(db.select(Meeting.category_id, db.func.count(Meeting.id))
                                    .group_by(Meeting.category_id)).all())
    items = db.session.execute(db.select(MeetingCategory).order_by(MeetingCategory.name)).scalars().all()
    return render_template("admin/categories.html", items=items, usage=usage)


@bp.get("/ai-operations")
def ai_operations():
    status = request.args.get("status", "failed")
    stmt = db.select(AIOperation)
    if status in ("failed", "success"):
        stmt = stmt.where(AIOperation.status == status)
    page = db.paginate(stmt.order_by(AIOperation.id.desc()), page=request.args.get("page", 1, type=int), per_page=25,
                       error_out=False)
    return render_template("admin/ai_operations.html", page=page, status=status)


@bp.get("/logs")
def logs():
    page = db.paginate(db.select(ActivityLog).order_by(ActivityLog.id.desc()),
                       page=request.args.get("page", 1, type=int), per_page=40, error_out=False)
    tail = []
    path = current_app.config.get("LOG_FILE")
    if path and os.path.isfile(path):
        with open(path, "r", encoding="utf-8", errors="replace") as handle:
            tail = handle.readlines()[-150:]
    return render_template("admin/logs.html", page=page, tail=tail)


@bp.route("/issues", methods=["GET", "POST"])
def issues():
    if request.method == "POST":
        report = db.get_or_404(IssueReport, request.form.get("id", type=int) or 0)
        status = request.form.get("status")
        if status not in ISSUE_STATUSES:
            abort(400)
        note, error = validate_text(request.form.get("admin_note"), 2000, "Note")
        if error:
            flash(error, "error")
        else:
            report.status, report.admin_note = status, note or None
            if report.user_id:
                from services.notification_service import create_notification
                create_notification(report.user, "info", f"Your issue report is now '{status}'", report.subject,
                                    dedupe_key=f"issue:{report.id}:{status}")
            log_activity("admin.issue_update", "issue", report.id, status)
            db.session.commit()
            flash("Issue updated.", "success")
        return redirect(url_for("admin.issues", status=request.args.get("status", "")))
    status = request.args.get("status", "")
    stmt = db.select(IssueReport)
    if status in ISSUE_STATUSES:
        stmt = stmt.where(IssueReport.status == status)
    page = db.paginate(stmt.order_by(IssueReport.id.desc()), page=request.args.get("page", 1, type=int), per_page=20,
                       error_out=False)
    return render_template("admin/issues.html", page=page, status=status, statuses=ISSUE_STATUSES)
