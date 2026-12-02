from flask import Blueprint, abort, flash, redirect, render_template, request, url_for
from flask_login import current_user, login_required

from app.extensions import db
from app.models import Meeting, MeetingDecision, MeetingSummary, SUMMARY_LIST_FIELDS
from app.utils.security import owned_meeting_or_404, rate_limit
from app.utils.validators import validate_text
from services import meeting_analysis_service as ai
from services import pipeline_service
from services.activity_service import log_activity
from services.gemini_service import AIServiceError

bp = Blueprint("analysis", __name__, url_prefix="/analysis")

LIST_LABELS = {
    "objectives": "Objectives", "agenda": "Agenda covered", "topics": "Important topics",
    "discussion_points": "Main discussion points", "outcomes": "Meeting outcomes", "questions": "Important questions",
    "unresolved": "Unresolved issues", "risks": "Risks and challenges", "follow_ups": "Follow-up requirements",
    "next_steps": "Next steps", "next_agenda": "Suggested next-meeting agenda", "keywords": "Keywords",
    "repeated": "Repeated / duplicate discussion",
}


def _lines(raw, limit=40):
    out, seen = [], set()
    for line in (raw or "").splitlines():
        text = " ".join(line.lstrip("•-* ").split())[:500]
        if text and text.lower() not in seen:
            seen.add(text.lower())
            out.append(text)
    return out[:limit]


@bp.post("/<int:meeting_id>/run")
@login_required
@rate_limit(15, 600, scope="analysis_run", per_user=True)
def run(meeting_id):
    meeting = owned_meeting_or_404(meeting_id)
    if pipeline_service.is_busy(meeting):
        flash("This meeting is already being processed.", "info")
    elif not meeting.has_transcript:
        flash("Add a transcript or recording first.", "error")
    else:
        log_activity("meeting.analyze_requested", "meeting", meeting.id)
        pipeline_service.start_processing(meeting, transcribe=False, analyze=True)
        flash("Analysis started. Your own edits to decisions and tasks are kept.", "success")
    return redirect(url_for("meetings.detail", meeting_id=meeting.id))


@bp.route("/<int:meeting_id>/edit", methods=["GET", "POST"])
@login_required
def edit(meeting_id):
    meeting = owned_meeting_or_404(meeting_id)
    record = meeting.summary_record
    if request.method == "POST":
        summary, e1 = validate_text(request.form.get("summary"), 20000, "Summary")
        executive, e2 = validate_text(request.form.get("executive_summary"), 3000, "Executive summary")
        if e1 or e2:
            flash(e1 or e2, "error")
        else:
            record = record or MeetingSummary()
            meeting.summary_record = record
            meeting.summary, record.executive_summary = summary, executive
            for field in SUMMARY_LIST_FIELDS:
                if f"list_{field}" in request.form:
                    record.set_lst(field, _lines(request.form.get(f"list_{field}")))
            wanted = _lines(request.form.get("decisions"))
            existing = {d.text.lower(): d for d in meeting.decision_rows}
            for row in list(meeting.decision_rows):
                if row.text.lower() not in {w.lower() for w in wanted}:
                    meeting.decision_rows.remove(row)
            for text in wanted:
                row = existing.get(text.lower())
                if row is None:
                    meeting.decision_rows.append(MeetingDecision(text=text, is_ai=False, is_edited=True))
                else:
                    row.is_edited = True
            record.is_edited = True
            log_activity("analysis.edit", "meeting", meeting.id)
            db.session.commit()
            flash("Analysis updated.", "success")
            return redirect(url_for("meetings.detail", meeting_id=meeting.id))
    return render_template("analysis/edit.html", meeting=meeting, record=record, labels=LIST_LABELS)


@bp.post("/<int:meeting_id>/followup-email")
@login_required
@rate_limit(10, 600, scope="followup", per_user=True)
def followup_email(meeting_id):
    meeting = owned_meeting_or_404(meeting_id)
    if not meeting.summary:
        flash("Analyze the meeting first.", "error")
        return redirect(url_for("meetings.detail", meeting_id=meeting.id))
    try:
        draft = ai.draft_followup_email(meeting, current_user.name)
        pipeline_service.record_operation(current_user.id, meeting.id, "followup_email", True)
    except AIServiceError as exc:
        pipeline_service.record_operation(current_user.id, meeting.id, "followup_email", False, exc.user_message)
        flash(exc.user_message, "error")
        return redirect(url_for("meetings.detail", meeting_id=meeting.id))
    emails = [p.email for p in meeting.participants if p.email]
    return render_template("analysis/email.html", meeting=meeting, draft=draft, emails=emails)


@bp.route("/compare", methods=["GET", "POST"])
@login_required
@rate_limit(10, 600, scope="compare", per_user=True)
def compare():
    meetings = db.session.execute(db.select(Meeting).where(
        Meeting.user_id == current_user.id, Meeting.summary != "").order_by(Meeting.meeting_date.desc())
    ).scalars().all()
    result = first = second = None
    if request.method == "POST":
        a, b = request.form.get("a", type=int), request.form.get("b", type=int)
        by_id = {m.id: m for m in meetings}  # only the user's own, analyzed meetings can be compared
        if not a or not b or a == b or a not in by_id or b not in by_id:
            flash("Choose two different analyzed meetings.", "error")
        else:
            first, second = by_id[a], by_id[b]
            try:
                result = ai.compare_meetings(first, second)
                pipeline_service.record_operation(current_user.id, None, "compare", True)
            except AIServiceError as exc:
                pipeline_service.record_operation(current_user.id, None, "compare", False, exc.user_message)
                flash(exc.user_message, "error")
    return render_template("analysis/compare.html", meetings=meetings, result=result, first=first, second=second)
