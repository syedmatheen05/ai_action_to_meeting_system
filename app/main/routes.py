from flask import Blueprint, flash, jsonify, redirect, render_template, request, url_for
from flask_login import current_user, login_required

from app.extensions import db
from app.models import IssueReport
from app.utils.security import rate_limit
from app.utils.validators import validate_text
from services.activity_service import log_activity

bp = Blueprint("main", __name__)


@bp.get("/")
def index():
    return redirect(url_for("dashboard.index" if current_user.is_authenticated else "auth.login"))


@bp.get("/healthz")
def healthz():
    try:
        db.session.execute(db.text("SELECT 1"))
        return jsonify(status="ok")
    except Exception:  # noqa: BLE001
        return jsonify(status="database unavailable"), 503


@bp.route("/report-issue", methods=["GET", "POST"])
@login_required
@rate_limit(5, 600, scope="issue", per_user=True)
def report_issue():
    if request.method == "POST":
        subject, e1 = validate_text(request.form.get("subject"), 150, "Subject", required=True)
        description, e2 = validate_text(request.form.get("description"), 4000, "Description", required=True)
        if e1 or e2:
            flash(e1 or e2, "error")
        else:
            report = IssueReport(user_id=current_user.id, subject=subject, description=description)
            db.session.add(report)
            db.session.flush()
            log_activity("issue.report", "issue", report.id, subject)
            db.session.commit()
            flash("Thanks - your report was sent to the administrators.", "success")
            return redirect(url_for("dashboard.index"))
    return render_template("report_issue.html")


# ---- URLs of the original application keep working ----
@bp.get("/meeting/new")
def legacy_new():
    return redirect(url_for("meetings.new"), 301)


@bp.get("/meeting/<int:meeting_id>")
def legacy_meeting(meeting_id):
    return redirect(url_for("meetings.detail", meeting_id=meeting_id), 301)


@bp.post("/task/<int:task_id>/status")
def legacy_task_status(task_id):
    return redirect(url_for("tasks.set_status", task_id=task_id), 307)
