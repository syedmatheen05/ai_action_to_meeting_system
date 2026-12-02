"""The repaired audio/transcript -> analysis -> saved results workflow, end to end (Gemini is faked)."""
from app.extensions import db
from app.models import AIOperation, Document, Meeting, Notification
from services.gemini_service import AIServiceError
from tests.conftest import TRANSCRIPT, meeting_id_from, new_meeting, post_audio, wav_bytes


def _meeting(app, mid):
    return db.session.get(Meeting, mid)


def test_manual_transcript_is_analyzed_and_saved(app, auth_client):
    r = new_meeting(auth_client)
    mid = meeting_id_from(r)
    with app.app_context():
        m = _meeting(app, mid)
        assert m.ai_status == "completed" and m.ai_error is None
        assert m.summary and m.decisions == ["Launch on Friday"]
        assert {t.description for t in m.tasks} == {"Prepare release notes", "Book demo room"}
        notes = {t.description: t for t in m.tasks}
        assert notes["Prepare release notes"].assignee_name == "Asha"       # matched to a participant
        assert notes["Prepare release notes"].assignee_id is not None
        assert notes["Prepare release notes"].priority == "High"
        assert notes["Prepare release notes"].deadline.strftime("%Y-%m-%d") == "2030-01-15"
        assert notes["Book demo room"].is_unassigned and notes["Book demo room"].deadline is None
        assert m.current_transcript.source == "manual" and m.transcript == TRANSCRIPT
        assert m.summary_record.lst("unresolved") == ["Budget"]
        assert db.session.execute(db.select(AIOperation).where(AIOperation.status == "success")).scalars().all()
    page = auth_client.get(f"/meetings/{mid}")
    assert page.status_code == 200 and b"Launch on Friday" in page.data and b"Prepare release notes" in page.data


def test_blank_title_gets_ai_title_and_category(app, auth_client):
    mid = meeting_id_from(new_meeting(auth_client, title=""))
    with app.app_context():
        m = _meeting(app, mid)
        assert m.title == "Launch planning sync" and m.auto_title is False
        assert m.category is not None and m.category.name == "Planning"


def test_audio_upload_transcribes_then_analyzes(app, auth_client, gemini):
    r = post_audio(auth_client)
    assert r.status_code == 302
    mid = meeting_id_from(r)
    with app.app_context():
        m = _meeting(app, mid)
        assert m.ai_status == "completed"
        t = m.current_transcript
        assert t.source == "audio" and t.language == "English" and t.has_timestamps
        assert [s.speaker for s in t.segments] == ["Speaker 1", "Speaker 2"] and t.segments[1].start_seconds == 9
        assert "We agreed to launch on Friday." in m.transcript
        assert m.audio_document is not None and len(m.tasks) == 2
    assert gemini.transcribe_calls == 1
    assert auth_client.get(f"/transcripts/{mid}").status_code == 200
    assert auth_client.get(f"/transcripts/{mid}?view=speakers").status_code == 200
    assert b"We agreed" in auth_client.get(f"/transcripts/{mid}/download.txt").data


def test_plain_text_fallback_when_structured_answer_unusable(app, auth_client, gemini):
    gemini.structured = False
    mid = meeting_id_from(post_audio(auth_client))
    with app.app_context():
        m = _meeting(app, mid)
        assert m.ai_status == "completed" and not m.current_transcript.has_timestamps
        assert m.current_transcript.segments[0].speaker == "Speaker 1"


def test_transcription_failure_is_visible_and_retryable(app, auth_client, gemini):
    gemini.fail_transcription = AIServiceError("Gemini quota reached.", 429)
    mid = meeting_id_from(post_audio(auth_client))
    with app.app_context():
        m = _meeting(app, mid)
        assert m.ai_status == "failed" and "Transcription failed" in m.ai_error and "quota" in m.ai_error
        assert not m.has_transcript and m.audio_document is not None    # the recording was kept for retry
        failed = db.session.execute(db.select(AIOperation).where(AIOperation.status == "failed")).scalars().all()
        assert failed and failed[0].operation == "transcription"
    page = auth_client.get(f"/meetings/{mid}")
    assert b"Retry transcription" in page.data and b"quota" in page.data
    gemini.fail_transcription = None
    assert auth_client.post(f"/transcripts/{mid}/retranscribe", data={"analyze": "1"}).status_code == 302
    with app.app_context():
        m = _meeting(app, mid)
        assert m.ai_status == "completed" and m.has_transcript and len(m.tasks) == 2


