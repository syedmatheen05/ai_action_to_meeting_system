"""Environment-driven configuration. Nothing deployment-specific is required to run locally."""
import logging
import os
import tempfile
from urllib.parse import quote, unquote

from dotenv import load_dotenv
from sqlalchemy.engine import make_url
from sqlalchemy.pool import StaticPool

load_dotenv()
BASE_DIR = os.path.abspath(os.path.dirname(__file__))
logger = logging.getLogger(__name__)


def env_bool(name, default=False):
    value = os.environ.get(name)
    if value is None or value.strip() == "":
        return default
    return value.strip().lower() in {"1", "true", "yes", "on"}


def env_int(name, default):
    value = os.environ.get(name, "").strip()
    try:
        return int(value) if value else default
    except ValueError:
        return default


def encode_url_password(url):
    """Percent-encode the password in a database URL so characters like @ + # / : ? do not break parsing."""
    scheme, sep, rest = url.partition("://")
    if not sep or "@" not in rest:
        return url
    userinfo, _, hostpart = rest.rpartition("@")
    if ":" not in userinfo:
        return url
    user, _, password = userinfo.partition(":")
    return f"{scheme}://{user}:{quote(unquote(password), safe='')}@{hostpart}"


def normalize_database_url(url):
    url = (url or "").strip()
    if url.startswith("postgres://"):
        url = "postgresql://" + url[len("postgres://"):]
    if url.startswith("postgresql+psycopg://"):
        url = "postgresql://" + url[len("postgresql+psycopg://"):]
    if url.startswith("postgresql"):
        url = encode_url_password(url)
    return url


class Config:
    IS_PRODUCTION = "production" in (os.environ.get("FLASK_ENV", "").lower(), os.environ.get("APP_ENV", "").lower())
    TESTING = False

    SECRET_KEY = os.environ.get("SECRET_KEY", "").strip()
    SESSION_COOKIE_HTTPONLY = True
    SESSION_COOKIE_SAMESITE = "Lax"
    SESSION_COOKIE_SECURE = IS_PRODUCTION
    REMEMBER_COOKIE_HTTPONLY = True
    REMEMBER_COOKIE_SAMESITE = "Lax"
    REMEMBER_COOKIE_SECURE = IS_PRODUCTION
    PERMANENT_SESSION_LIFETIME = 60 * 60 * 24 * 7
    WTF_CSRF_TIME_LIMIT = None

    APP_TIMEZONE = os.environ.get("APP_TIMEZONE", "UTC").strip() or "UTC"

    # Uploads
    UPLOAD_FOLDER = os.environ.get("UPLOAD_FOLDER") or os.path.join(BASE_DIR, "uploads")
    MAX_AUDIO_MB = env_int("MAX_AUDIO_MB", 100)
    MAX_DOCUMENT_MB = env_int("MAX_DOCUMENT_MB", 15)
    MAX_AVATAR_MB = 2
    MAX_CONTENT_LENGTH = (max(env_int("MAX_AUDIO_MB", 100), env_int("MAX_DOCUMENT_MB", 15)) + 2) * 1024 * 1024
    MAX_FORM_MEMORY_SIZE = 2 * 1024 * 1024
    KEEP_AUDIO = env_bool("KEEP_AUDIO", True)
    MAX_TRANSCRIPT_CHARS = env_int("MAX_TRANSCRIPT_CHARS", 200_000)
    MIN_TRANSCRIPT_CHARS = 20
    MAX_CHAT_MESSAGE_CHARS = 2000
    ITEMS_PER_PAGE = 20

    # Gemini
    GEMINI_API_KEY = os.environ.get("GEMINI_API_KEY", "").strip()
    GEMINI_TEXT_MODEL = os.environ.get("GEMINI_TEXT_MODEL", "gemini-3.5-flash-lite").strip()
    GEMINI_AUDIO_MODEL = os.environ.get("GEMINI_AUDIO_MODEL", "gemini-3.5-flash-lite").strip()
    GEMINI_API_VERSION = os.environ.get("GEMINI_API_VERSION", "v1beta").strip() or "v1beta"
    GEMINI_TIMEOUT_SECONDS = env_int("GEMINI_TIMEOUT_SECONDS", 120)
    GEMINI_AUDIO_TIMEOUT_SECONDS = env_int("GEMINI_AUDIO_TIMEOUT_SECONDS", 600)
    GEMINI_INLINE_AUDIO_MAX_MB = 15
    AI_ASYNC = True  # run transcription/analysis in a background thread and poll for status
    AI_STALE_MINUTES = 20  # a job that has been "running" longer than this is considered dead

    # Mail
    MAIL_SERVER = os.environ.get("MAIL_SERVER", "").strip()
    MAIL_PORT = env_int("MAIL_PORT", 587)
    MAIL_USE_TLS = env_bool("MAIL_USE_TLS", True)
    MAIL_USERNAME = os.environ.get("MAIL_USERNAME", "").strip()
    MAIL_PASSWORD = os.environ.get("MAIL_PASSWORD", "")
    MAIL_DEFAULT_SENDER = os.environ.get("MAIL_DEFAULT_SENDER", "").strip()

    # Reminders / background jobs
    SCHEDULER_ENABLED = env_bool("SCHEDULER_ENABLED", True)
    REMINDER_INTERVAL_MINUTES = max(1, env_int("REMINDER_INTERVAL_MINUTES", 5))

    # Accounts
    REQUIRE_EMAIL_VERIFICATION = env_bool("REQUIRE_EMAIL_VERIFICATION", False)
    RATELIMIT_ENABLED = env_bool("RATELIMIT_ENABLED", True)
    RESET_TOKEN_HOURS = 2
    ADMIN_EMAIL = os.environ.get("ADMIN_EMAIL", "").strip().lower()
    ADMIN_PASSWORD = os.environ.get("ADMIN_PASSWORD", "")
    ADMIN_NAME = os.environ.get("ADMIN_NAME", "Administrator").strip() or "Administrator"
    # Public address used in emailed links, e.g. https://nexus.example.com (never trust the Host header for these)
    APP_BASE_URL = os.environ.get("APP_BASE_URL", "").strip().rstrip("/")

    SQLALCHEMY_TRACK_MODIFICATIONS = False

    @classmethod
    def database_url(cls):
        url = normalize_database_url(os.environ.get("SUPABASE") or os.environ.get("DATABASE_URL") or "")
        if not url:
            if cls.IS_PRODUCTION:
                raise RuntimeError("SUPABASE (or DATABASE_URL) environment variable is not set")
            url = "sqlite:///nexus.db"  # resolved inside the instance folder, same file as the original app
            logger.warning("SUPABASE is not set; using the local SQLite file instance/nexus.db.")
        return url

    @classmethod
    def init(cls):
        """Return the final config mapping (called once by the app factory)."""
        values = {k: getattr(cls, k) for k in dir(cls) if k.isupper()}
        if not values["SECRET_KEY"]:
            if cls.IS_PRODUCTION:
                raise RuntimeError("SECRET_KEY environment variable is not set")
            logger.warning("SECRET_KEY is not set; using an insecure development key.")
            values["SECRET_KEY"] = "insecure-development-key"
        url = cls.database_url()
        values["SQLALCHEMY_DATABASE_URI"] = url
        # Schema changes at startup are automatic only for the local SQLite file; PostgreSQL uses `init-db`.
        values["AUTO_DB_SETUP"] = env_bool("AUTO_DB_SETUP", url.startswith("sqlite"))
        if url.startswith("postgresql"):
            connect_args = {"connect_timeout": max(2, env_int("DB_CONNECT_TIMEOUT", 10))}
            if "sslmode=" not in url:
                connect_args["sslmode"] = os.environ.get("DB_SSLMODE", "require")
            values["SQLALCHEMY_ENGINE_OPTIONS"] = {
                "pool_size": max(1, env_int("DB_POOL_SIZE", 5)), "max_overflow": 5, "pool_timeout": 15,
                "pool_pre_ping": True, "pool_recycle": 280, "connect_args": connect_args}
        return values


