"""Audio/transcript -> saved meeting results. This is the workflow that was repaired.

Why it is built this way (the original did everything inside one blocking request):
  * every step is persisted before the next one starts - a transcript that was produced is never lost because the
    analysis afterwards failed;
  * the work runs in a background thread and the page polls /meetings/<id>/status, so there is no long-lived HTTP
    request that proxies/browsers can time out;
  * failures set ai_status='failed' + a friendly ai_error and are written to ai_operation, and the meeting page
    offers "Retry transcription" / "Retry analysis" - success is only shown when the data is really saved;
  * a meeting that is already transcribing/analyzing refuses a second job (no duplicate submissions).
"""
import logging
import threading
import time
from datetime import timedelta

from flask import current_app

from app.extensions import db
from app.models import (AIOperation, Meeting, MeetingCategory, MeetingDecision, MeetingSummary, Transcript,
                        TranscriptSegment)
from app.utils.timeutil import localnow, utcnow
from app.utils.uploads import remove_file, resolve_upload_path, subfolder
from services import meeting_analysis_service, notification_service, task_service, transcription_service
from services.activity_service import log_activity
from services.gemini_service import AIServiceError
from services.participant_service import resolve_assignee

logger = logging.getLogger(__name__)


def upload_dir(kind):
    return subfolder(current_app.config["UPLOAD_FOLDER"], kind)


def record_operation(user_id, meeting_id, operation, ok, error=None, started=None, model=None):
    try:
        db.session.add(AIOperation(
            user_id=user_id, meeting_id=meeting_id, operation=operation, status="success" if ok else "failed",
            error_message=(error or "")[:500] or None, model_name=model,
            duration_ms=int((time.monotonic() - started) * 1000) if started else None))
        db.session.commit()
    except Exception:  # noqa: BLE001
        db.session.rollback()
        logger.exception("Could not record AI operation")


def is_busy(meeting):
    """True while a job is running; a job older than AI_STALE_MINUTES is treated as dead so the user can retry."""
    if meeting.ai_status not in ("transcribing", "analyzing"):
        return False
    started = meeting.ai_updated_at or utcnow()
    return utcnow() - started < timedelta(minutes=current_app.config.get("AI_STALE_MINUTES", 20))


def set_status(meeting, status, error=None):
    meeting.ai_status = status
    meeting.ai_error = error
    meeting.ai_updated_at = utcnow()
    db.session.commit()


def save_transcript(meeting, text, source, language=None, model=None, segments=None, has_timestamps=False):
    """Store a new current transcript version and keep Meeting.transcript (the searchable copy) in sync."""
    for old in meeting.transcripts:
        old.is_current = False
    version = max([t.version for t in meeting.transcripts] or [0]) + 1
    transcript = Transcript(version=version, content=text, language=language or None, source=source,
                            model_name=model, has_timestamps=has_timestamps, is_current=True)
    for position, seg in enumerate(segments or []):
        transcript.segments.append(TranscriptSegment(
            position=position, speaker=seg.get("speaker"), start_seconds=seg.get("start"),
            end_seconds=seg.get("end"), text=seg["text"]))
    meeting.transcripts.append(transcript)
    meeting.transcript = text
    return transcript


def apply_analysis(meeting, data):
    """Persist a validated analysis dict: summary, structured lists, decisions and tasks (without destroying edits)."""
    meeting.summary = data["summary"]
    record = meeting.summary_record or MeetingSummary()
    record.executive_summary = data["executive_summary"]
    record.tone, record.tone_notes = data["tone"] or None, data["tone_notes"] or None
    record.set_lst("topics", data["topics"])
    record.set_lst("discussion_points", data["discussion_points"])
    record.set_lst("keywords", data["keywords"])
    record.set_lst("outcomes", data["outcomes"])
    record.set_lst("questions", data["questions"])
    record.set_lst("unresolved", data["unresolved_issues"])
    record.set_lst("risks", data["risks"])
    record.set_lst("follow_ups", data["follow_ups"])
    record.set_lst("next_steps", data["next_steps"])
    record.set_lst("repeated", data["repeated_topics"])
    record.set_lst("next_agenda", data["next_meeting_agenda"])
    record.set_lst("objectives", data["objectives"])
    record.set_lst("agenda", data["agenda"])
    record.model_name = current_app.config.get("GEMINI_TEXT_MODEL")
    record.is_edited = False
    record.generated_at = utcnow()
    meeting.summary_record = record

    for row in [d for d in meeting.decision_rows if d.is_ai and not d.is_edited]:
        meeting.decision_rows.remove(row)
    kept = {d.text.lower() for d in meeting.decision_rows}
    for text in data["decisions"]:
        if text.lower() not in kept:
            meeting.decision_rows.append(MeetingDecision(text=text, is_ai=True))

    for task in [t for t in meeting.tasks if t.source == "ai" and not t.is_edited and t.status == "Pending"]:
        meeting.tasks.remove(task)
    existing = {t.description.lower() for t in meeting.tasks}
    created = []
    for item in data["action_items"]:
        if item["description"].lower() in existing:
            continue
        existing.add(item["description"].lower())
        created.append(task_service.create_task(meeting, {
            "description": item["description"], "assignee_name": item["assignee"],
            "deadline": meeting_analysis_service.parse_deadline(item["deadline"]),
            "priority": item["priority"], "category": item["category"]}, meeting.user_id, source="ai"))

    if meeting.auto_title and data["suggested_title"]:
        meeting.title, meeting.auto_title = data["suggested_title"], False
    if not meeting.category_id and data["suggested_category"]:
        category = db.session.execute(db.select(MeetingCategory).where(
            MeetingCategory.name == data["suggested_category"], MeetingCategory.is_active.is_(True))).scalar_one_or_none()
        if category:
            meeting.category_id = category.id
    if meeting.status == "Scheduled":
        meeting.status = "Completed"
    return created


