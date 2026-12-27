from datetime import datetime, time

from flask import (Blueprint, abort, current_app, flash, jsonify, redirect, render_template, request, url_for)
from flask_login import current_user, login_required
from sqlalchemy import or_

from app.constants import MEETING_STATUSES
from app.extensions import db
from app.meetings.forms import blank_form_values, consume_form_token, issue_form_token, parse_meeting_form
from app.models import (ChatMessage, Document, Meeting, MeetingParticipant, Participant)
from app.utils.common import like_pattern
from app.utils.security import is_safe_redirect, owned_meeting_or_404, rate_limit
from app.utils.timeutil import localnow
from app.utils.uploads import UploadError, remove_file, save_audio_upload
from app.utils.validators import parse_datetime, validate_transcript
from services import notification_service, pipeline_service
from services.activity_service import log_activity
from services.document_service import delete_document_files
from services.participant_service import link_participants

bp = Blueprint("meetings", __name__, url_prefix="/meetings")


@bp.get("/")
@login_required
def index():
    a = request.args
    stmt = db.select(Meeting).where(Meeting.user_id == current_user.id)
    stmt = stmt.where(Meeting.is_archived.is_(a.get("archived") == "1"))
    q = (a.get("q") or "").strip()
    if q:
        p = like_pattern(q)
        stmt = stmt.where(or_(Meeting.title.ilike(p, escape="\\"), Meeting.description.ilike(p, escape="\\"),
                              Meeting.summary.ilike(p, escape="\\"), Meeting.tags.ilike(p, escape="\\")))
    if a.get("status") in MEETING_STATUSES:
        stmt = stmt.where(Meeting.status == a["status"])
    if a.get("category_id", type=int):
        stmt = stmt.where(Meeting.category_id == a.get("category_id", type=int))
    if a.get("meeting_type"):
        stmt = stmt.where(Meeting.meeting_type == a["meeting_type"])
    start, _ = parse_datetime(a.get("date_from"))
    end, _ = parse_datetime(a.get("date_to"))
    if start:
        stmt = stmt.where(Meeting.meeting_date >= start)
    if end:
        stmt = stmt.where(Meeting.meeting_date <= datetime.combine(end.date(), time.max))
    page = db.paginate(stmt.order_by(Meeting.meeting_date.desc(), Meeting.id.desc()),
                       page=a.get("page", 1, type=int), per_page=current_app.config["ITEMS_PER_PAGE"], error_out=False)
    return render_template("meetings/index.html", page=page, args=a)


