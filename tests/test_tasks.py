from datetime import timedelta

from app.extensions import db
from app.models import Meeting, Task
from app.utils.timeutil import localnow, start_of_today
from services import task_service
from tests.conftest import meeting_id_from, new_meeting


def _first_task_id(app, mid, desc="Book demo room"):
    with app.app_context():
        return next(t.id for t in db.session.get(Meeting, mid).tasks if t.description == desc)


def test_manual_task_create_edit_history_and_status(app, auth_client):
    mid = meeting_id_from(new_meeting(auth_client))
    r = auth_client.post("/tasks/new", data={"meeting_id": mid, "description": "Send invoice", "assignee_name": "Ravi",
                                             "deadline": "2030-02-01", "priority": "Urgent", "status": "Pending",
                                             "category": "Administrative", "details": "Use template B"})
    assert r.status_code == 302
    tid = int(r.headers["Location"].rstrip("/").split("/")[-1])
    with app.app_context():
        t = db.session.get(Task, tid)
        assert t.source == "manual" and t.priority == "Urgent" and t.assignee_name == "Ravi" and t.assignee_id
        assert t.deadline.strftime("%Y-%m-%d") == "2030-02-01"
    auth_client.post(f"/tasks/{tid}/edit", data={"description": "Send invoice", "assignee_name": "Asha",
                                                 "deadline": "2030-02-05", "priority": "Low", "status": "Pending",
                                                 "category": "Administrative"})
    auth_client.post(f"/tasks/{tid}/status", data={"status": "Completed"})
    with app.app_context():
        t = db.session.get(Task, tid)
        fields = [(h.field, h.old_value, h.new_value) for h in t.history]
        assert ("assignee_name", "Ravi", "Asha") in fields and ("priority", "Urgent", "Low") in fields
        assert ("status", "Pending", "Completed") in fields
        assert t.status == "Completed" and t.completed_at is not None and t.is_edited
    auth_client.post(f"/tasks/{tid}/status", data={"status": "Cancelled"})
    with app.app_context():
        t = db.session.get(Task, tid)
        assert t.status == "Cancelled" and t.completed_at is None
    assert b"Send invoice" in auth_client.get(f"/tasks/{tid}").data


def test_task_validation(app, auth_client):
    mid = meeting_id_from(new_meeting(auth_client))
    bad_cases = [{"description": ""}, {"description": "x", "deadline": "not-a-date"},
                 {"description": "x", "priority": "Whenever"}, {"description": "x" * 701}]
    for extra in bad_cases:
        r = auth_client.post("/tasks/new", data={"meeting_id": mid, **extra})
        assert r.status_code == 200, extra   # form re-rendered with an error, nothing created
    assert auth_client.post(f"/tasks/{_first_task_id(app, mid)}/status", data={"status": "Nope"}).status_code == 400
    with app.app_context():
        assert db.session.execute(db.select(db.func.count(Task.id))).scalar_one() == 2  # only the AI tasks


def test_comments_and_delete(app, auth_client):
    mid = meeting_id_from(new_meeting(auth_client))
    tid = _first_task_id(app, mid)
    auth_client.post(f"/tasks/{tid}/comment", data={"content": "Waiting on legal"})
    assert b"Waiting on legal" in auth_client.get(f"/tasks/{tid}").data
    auth_client.post(f"/tasks/{tid}/comment", data={"content": ""})
    auth_client.post(f"/tasks/{tid}/delete")
    with app.app_context():
        assert db.session.get(Task, tid) is None


def test_overdue_detection_and_filter(app, auth_client):
    mid = meeting_id_from(new_meeting(auth_client))
    with app.app_context():
        tid = db.session.get(Meeting, mid).tasks[0].id
        t = db.session.get(Task, tid)
        t.deadline = start_of_today() - timedelta(days=2)
        t.status = "In Progress"
        due_today = db.session.get(Meeting, mid).tasks[1]
        due_today.deadline = start_of_today()          # due today is NOT overdue
        db.session.commit()
        assert db.session.get(Task, tid).is_overdue and not due_today.is_overdue
        t.status = "Completed"
        db.session.commit()
        assert not db.session.get(Task, tid).is_overdue  # completed work is never overdue
        t.status = "In Progress"
        db.session.commit()
    page = auth_client.get("/tasks/?overdue=1").data
    assert b"Prepare release notes" in page or b"Book demo room" in page
    assert page.count(b"Overdue") >= 1


def test_filter_sort_search(app, auth_client):
    new_meeting(auth_client)
    assert b"Prepare release notes" in auth_client.get("/tasks/?priority=High").data
    assert b"Book demo room" not in auth_client.get("/tasks/?priority=High").data
    assert b"Book demo room" in auth_client.get("/tasks/?q=demo").data
    assert b"Prepare release notes" not in auth_client.get("/tasks/?q=demo").data
    assert auth_client.get("/tasks/?sort=priority").status_code == 200
    assert auth_client.get("/tasks/?sort=deadline&status=Pending&assignee=Asha").status_code == 200
    assert auth_client.get("/tasks/?q=%25").status_code == 200   # LIKE wildcards are escaped, no error


def test_task_query_orders_by_priority(app, auth_client):
    new_meeting(auth_client)
    with app.app_context():
        from app.models import User
        uid = db.session.execute(db.select(User.id)).scalar_one()
        from werkzeug.datastructures import MultiDict
        rows = db.session.execute(task_service.task_query(uid, MultiDict({"sort": "priority"}))).scalars().all()
        assert rows[0].priority == "High"


def test_legacy_task_status_url_still_works(app, auth_client):
    mid = meeting_id_from(new_meeting(auth_client))
    tid = _first_task_id(app, mid)
    r = auth_client.post(f"/task/{tid}/status", data={"status": "Completed"})
    assert r.status_code == 307 and f"/tasks/{tid}/status" in r.headers["Location"]
