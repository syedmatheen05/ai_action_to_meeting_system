import io
from datetime import timedelta

from app.extensions import db
from app.models import (ActivityLog, ChatMessage, Document, IssueReport, Meeting, MeetingCategory, Notification,
                        Participant, Task, User)
from app.utils.timeutil import localnow, start_of_today
from services import notification_service
from tests.conftest import make_user, meeting_id_from, new_meeting


# ------------------------------------------------------------------ calendar
def test_calendar_views_show_meetings_and_deadlines(app, auth_client):
    mid = meeting_id_from(new_meeting(auth_client, meeting_date=localnow().strftime("%Y-%m-%dT10:30")))
    for view in ("month", "week", "day"):
        r = auth_client.get(f"/calendar/?view={view}")
        assert r.status_code == 200 and b"Launch sync" in r.data, view
    assert auth_client.get("/calendar/?view=month&date=garbage").status_code == 200   # bad date falls back to today
    assert auth_client.get("/calendar/?view=month&date=2030-01-01").status_code == 200
    assert b"Prepare release notes" in auth_client.get("/calendar/?view=month&date=2030-01-10").data  # deadline marker


def test_schedule_form_prefills_date(auth_client):
    r = auth_client.get("/meetings/new?mode=schedule&date=2031-03-04")
    assert b"2031-03-04" in r.data


# ------------------------------------------------------------------ participants
def test_participants_crud_and_history(app, auth_client):
    mid = meeting_id_from(new_meeting(auth_client))
    page = auth_client.get("/participants/")
    assert b"Asha" in page.data and b"Ravi" in page.data
    assert b"Asha" in auth_client.get("/participants/?q=asha").data and b"Ravi" not in auth_client.get("/participants/?q=asha").data
    r = auth_client.post("/participants/", data={"name": "Mira", "email": "mira@example.com"})
    assert r.status_code == 302
    assert b"already exists" in auth_client.post("/participants/", data={"name": "M2", "email": "mira@example.com"},
                                                 follow_redirects=True).data
    with app.app_context():
        asha = db.session.execute(db.select(Participant).where(Participant.name == "Asha")).scalar_one()
        aid = asha.id
    detail = auth_client.get(f"/participants/{aid}")
    assert b"Prepare release notes" in detail.data and b"Launch sync" in detail.data   # tasks + meeting history
    auth_client.post(f"/participants/{aid}/update", data={"name": "Asha K", "email": "asha@example.com"})
    with app.app_context():
        assert db.session.get(Participant, aid).name == "Asha K"
        assert any(t.assignee_name == "Asha K" for t in db.session.get(Meeting, mid).tasks)
    auth_client.post(f"/meetings/{mid}/participants", data={"participants": "Zoya <zoya@example.com>"})
    with app.app_context():
        assert "Zoya" in [p.name for p in db.session.get(Meeting, mid).participants]
    assert b"Invalid participant email" in auth_client.post(
        f"/meetings/{mid}/participants", data={"participants": "Bad <not-an-email>"}, follow_redirects=True).data


def test_participant_email_is_validated(auth_client):
    r = auth_client.post("/participants/", data={"name": "Bad", "email": "nope"}, follow_redirects=True)
    assert b"valid email" in r.data


# ------------------------------------------------------------------ chatbot
def test_meeting_chat_answers_and_persists(app, auth_client, gemini):
    mid = meeting_id_from(new_meeting(auth_client))
    r = auth_client.post(f"/chat/{mid}", json={"message": "What was decided?"})
    assert r.status_code == 200 and r.get_json()["answer"] == "Answer to: What was decided?"
    assert "Launch on Friday" in gemini.systems[-1] and "Prepare release notes" in gemini.systems[-1]   # real stored data
    with app.app_context():
        roles = [m.role for m in db.session.execute(db.select(ChatMessage)).scalars()]
        assert roles == ["user", "assistant"]
    assert auth_client.post(f"/chat/{mid}", json={"message": ""}).status_code == 400
    assert auth_client.post(f"/chat/{mid}", json={"message": "x" * 3000}).status_code == 400
    assert auth_client.post(f"/chat/{mid}/clear").status_code == 302


