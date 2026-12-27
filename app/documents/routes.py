from flask import Blueprint, abort, current_app, flash, redirect, request, send_file, url_for
from flask_login import current_user, login_required

from app.extensions import db
from app.models import Document
from app.utils.common import dump_json_list
from app.utils.security import owned_meeting_or_404, rate_limit
from app.utils.uploads import UploadError, remove_file, resolve_upload_path, save_document_upload
from services import document_service, meeting_analysis_service, pipeline_service
from services.activity_service import log_activity
from services.gemini_service import AIServiceError

bp = Blueprint("documents", __name__, url_prefix="/documents")


def _owned_document(document_id):
    return db.first_or_404(db.select(Document).where(
        Document.id == document_id, Document.user_id == current_user.id, Document.kind == "attachment"))


def _to_meeting(meeting_id):
    return redirect(url_for("meetings.detail", meeting_id=meeting_id) + "#documents")


@bp.post("/<int:meeting_id>/upload")
@login_required
@rate_limit(20, 600, scope="doc_upload", per_user=True)
def upload(meeting_id):
    meeting = owned_meeting_or_404(meeting_id)
    files = [f for f in request.files.getlist("documents") if f and f.filename]
    if not files:
        flash("Choose at least one file to upload.", "error")
        return _to_meeting(meeting.id)
    folder = pipeline_service.upload_dir("documents")
    added = 0
    if len(files) > 5:
        flash(f"Only 5 files can be uploaded at once; {len(files) - 5} were skipped.", "error")
    for file in files[:5]:
        try:
            saved = save_document_upload(file, folder, current_app.config["MAX_DOCUMENT_MB"] * 1024 * 1024)
        except UploadError as exc:
            flash(f"{file.filename}: {exc}", "error")
            continue
        meeting.documents.append(Document(
            user_id=current_user.id, kind="attachment", original_name=saved.original_name,
            stored_name=saved.stored_name, mime_type=saved.mime_type, size_bytes=saved.size_bytes,
            extracted_text=document_service.extract_text(saved.path, saved.extension) or None))
        log_activity("document.upload", "meeting", meeting.id, saved.original_name)
        added += 1
    db.session.commit()
    if added:
        flash(f"{added} document(s) uploaded.", "success")
    return _to_meeting(meeting.id)


@bp.get("/<int:document_id>/download")
@login_required
def download(document_id):
    doc = _owned_document(document_id)
    path = resolve_upload_path(pipeline_service.upload_dir("documents"), doc.stored_name)
    if not path:
        abort(404)
    log_activity("document.download", "document", doc.id, doc.original_name, commit=True)
    return send_file(path, as_attachment=True, download_name=doc.original_name,
                     mimetype=doc.mime_type or "application/octet-stream")


@bp.post("/<int:document_id>/delete")
@login_required
def delete(document_id):
    doc = _owned_document(document_id)
    meeting_id = doc.meeting_id
    path = resolve_upload_path(pipeline_service.upload_dir("documents"), doc.stored_name)
    if path:
        remove_file(path)
    log_activity("document.delete", "document", doc.id, doc.original_name)
    db.session.delete(doc)
    db.session.commit()
    flash("Document deleted.", "success")
    return _to_meeting(meeting_id)


@bp.post("/<int:document_id>/summarize")
@login_required
@rate_limit(10, 600, scope="doc_summarize", per_user=True)
def summarize(document_id):
    doc = _owned_document(document_id)
    if not (doc.extracted_text or "").strip():
        flash("No readable text could be extracted from this document (it may be scanned or encrypted).", "error")
        return _to_meeting(doc.meeting_id)
    try:
        summary, points = meeting_analysis_service.summarize_document(doc.extracted_text, doc.meeting.title)
        doc.summary, doc.key_points_json = summary, dump_json_list(points)
        db.session.commit()
        pipeline_service.record_operation(current_user.id, doc.meeting_id, "document_summary", True)
        flash("Document summarized (AI suggestion - please verify).", "success")
    except AIServiceError as exc:
        pipeline_service.record_operation(current_user.id, doc.meeting_id, "document_summary", False, exc.user_message)
        flash(exc.user_message, "error")
    return _to_meeting(doc.meeting_id)
