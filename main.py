"""NEXUS AI - Meeting to Action.

Single-file Flask app (same layout as the 24/7 Roadside Assist project):
  main.py   configuration, extensions, models, startup schema check, reminders, routes
  forms.py  input validation + audio upload handling
  ai.py     Gemini calls (analysis, chat, transcription)

Run locally:  python main.py        Production:  gunicorn main:app  (see Procfile)
"""
import json
import logging
import os
import tempfile
from collections import defaultdict
from datetime import datetime, timedelta, timezone
from typing import Optional

from dotenv import load_dotenv
from flask import Flask, flash, jsonify, redirect, render_template, request, url_for
from flask_login import LoginManager, UserMixin, current_user, login_required, login_user, logout_user
from flask_mailman import EmailMessage, Mail
from flask_sqlalchemy import SQLAlchemy
from flask_wtf import CSRFProtect
from sqlalchemy import CheckConstraint, ForeignKey, Integer, String, Text, func
from sqlalchemy.exc import IntegrityError, SQLAlchemyError
from sqlalchemy.orm import DeclarativeBase, Mapped, joinedload, mapped_column, relationship, selectinload
from sqlalchemy.pool import NullPool
from werkzeug.exceptions import HTTPException, RequestEntityTooLarge
from werkzeug.security import check_password_hash, generate_password_hash
from urllib.parse import quote, unquote, urljoin, urlparse

from ai import (
    CHAT_SYSTEM_INSTRUCTION, AIServiceError, analyze_meeting, get_gemini_service, parse_deadline,
    transcribe_saved_audio,
)
from forms import (
    DEFAULT_ASSIGNEE, TASK_STATUSES, AudioUploadError, save_audio_upload, validate_chat_message,
    validate_email_address, validate_name, validate_password, validate_task_status, validate_title,
    validate_transcript,
)

load_dotenv()
logger = logging.getLogger(__name__)


def _bool(name, default=False):
    value = os.environ.get(name)
    if value is None or value.strip() == "":
        return default
    return value.strip().lower() in {"1", "true", "yes", "on"}


def _int(name, default):
    value = os.environ.get(name, "").strip()
    try:
        return int(value) if value else default
    except ValueError:
        return default


# APP CONFIGURATION
IS_PRODUCTION = "production" in (os.environ.get("FLASK_ENV", "").lower(), os.environ.get("APP_ENV", "").lower())

if not logging.getLogger().handlers:
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s: %(message)s")

app = Flask(__name__)

secret_key = os.environ.get("SECRET_KEY", "").strip()
if not secret_key:
    if IS_PRODUCTION:
        raise RuntimeError("SECRET_KEY environment variable is not set")
    logger.warning("SECRET_KEY is not set; using an insecure development key.")
    secret_key = "insecure-development-key"
app.config["SECRET_KEY"] = secret_key

app.config["SESSION_COOKIE_HTTPONLY"] = True
app.config["SESSION_COOKIE_SAMESITE"] = "Lax"
app.config["SESSION_COOKIE_SECURE"] = IS_PRODUCTION
app.config["REMEMBER_COOKIE_HTTPONLY"] = True
app.config["REMEMBER_COOKIE_SAMESITE"] = "Lax"
app.config["REMEMBER_COOKIE_SECURE"] = IS_PRODUCTION
app.config["WTF_CSRF_TIME_LIMIT"] = None

# Behind a platform proxy (Render, Railway, Heroku...) trust X-Forwarded-* so https/host are detected.
if IS_PRODUCTION:
    from werkzeug.middleware.proxy_fix import ProxyFix

    app.wsgi_app = ProxyFix(app.wsgi_app, x_for=1, x_proto=1, x_host=1)  # type: ignore[method-assign]

