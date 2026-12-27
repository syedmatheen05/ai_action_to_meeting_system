"""Application factory: configuration, extensions, database startup, routes, CLI and error pages."""
import importlib
import logging
import os

import click
from flask import Flask, render_template, request
from flask_login import current_user
from flask_wtf.csrf import CSRFError

from app import constants
from app.db_check import check_connection, missing_schema, validate_database_url
from app.db_upgrade import upgrade_schema
from app.extensions import csrf, db, login_manager, mail, migrate
from app.scheduler import start_scheduler
from app.utils import timeutil
from config import BASE_DIR, Config, TestingConfig

logger = logging.getLogger(__name__)
BLUEPRINTS = ("main", "auth", "dashboard", "meetings", "transcription", "analysis", "minutes", "documents",
              "tasks", "participants", "calendar", "analytics", "search", "chatbot", "notifications", "admin")


def seed_defaults():
    """Default meeting categories and the first administrator. Safe to run repeatedly."""
    from flask import current_app

    from app.models import MeetingCategory, User

    existing = set(db.session.execute(db.select(MeetingCategory.name)).scalars())
    for name, colour in constants.DEFAULT_CATEGORIES:
        if name not in existing:
            db.session.add(MeetingCategory(name=name, color=colour))
    email, password = current_app.config.get("ADMIN_EMAIL"), current_app.config.get("ADMIN_PASSWORD")
    if email and password and not db.session.execute(db.select(User).filter_by(email=email)).scalar():
        _new_admin(current_app.config["ADMIN_NAME"], email, password)
    db.session.commit()


def _new_admin(name, email, password):
    from app.models import User

    user = User(name=name, email=email, role="admin", email_verified=True)
    user.set_password(password)
    db.session.add(user)


@login_manager.user_loader
def load_user(session_id):
    from app.models import User

    user_id, _, nonce = str(session_id).partition(".")
    user = db.session.get(User, int(user_id)) if user_id.isdigit() else None
    if user is None or (user.session_nonce or "") != nonce or not user.is_active:
        return None
    return user


def create_app(config_name=None):
    cfg = TestingConfig if config_name == "testing" else Config
    app = Flask(__name__, root_path=BASE_DIR, instance_path=os.path.join(BASE_DIR, "instance"),
                template_folder="templates", static_folder="static")
    app.config.update(cfg.init())
    os.makedirs(app.instance_path, exist_ok=True)
    os.makedirs(app.config["UPLOAD_FOLDER"], exist_ok=True)

    url = app.config["SQLALCHEMY_DATABASE_URI"]
    if url.startswith("postgresql"):
        validate_database_url(url)

    db.init_app(app)
    migrate.init_app(app, db)
    csrf.init_app(app)
    mail.init_app(app)
    login_manager.init_app(app)
    login_manager.login_view = "auth.login"
    login_manager.login_message = "Please sign in to continue."
    login_manager.login_message_category = "info"

    from app import models  # noqa: F401  (register tables)
    from services.gemini_service import GeminiService

    app.extensions["gemini"] = GeminiService.from_config(app.config)
    for name in BLUEPRINTS:
        app.register_blueprint(importlib.import_module(f"app.{name}.routes").bp)

    _register_templates(app)
    _register_errors(app)
    _register_cli(app)

    app.config["SCHEMA_READY"] = True
    if not app.testing:
        with app.app_context():
            check_connection(url)
            if app.config["AUTO_DB_SETUP"]:
                upgrade_schema(app)
                seed_defaults()
            elif missing_schema():
                app.config["SCHEMA_READY"] = False
        if app.config["SCHEMA_READY"]:
            start_scheduler(app)
    return app


def _register_templates(app):
    app.jinja_env.filters.update(
        slug=lambda v: str(v or "").lower().replace(" ", "-"),
        dt=timeutil.fmt_dt, d=timeutil.fmt_date, audit=timeutil.fmt_audit)
    app.jinja_env.globals.update(
        {k: getattr(constants, k) for k in dir(constants) if k.isupper()})

    def active_categories():
        from app.models import MeetingCategory
        return db.session.execute(db.select(MeetingCategory).order_by(MeetingCategory.name)).scalars().all()

    app.jinja_env.globals["active_categories"] = active_categories

    @app.context_processor
    def inject_counts():
        unread = 0
        if current_user.is_authenticated:
            from app.models import Notification
            unread = db.session.query(Notification).filter_by(user_id=current_user.id, is_read=False).count()
        return {"unread_count": unread, "today": timeutil.today()}

    @app.after_request
    def security_headers(response):
        response.headers.setdefault("X-Content-Type-Options", "nosniff")
        response.headers.setdefault("X-Frame-Options", "DENY")
        response.headers.setdefault("Referrer-Policy", "same-origin")
        response.headers.setdefault("Content-Security-Policy",
                                    "default-src 'self'; img-src 'self' data:; style-src 'self' 'unsafe-inline'; "
                                    "script-src 'self'; frame-ancestors 'none'")
        return response


def _register_errors(app):
    messages = {400: "That request was not valid.", 403: "You do not have access to this page.",
                404: "That page could not be found.", 405: "That action is not allowed.", 413: "The file is too large.",
                429: "Too many attempts. Please wait a few minutes.", 500: "Something went wrong."}

    def handle(error):
        code = getattr(error, "code", 500) or 500
        if code == 500:
            db.session.rollback()
        text = messages.get(code, "Request failed.")
        if request.is_json:
            return {"error": text}, code
        return render_template("error.html", code=code, message=text), code

    for code in messages:
        app.register_error_handler(code, handle)

    @app.errorhandler(CSRFError)
    def csrf_error(_error):
        return render_template("error.html", code=400,
                               message="Your form expired. Reload the page and try again."), 400


def _register_cli(app):
    @app.cli.command("init-db")
    def init_db():
        """Create or upgrade tables (never drops data)."""
        for action in upgrade_schema(app):
            click.echo(action)
        seed_defaults()
        click.echo("Database is ready.")

    @app.cli.command("create-admin")
    @click.option("--name", prompt=True)
    @click.option("--email", prompt=True)
    @click.password_option()
    def create_admin(name, email, password):
        from app.models import User

        email = email.strip().lower()
        user = db.session.execute(db.select(User).filter_by(email=email)).scalar()
        if user:
            user.role = "admin"
            user.set_password(password)
        else:
            _new_admin(name, email, password)
        db.session.commit()
        click.echo("Administrator saved.")

    @app.cli.command("send-reminders")
    def send_reminders():
        from services.notification_service import run_reminders

        run_reminders()
        click.echo("Reminders processed.")