def test_chat_reports_ai_errors_without_saving(app, auth_client, gemini):
    from services.gemini_service import AIServiceError
    mid = meeting_id_from(new_meeting(auth_client))
    gemini.generate_chat_reply = lambda *a, **k: (_ for _ in ()).throw(AIServiceError("Quota reached.", 429))
    r = auth_client.post(f"/chat/{mid}", json={"message": "Hello?"})
    assert r.status_code == 429 and "Quota" in r.get_json()["error"]
    with app.app_context():
        assert db.session.execute(db.select(ChatMessage)).scalars().all() == []


def test_chat_requires_csrf_in_production_mode(app):
    app.config["WTF_CSRF_ENABLED"] = True
    c = app.test_client()
    make_user(app, email="csrf@example.com")
    assert c.post("/auth/login", data={"email": "csrf@example.com", "password": "Passw0rd!"}).status_code == 400


# ------------------------------------------------------------------ minutes
def test_minutes_edit_and_pdf(app, auth_client):
    mid = meeting_id_from(new_meeting(auth_client))
    page = auth_client.get(f"/minutes/{mid}")
    assert page.status_code == 200 and b"Launch on Friday" in page.data       # drafted from real data
    auth_client.post(f"/minutes/{mid}", data={"objectives": "Agree launch", "agenda": "1. Launch", "discussion": "Edited <b>text</b> & more",
                                              "decisions": "Launch on Friday", "action_items": "", "next_meeting": "Next Friday"})
    pdf = auth_client.get(f"/minutes/{mid}/pdf")
    assert pdf.status_code == 200 and pdf.data.startswith(b"%PDF") and pdf.mimetype == "application/pdf"
    assert "attachment" in pdf.headers["Content-Disposition"]
    auth_client.post(f"/minutes/{mid}/regenerate")
    assert auth_client.get(f"/minutes/{mid}/pdf").data.startswith(b"%PDF")


# ------------------------------------------------------------------ analytics
def test_analytics_numbers_come_from_database(app, auth_client):
    new_meeting(auth_client)
    with app.app_context():
        t = db.session.execute(db.select(Task).where(Task.description == "Book demo room")).scalar_one()
        t.status = "Completed"
        db.session.commit()
    from services.analytics_service import compute_stats
    with app.app_context():
        uid = db.session.execute(db.select(User.id)).scalar_one()
        stats = compute_stats(uid)
    t = stats["totals"]
    assert (t["meetings"], t["tasks"], t["completed"], t["pending"], t["completion_pct"]) == (1, 2, 1, 1, 50)
    assert stats["by_priority"]["values"][stats["by_priority"]["labels"].index("High")] == 1
    page = auth_client.get("/analytics/")
    assert page.status_code == 200 and b"50%" in page.data
    assert auth_client.get("/analytics/?start=2000-01-01&end=2000-12-31").status_code == 200
    assert b"No data for this period" in auth_client.get("/analytics/?start=2000-01-01&end=2000-12-31").data
    assert b"Invalid date range" in auth_client.get("/analytics/?start=2030-02-01&end=2030-01-01").data


def test_analytics_exports(auth_client):
    new_meeting(auth_client)
    csv = auth_client.get("/analytics/export.csv")
    assert csv.status_code == 200 and b"Totals,meetings,1" in csv.data.replace(b"\r", b"")
    pdf = auth_client.get("/analytics/export.pdf")
    assert pdf.status_code == 200 and pdf.data.startswith(b"%PDF")


def test_weekly_report_uses_ai_and_real_stats(auth_client, gemini):
    new_meeting(auth_client)
    r = auth_client.post("/analytics/weekly-report")
    assert r.status_code == 200 and b"Thanks all" in r.data
    assert "Meetings: 1" in gemini.prompts[-1]


def test_dashboard_stats_match_data(auth_client):
    new_meeting(auth_client)
    page = auth_client.get("/dashboard/").data.decode()
    assert "Total meetings" in page and "Launch planning sync" in page