# Uploads (audio is deleted right after transcription, so a temp folder is fine on read-only/ephemeral hosts)
app.config["UPLOAD_FOLDER"] = os.environ.get("UPLOAD_FOLDER") or os.path.join(tempfile.gettempdir(), "nexus_uploads")
app.config["MAX_AUDIO_MB"] = _int("MAX_AUDIO_MB", 100)
app.config["MAX_CONTENT_LENGTH"] = (app.config["MAX_AUDIO_MB"] + 2) * 1024 * 1024
app.config["MAX_FORM_MEMORY_SIZE"] = 2 * 1024 * 1024  # long pasted transcripts exceed Werkzeug's 500 kB default
app.config["MAX_TRANSCRIPT_CHARS"] = _int("MAX_TRANSCRIPT_CHARS", 200_000)
app.config["MIN_TRANSCRIPT_CHARS"] = 20
app.config["MAX_CHAT_MESSAGE_CHARS"] = 2000
app.config["TASKS_PER_PAGE"] = 25
try:
    os.makedirs(app.config["UPLOAD_FOLDER"], exist_ok=True)
except OSError:
    logger.warning("Could not create the upload folder %s", app.config["UPLOAD_FOLDER"])

# Gemini
app.config["GEMINI_API_KEY"] = os.environ.get("GEMINI_API_KEY", "").strip()
app.config["GEMINI_TEXT_MODEL"] = os.environ.get("GEMINI_TEXT_MODEL", "gemini-3.5-flash-lite").strip()
app.config["GEMINI_AUDIO_MODEL"] = os.environ.get("GEMINI_AUDIO_MODEL", "gemini-3.5-flash-lite").strip()
app.config["GEMINI_TIMEOUT_SECONDS"] = _int("GEMINI_TIMEOUT_SECONDS", 120)
app.config["GEMINI_AUDIO_TIMEOUT_SECONDS"] = _int("GEMINI_AUDIO_TIMEOUT_SECONDS", 600)
app.config["GEMINI_INLINE_AUDIO_MAX_MB"] = 15

# Mail + reminders (optional)
app.config["MAIL_SERVER"] = os.environ.get("MAIL_SERVER", "").strip()
app.config["MAIL_PORT"] = _int("MAIL_PORT", 587)
app.config["MAIL_USE_TLS"] = _bool("MAIL_USE_TLS", True)
app.config["MAIL_USERNAME"] = os.environ.get("MAIL_USERNAME", "").strip()
app.config["MAIL_PASSWORD"] = os.environ.get("MAIL_PASSWORD", "")
app.config["MAIL_DEFAULT_SENDER"] = os.environ.get("MAIL_DEFAULT_SENDER", "").strip()
app.config["REMINDER_INTERVAL_MINUTES"] = max(1, _int("REMINDER_INTERVAL_MINUTES", 30))
app.config["SCHEDULER_ENABLED"] = _bool("SCHEDULER_ENABLED", True)

def encode_url_password(url):
    """Percent-encode the password in a database URL so characters like @ + # / : ? do not break parsing."""
    scheme, sep, rest = url.partition("://")
    if not sep or "@" not in rest:
        return url
    userinfo, _, hostpart = rest.rpartition("@")  # the LAST @ separates credentials from host
    if ":" not in userinfo:
        return url
    user, _, password = userinfo.partition(":")
    return f"{scheme}://{user}:{quote(unquote(password), safe='')}@{hostpart}"


# DATABASE (Supabase PostgreSQL via the SUPABASE env var, like the Roadside project; DATABASE_URL also works)
database_url = (os.environ.get("SUPABASE") or os.environ.get("DATABASE_URL") or "").strip()
if database_url.startswith("postgres://"):
    database_url = "postgresql://" + database_url[len("postgres://"):]
if database_url.startswith("postgresql+psycopg://"):  # old NEXUS URL style; this build uses psycopg2
    database_url = "postgresql://" + database_url[len("postgresql+psycopg://"):]
if database_url.startswith("postgresql"):
    database_url = encode_url_password(database_url)
if not database_url:
    if IS_PRODUCTION:
        raise RuntimeError("SUPABASE (or DATABASE_URL) environment variable is not set")
    database_url = "sqlite:///nexus.db"
    logger.warning("SUPABASE is not set; using the local SQLite file instance/nexus.db.")