def test_analysis_failure_keeps_transcript_and_can_retry(app, auth_client, gemini):
    gemini.fail_analysis = AIServiceError("The AI returned an unreadable response. Please try again.")
    mid = meeting_id_from(new_meeting(auth_client))
    with app.app_context():
        m = _meeting(app, mid)
        assert m.ai_status == "failed" and "Analysis failed" in m.ai_error
        assert m.transcript == TRANSCRIPT and m.tasks == []     # user input preserved, nothing fabricated
    assert b"Retry analysis" in auth_client.get(f"/meetings/{mid}").data
    gemini.fail_analysis = None
    auth_client.post(f"/analysis/{mid}/run")
    with app.app_context():
        assert _meeting(app, mid).ai_status == "completed"


def test_invalid_analysis_json_is_rejected_not_saved(app, auth_client, gemini):
    gemini.analysis = {"summary": "", "action_items": "oops"}
    mid = meeting_id_from(new_meeting(auth_client))
    with app.app_context():
        m = _meeting(app, mid)
        assert m.ai_status == "failed" and not m.summary and m.tasks == []


def test_rerun_keeps_user_edits(app, auth_client):
    mid = meeting_id_from(new_meeting(auth_client))
    with app.app_context():
        task = next(t for t in _meeting(app, mid).tasks if t.description == "Book demo room")
        tid = task.id
    auth_client.post(f"/tasks/{tid}/edit", data={"description": "Book the big demo room", "priority": "Low",
                                                 "status": "In Progress", "category": "General"})
    auth_client.post(f"/analysis/{mid}/run")
    with app.app_context():
        descriptions = [t.description for t in _meeting(app, mid).tasks]
        assert "Book the big demo room" in descriptions          # edited task kept
        assert descriptions.count("Prepare release notes") == 1  # unedited AI task replaced, not duplicated


def test_rejects_invalid_audio_and_keeps_form_data(app, auth_client):
    r = post_audio(auth_client, content=b"this is not audio at all, just text")
    assert r.status_code == 200 and b"valid audio" in r.data
    r = post_audio(auth_client, name="malware.exe")
    assert r.status_code == 200 and b"Unsupported" in r.data
    with app.app_context():
        assert db.session.execute(db.select(Meeting)).scalars().all() == []


def test_duplicate_submission_is_blocked(app, auth_client):
    page = auth_client.get("/meetings/new")
    token = page.get_data(as_text=True).split('name="form_token" value="')[1].split('"')[0]
    data = {"title": "Once", "transcript": TRANSCRIPT + " unique", "form_token": token}
    first = auth_client.post("/meetings/new", data=data)
    second = auth_client.post("/meetings/new", data=data)
    assert first.status_code == 302 and second.status_code == 302
    with app.app_context():
        assert len(db.session.execute(db.select(Meeting)).scalars().all()) == 1


def test_identical_transcript_is_not_duplicated(app, auth_client):
    a = meeting_id_from(new_meeting(auth_client))
    b = meeting_id_from(new_meeting(auth_client, title="Again"))
    assert a == b


def test_busy_meeting_rejects_a_second_job(app, auth_client):
    mid = meeting_id_from(new_meeting(auth_client))
    from app.utils.timeutil import utcnow
    with app.app_context():
        m = _meeting(app, mid)
        m.ai_status, m.ai_updated_at = "analyzing", utcnow()
        db.session.commit()
    r = auth_client.post(f"/analysis/{mid}/run", follow_redirects=True)
    assert b"already being processed" in r.data
    assert auth_client.get(f"/meetings/{mid}/status.json").get_json()["busy"] is True


