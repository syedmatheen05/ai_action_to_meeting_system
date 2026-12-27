"""Diagnose the database connection:  python check_db.py   (never prints the password, changes nothing)."""
import os
import sys

from flask import Flask

from app import models  # noqa: F401  (register tables)
from app.db_check import (SETUP_COMMAND, DatabaseStartupError, check_connection, missing_schema, safe_url,
                          validate_database_url)
from app.extensions import db
from config import Config


def main():
    source = "SUPABASE" if os.environ.get("SUPABASE") else "DATABASE_URL" if os.environ.get("DATABASE_URL") else "none"
    try:
        values = Config.init()
        url = values["SQLALCHEMY_DATABASE_URI"]
        print(f"Variable used : {source}")
        print(f"Database URL  : {safe_url(url)}")
        validate_database_url(url)
        app = Flask(__name__)
        app.config.update(values)
        db.init_app(app)
        with app.app_context():
            check_connection(url)
            print("Connection    : OK")
            missing = missing_schema()
    except (DatabaseStartupError, RuntimeError) as exc:
        print(f"\nFAILED: {exc}")
        return 1
    print("Schema        : " + (f"{len(missing)} item(s) missing - run: {SETUP_COMMAND}" if missing else "up to date"))
    return 0


if __name__ == "__main__":
    sys.exit(main())