app.config["SQLALCHEMY_DATABASE_URI"] = database_url
app.config["SQLALCHEMY_TRACK_MODIFICATIONS"] = False


class Base(DeclarativeBase):
    pass


if database_url.startswith("postgresql"):
    connect_args = {"connect_timeout": 10}
    if "sslmode=" not in database_url:
        connect_args["sslmode"] = os.environ.get("DB_SSLMODE", "require")
    # NullPool: no pooled connections kept open, which suits Supabase's pooler and gunicorn workers.
    db = SQLAlchemy(model_class=Base, engine_options={"poolclass": NullPool, "connect_args": connect_args})
else:
    db = SQLAlchemy(model_class=Base)

db.init_app(app)

login_manager = LoginManager()
login_manager.login_view = "login"  # type: ignore
login_manager.login_message = None
login_manager.init_app(app)

csrf = CSRFProtect(app)
mail = Mail()
mail.init_app(app)


def utcnow():
    """Current UTC time as a naive datetime (the format the database columns already use)."""
    return datetime.now(timezone.utc).replace(tzinfo=None)


# DATABASE MODELS (table names are unchanged, so an existing Supabase database keeps working)
class User(UserMixin, db.Model):
    __tablename__ = "user"
    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    name: Mapped[str] = mapped_column(String(120), nullable=False)
    email: Mapped[str] = mapped_column(String(255), unique=True, nullable=False, index=True)
    password_hash: Mapped[str] = mapped_column(String(255), nullable=False)
    created_at: Mapped[Optional[datetime]] = mapped_column(db.DateTime, default=utcnow)

    meetings = relationship("Meeting", back_populates="owner", cascade="all, delete-orphan", passive_deletes=True)
    chat_messages = relationship("ChatMessage", back_populates="author", cascade="all, delete-orphan",
                                 passive_deletes=True)

    def set_password(self, password):
        self.password_hash = generate_password_hash(password)

    def check_password(self, password):
        return check_password_hash(self.password_hash, password)


class Meeting(db.Model):
    __tablename__ = "meeting"
    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    user_id: Mapped[int] = mapped_column(ForeignKey("user.id", ondelete="CASCADE"), nullable=False, index=True)
    title: Mapped[str] = mapped_column(String(200), nullable=False)
    meeting_date: Mapped[Optional[datetime]] = mapped_column(db.DateTime, default=utcnow)
    audio_filename: Mapped[Optional[str]] = mapped_column(String(255))
    transcript: Mapped[Optional[str]] = mapped_column(Text, default="")
    summary: Mapped[Optional[str]] = mapped_column(Text, default="")
    decisions_json: Mapped[Optional[str]] = mapped_column(Text, default="[]")
    topics_json: Mapped[Optional[str]] = mapped_column(Text, default="[]")
    ai_status: Mapped[Optional[str]] = mapped_column(String(40), default="pending")
    created_at: Mapped[Optional[datetime]] = mapped_column(db.DateTime, default=utcnow, index=True)

    owner = relationship("User", back_populates="meetings")
    tasks = relationship("Task", back_populates="meeting", cascade="all, delete-orphan", passive_deletes=True,
                         order_by="Task.id")
    chat_messages = relationship("ChatMessage", back_populates="meeting", cascade="all, delete-orphan",
                                 passive_deletes=True, order_by="ChatMessage.id")

    @property
    def decisions(self):
        return load_json_list(self.decisions_json)

    @property
    def topics(self):
        return load_json_list(self.topics_json)


class Task(db.Model):
    __tablename__ = "task"
    __table_args__ = (CheckConstraint("status IN ('Pending', 'In Progress', 'Completed')", name="ck_task_status"),)
    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    meeting_id: Mapped[int] = mapped_column(ForeignKey("meeting.id", ondelete="CASCADE"), nullable=False, index=True)
    description: Mapped[str] = mapped_column(String(700), nullable=False)
    assignee_name: Mapped[Optional[str]] = mapped_column(String(150), default=DEFAULT_ASSIGNEE)
    deadline: Mapped[Optional[datetime]] = mapped_column(db.DateTime)
    status: Mapped[Optional[str]] = mapped_column(String(30), default=TASK_STATUSES[0], index=True)
    reminder_sent: Mapped[Optional[bool]] = mapped_column(db.Boolean, default=False)
    created_at: Mapped[Optional[datetime]] = mapped_column(db.DateTime, default=utcnow)

    meeting = relationship("Meeting", back_populates="tasks")


