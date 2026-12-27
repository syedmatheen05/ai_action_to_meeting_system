"""Regression tests: database startup handling, redirects, rate limits, emailed links, exports, smoke crawl."""
import re
from html.parser import HTMLParser

import pytest
from sqlalchemy.exc import OperationalError

from app import create_app
from app.db_check import DatabaseStartupError, check_connection, explain_error, validate_database_url
from app.extensions import db
from app.utils.security import is_safe_redirect
from config import Config, TestingConfig
from services import auth_service, report_service
from tests.conftest import login, make_user, meeting_id_from, new_meeting

POOLER = "postgresql://postgres.abcdefgh:S3cretValue@aws-1-ap-southeast-1.pooler.supabase.com:6543/postgres"


@pytest.mark.parametrize("url", [
    "https://abcdefgh.supabase.co",
    "postgresql://postgres:[YOUR-PASSWORD]@db.abc.supabase.co:5432/postgres",
    "postgresql://postgres:pw@aws-1-ap-southeast-1.pooler.supabase.com:6543/postgres",  # no .project-ref
])
def test_obvious_url_mistakes_are_explained(url):
    with pytest.raises(DatabaseStartupError):
        validate_database_url(url)


def test_tenant_not_found_message_is_actionable_and_hides_password():
    error = OperationalError("x", {}, Exception("FATAL:  (ENOTFOUND) tenant/user postgres.abcdefgh not found"))
    text = explain_error(error, POOLER)
    assert "Connect" in text and "S3cretValue" not in text


def test_bad_credentials_are_not_retried(app, monkeypatch):
    calls = []

    def fail():
        calls.append(1)
        raise OperationalError("x", {}, Exception("password authentication failed"))

    with app.app_context():
        monkeypatch.setattr(db.engine, "connect", fail)
        with pytest.raises(DatabaseStartupError, match="password is wrong"):
            check_connection(POOLER)
    assert len(calls) == 1


def test_timeouts_are_retried_a_limited_number_of_times(app, monkeypatch):
    calls = []

    def fail():
        calls.append(1)
        raise OperationalError("x", {}, Exception("timeout expired"))

    with app.app_context():
        monkeypatch.setattr(db.engine, "connect", fail)
        with pytest.raises(DatabaseStartupError):
            check_connection(POOLER, sleep=lambda _s: None)
    assert len(calls) == 3


@pytest.mark.parametrize("configured,expected", [(POOLER, False), ("sqlite:///x.db", True)])
def test_schema_is_only_changed_automatically_for_sqlite(monkeypatch, configured, expected):
    monkeypatch.delenv("AUTO_DB_SETUP", raising=False)
    monkeypatch.setenv("SUPABASE", configured)
    assert Config.init()["AUTO_DB_SETUP"] is expected


def test_test_database_guard_refuses_remote_hosts(monkeypatch):
    monkeypatch.setenv("TEST_DATABASE_URL", POOLER)
    with pytest.raises(RuntimeError):
        TestingConfig.init()


@pytest.mark.parametrize("target", ["/\\evil.com", "\\\\evil.com", "//evil.com", "///evil.com", "/\t/evil.com",
                                    "https://evil.com/x"])
def test_open_redirects_are_refused(app, target):
    with app.test_request_context("/"):
        assert not is_safe_redirect(target)


def test_reloading_forms_does_not_lock_people_out(app, client):
    app.config["RATELIMIT_ENABLED"] = True
    assert {client.get("/auth/register").status_code for _ in range(30)} == {200}
    codes = [client.post("/auth/login", data={"email": "a@b.co", "password": "nope1234"}).status_code
             for _ in range(11)]
    assert codes[-1] == 429


def test_emailed_links_use_configured_address_not_host_header(app):
    app.config["APP_BASE_URL"] = "https://nexus.example.com"
    with app.test_request_context("/", headers={"Host": "attacker.test"}):
        assert auth_service.external_url("auth.reset_password", token="t") == \
            "https://nexus.example.com/auth/reset/t"
    app.config.update(APP_BASE_URL="", IS_PRODUCTION=True)
    with app.app_context():
        assert not auth_service.links_can_be_emailed()


def test_csv_export_neutralises_formulas():
    empty = {"labels": [], "values": []}
    stats = {"totals": {}, "meetings_by_month": empty, "by_priority": empty, "by_category": empty,
             "by_type": empty, "by_status": empty, "completed_per_week": empty,
             "assignees": [{"name": "=HYPERLINK(1)", "assigned": 1, "completed": 0, "overdue": 0, "rate": 0}]}
    assert "'=HYPERLINK(1)" in report_service.analytics_csv(stats)


def test_minutes_opened_before_analysis_pick_up_the_results(app, auth_client):
    mid = meeting_id_from(new_meeting(auth_client, transcript="", status="Scheduled"))
    assert b"Launch on Friday" not in auth_client.get(f"/minutes/{mid}").data
    auth_client.post(f"/transcripts/{mid}/edit", data={"transcript": "We agreed to launch on Friday.", "analyze": "1"})
    assert b"Launch on Friday" in auth_client.get(f"/minutes/{mid}").data


class _Page(HTMLParser):
    def __init__(self):
        super().__init__()
        self.links, self.forms, self.inline_handlers = set(), [], []

    def handle_starttag(self, tag, attrs):
        a = dict(attrs)
        self.inline_handlers += [k for k in a if k.startswith("on")]
        if tag == "script" and not a.get("src"):
            self.inline_handlers.append("inline <script>")  # the Content-Security-Policy would block it
        for key in ("href", "src"):
            value = a.get(key) or ""
            if value.startswith("/") and not value.startswith("//"):
                self.links.add(value.split("#")[0])
        if tag == "form":
            self.forms.append({"method": (a.get("method") or "get").lower(), "action": a.get("action"), "csrf": False})
        if tag == "input" and a.get("name") == "csrf_token" and self.forms:
            self.forms[-1]["csrf"] = True


def test_every_linked_page_loads_and_every_post_form_has_csrf(app):
    """Crawl the whole UI as an administrator with data present and CSRF switched ON."""
    make_user(app, email="boss@example.com", role="admin")
    c = app.test_client()
    assert login(c, "boss@example.com").status_code == 302
    mid = meeting_id_from(new_meeting(c))
    c.post("/report-issue", data={"subject": "s", "description": "d"})
    app.config["WTF_CSRF_ENABLED"] = True

    queue, seen, problems = ["/", "/dashboard/", f"/meetings/{mid}"], set(), []
    while queue:
        url = queue.pop().replace("&amp;", "&")
        if url in seen or len(seen) > 250:
            continue
        seen.add(url)
        response = c.get(url, follow_redirects=True)
        optional = re.search(r"/(avatar|audio)$", url)
        if response.status_code != 200 and not (optional and response.status_code == 404):
            problems.append((url, response.status_code))
            continue
        if response.mimetype != "text/html":
            continue
        page = _Page()
        page.feed(response.get_data(as_text=True))
        problems += [(url, h) for h in page.inline_handlers]
        problems += [(url, "no csrf", f["action"]) for f in page.forms if f["method"] == "post" and not f["csrf"]]
        queue += [link for link in page.links if not link.startswith("/auth/logout")]
    assert not problems
    assert len(seen) > 25


def test_gemini_client_pins_the_api_version():
    from services.gemini_service import GeminiService
    client = GeminiService("k", "m", "m")._client(5)
    assert client._api_client._http_options.api_version == "v1beta"