# ------------------------------------------------------------------ notifications
def _make_overdue_task(app):
    with app.app_context():
        m = db.session.execute(db.select(Meeting)).scalars().first()
        t = m.tasks[0]
        t.deadline = start_of_today() - timedelta(days=1)
        db.session.commit()
        return t.id


def test_reminders_create_each_notification_once(app, auth_client):
    new_meeting(auth_client)
    _make_overdue_task(app)
    with app.app_context():
        assert notification_service.run_reminders() >= 1
        before = db.session.execute(db.select(db.func.count(Notification.id)).where(Notification.kind == "task_overdue")).scalar_one()
        assert before == 1
        notification_service.run_reminders()
        notification_service.run_reminders()
        after = db.session.execute(db.select(db.func.count(Notification.id)).where(Notification.kind == "task_overdue")).scalar_one()
        assert after == 1                                            # no duplicates


def test_meeting_reminder_and_due_soon(app, auth_client):
    soon = (localnow() + timedelta(minutes=30)).strftime("%Y-%m-%dT%H:%M")
    new_meeting(auth_client, transcript="", title="Standup soon", meeting_date=soon, status="Scheduled")
    with app.app_context():
        notification_service.run_reminders()
        kinds = [n.kind for n in db.session.execute(db.select(Notification)).scalars()]
        assert "meeting_reminder" in kinds


def test_reminders_respect_preferences(app, auth_client):
    new_meeting(auth_client)
    _make_overdue_task(app)
    auth_client.post("/auth/settings", data={"reminder_minutes": "60", "deadline_reminder_hours": "24"})  # all flags off
    with app.app_context():
        notification_service.run_reminders()
        assert db.session.execute(db.select(Notification).where(Notification.kind == "task_overdue")).scalars().all() == []


def test_email_digest_sent_once_and_only_when_configured(app, auth_client, monkeypatch):
    sent = []
    monkeypatch.setattr(notification_service, "send_email", lambda to, subject, body: sent.append((to, subject)) or True)
    new_meeting(auth_client)
    _make_overdue_task(app)
    with app.app_context():
        notification_service.run_reminders()
        notification_service.run_reminders()
        statuses = {n.email_status for n in db.session.execute(db.select(Notification).where(Notification.kind == "task_overdue")).scalars()}
        assert statuses == {"sent"}
    overdue_mails = [s for s in sent if "overdue" in s[1].lower() or "notifications" in s[1].lower()]
    assert len(overdue_mails) >= 1
    n = len(sent)
    with app.app_context():
        notification_service.run_reminders()
    assert len(sent) == n                                            # nothing re-sent


def test_failed_email_is_not_reported_as_sent(app, auth_client, monkeypatch):
    monkeypatch.setattr(notification_service, "send_email", lambda *a, **k: False)
    new_meeting(auth_client)
    _make_overdue_task(app)
    with app.app_context():
        for _ in range(4):
            notification_service.run_reminders()
        statuses = {n.email_status for n in db.session.execute(db.select(Notification).where(Notification.kind == "task_overdue")).scalars()}
        assert "sent" not in statuses and statuses == {"failed"}   # gave up after the max attempts, never "sent"


def test_no_email_when_mail_unconfigured(app, monkeypatch):
    app.config["MAIL_BACKEND"] = "smtp"
    app.config["MAIL_SERVER"] = ""
    with app.app_context():
        from services.email_service import mail_is_configured, send_email
        assert mail_is_configured() is False and send_email("a@b.com", "s", "b") is False


def test_notification_pages_and_mark_read(app, auth_client):
    new_meeting(auth_client)
    with app.app_context():
        assert db.session.execute(db.select(db.func.count(Notification.id))).scalar_one() >= 1
        nid = db.session.execute(db.select(Notification.id)).scalars().first()
    assert auth_client.get("/notifications/").status_code == 200
    assert auth_client.post(f"/notifications/{nid}/read").status_code == 302
    auth_client.post("/notifications/read-all")
    with app.app_context():
        assert db.session.execute(db.select(Notification).where(Notification.is_read.is_(False))).scalars().all() == []
    assert b"caught up" in auth_client.get("/notifications/?filter=unread").data