class ChatMessage(db.Model):
    __tablename__ = "chat_message"
    __table_args__ = (CheckConstraint("role IN ('user', 'assistant')", name="ck_chat_message_role"),)
    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    meeting_id: Mapped[int] = mapped_column(ForeignKey("meeting.id", ondelete="CASCADE"), nullable=False, index=True)
    user_id: Mapped[int] = mapped_column(ForeignKey("user.id", ondelete="CASCADE"), nullable=False, index=True)
    role: Mapped[str] = mapped_column(String(20), nullable=False)
    content: Mapped[str] = mapped_column(Text, nullable=False)
    created_at: Mapped[Optional[datetime]] = mapped_column(db.DateTime, default=utcnow)

    meeting = relationship("Meeting", back_populates="chat_messages")
    author = relationship("User", back_populates="chat_messages")


# STARTUP DATABASE CHECK
def ensure_database_schema():
    """Create any missing tables on startup (no manual `flask db upgrade` step any more)."""
    with app.app_context():
        db.create_all()


try:
    ensure_database_schema()
except Exception as exc:  # noqa: BLE001
    # Do not hide the original error; make it visible in deployment logs.
    print("DATABASE STARTUP ERROR:", exc)


# HELPERS
def load_json_list(raw):
    """Decode a JSON list stored in a text column; return [] for anything unusable."""
    try:
        value = json.loads(raw or "[]")
    except (TypeError, ValueError):
        return []
    return [str(item) for item in value] if isinstance(value, list) else []


def is_safe_redirect(target):
    """True when `target` points to this same site (prevents open redirects)."""
    if not target:
        return False
    host_url = urlparse(request.host_url)
    redirect_url = urlparse(urljoin(request.host_url, target))
    return redirect_url.scheme in {"http", "https"} and host_url.netloc == redirect_url.netloc


@login_manager.user_loader
def load_user(user_id):
    try:
        return db.session.get(User, int(user_id))
    except (TypeError, ValueError):
        return None


def get_user_by_email(email):
    if not email:
        return None
    return db.session.execute(db.select(User).where(User.email == email)).scalar_one_or_none()


def user_tasks_stmt(user_id):
    """SELECT for all tasks belonging to meetings owned by `user_id`."""
    return db.select(Task).join(Meeting, Task.meeting_id == Meeting.id).where(Meeting.user_id == user_id)


def task_counts_for_user(user_id):
    """Return {status: count} for all of a user's tasks (always contains every status)."""
    rows = db.session.execute(
        db.select(Task.status, func.count(Task.id))
        .join(Meeting, Task.meeting_id == Meeting.id)
        .where(Meeting.user_id == user_id)
        .group_by(Task.status)
    ).all()
    counts = {status: 0 for status in TASK_STATUSES}
    for status, total in rows:
        if status in counts:
            counts[status] = total
    return counts


# MEETING CHAT HELPERS
CHAT_HISTORY_LIMIT = 10  # messages sent to Gemini as context
CHAT_HISTORY_SHOWN = 50  # messages rendered on the meeting page
DUPLICATE_WINDOW = timedelta(minutes=2)


def build_meeting_context(meeting):
    action_items = [
        {
            "description": task.description,
            "assignee": task.assignee_name or "Unassigned",
            "deadline": task.deadline.strftime("%Y-%m-%d") if task.deadline else "none stated",
            "status": task.status,
        }
        for task in meeting.tasks
    ]
    return (
        f"Title: {meeting.title}\n"
        f"Summary: {meeting.summary}\n"
        f"Decisions: {json.dumps(meeting.decisions, ensure_ascii=False)}\n"
        f"Topics: {json.dumps(meeting.topics, ensure_ascii=False)}\n"
        f"Action items: {json.dumps(action_items, ensure_ascii=False)}\n"
        f"Transcript:\n{meeting.transcript}"
    )


