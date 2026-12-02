import io
import json

import pytest

from app import create_app, seed_defaults
from app.extensions import db
from app.models import User, UserPreference
from app.utils.security import reset_rate_limits
from services.gemini_service import AIServiceError

TRANSCRIPT = ("Asha: We agreed to launch on Friday. Ravi: I will book the demo room. "
              "Asha: I will prepare the release notes by 15 January 2030. Budget is still unresolved.")

DEFAULT_ANALYSIS = {
    "summary": "The team discussed the launch plan and agreed on a Friday launch.",
    "executive_summary": "Launch plan reviewed; Friday launch agreed.",
    "decisions": ["Launch on Friday"], "topics": ["Launch"], "keywords": ["launch"],
    "discussion_points": ["Timeline"], "outcomes": ["Launch date fixed"], "questions": [],
    "unresolved_issues": ["Budget"], "risks": ["Vendor delay"], "follow_ups": [], "next_steps": ["Prepare release"],
    "repeated_topics": [], "next_meeting_agenda": ["Budget"], "objectives": ["Agree launch date"], "agenda": ["Launch"],
    "action_items": [
        {"description": "Prepare release notes", "assignee": "Asha", "deadline": "2030-01-15", "priority": "High",
         "category": "Communication"},
        {"description": "Book demo room", "assignee": "Unassigned", "deadline": "", "priority": "", "category": ""},
    ],
    "tone": "positive", "tone_notes": "Constructive.", "suggested_title": "Launch planning sync",
    "suggested_category": "Planning",
}


class FakeGemini:
    """Stands in for GeminiService: deterministic, offline, and records what it was asked."""

    def __init__(self):
        self.analysis = dict(DEFAULT_ANALYSIS)
        self.fail_transcription = None   # set to an AIServiceError to simulate a failure
        self.fail_analysis = None
        self.structured = True
        self.prompts = []
        self.systems = []
        self.transcribe_calls = 0

    def transcribe_audio(self, path, mime_type, prompt, schema=None):
        self.transcribe_calls += 1
        if self.fail_transcription:
            raise self.fail_transcription
        if schema is not None and self.structured:
            return json.dumps({"language": "English", "no_speech": False, "segments": [
                {"speaker": "Speaker 1", "start": "00:00", "text": "We agreed to launch on Friday."},
                {"speaker": "Speaker 2", "start": "00:09", "text": "I will book the demo room."}]})
        return "Speaker 1: We agreed to launch on Friday.\n\nSpeaker 2: I will book the demo room."

    def generate_json(self, prompt, schema, system_instruction=None):
        self.prompts.append(prompt)
        if self.fail_analysis:
            raise self.fail_analysis
        return self.analysis

    def generate_text(self, prompt, system_instruction=None):
        self.prompts.append(prompt)
        return "Subject: Follow-up\n\nThanks all."

    def generate_chat_reply(self, system_instruction, history, question):
        self.systems.append(system_instruction)
        self.prompts.append(question)
        return f"Answer to: {question}"


@pytest.fixture
def app(tmp_path):
    reset_rate_limits()
    application = create_app("testing")
    application.config["UPLOAD_FOLDER"] = str(tmp_path / "uploads")
    with application.app_context():
        db.create_all()
        seed_defaults()
    application.extensions["gemini"] = FakeGemini()
    yield application
    with application.app_context():
        db.session.remove()
        db.drop_all()


@pytest.fixture
def gemini(app):
    return app.extensions["gemini"]


@pytest.fixture
def client(app):
    return app.test_client()


def make_user(app, email="user@example.com", password="Passw0rd!", name="Test User", role="user", active=True):
    with app.app_context():
        user = User(name=name, email=email, role=role, is_active_account=active, email_verified=True, session_nonce="")
        user.set_password(password)
        user.preferences = UserPreference()
        db.session.add(user)
        db.session.commit()
        return user.id


def login(client, email="user@example.com", password="Passw0rd!"):
    return client.post("/auth/login", data={"email": email, "password": password}, follow_redirects=False)


@pytest.fixture
def user(app):
    return make_user(app)


@pytest.fixture
def auth_client(app, user):
    c = app.test_client()
    assert login(c).status_code == 302
    return c


@pytest.fixture
def other_client(app):
    make_user(app, email="other@example.com", name="Other Person")
    c = app.test_client()
    assert login(c, "other@example.com").status_code == 302
    return c


@pytest.fixture
def admin_client(app):
    make_user(app, email="admin@example.com", name="Admin", role="admin")
    c = app.test_client()
    assert login(c, "admin@example.com").status_code == 302
    return c


def new_meeting(client, transcript=TRANSCRIPT, title="Launch sync", **extra):
    """Create a meeting through the real form (with its one-time token) and return the response."""
    page = client.get("/meetings/new")
    token = page.get_data(as_text=True).split('name="form_token" value="')[1].split('"')[0]
    data = {"title": title, "transcript": transcript, "form_token": token, "participants": "Asha, asha@example.com\nRavi"}
    data.update(extra)
    return client.post("/meetings/new", data=data, follow_redirects=False)


def meeting_id_from(response):
    return int(response.headers["Location"].rstrip("/").split("/")[-1].split("#")[0])


def wav_bytes(size=64):
    return b"RIFF" + b"\x24\x00\x00\x00" + b"WAVE" + b"fmt " + b"\x00" * size


def post_audio(client, data=None, name="meeting.wav", content=None):
    page = client.get("/meetings/new")
    token = page.get_data(as_text=True).split('name="form_token" value="')[1].split('"')[0]
    form = {"title": "Audio meeting", "form_token": token,
            "audio": (io.BytesIO(content if content is not None else wav_bytes()), name, "audio/wav")}
    form.update(data or {})
    return client.post("/meetings/new", data=form, content_type="multipart/form-data")
