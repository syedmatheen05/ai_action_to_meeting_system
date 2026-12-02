"""NEXUS AI - Meeting to Action. Flask application factory."""
import logging
import os
import tempfile
from logging.handlers import RotatingFileHandler

from flask import Flask, flash, jsonify, redirect, render_template, request, url_for
from flask_login import current_user
from werkzeug.exceptions import HTTPException, RequestEntityTooLarge

from app.extensions import csrf, db, login_manager, mail, migrate
from app.utils.timeutil import fmt_audit, fmt_date, fmt_dt

logger = logging.getLogger(__name__)


def create_app(config_name=None):
    from config import Config, TestingConfig

    config_class = TestingConfig if config_name == "testing" else Config
    app = Flask(__name__, template_folder="../templates", static_folder="../static")
    app.config.update(config_class.init())
    app.config["MAIL_BACKEND"] = "locmem" if app.config["TESTING"] else "smtp"

    if not logging.getLogger().handlers:
        logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s: %(message)s")
    _prepare_folders(app)

    if app.config["IS_PRODUCTION"]:
        from werkzeug.middleware.proxy_fix import ProxyFix
        app.wsgi_app = ProxyFix(app.wsgi_app, x_for=1, x_proto=1, x_host=1)  # type: ignore[method-assign]

    db.init_app(app)
    migrate.init_app(app, db, directory=os.path.join(os.path.dirname(app.root_path), "migrations"))
    login_manager.init_app(app)
    login_manager.login_view = "auth.login"
    login_manager.login_message = None
    csrf.init_app(app)
    mail.init_app(app)

    from app import models  # noqa: F401  (register all tables)
    _register_login_loader()
    _register_blueprints(app)
    _register_template_helpers(app)
    _register_error_handlers(app)
    _register_cli(app)

    if app.config["AUTO_DB_SETUP"]:
        with app.app_context():
            from app.db_upgrade import upgrade_schema
            upgrade_schema(app)
            seed_defaults()
    from app.scheduler import start_scheduler
    start_scheduler(app)
    return app


def _prepare_folders(app):
    folder = app.config["UPLOAD_FOLDER"]
    try:
        os.makedirs(folder, exist_ok=True)
    except OSError:
        fallback = os.path.join(tempfile.gettempdir(), "nexus_uploads")
        logger.warning("Upload folder %s is not writable; using %s", folder, fallback)
        os.makedirs(fallback, exist_ok=True)
        app.config["UPLOAD_FOLDER"] = fallback
    if not app.config["TESTING"]:
        try:
            log_dir = os.path.join(app.instance_path, "logs")
            os.makedirs(log_dir, exist_ok=True)
            handler = RotatingFileHandler(os.path.join(log_dir, "nexus.log"), maxBytes=1_000_000, backupCount=3,
                                          encoding="utf-8")
            handler.setFormatter(logging.Formatter("%(asctime)s %(levelname)s %(name)s: %(message)s"))
            handler.setLevel(logging.INFO)
            root = logging.getLogger()
            if not any(isinstance(h, RotatingFileHandler) for h in root.handlers):
                root.addHandler(handler)
            root.setLevel(logging.INFO)
            app.config["LOG_FILE"] = os.path.join(log_dir, "nexus.log")
        except OSError:
            logger.warning("Could not create the log file; logging to console only.")


def _register_login_loader():
    from app.models import User

    @login_manager.user_loader
    def load_user(session_id):
        try:
            user_id, _, nonce = str(session_id).partition(".")
            user = db.session.get(User, int(user_id))
        except (TypeError, ValueError):
            return None
        if user is None or (user.session_nonce or "") != nonce or not user.is_active:
            return None  # deactivated accounts and "log out everywhere" invalidate the session
        return user


def _register_blueprints(app):
    from app.admin.routes import bp as admin_bp
    from app.analysis.routes import bp as analysis_bp
    from app.analytics.routes import bp as analytics_bp
    from app.auth.routes import bp as auth_bp
    from app.calendar.routes import bp as calendar_bp
    from app.chatbot.routes import bp as chatbot_bp
    from app.dashboard.routes import bp as dashboard_bp
    from app.documents.routes import bp as documents_bp
    from app.main.routes import bp as main_bp
    from app.meetings.routes import bp as meetings_bp
    from app.minutes.routes import bp as minutes_bp
    from app.notifications.routes import bp as notifications_bp
    from app.participants.routes import bp as participants_bp
    from app.search.routes import bp as search_bp
    from app.tasks.routes import bp as tasks_bp
    from app.transcription.routes import bp as transcription_bp

    for blueprint in (main_bp, auth_bp, dashboard_bp, meetings_bp, transcription_bp, analysis_bp, tasks_bp,
                      calendar_bp, participants_bp, chatbot_bp, minutes_bp, analytics_bp, notifications_bp,
                      documents_bp, search_bp, admin_bp):
        app.register_blueprint(blueprint)