def recent_chat_history(meeting_id, user_id):
    rows = db.session.execute(
        db.select(ChatMessage)
        .where(ChatMessage.meeting_id == meeting_id, ChatMessage.user_id == user_id)
        .order_by(ChatMessage.id.desc())
        .limit(CHAT_HISTORY_LIMIT)
    ).scalars().all()
    return [(row.role, row.content) for row in reversed(rows)]


def answer_question(meeting, user_id, question):
    """Return Gemini's answer to `question` about `meeting` (history-aware)."""
    system_instruction = CHAT_SYSTEM_INSTRUCTION.format(context=build_meeting_context(meeting))
    history = recent_chat_history(meeting.id, user_id)
    return get_gemini_service().generate_chat_reply(system_instruction, history, question)


# EMAIL REMINDERS
REMINDER_WINDOW_HOURS = 24
_scheduler = None


def mail_is_configured():
    return bool(app.config.get("MAIL_SERVER") and app.config.get("MAIL_DEFAULT_SENDER"))


def build_reminder_message(owner, tasks):
    lines = [f"Hi {owner.name},", "", "These action items are due within 24 hours or are overdue:", ""]
    for task in tasks:
        due = task.deadline.strftime("%d %b %Y") if task.deadline else "no date"
        lines.append(f"- {task.description} (meeting: {task.meeting.title}, owner: {task.assignee_name}, due {due})")
    lines += ["", "Open NEXUS to update their status."]
    return EmailMessage(
        subject=f"NEXUS reminder: {len(tasks)} action item(s) need attention",
        body="\n".join(lines),
        from_email=app.config["MAIL_DEFAULT_SENDER"],
        to=[owner.email],
    )


def send_due_reminders():
    """Email each meeting owner a digest of due/overdue tasks. Returns the number of emails sent."""
    with app.app_context():
        if not mail_is_configured():
            logger.info("Reminders skipped: mail is not configured")
            return 0
        window_end = utcnow() + timedelta(hours=REMINDER_WINDOW_HOURS)
        due_tasks = db.session.execute(
            db.select(Task)
            .options(joinedload(Task.meeting).joinedload(Meeting.owner))
            .where(
                Task.status != "Completed",
                Task.reminder_sent.is_(False),
                Task.deadline.isnot(None),
                Task.deadline <= window_end,
            )
            .order_by(Task.deadline)
        ).scalars().all()
        by_owner = defaultdict(list)
        for task in due_tasks:
            by_owner[task.meeting.owner].append(task)

        sent = 0
        for owner, tasks in by_owner.items():
            try:
                build_reminder_message(owner, tasks).send()
            except Exception:  # noqa: BLE001 - one failing mailbox must not stop the others
                logger.exception("Could not send reminder email to user %s", owner.id)
                continue
            for task in tasks:
                task.reminder_sent = True
            try:
                db.session.commit()
            except Exception:  # noqa: BLE001
                db.session.rollback()
                logger.exception("Reminder was sent but could not be recorded for user %s", owner.id)
                continue
            sent += 1
        return sent


def start_scheduler():
    """Start one background reminder job for this process (no-op if disabled, unconfigured or running)."""
    global _scheduler
    if not app.config["SCHEDULER_ENABLED"] or not mail_is_configured():
        return None
    if _scheduler is not None and _scheduler.running:
        return _scheduler
    from apscheduler.schedulers.background import BackgroundScheduler

    scheduler = BackgroundScheduler(daemon=True)
    scheduler.add_job(
        send_due_reminders,
        "interval",
        minutes=app.config["REMINDER_INTERVAL_MINUTES"],
        id="nexus-reminders",
        replace_existing=True,
        max_instances=1,
        coalesce=True,
    )
    scheduler.start()
    _scheduler = scheduler
    logger.info("Reminder scheduler started (every %s minutes)", app.config["REMINDER_INTERVAL_MINUTES"])
    return scheduler


