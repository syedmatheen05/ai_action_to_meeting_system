"""One user must never be able to read or change another user's data."""
from app.extensions import db
from app.models import Document, Meeting, Participant, Task
from tests.conftest import meeting_id_from, new_meeting, post_audio


def _setup(app, auth_client):
    mid = meeting_id_from(new_meeting(auth_client, title="Secret board meeting"))
    with app.app_context():
        m = db.session.get(Meeting, mid)
        tid = m.tasks[0].id
        pid = m.participants[0].id
    return mid, tid, pid


def test_other_user_cannot_view_or_modify_meeting(app, auth_client, other_client):
    mid, tid, pid = _setup(app, auth_client)
    for url in (f"/meetings/{mid}", f"/meetings/{mid}/edit", f"/meetings/{mid}/status.json", f"/transcripts/{mid}",
                f"/transcripts/{mid}/download.txt", f"/minutes/{mid}", f"/minutes/{mid}/pdf",
                f"/analysis/{mid}/edit", f"/tasks/{tid}", f"/tasks/{tid}/edit", f"/participants/{pid}"):
        assert other_client.get(url).status_code == 404, url
    for url, data in ((f"/meetings/{mid}/delete", {}), (f"/meetings/{mid}/archive", {}),
                      (f"/meetings/{mid}/status", {"status": "Cancelled"}), (f"/tasks/{tid}/delete", {}),
                      (f"/tasks/{tid}/status", {"status": "Completed"}), (f"/tasks/{tid}/comment", {"content": "hi"}),
                      (f"/analysis/{mid}/run", {}), (f"/transcripts/{mid}/retranscribe", {}),
                      (f"/minutes/{mid}/regenerate", {}), (f"/participants/{pid}/delete", {}),
                      (f"/participants/{pid}/update", {"name": "Hacked"}), (f"/chat/{mid}", {})):
        assert other_client.post(url, data=data).status_code == 404, url
    with app.app_context():
        assert db.session.get(Meeting, mid) is not None
        assert db.session.get(Task, tid).status == "Pending"
        assert db.session.get(Participant, pid).name != "Hacked"


def test_other_user_cannot_create_task_in_foreign_meeting(app, auth_client, other_client):
    mid, _, _ = _setup(app, auth_client)
    r = other_client.post("/tasks/new", data={"meeting_id": mid, "description": "Planted task"})
    assert r.status_code == 404
    with app.app_context():
        assert all(t.description != "Planted task" for t in db.session.execute(db.select(Task)).scalars())


def test_lists_search_and_calendar_are_scoped(app, auth_client, other_client):
    _setup(app, auth_client)
    assert b"Secret board meeting" not in other_client.get("/meetings/").data
    assert b"Secret board meeting" not in other_client.get("/dashboard/").data
    assert b"Prepare release notes" not in other_client.get("/tasks/").data
    assert b"Secret board meeting" not in other_client.get("/search/?q=Secret").data
    assert b"Secret board meeting" not in other_client.get("/search/?q=launch&scope=transcripts").data
    assert b"Asha" not in other_client.get("/participants/").data
    assert b"Secret board meeting" not in other_client.get("/calendar/?view=month&date=2026-01-01").data
    assert b"Secret board meeting" not in other_client.get("/transcripts/search?q=Friday").data
    assert b"Secret board meeting" in auth_client.get("/search/?q=Secret").data


def test_workspace_assistant_only_sees_own_data(app, auth_client, other_client, gemini):
    _setup(app, auth_client)
    new_meeting(other_client, title="Other private plan", transcript="Zed: Our acquisition target is Contoso Ltd, strictly secret.")
    r = other_client.post("/chat/workspace", json={"message": "what meetings do I have?"})
    assert r.status_code == 200
    system = gemini.systems[-1]
    assert "Other private plan" in system
    assert "Secret board meeting" not in system


def test_document_access_is_owner_only(app, auth_client, other_client):
    import io
    mid, _, _ = _setup(app, auth_client)
    r = auth_client.post(f"/documents/{mid}/upload", data={"documents": (io.BytesIO(b"agenda text"), "agenda.txt")},
                         content_type="multipart/form-data")
    assert r.status_code == 302
    with app.app_context():
        doc = db.session.execute(db.select(Document).where(Document.kind == "attachment")).scalar_one()
        did = doc.id
    assert auth_client.get(f"/documents/{did}/download").status_code == 200
    assert other_client.get(f"/documents/{did}/download").status_code == 404
    assert other_client.post(f"/documents/{did}/delete").status_code == 404
    assert other_client.post(f"/documents/{mid}/upload", data={"documents": (io.BytesIO(b"x"), "x.txt")},
                             content_type="multipart/form-data").status_code == 404


def test_audio_stream_is_owner_only(app, auth_client, other_client):
    mid = meeting_id_from(post_audio(auth_client))
    assert auth_client.get(f"/transcripts/{mid}/audio").status_code == 200
    assert other_client.get(f"/transcripts/{mid}/audio").status_code == 404


def test_search_filter_cannot_use_foreign_participant(app, auth_client, other_client):
    _, _, pid = _setup(app, auth_client)
    r = other_client.get(f"/search/?participant_id={pid}")
    assert r.status_code == 200 and b"Secret board meeting" not in r.data


def test_unauthenticated_requests_are_redirected(client):
    for url in ("/meetings/", "/tasks/", "/calendar/", "/analytics/", "/notifications/", "/search/", "/chat/",
                "/participants/"):
        assert client.get(url).status_code == 302, url
    assert client.post("/chat/1", json={"message": "x"}).status_code == 302


def test_security_headers_present(auth_client):
    r = auth_client.get("/dashboard/")
    assert r.headers["X-Content-Type-Options"] == "nosniff" and "script-src 'self'" in r.headers["Content-Security-Policy"]


def test_xss_in_titles_is_escaped(app, auth_client):
    mid = meeting_id_from(new_meeting(auth_client, title="<script>alert(1)</script>"))
    page = auth_client.get(f"/meetings/{mid}").data
    assert b"<script>alert(1)</script>" not in page and b"&lt;script&gt;" in page
