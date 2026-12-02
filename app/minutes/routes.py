from flask import Blueprint, Response, flash, redirect, render_template, request, url_for
from flask_login import login_required

from app.extensions import db
from app.utils.common import slugify
from app.utils.security import owned_meeting_or_404
from app.utils.validators import validate_text
from services import minutes_service, report_service
from services.activity_service import log_activity

bp = Blueprint("minutes", __name__, url_prefix="/minutes")

FIELDS = (("objectives", "Objectives"), ("agenda", "Agenda"), ("discussion", "Discussion summary"),
          ("decisions", "Decisions taken"), ("action_items", "Notes on action items"), ("next_meeting", "Next meeting"))


@bp.route("/<int:meeting_id>", methods=["GET", "POST"])
@login_required
def edit(meeting_id):
    meeting = owned_meeting_or_404(meeting_id)
    minutes = minutes_service.get_or_create_minutes(meeting)
    if request.method == "POST":
        values, error = {}, None
        for key, label in FIELDS:
            values[key], error = validate_text(request.form.get(key), 20000, label)
            if error:
                break
        if error:
            flash(error, "error")
        else:
            for key, value in values.items():
                setattr(minutes, key, value)
            minutes.generated_from_data = False
            log_activity("minutes.edit", "meeting", meeting.id)
            db.session.commit()
            flash("Minutes saved.", "success")
            return redirect(url_for("minutes.edit", meeting_id=meeting.id))
    db.session.commit()
    return render_template("minutes/edit.html", meeting=meeting, minutes=minutes, fields=FIELDS)


@bp.post("/<int:meeting_id>/regenerate")
@login_required
def regenerate(meeting_id):
    meeting = owned_meeting_or_404(meeting_id)
    minutes_service.regenerate_minutes(meeting)
    log_activity("minutes.regenerate", "meeting", meeting.id)
    db.session.commit()
    flash("Minutes rebuilt from the current meeting data. Your previous edits were replaced.", "success")
    return redirect(url_for("minutes.edit", meeting_id=meeting.id))


@bp.get("/<int:meeting_id>/pdf")
@login_required
def pdf(meeting_id):
    meeting = owned_meeting_or_404(meeting_id)
    minutes = minutes_service.get_or_create_minutes(meeting)
    db.session.commit()
    data = report_service.minutes_pdf(meeting, minutes)
    log_activity("minutes.download", "meeting", meeting.id, commit=True)
    return Response(data, mimetype="application/pdf", headers={
        "Content-Disposition": f'attachment; filename="minutes-{slugify(meeting.title)}.pdf"'})