@app.cli.command("send-reminders")
def send_reminders_command():
    """Send due-task reminder emails once (useful for cron / a platform scheduler)."""
    print(f"Reminder emails sent: {send_due_reminders()}")


# AUTH ROUTES
@app.route("/")
def home():
    if current_user.is_authenticated:
        return redirect(url_for("dashboard"))
    return redirect(url_for("login"))


@app.route("/auth/login", methods=["GET", "POST"])
def login():
    if current_user.is_authenticated:
        return redirect(url_for("dashboard"))
    if request.method == "POST":
        email = (request.form.get("email") or "").strip().lower()
        password = request.form.get("password") or ""
        user = get_user_by_email(email)
        if user and user.check_password(password):
            login_user(user, remember=True)
            target = request.args.get("next")
            return redirect(target if is_safe_redirect(target) else url_for("dashboard"))
        flash("Invalid email or password.", "error")
    return render_template("login.html")


@app.route("/auth/signup", methods=["GET", "POST"])
def signup():
    if current_user.is_authenticated:
        return redirect(url_for("dashboard"))
    if request.method == "POST":
        name, name_error = validate_name(request.form.get("name"))
        email, email_error = validate_email_address(request.form.get("email"))
        password, password_error = validate_password(request.form.get("password"))
        error = name_error or email_error or password_error
        if error:
            flash(error, "error")
            return render_template("signup.html", form=request.form), 400
        if get_user_by_email(email):
            flash("An account with that email already exists.", "error")
            return render_template("signup.html", form=request.form), 409
        user = User(name=name, email=email)
        user.set_password(password)
        db.session.add(user)
        try:
            db.session.commit()
        except IntegrityError:
            db.session.rollback()
            flash("An account with that email already exists.", "error")
            return render_template("signup.html", form=request.form), 409
        except SQLAlchemyError:
            db.session.rollback()
            logger.exception("Could not create user account")
            flash("We could not create your account right now. Please try again.", "error")
            return render_template("signup.html", form=request.form), 500
        login_user(user)
        return redirect(url_for("dashboard"))
    return render_template("signup.html")


@app.route("/auth/logout", methods=["POST"])
def logout():
    logout_user()
    return redirect(url_for("login"))


# DASHBOARD + ANALYTICS
@app.route("/dashboard")
@login_required
def dashboard():
    meetings = db.session.execute(
        db.select(Meeting)
        .options(selectinload(Meeting.tasks))
        .where(Meeting.user_id == current_user.id)
        .order_by(Meeting.created_at.desc())
        .limit(8)
    ).scalars().all()
    counts = task_counts_for_user(current_user.id)
    meeting_total = db.session.execute(
        db.select(func.count(Meeting.id)).where(Meeting.user_id == current_user.id)
    ).scalar_one()
    stats = {
        "meetings": meeting_total,
        "tasks": sum(counts.values()),
        "pending": counts[TASK_STATUSES[0]],
        "progress": counts[TASK_STATUSES[1]],
        "completed": counts[TASK_STATUSES[2]],
    }
    return render_template("dashboard.html", meetings=meetings, stats=stats)


@app.route("/analytics")
@login_required
def analytics():
    counts = task_counts_for_user(current_user.id)
    data = {"labels": list(TASK_STATUSES), "values": [counts[status] for status in TASK_STATUSES]}
    return render_template("analytics.html", data=data)


# MEETING ROUTES
def _meeting_form_page(form, status=200):
    return render_template("new_meeting.html", form=form), status


def _find_recent_duplicate(user_id, title, transcript):
    """Detect an accidental double submit of the same meeting."""
    return db.session.execute(
        db.select(Meeting)
        .where(
            Meeting.user_id == user_id,
            Meeting.title == title,
            Meeting.transcript == transcript,
            Meeting.created_at >= utcnow() - DUPLICATE_WINDOW,
        )
        .order_by(Meeting.id.desc())
        .limit(1)
    ).scalar_one_or_none()