def test_other_users_notification_cannot_be_marked(app, auth_client, other_client):
    new_meeting(auth_client)
    with app.app_context():
        nid = db.session.execute(db.select(Notification.id)).scalars().first()
    assert other_client.post(f"/notifications/{nid}/read").status_code == 404


# ------------------------------------------------------------------ documents
def test_document_upload_validation_download_delete(app, auth_client):
    mid = meeting_id_from(new_meeting(auth_client))
    up = lambda name, data: auth_client.post(f"/documents/{mid}/upload", data={"documents": (io.BytesIO(data), name)},
                                             content_type="multipart/form-data", follow_redirects=True)
    assert b"uploaded" in up("agenda.txt", b"Agenda: budget review").data
    assert b"Unsupported" in up("run.exe", b"MZ....").data
    assert b"does not match" in up("fake.pdf", b"not a pdf").data
    assert b"does not match" in up("fake.docx", b"PK\x03\x04junk").data
    assert b"empty" in up("empty.txt", b"").data
    with app.app_context():
        doc = db.session.execute(db.select(Document).where(Document.kind == "attachment")).scalar_one()
        assert "budget" in doc.extracted_text and doc.stored_name != "agenda.txt"
        did, stored = doc.id, doc.stored_name
    dl = auth_client.get(f"/documents/{did}/download")
    assert dl.status_code == 200 and dl.data == b"Agenda: budget review" and "agenda.txt" in dl.headers["Content-Disposition"]
    assert b"AI summary" in auth_client.get(f"/meetings/{mid}").data
    assert auth_client.post(f"/documents/{did}/summarize").status_code == 302
    auth_client.post(f"/documents/{did}/delete")
    import os
    assert os.listdir(os.path.join(app.config["UPLOAD_FOLDER"], "documents")) == []
    with app.app_context():
        assert db.session.get(Document, did) is None


def test_docx_upload_and_text_extraction(app, auth_client, tmp_path):
    from docx import Document as Docx
    path = tmp_path / "notes.docx"
    d = Docx()
    d.add_paragraph("Quarterly roadmap review")
    d.save(path)
    mid = meeting_id_from(new_meeting(auth_client))
    r = auth_client.post(f"/documents/{mid}/upload", data={"documents": (open(path, "rb"), "notes.docx")},
                         content_type="multipart/form-data")
    assert r.status_code == 302
    with app.app_context():
        doc = db.session.execute(db.select(Document).where(Document.kind == "attachment")).scalar_one()
        assert "roadmap" in doc.extracted_text


# ------------------------------------------------------------------ search
def test_search_across_entities_and_filters(app, auth_client):
    mid = meeting_id_from(new_meeting(auth_client))
    auth_client.post(f"/minutes/{mid}", data={"objectives": "", "agenda": "", "discussion": "Budget minutes text",
                                              "decisions": "", "action_items": "", "next_meeting": ""})
    assert b"Launch sync" in auth_client.get("/search/?q=launch").data
    assert b"Launch on Friday" in auth_client.get("/search/?q=Friday&scope=decisions").data
    assert b"Prepare release notes" in auth_client.get("/search/?q=release&scope=tasks").data
    assert b"Asha" in auth_client.get("/search/?q=asha&scope=participants").data
    assert b"Budget minutes text" in auth_client.get("/search/?q=Budget+minutes&scope=minutes").data
    assert b"We agreed" not in auth_client.get("/search/?q=zzzznomatch").data
    assert b"No results" in auth_client.get("/search/?q=zzzznomatch").data
    assert b"Prepare release notes" in auth_client.get("/search/?priority=High").data
    assert b"Launch sync" in auth_client.get("/search/?q=launch&status=Completed").data
    assert b"No results" in auth_client.get("/search/?q=launch&date_from=2000-01-01&date_to=2000-01-02").data
    assert auth_client.get("/search/?q=%25_%5C").status_code == 200


