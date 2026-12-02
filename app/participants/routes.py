from flask import Blueprint, abort, current_app, flash, redirect, render_template, request, url_for
from flask_login import current_user, login_required
from sqlalchemy import or_

from app.extensions import db
from app.models import Meeting, MeetingParticipant, Participant, Task
from app.utils.common import like_pattern
from app.utils.validators import validate_email_address, validate_name
from services.activity_service import log_activity

bp = Blueprint("participants", __name__, url_prefix="/participants")


def _mine(participant_id):
    return db.first_or_404(db.select(Participant).where(Participant.id == participant_id,
                                                        Participant.user_id == current_user.id))


@bp.get("/")
@login_required
def index():
    q = (request.args.get("q") or "").strip()
    stmt = db.select(Participant).where(Participant.user_id == current_user.id)
    if q:
        stmt = stmt.where(or_(Participant.name.ilike(like_pattern(q), escape="\\"),
                              Participant.email.ilike(like_pattern(q), escape="\\")))
    page = db.paginate(stmt.order_by(Participant.name), page=request.args.get("page", 1, type=int),
                       per_page=current_app.config["ITEMS_PER_PAGE"], error_out=False)
    ids = [p.id for p in page.items]
    meeting_counts = dict(db.session.execute(
        db.select(MeetingParticipant.participant_id, db.func.count(MeetingParticipant.id))
        .where(MeetingParticipant.participant_id.in_(ids)).group_by(MeetingParticipant.participant_id)).all()) if ids else {}
    open_counts = dict(db.session.execute(
        db.select(Task.assignee_id, db.func.count(Task.id))
        .where(Task.assignee_id.in_(ids), Task.status.in_(("Pending", "In Progress"))).group_by(Task.assignee_id)
    ).all()) if ids else {}
    return render_template("participants/index.html", page=page, q=q, meeting_counts=meeting_counts,
                           open_counts=open_counts)


@bp.post("/")
@login_required
def create():
    name, e1 = validate_name(request.form.get("name"), "participant name")
    email, e2 = validate_email_address(request.form.get("email"), required=False)
    error = e1 or e2
    if not error and email and db.session.execute(db.select(Participant.id).where(
            Participant.user_id == current_user.id, Participant.email == email)).first():
        error = "A participant with this email already exists."
    if error:
        flash(error, "error")
    else:
        person = Participant(user_id=current_user.id, name=name, email=email)
        db.session.add(person)
        db.session.flush()
        log_activity("participant.create", "participant", person.id, name)
        db.session.commit()
        flash("Participant added.", "success")
    return redirect(url_for("participants.index"))


@bp.get("/<int:participant_id>")
@login_required
def detail(participant_id):
    person = _mine(participant_id)
    meetings = [l.meeting for l in sorted(person.links, key=lambda l: l.meeting.meeting_date or l.meeting.created_at,
                                          reverse=True)]
    tasks = db.session.execute(db.select(Task).where(Task.assignee_id == person.id)
                               .order_by(Task.status, Task.deadline.is_(None), Task.deadline)).scalars().all()
    return render_template("participants/detail.html", person=person, meetings=meetings, tasks=tasks)


@bp.post("/<int:participant_id>/update")
@login_required
def update(participant_id):
    person = _mine(participant_id)
    name, e1 = validate_name(request.form.get("name"), "participant name")
    email, e2 = validate_email_address(request.form.get("email"), required=False)
    error = e1 or e2
    if not error and email and db.session.execute(db.select(Participant.id).where(
            Participant.user_id == current_user.id, Participant.email == email, Participant.id != person.id)).first():
        error = "Another participant already uses this email."
    if error:
        flash(error, "error")
    else:
        person.name, person.email = name, email
        for task in db.session.execute(db.select(Task).where(Task.assignee_id == person.id)).scalars():
            task.assignee_name = name
        log_activity("participant.update", "participant", person.id)
        db.session.commit()
        flash("Participant updated.", "success")
    return redirect(url_for("participants.detail", participant_id=person.id))


@bp.post("/<int:participant_id>/delete")
@login_required
def delete(participant_id):
    person = _mine(participant_id)
    log_activity("participant.delete", "participant", person.id, person.name)
    db.session.delete(person)
    db.session.commit()
    flash("Participant deleted. Their tasks keep the assignee name.", "success")
    return redirect(url_for("participants.index"))