@app.route("/meeting/new", methods=["GET", "POST"])
@login_required
def new_meeting():
    if request.method == "GET":
        return _meeting_form_page({})

    config = app.config
    form = {"title": request.form.get("title", ""), "transcript": request.form.get("transcript", "")}
    title, error = validate_title(form["title"])
    if error:
        flash(error, "error")
        return _meeting_form_page(form, 400)

    transcript = form["transcript"]
    audio = request.files.get("audio")
    audio_name = None
    if audio and audio.filename:
        try:
            saved = save_audio_upload(audio, config["UPLOAD_FOLDER"], config["MAX_AUDIO_MB"] * 1024 * 1024)
        except AudioUploadError as exc:
            flash(str(exc), "error")
            return _meeting_form_page(form, 400)
        audio_name = saved.original_name
        try:
            transcript = transcribe_saved_audio(saved)
        except AIServiceError as exc:
            flash(f"Audio transcription failed: {exc.user_message}", "error")
            return _meeting_form_page(form, exc.status_code)
        form["transcript"] = transcript

    transcript, error = validate_transcript(transcript, config["MIN_TRANSCRIPT_CHARS"], config["MAX_TRANSCRIPT_CHARS"])
    if error:
        flash(error, "error")
        return _meeting_form_page(form, 400)

    existing = _find_recent_duplicate(current_user.id, title, transcript)
    if existing:
        flash("This meeting was already analyzed a moment ago.", "info")
        return redirect(url_for("meeting_detail", meeting_id=existing.id))

    try:
        result = analyze_meeting(transcript, utcnow())
    except AIServiceError as exc:
        message = f"AI analysis failed: {exc.user_message}"
        if audio_name:
            message += " The transcript is filled in below so you can retry without uploading again."
        flash(message, "error")
        return _meeting_form_page(form, exc.status_code)

    meeting = Meeting(
        user_id=current_user.id,
        title=title,
        transcript=transcript,
        summary=result["summary"],
        decisions_json=json.dumps(result["decisions"], ensure_ascii=False),
        topics_json=json.dumps(result["topics"], ensure_ascii=False),
        audio_filename=audio_name,
        ai_status="completed",
    )
    for item in result["action_items"]:
        meeting.tasks.append(
            Task(
                description=item["description"],
                assignee_name=item["assignee"] or DEFAULT_ASSIGNEE,
                deadline=parse_deadline(item["deadline"]),
            )
        )
    db.session.add(meeting)
    try:
        db.session.commit()
    except SQLAlchemyError:
        db.session.rollback()
        logger.exception("Could not save meeting for user %s", current_user.id)
        flash("The analysis finished but the meeting could not be saved. Please try again.", "error")
        return _meeting_form_page(form, 500)
    return redirect(url_for("meeting_detail", meeting_id=meeting.id))


@app.route("/meeting/<int:meeting_id>")
@login_required
def meeting_detail(meeting_id):
    meeting = db.first_or_404(db.select(Meeting).where(Meeting.id == meeting_id, Meeting.user_id == current_user.id))
    history = [m for m in meeting.chat_messages if m.user_id == current_user.id][-CHAT_HISTORY_SHOWN:]
    return render_template(
        "meeting_detail.html",
        meeting=meeting,
        decisions=meeting.decisions,
        topics=meeting.topics,
        chat_history=history,
    )


# TASK ROUTES
@app.route("/tasks")
@login_required
def list_tasks():
    page = request.args.get("page", 1, type=int)
    pagination = db.paginate(
        user_tasks_stmt(current_user.id)
        .options(joinedload(Task.meeting))
        .order_by(Task.created_at.desc(), Task.id.desc()),
        page=max(page, 1),
        per_page=app.config["TASKS_PER_PAGE"],
        error_out=False,
    )
    return render_template("tasks.html", tasks=pagination.items, pagination=pagination)