def _register_template_helpers(app):
    from app.constants import (MEETING_STATUSES, MEETING_TYPES, TASK_CATEGORIES, TASK_PRIORITIES, TASK_STATUSES)
    from app.models import MeetingCategory, Notification
    from services.email_service import mail_is_configured

    app.jinja_env.filters["dt"] = fmt_dt
    app.jinja_env.filters["d"] = fmt_date
    app.jinja_env.filters["audit"] = fmt_audit
    app.jinja_env.filters["slug"] = lambda v: str(v or "").lower().replace(" ", "-")

    @app.context_processor
    def inject():
        unread = 0
        try:
            if current_user.is_authenticated:
                unread = db.session.execute(db.select(db.func.count(Notification.id)).where(
                    Notification.user_id == current_user.id, Notification.is_read.is_(False))).scalar_one()
        except Exception:  # noqa: BLE001 - the error page itself must still render if the database is down
            db.session.rollback()
            logger.exception("Could not load the unread notification count")
        return {"unread_count": unread, "TASK_STATUSES": TASK_STATUSES, "TASK_PRIORITIES": TASK_PRIORITIES,
                "TASK_CATEGORIES": TASK_CATEGORIES, "MEETING_STATUSES": MEETING_STATUSES,
                "MEETING_TYPES": MEETING_TYPES, "mail_ready": mail_is_configured(),
                "active_categories": lambda: db.session.execute(db.select(MeetingCategory).where(
                    MeetingCategory.is_active.is_(True)).order_by(MeetingCategory.name)).scalars().all()}

    @app.after_request
    def security_headers(response):
        response.headers.setdefault("X-Content-Type-Options", "nosniff")
        response.headers.setdefault("X-Frame-Options", "DENY")
        response.headers.setdefault("Referrer-Policy", "same-origin")
        response.headers.setdefault(
            "Content-Security-Policy",
            "default-src 'self'; img-src 'self' data:; style-src 'self' 'unsafe-inline'; script-src 'self'; "
            "frame-ancestors 'none'; form-action 'self'; base-uri 'self'")
        if request.endpoint and request.endpoint != "static":
            response.headers.setdefault("Cache-Control", "no-store")
        return response


def _wants_json():
    return request.is_json or request.path.startswith("/chat/") or request.path.endswith("/status.json") \
        or request.headers.get("Accept", "").startswith("application/json")


def _register_error_handlers(app):
    @app.errorhandler(RequestEntityTooLarge)
    def too_large(_error):
        limit = max(app.config["MAX_AUDIO_MB"], app.config["MAX_DOCUMENT_MB"])
        message = f"The upload is too large. The maximum file size is {limit} MB."
        if _wants_json():
            return jsonify(error=message), 413
        flash(message, "error")
        return redirect(url_for("meetings.new") if current_user.is_authenticated else url_for("auth.login"))

    @app.errorhandler(HTTPException)
    def http_error(error):
        if error.code == 400 and "CSRF" in (error.description or ""):
            message = "Your session expired or the form was invalid. Please reload the page and try again."
        else:
            message = {403: "You do not have permission to view this page.", 404: "That page could not be found.",
                       405: "That action is not allowed here.",
                       429: "Too many requests. Please wait a moment and try again."}.get(
                error.code, error.description or "Something went wrong.")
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


def seed_defaults():
    """Default meeting categories and (optionally) the first administrator from ADMIN_EMAIL / ADMIN_PASSWORD."""
    from flask import current_app

    from app.constants import DEFAULT_CATEGORIES
    from app.models import MeetingCategory, User, UserPreference

    if not db.session.execute(db.select(MeetingCategory.id).limit(1)).first():
        for name, color in DEFAULT_CATEGORIES:
            db.session.add(MeetingCategory(name=name, color=color))
    cfg = current_app.config
    if cfg.get("ADMIN_EMAIL") and cfg.get("ADMIN_PASSWORD"):
        exists = db.session.execute(db.select(User.id).where(User.email == cfg["ADMIN_EMAIL"])).first()
        if not exists:
            admin = User(name=cfg["ADMIN_NAME"], email=cfg["ADMIN_EMAIL"], role="admin", email_verified=True,
                         is_active_account=True, session_nonce="")
            admin.set_password(cfg["ADMIN_PASSWORD"])
            admin.preferences = UserPreference()
            db.session.add(admin)
            logger.info("Administrator account %s created from ADMIN_EMAIL/ADMIN_PASSWORD", cfg["ADMIN_EMAIL"])
    db.session.commit()


def _register_cli(app):
    import click

    @app.cli.command("init-db")
    def init_db():
        """Create missing tables / columns (safe: never drops anything) and seed default categories."""
        from app.db_upgrade import upgrade_schema
        actions = upgrade_schema(app)
        seed_defaults()
        click.echo("Database ready. " + ("; ".join(actions) if actions else "No changes were needed."))

    @app.cli.command("upgrade-db")
    def upgrade_db():
        """Upgrade a database created by the original NEXUS app (see README). Back it up first."""
        from app.db_upgrade import upgrade_schema
        actions = upgrade_schema(app)
        click.echo("\n".join(actions) if actions else "Nothing to upgrade.")

    @app.cli.command("create-admin")
    @click.option("--email", prompt=True)
    @click.option("--name", default="Administrator", show_default=True)
    @click.password_option()
    def create_admin(email, name, password):
        """Create an administrator, or promote an existing account (and set its password)."""
        from app.models import User, UserPreference
        from app.utils.validators import validate_email_address, validate_password
        email, error = validate_email_address(email)
        password, perr = validate_password(password)
        if error or perr:
            raise click.ClickException(error or perr)
        user = db.session.execute(db.select(User).where(User.email == email)).scalar_one_or_none()
        if user is None:
            user = User(name=name, email=email, session_nonce="")
            user.preferences = UserPreference()
            db.session.add(user)
        user.role, user.is_active_account, user.email_verified = "admin", True, True
        user.set_password(password)
        db.session.commit()
        click.echo(f"Administrator ready: {email}")

    @app.cli.command("send-reminders")
    def send_reminders():
        """Create due reminders and send queued emails once (for a platform cron job)."""
        from services.notification_service import run_reminders
        click.echo(f"Reminders created: {run_reminders()}")