# ------------------------------------------------------------------ admin & logs & issues
def test_admin_manages_users_and_categories(app, admin_client, auth_client):
    with app.app_context():
        uid = db.session.execute(db.select(User.id).where(User.email == "user@example.com")).scalar_one()
        admin_id = db.session.execute(db.select(User.id).where(User.email == "admin@example.com")).scalar_one()
    assert b"user@example.com" in admin_client.get("/admin/users").data
    admin_client.post(f"/admin/users/{uid}/toggle")
    with app.app_context():
        assert db.session.get(User, uid).is_active_account is False
    assert auth_client.get("/dashboard/").status_code == 302       # the deactivated user's session stops working
    admin_client.post(f"/admin/users/{admin_id}/toggle")           # cannot deactivate yourself
    admin_client.post(f"/admin/users/{admin_id}/role", data={"role": "user"})
    with app.app_context():
        admin = db.session.get(User, admin_id)
        assert admin.is_active_account and admin.role == "admin"
    link = admin_client.post(f"/admin/users/{uid}/reset-link")
    assert b"/auth/reset/" in link.data
    admin_client.post("/admin/categories", data={"action": "add", "name": "Legal", "color": "#112233"})
    with app.app_context():
        assert db.session.execute(db.select(MeetingCategory).where(MeetingCategory.name == "Legal")).scalar_one()
    assert b"already exists" in admin_client.post("/admin/categories", data={"action": "add", "name": "legal", "color": "#112233"},
                                                  follow_redirects=True).data
    for url in ("/admin/", "/admin/meetings", "/admin/ai-operations", "/admin/logs", "/admin/issues", "/admin/categories"):
        assert admin_client.get(url).status_code == 200, url


def test_admin_sees_failed_ai_operations(app, admin_client, auth_client, gemini):
    from services.gemini_service import AIServiceError
    gemini.fail_analysis = AIServiceError("Model overloaded.", 503)
    new_meeting(auth_client)
    page = admin_client.get("/admin/ai-operations")
    assert b"Model overloaded." in page.data and b"analysis" in page.data


def test_admin_cannot_read_private_content(app, admin_client, auth_client):
    mid = meeting_id_from(new_meeting(auth_client, title="Visible title"))
    assert b"Visible title" in admin_client.get("/admin/meetings").data
    assert admin_client.get(f"/meetings/{mid}").status_code == 404      # content stays private even from admins
    assert admin_client.get(f"/transcripts/{mid}").status_code == 404


def test_issue_report_flow(app, auth_client, admin_client):
    assert auth_client.post("/report-issue", data={"subject": "Bug", "description": "Broken button"}).status_code == 302
    with app.app_context():
        iid = db.session.execute(db.select(IssueReport.id)).scalar_one()
    assert b"Broken button" in admin_client.get("/admin/issues").data
    admin_client.post("/admin/issues", data={"id": iid, "status": "Resolved", "admin_note": "Fixed"})
    with app.app_context():
        assert db.session.get(IssueReport, iid).status == "Resolved"
        assert db.session.execute(db.select(Notification).where(Notification.title.like("Your issue report%"))).scalars().all()
    assert auth_client.get("/admin/issues").status_code == 403


def test_activity_log_records_key_events(app, auth_client):
    mid = meeting_id_from(new_meeting(auth_client))
    auth_client.post(f"/meetings/{mid}/edit", data={"title": "T2", "meeting_type": "Other", "status": "Completed"})
    auth_client.post(f"/meetings/{mid}/delete")
    with app.app_context():
        actions = {a.action for a in db.session.execute(db.select(ActivityLog)).scalars()}
    assert {"auth.login", "meeting.create", "meeting.update", "meeting.delete", "meeting.analyzed", "task.create"} <= actions


def test_healthz_and_error_pages(client, auth_client):
    assert client.get("/healthz").get_json() == {"status": "ok"}
    r = auth_client.get("/nonexistent")
    assert r.status_code == 404 and b"could not be found" in r.data and b"Traceback" not in r.data
