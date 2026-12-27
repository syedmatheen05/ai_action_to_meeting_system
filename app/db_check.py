"""Startup database check: fail fast with an actionable message instead of a long SQLAlchemy traceback."""
import logging
import time

from sqlalchemy import inspect, text
from sqlalchemy.engine import make_url
from sqlalchemy.exc import ArgumentError, OperationalError

from app.extensions import db

logger = logging.getLogger(__name__)

SETUP_COMMAND = "flask --app main init-db"
TRANSIENT_MARKERS = ("timeout expired", "timed out", "server closed the connection", "connection reset")


class DatabaseStartupError(RuntimeError):
    """The database cannot be used. The message is safe to print (it never contains the password)."""


def safe_url(url):
    """The URL with its password hidden."""
    try:
        return make_url(url).render_as_string(hide_password=True)
    except (ArgumentError, ValueError):
        return "<unreadable database URL>"


def validate_database_url(url):
    """Catch common copy/paste mistakes before opening a connection."""
    if url.startswith(("http://", "https://")):
        raise DatabaseStartupError(
            "SUPABASE must be the PostgreSQL connection string (postgresql://...), not the project's https:// URL. "
            "In the Supabase dashboard click 'Connect' and copy the Session pooler string.")
    if "[YOUR-PASSWORD]" in url.upper() or "%5BYOUR-PASSWORD%5D" in url.upper():
        raise DatabaseStartupError("Replace [YOUR-PASSWORD] in the connection string with your database password "
                                   "(without the square brackets).")
    try:
        parsed = make_url(url)
    except (ArgumentError, ValueError):
        raise DatabaseStartupError("The database URL could not be parsed. Copy it again from the Supabase "
                                   "'Connect' dialog.") from None
    host = parsed.host or ""
    if host.endswith(".pooler.supabase.com") and "." not in (parsed.username or ""):
        raise DatabaseStartupError("Supabase pooler connections need the user name 'postgres.<project-ref>', "
                                   f"but it is '{parsed.username}'. Copy the string from the 'Connect' dialog.")


def explain_error(exc, url):
    """Turn a driver error into advice. Only the first line of the driver message is shown."""
    message = str(getattr(exc, "orig", exc)).strip()
    low = message.lower()
    if "tenant/user" in low or "tenant or user not found" in low or "enotfound" in low:
        advice = ("Supabase's pooler does not know this project + host combination. This is NOT fixed by changing "
                  "code:\n  1. Open the project in the Supabase dashboard (restore it if it is paused).\n"
                  "  2. Click 'Connect', choose 'Session pooler', and copy the WHOLE string (do not type the host).\n"
                  "  3. Check the user is postgres.<project-ref> for THIS project, then replace only the password.\n"
                  "  4. Still failing with a freshly copied string? Contact Supabase support.")
    elif "password authentication failed" in low:
        advice = "The database password is wrong. Reset it in Supabase (Database settings) and update .env."
    elif "could not translate host name" in low:
        advice = "The host name does not resolve. Check the host in the connection string and your internet."
    elif "network is unreachable" in low:
        advice = ("The host is unreachable. The direct db.<ref>.supabase.co host is IPv6-only by default; "
                  "use the Session pooler string instead.")
    elif any(marker in low for marker in TRANSIENT_MARKERS) or "connection refused" in low:
        advice = "The server did not answer. Check the port, your firewall/VPN, and that the project is running."
    else:
        advice = "Check the connection string and that the database is running."
    first_line = message.splitlines()[0][:300] if message else type(exc).__name__
    return f"Cannot connect to the database at {safe_url(url)}\n  {first_line}\n{advice}"


def check_connection(url, attempts=3, delay=2.0, sleep=time.sleep):
    """Run SELECT 1. Only transient network errors are retried (bad credentials fail immediately)."""
    for attempt in range(1, attempts + 1):
        try:
            with db.engine.connect() as conn:
                conn.execute(text("SELECT 1"))
            return
        except OperationalError as exc:
            low = str(exc.orig).lower()
            if attempt < attempts and any(marker in low for marker in TRANSIENT_MARKERS):
                logger.warning("Database did not answer (attempt %s of %s); retrying", attempt, attempts)
                sleep(delay)
                continue
            raise DatabaseStartupError(explain_error(exc, url)) from None


def missing_schema():
    """Names of model tables / columns that the database lacks (read-only, a handful of queries)."""
    present = {name: {c["name"] for c in columns}
               for (_schema, name), columns in inspect(db.engine).get_multi_columns().items()}
    missing = []
    for table in db.metadata.sorted_tables:
        if table.name not in present:
            missing.append(table.name)
        else:
            missing += [f"{table.name}.{c.name}" for c in table.columns if c.name not in present[table.name]]
    return missing