@bp.route("/new", methods=["GET", "POST"])
@login_required
@rate_limit(30, 600, scope="meeting_create", per_user=True)
def new():
    cfg = current_app.config
    values = blank_form_values()
    if request.args.get("date"):
        when, _ = parse_datetime(request.args["date"])
        if when:
            values = blank_form_values(when.replace(hour=9, minute=0) if when.hour == 0 else when)
    if request.args.get("mode") == "schedule":
        values["status"] = "Scheduled"
    if request.method == "POST":
        values.update({k: request.form.get(k, "") for k in values})
        if not consume_form_token(request.form.get("form_token")):
            flash("That form was already submitted. Check your meetings list before submitting again.", "info")
            return redirect(url_for("meetings.index"))
        transcript = (request.form.get("transcript") or "").strip()
        audio_file = request.files.get("audio")
        has_audio = bool(audio_file and audio_file.filename)
        data, error = parse_meeting_form(request.form, require_title=not (transcript or has_audio))
        if not error and transcript:
            _, error = validate_transcript(transcript, cfg["MIN_TRANSCRIPT_CHARS"], cfg["MAX_TRANSCRIPT_CHARS"])
        saved = None
        if not error and has_audio:
            try:
                saved = save_audio_upload(audio_file, pipeline_service.upload_dir("audio"),
                                          cfg["MAX_AUDIO_MB"] * 1024 * 1024)
            except UploadError as exc:
                error = str(exc)
        if not error and transcript and db.session.execute(db.select(Meeting.id).where(
                Meeting.user_id == current_user.id, Meeting.transcript == transcript)).first():
            existing = db.session.execute(db.select(Meeting).where(
                Meeting.user_id == current_user.id, Meeting.transcript == transcript)).scalars().first()
            if saved:
                remove_file(saved.path)  # no meeting will refer to it
            flash("A meeting with this exact transcript already exists.", "info")
            return redirect(url_for("meetings.detail", meeting_id=existing.id))
        if error:
            flash(error + (" Please choose the audio file again." if has_audio else ""), "error")
            return render_template("meetings/form.html", meeting=None, values=values, token=issue_form_token(),
                                   participants_text=values["participants"])
        participants = data.pop("participants")
        has_content = bool(transcript or saved)
        meeting = Meeting(user_id=current_user.id, **data)
        meeting.title = data["title"] or "Untitled meeting"
        meeting.auto_title = not data["title"]
        meeting.meeting_date = data["meeting_date"] or localnow()
        if has_content:
            meeting.status = "Completed"
        meeting.audio_filename = saved.original_name if saved else None
        db.session.add(meeting)
        db.session.flush()
        link_participants(meeting, participants)
        if saved:
            meeting.documents.append(Document(user_id=current_user.id, kind="audio", original_name=saved.original_name,
                                              stored_name=saved.stored_name, mime_type=saved.mime_type,
                                              size_bytes=saved.size_bytes))
        if transcript:
            pipeline_service.save_transcript(meeting, transcript, "manual")
        log_activity("meeting.create", "meeting", meeting.id, meeting.title)
        db.session.commit()
        if has_content:
            pipeline_service.start_processing(meeting, transcribe=bool(saved) and not transcript, analyze=True)
            flash("Meeting saved. " + ("Transcribing and analyzing the recording…" if (saved and not transcript)
                                        else "Analyzing the transcript…"), "success")
        else:
            flash("Meeting scheduled." if meeting.status == "Scheduled" else "Meeting created.", "success")
        return redirect(url_for("meetings.detail", meeting_id=meeting.id))
    return render_template("meetings/form.html", meeting=None, values=values, token=issue_form_token(),
                           participants_text="")


@bp.get("/<int:meeting_id>")
@login_required
def detail(meeting_id):
    meeting = owned_meeting_or_404(meeting_id)
    chat = db.session.execute(db.select(ChatMessage).where(
        ChatMessage.meeting_id == meeting.id, ChatMessage.user_id == current_user.id)
        .order_by(ChatMessage.id)).scalars().all()
    return render_template("meetings/detail.html", meeting=meeting, chat=chat, busy=pipeline_service.is_busy(meeting),
                           now=localnow())


@bp.get("/<int:meeting_id>/status.json")
@login_required
def status_json(meeting_id):
    meeting = owned_meeting_or_404(meeting_id)
    busy = pipeline_service.is_busy(meeting)
    return jsonify(status=meeting.ai_status, busy=busy, error=meeting.ai_error,
                   has_transcript=meeting.has_transcript)


@bp.route("/<int:meeting_id>/edit", methods=["GET", "POST"])
@login_required
def edit(meeting_id):
    meeting = owned_meeting_or_404(meeting_id)
    if request.method == "POST":
        data, error = parse_meeting_form(request.form)
        if error:
            flash(error, "error")
        else:
            participants = data.pop("participants")
            for key, value in data.items():
                if key == "meeting_date" and value is None:
                    continue
                setattr(meeting, key, value)
            meeting.auto_title = False
            if participants:
                link_participants(meeting, participants)
            log_activity("meeting.update", "meeting", meeting.id, meeting.title)
            db.session.commit()
            flash("Meeting updated.", "success")
            return redirect(url_for("meetings.detail", meeting_id=meeting.id))
    values = {
        "title": meeting.title, "description": meeting.description or "",
        "meeting_date": meeting.meeting_date.strftime("%Y-%m-%dT%H:%M") if meeting.meeting_date else "",
        "duration_minutes": meeting.duration_minutes or "", "location": meeting.location or "",
        "meeting_link": meeting.meeting_link or "", "meeting_type": meeting.meeting_type or "Other",
        "status": meeting.status or "Completed", "category_id": meeting.category_id or "", "tags": meeting.tags or "",
        "participants": "", "transcript": ""}
    if request.method == "POST":
        values.update({k: request.form.get(k, values[k]) for k in values})
    return render_template("meetings/form.html", meeting=meeting, values=values, token=None, participants_text="")