def test_schedule_only_meeting_and_status_changes(app, auth_client):
    r = auth_client.post("/meetings/new", data={
        "title": "Planning", "meeting_date": "2099-05-01T10:00", "status": "Scheduled",
        "form_token": auth_client.get("/meetings/new").get_data(as_text=True).split('name="form_token" value="')[1].split('"')[0]})
    mid = meeting_id_from(r)
    with app.app_context():
        m = _meeting(app, mid)
        assert m.status == "Scheduled" and m.ai_status == "none" and not m.has_transcript
    assert auth_client.post(f"/meetings/{mid}/status", data={"status": "Cancelled"}).status_code == 302
    assert auth_client.post(f"/meetings/{mid}/status", data={"status": "bogus"}).status_code == 400


def test_edit_archive_delete_meeting(app, auth_client):
    mid = meeting_id_from(new_meeting(auth_client))
    r = auth_client.post(f"/meetings/{mid}/edit", data={"title": "Renamed", "meeting_type": "Planning",
                                                        "status": "Completed", "duration_minutes": "45",
                                                        "meeting_date": "2030-01-01T09:00"})
    assert r.status_code == 302
    with app.app_context():
        m = _meeting(app, mid)
        assert m.title == "Renamed" and m.duration_minutes == 45
    auth_client.post(f"/meetings/{mid}/archive")
    assert b"Renamed" not in auth_client.get("/meetings/").data
    assert b"Renamed" in auth_client.get("/meetings/?archived=1").data
    auth_client.post(f"/meetings/{mid}/delete")
    with app.app_context():
        assert _meeting(app, mid) is None
        from app.models import Task
        assert db.session.execute(db.select(Task)).scalars().all() == []


def test_audio_file_removed_when_meeting_deleted(app, auth_client):
    import os
    mid = meeting_id_from(post_audio(auth_client))
    audio_dir = os.path.join(app.config["UPLOAD_FOLDER"], "audio")
    assert len(os.listdir(audio_dir)) == 1
    auth_client.post(f"/meetings/{mid}/delete")
    assert os.listdir(audio_dir) == []


def test_edit_transcript_creates_version_and_restore(app, auth_client):
    mid = meeting_id_from(new_meeting(auth_client))
    auth_client.post(f"/transcripts/{mid}/edit", data={"transcript": "Speaker 1: Edited text that is long enough."})
    with app.app_context():
        m = _meeting(app, mid)
        assert [t.version for t in m.transcripts] == [1, 2] and m.transcript.startswith("Speaker 1: Edited")
        first_id = m.transcripts[0].id
    auth_client.post(f"/transcripts/{mid}/restore/{first_id}")
    with app.app_context():
        assert _meeting(app, mid).transcript == TRANSCRIPT


def test_edit_ai_results(app, auth_client):
    mid = meeting_id_from(new_meeting(auth_client))
    r = auth_client.post(f"/analysis/{mid}/edit", data={"summary": "Corrected summary.", "executive_summary": "Short.",
                                                        "decisions": "Launch on Monday\nHire a tester",
                                                        "list_risks": "Only risk"})
    assert r.status_code == 302
    with app.app_context():
        m = _meeting(app, mid)
        assert m.summary == "Corrected summary." and m.decisions == ["Launch on Monday", "Hire a tester"]
        assert m.summary_record.lst("risks") == ["Only risk"] and m.summary_record.is_edited


def test_ai_features_followup_and_compare(app, auth_client):
    a = meeting_id_from(new_meeting(auth_client))
    b = meeting_id_from(new_meeting(auth_client, title="Second", transcript=TRANSCRIPT + " Different words here."))
    assert b"Thanks all" in auth_client.post(f"/analysis/{a}/followup-email").data
    r = auth_client.post("/analysis/compare", data={"a": a, "b": b})
    assert r.status_code == 200 and b"Subject: Follow-up" in r.data