def _fail(meeting_id, user_id, operation, exc_message, started, model, stage_label):
    db.session.rollback()
    meeting = db.session.get(Meeting, meeting_id)
    if meeting is not None:
        set_status(meeting, "failed", f"{stage_label} failed: {exc_message}")
    record_operation(user_id, meeting_id, operation, False, exc_message, started, model)


def process_meeting(meeting_id, transcribe, analyze):
    """Run the requested stages for a meeting. Returns True when every requested stage succeeded."""
    meeting = db.session.get(Meeting, meeting_id)
    if meeting is None:
        return False
    user_id = meeting.user_id
    cfg = current_app.config

    if transcribe:
        started = time.monotonic()
        try:
            set_status(meeting, "transcribing")
            audio = meeting.audio_document
            path = resolve_upload_path(upload_dir("audio"), audio.stored_name) if audio else None
            if path is None:
                raise AIServiceError("The recording is no longer available. Upload the audio again.", 410)
            result = transcription_service.transcribe_file(path, audio.mime_type or "audio/mp3")
            save_transcript(meeting, result.text, "audio" if len(meeting.transcripts) == 0 else "retranscribed",
                            language=result.language, model=cfg.get("GEMINI_AUDIO_MODEL"),
                            segments=result.segments, has_timestamps=result.has_timestamps)
            meeting.ai_error = None
            db.session.commit()
            record_operation(user_id, meeting_id, "transcription", True, None, started, cfg.get("GEMINI_AUDIO_MODEL"))
            meeting = db.session.get(Meeting, meeting_id)
            if not cfg.get("KEEP_AUDIO", True) and audio is not None:
                remove_file(path)
                db.session.delete(audio)
                db.session.commit()
                meeting = db.session.get(Meeting, meeting_id)
        except AIServiceError as exc:
            _fail(meeting_id, user_id, "transcription", exc.user_message, started, cfg.get("GEMINI_AUDIO_MODEL"),
                  "Transcription")
            return False
        except Exception:  # noqa: BLE001 - never leave the meeting stuck in 'transcribing'
            logger.exception("Unexpected transcription failure for meeting %s", meeting_id)
            _fail(meeting_id, user_id, "transcription", "Unexpected error while saving the transcript.", started,
                  cfg.get("GEMINI_AUDIO_MODEL"), "Transcription")
            return False

    if analyze:
        started = time.monotonic()
        try:
            set_status(meeting, "analyzing")
            categories = [c.name for c in db.session.execute(
                db.select(MeetingCategory).where(MeetingCategory.is_active.is_(True))).scalars()]
            data = meeting_analysis_service.analyze_transcript(
                meeting.transcript, localnow(), categories, [p.name for p in meeting.participants])
            created = apply_analysis(meeting, data)
            meeting.ai_status, meeting.ai_error, meeting.ai_updated_at = "completed", None, utcnow()
            db.session.commit()
            record_operation(user_id, meeting_id, "analysis", True, None, started, cfg.get("GEMINI_TEXT_MODEL"))
            meeting = db.session.get(Meeting, meeting_id)
            notification_service.create_notification(
                meeting.owner, "meeting_completed", f"Analysis ready: {meeting.title}",
                f"{len(created)} action item(s) extracted.", link=f"/meetings/{meeting.id}",
                dedupe_key=f"analysis:{meeting.id}:{meeting.ai_updated_at:%Y%m%d%H%M%S}", email=True)
            notification_service.notify_tasks_created(meeting, len(created))
            log_activity("meeting.analyzed", "meeting", meeting.id, f"{len(created)} tasks", user_id=user_id)
            db.session.commit()
            notification_service.flush_pending_emails()
        except AIServiceError as exc:
            _fail(meeting_id, user_id, "analysis", exc.user_message, started, cfg.get("GEMINI_TEXT_MODEL"), "Analysis")
            return False
        except Exception:  # noqa: BLE001
            logger.exception("Unexpected analysis failure for meeting %s", meeting_id)
            _fail(meeting_id, user_id, "analysis", "Unexpected error while saving the analysis.", started,
                  cfg.get("GEMINI_TEXT_MODEL"), "Analysis")
            return False
    return True


def start_processing(meeting, transcribe, analyze):
    """Mark the meeting as busy and run the job (background thread, or inline when AI_ASYNC is False)."""
    meeting.ai_status = "transcribing" if transcribe else "analyzing"
    meeting.ai_error = None
    meeting.ai_updated_at = utcnow()
    db.session.commit()
    meeting_id = meeting.id
    app = current_app._get_current_object()

    def job():
        with app.app_context():
            try:
                process_meeting(meeting_id, transcribe, analyze)
            except Exception:  # noqa: BLE001
                logger.exception("Processing job crashed for meeting %s", meeting_id)
            finally:
                db.session.remove()

    if app.config.get("AI_ASYNC", True):
        threading.Thread(target=job, name=f"nexus-ai-{meeting_id}", daemon=True).start()
    else:
        process_meeting(meeting_id, transcribe, analyze)