@bp.post("/<int:meeting_id>/delete")
@login_required
def delete(meeting_id):
    meeting = owned_meeting_or_404(meeting_id)
    title = meeting.title
    delete_document_files(meeting.documents)
    log_activity("meeting.delete", "meeting", meeting.id, title)
    db.session.delete(meeting)
    db.session.commit()
    flash(f"Meeting '{title}' deleted.", "success")
    return redirect(url_for("meetings.index"))


@bp.post("/<int:meeting_id>/archive")
@login_required
def archive(meeting_id):
    meeting = owned_meeting_or_404(meeting_id)
    meeting.is_archived = not meeting.is_archived
    log_activity("meeting.archive" if meeting.is_archived else "meeting.unarchive", "meeting", meeting.id)
    db.session.commit()
    flash("Meeting archived." if meeting.is_archived else "Meeting restored.", "success")
    return redirect(url_for("meetings.index") if meeting.is_archived else url_for("meetings.detail",
                                                                                   meeting_id=meeting.id))


@bp.post("/<int:meeting_id>/status")
@login_required
def set_status(meeting_id):
    meeting = owned_meeting_or_404(meeting_id)
    status = request.form.get("status")
    if status not in MEETING_STATUSES:
        abort(400)
    previous, meeting.status = meeting.status, status
    log_activity("meeting.status", "meeting", meeting.id, f"{previous} -> {status}")
    if status == "Completed" and previous != "Completed":
        notification_service.create_notification(
            meeting.owner, "meeting_completed", f"Meeting completed: {meeting.title}",
            "Add a transcript or recording to extract decisions and action items.", link=f"/meetings/{meeting.id}",
            dedupe_key=f"completed:{meeting.id}")
    db.session.commit()
    flash(f"Meeting marked as {status.lower()}.", "success")
    back = request.referrer
    return redirect(back if is_safe_redirect(back) else url_for("meetings.detail", meeting_id=meeting.id))


@bp.post("/<int:meeting_id>/participants")
@login_required
def add_participants(meeting_id):
    from app.utils.validators import parse_participant_lines
    meeting = owned_meeting_or_404(meeting_id)
    try:
        pairs = parse_participant_lines(request.form.get("participants"))
    except ValueError as exc:
        flash(str(exc), "error")
        return redirect(url_for("meetings.detail", meeting_id=meeting.id) + "#participants")
    if not pairs:
        flash("Enter at least one participant (Name, email).", "error")
    else:
        link_participants(meeting, pairs)
        log_activity("meeting.participants_add", "meeting", meeting.id, f"{len(pairs)} added")
        db.session.commit()
        flash("Participants added.", "success")
    return redirect(url_for("meetings.detail", meeting_id=meeting.id) + "#participants")


@bp.post("/<int:meeting_id>/participants/<int:participant_id>/update")
@login_required
def update_participant(meeting_id, participant_id):
    meeting = owned_meeting_or_404(meeting_id)
    link = next((l for l in meeting.links if l.participant_id == participant_id), None)
    if link is None:
        abort(404)
    if request.form.get("remove"):
        db.session.delete(link)
        flash("Participant removed from this meeting.", "success")
    else:
        link.role = (request.form.get("role") or "Attendee").strip()[:80]
        link.responsibility = (request.form.get("responsibility") or "").strip()[:300] or None
        flash("Participant updated.", "success")
    log_activity("meeting.participants_update", "meeting", meeting.id)
    db.session.commit()
    return redirect(url_for("meetings.detail", meeting_id=meeting.id) + "#participants")
