from collections import OrderedDict

from flask import (Blueprint, Response, abort, current_app, flash, redirect, render_template, request, send_file,
                   url_for)
from flask_login import current_user, login_required

from app.extensions import db
from app.models import Document, Transcript
from app.utils.common import slugify
from app.utils.security import owned_meeting_or_404, rate_limit
from app.utils.uploads import UploadError, resolve_upload_path, save_audio_upload
from app.utils.validators import validate_transcript
from services import pipeline_service, report_service, transcription_service
from services.activity_service import log_activity
from services.search_service import search_all

bp = Blueprint("transcription", __name__, url_prefix="/transcripts")


def _back(meeting_id, anchor=""):
    return redirect(url_for("meetings.detail", meeting_id=meeting_id) + anchor)


@bp.get("/search")
@login_required
def search():
    q = (request.args.get("q") or "").strip()
    results = search_all(current_user.id, q, {}, scope="transcripts")["transcripts"] if q else []
    return render_template("transcription/search.html", q=q, results=results)


@bp.get("/<int:meeting_id>")
@login_required
def view(meeting_id):
    meeting = owned_meeting_or_404(meeting_id)
    versions = sorted(meeting.transcripts, key=lambda t: -t.version)
    selected = None
    version_id = request.args.get("v", type=int)
    if version_id:
        selected = next((t for t in versions if t.id == version_id), None)
        if selected is None:
            abort(404)
    selected = selected or meeting.current_transcript
    q = (request.args.get("q") or "").strip()
    segments = list(selected.segments) if selected else []
    if q:
        segments = [s for s in segments if q.lower() in (s.text or "").lower()]
    mode = request.args.get("view", "timeline")
    by_speaker = OrderedDict()
    if mode == "speakers":
        for seg in (selected.segments if selected else []):
            by_speaker.setdefault(seg.speaker or "Unlabelled", []).append(seg)
    return render_template("transcription/view.html", meeting=meeting, versions=versions, selected=selected,
                           segments=segments, q=q, mode=mode, by_speaker=by_speaker,
                           busy=pipeline_service.is_busy(meeting))


@bp.post("/<int:meeting_id>/edit")
@login_required
def edit(meeting_id):
    meeting = owned_meeting_or_404(meeting_id)
    cfg = current_app.config
    text, error = validate_transcript(request.form.get("transcript"), cfg["MIN_TRANSCRIPT_CHARS"],
                                      cfg["MAX_TRANSCRIPT_CHARS"])
    if error:
        flash(error, "error")
    elif pipeline_service.is_busy(meeting):
        flash("The meeting is being processed. Try again in a moment.", "error")
    else:
        segments = transcription_service.parse_plain_transcript(text)
        pipeline_service.save_transcript(meeting, text, "edited", segments=segments)
        log_activity("transcript.edit", "meeting", meeting.id)
        db.session.commit()
        if request.form.get("analyze") == "1":
            pipeline_service.start_processing(meeting, transcribe=False, analyze=True)
            flash("Transcript saved. Analyzing…", "success")
        else:
            flash("Transcript saved as a new version. Re-run the analysis to refresh the summary and tasks.", "success")
    return redirect(url_for("meetings.detail" if request.form.get("analyze") == "1" else "transcription.view",
                            meeting_id=meeting.id))


@bp.post("/<int:meeting_id>/restore/<int:transcript_id>")
@login_required
def restore(meeting_id, transcript_id):
    meeting = owned_meeting_or_404(meeting_id)
    old = next((t for t in meeting.transcripts if t.id == transcript_id), None)
    if old is None:
        abort(404)
    segments = [{"speaker": s.speaker, "start": s.start_seconds, "end": s.end_seconds, "text": s.text}
                for s in old.segments]
    pipeline_service.save_transcript(meeting, old.content, "edited", language=old.language, model=old.model_name,
                                     segments=segments, has_timestamps=old.has_timestamps)
    log_activity("transcript.restore", "meeting", meeting.id, f"v{old.version}")
    db.session.commit()
    flash(f"Version {old.version} restored as the current transcript.", "success")
    return redirect(url_for("transcription.view", meeting_id=meeting.id))


@bp.post("/<int:meeting_id>/retranscribe")
@login_required
@rate_limit(10, 600, scope="retranscribe", per_user=True)
def retranscribe(meeting_id):
    meeting = owned_meeting_or_404(meeting_id)
    if pipeline_service.is_busy(meeting):
        flash("This meeting is already being processed.", "info")
    elif meeting.audio_document is None:
        flash("There is no stored recording for this meeting. Upload an audio file first.", "error")
    else:
        log_activity("transcript.retranscribe", "meeting", meeting.id)
        pipeline_service.start_processing(meeting, transcribe=True, analyze=request.form.get("analyze") == "1")
        flash("Transcription started.", "success")
    return _back(meeting.id)


@bp.post("/<int:meeting_id>/audio")
@login_required
@rate_limit(10, 600, scope="audio_upload", per_user=True)
def upload_audio(meeting_id):
    meeting = owned_meeting_or_404(meeting_id)
    upload = request.files.get("audio")
    if pipeline_service.is_busy(meeting):
        flash("This meeting is already being processed.", "info")
        return _back(meeting.id)
    if not upload or not upload.filename:
        flash("Choose an audio file first.", "error")
        return _back(meeting.id)
    cfg = current_app.config
    try:
        saved = save_audio_upload(upload, pipeline_service.upload_dir("audio"), cfg["MAX_AUDIO_MB"] * 1024 * 1024)
    except UploadError as exc:
        flash(str(exc), "error")
        return _back(meeting.id)
    meeting.audio_filename = saved.original_name
    meeting.documents.append(Document(user_id=current_user.id, kind="audio", original_name=saved.original_name,
                                      stored_name=saved.stored_name, mime_type=saved.mime_type,
                                      size_bytes=saved.size_bytes))
    meeting.status = "Completed" if meeting.status == "Scheduled" else meeting.status
    log_activity("transcript.audio_upload", "meeting", meeting.id, saved.original_name)
    db.session.commit()
    pipeline_service.start_processing(meeting, transcribe=True, analyze=True)
    flash("Recording uploaded. Transcribing and analyzing…", "success")
    return _back(meeting.id)


@bp.get("/<int:meeting_id>/audio")
@login_required
def stream_audio(meeting_id):
    meeting = owned_meeting_or_404(meeting_id)
    audio = meeting.audio_document
    path = resolve_upload_path(pipeline_service.upload_dir("audio"), audio.stored_name) if audio else None
    if not path:
        abort(404)
    return send_file(path, mimetype=audio.mime_type or "audio/mpeg", conditional=True)


@bp.get("/<int:meeting_id>/download.txt")
@login_required
def download(meeting_id):
    meeting = owned_meeting_or_404(meeting_id)
    if not meeting.has_transcript:
        abort(404)
    body = report_service.transcript_text(meeting)
    return Response(body, mimetype="text/plain; charset=utf-8", headers={
        "Content-Disposition": f'attachment; filename="transcript-{slugify(meeting.title)}.txt"'})