@app.route("/task/<int:task_id>/status", methods=["POST"])
@login_required
def update_task(task_id):
    task = db.first_or_404(user_tasks_stmt(current_user.id).where(Task.id == task_id))
    status, error = validate_task_status(request.form.get("status"))
    if error:
        flash(error, "error")
    else:
        task.status = status
        try:
            db.session.commit()
        except SQLAlchemyError:
            db.session.rollback()
            logger.exception("Could not update task %s", task_id)
            flash("The task could not be updated. Please try again.", "error")
    target = request.referrer
    return redirect(target if is_safe_redirect(target) else url_for("dashboard"))


# CHATBOT ROUTE (JSON)
@app.route("/chat/<int:meeting_id>", methods=["POST"])
@login_required
def chat(meeting_id):
    meeting = db.session.execute(
        db.select(Meeting).where(Meeting.id == meeting_id, Meeting.user_id == current_user.id)
    ).scalar_one_or_none()
    if meeting is None:
        return jsonify(error="Meeting not found."), 404

    payload = request.get_json(silent=True)
    raw_message = payload.get("message") if isinstance(payload, dict) else None
    question, error = validate_chat_message(raw_message, app.config["MAX_CHAT_MESSAGE_CHARS"])
    if error:
        return jsonify(error=error), 400

    try:
        answer = answer_question(meeting, current_user.id, question)
    except AIServiceError as exc:
        return jsonify(error=exc.user_message), exc.status_code

    db.session.add_all(
        [
            ChatMessage(meeting_id=meeting.id, user_id=current_user.id, role="user", content=question),
            ChatMessage(meeting_id=meeting.id, user_id=current_user.id, role="assistant", content=answer),
        ]
    )
    try:
        db.session.commit()
    except SQLAlchemyError:
        db.session.rollback()
        logger.exception("Could not store chat messages for meeting %s", meeting.id)
    return jsonify(answer=answer)


# ERROR HANDLERS + RESPONSE HEADERS
def _wants_json():
    return request.is_json or request.path.startswith("/chat/")


@app.errorhandler(RequestEntityTooLarge)
def too_large(_error):
    message = f"The upload is too large. The maximum audio size is {app.config['MAX_AUDIO_MB']} MB."
    if _wants_json():
        return jsonify(error=message), 413
    flash(message, "error")
    if current_user.is_authenticated:
        return redirect(url_for("new_meeting"))
    return redirect(url_for("login"))


@app.errorhandler(HTTPException)
def http_error(error):
    if error.code == 400 and "CSRF" in (error.description or ""):
        message = "Your session expired or the form was invalid. Please reload the page and try again."
    else:
        message = {
            403: "You do not have permission to view this page.",
            404: "That page could not be found.",
            405: "That action is not allowed here.",
        }.get(error.code, error.description or "Something went wrong.")
    if _wants_json():
        return jsonify(error=message), error.code
    return render_template("error.html", code=error.code, message=message), error.code


@app.errorhandler(Exception)
def unexpected_error(error):
    logger.exception("Unhandled error: %s", error)
    db.session.rollback()
    if _wants_json():
        return jsonify(error="An unexpected error occurred. Please try again."), 500
    return render_template("error.html", code=500, message="An unexpected error occurred."), 500


@app.after_request
def add_security_headers(response):
    response.headers.setdefault("X-Content-Type-Options", "nosniff")
    response.headers.setdefault("X-Frame-Options", "DENY")
    response.headers.setdefault("Referrer-Policy", "same-origin")
    if request.endpoint and request.endpoint != "static":
        response.headers.setdefault("Cache-Control", "no-store")
    return response


# START
if __name__ == "__main__":
    debug = _bool("FLASK_DEBUG", False)
    # With the debug reloader two processes start; only start the scheduler in the serving one.
    if not debug or os.environ.get("WERKZEUG_RUN_MAIN") == "true":
        start_scheduler()
    app.run(host=os.getenv("HOST", "127.0.0.1"), port=int(os.getenv("PORT", "5000")), debug=debug)
else:
    # gunicorn main:app  (Procfile runs a single worker so reminders are not sent twice)
    start_scheduler()