class TestingConfig(Config):
    TESTING = True
    SECRET_KEY = "test-secret-key"
    WTF_CSRF_ENABLED = False
    SESSION_COOKIE_SECURE = False
    REMEMBER_COOKIE_SECURE = False
    SCHEDULER_ENABLED = False
    RATELIMIT_ENABLED = False
    AI_ASYNC = False
    AUTO_DB_SETUP = False
    APP_BASE_URL = ""
    GEMINI_API_KEY = "test-key"
    MAIL_SERVER = ""
    MAIL_BACKEND = "locmem"  # tests never open an SMTP connection
    APP_TIMEZONE = "UTC"
    ADMIN_EMAIL = ""
    UPLOAD_FOLDER = os.path.join(tempfile.gettempdir(), "nexus_test_uploads")

    @classmethod
    def init(cls):
        values = {k: getattr(cls, k) for k in dir(cls) if k.isupper()}
        url = os.environ.get("TEST_DATABASE_URL", "").strip()
        if url:  # the tests DROP every table, so only a local database named *test* is accepted
            url = normalize_database_url(url)
            parsed = make_url(url)
            if parsed.host not in ("localhost", "127.0.0.1") or "test" not in (parsed.database or ""):
                raise RuntimeError("TEST_DATABASE_URL must be a local database whose name contains 'test'.")
            values["SQLALCHEMY_DATABASE_URI"] = url
            values["SQLALCHEMY_ENGINE_OPTIONS"] = {}
            return values
        values["SQLALCHEMY_DATABASE_URI"] = "sqlite://"
        values["SQLALCHEMY_ENGINE_OPTIONS"] = {
            "poolclass": StaticPool, "connect_args": {"check_same_thread": False}}
        return values
