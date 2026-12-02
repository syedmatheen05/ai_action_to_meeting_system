from datetime import timedelta

from flask import Blueprint, Response, flash, render_template, request
from flask_login import current_user, login_required

from app.utils.security import rate_limit
from app.utils.timeutil import today
from app.utils.validators import parse_deadline
from services import analytics_service, meeting_analysis_service, pipeline_service, report_service
from services.gemini_service import AIServiceError

bp = Blueprint("analytics", __name__, url_prefix="/analytics")


def _range():
    start, e1 = parse_deadline(request.args.get("start"))
    end, e2 = parse_deadline(request.args.get("end"))
    if e1 or e2 or (start and end and start > end):
        flash("Invalid date range; showing all data.", "error")
        return None, None
    return (start.date() if start else None), (end.date() if end else None)


def _label(start, end):
    if not start and not end:
        return "All time"
    return f"{start or 'beginning'} to {end or 'today'}"


@bp.get("/")
@login_required
def index():
    start, end = _range()
    stats = analytics_service.compute_stats(current_user.id, start, end)
    return render_template("analytics/index.html", stats=stats, start=start, end=end, report=None)


@bp.get("/export.csv")
@login_required
def export_csv():
    start, end = _range()
    body = report_service.analytics_csv(analytics_service.compute_stats(current_user.id, start, end))
    return Response(body, mimetype="text/csv", headers={"Content-Disposition": 'attachment; filename="nexus-report.csv"'})


@bp.get("/export.pdf")
@login_required
def export_pdf():
    start, end = _range()
    stats = analytics_service.compute_stats(current_user.id, start, end)
    data = report_service.analytics_pdf(current_user.name, stats, _label(start, end))
    return Response(data, mimetype="application/pdf",
                    headers={"Content-Disposition": 'attachment; filename="nexus-report.pdf"'})


@bp.post("/weekly-report")
@login_required
@rate_limit(5, 600, scope="weekly_report", per_user=True)
def weekly_report():
    end = today()
    start = end - timedelta(days=6)
    stats = analytics_service.compute_stats(current_user.id, start, end)
    report = None
    try:
        report = meeting_analysis_service.weekly_productivity_report(
            analytics_service.stats_as_text(stats, f"{start} to {end}"))
        pipeline_service.record_operation(current_user.id, None, "weekly_report", True)
    except AIServiceError as exc:
        pipeline_service.record_operation(current_user.id, None, "weekly_report", False, exc.user_message)
        flash(exc.user_message, "error")
    return render_template("analytics/index.html", stats=analytics_service.compute_stats(current_user.id),
                           start=None, end=None, report=report, report_period=f"{start} to {end}")
