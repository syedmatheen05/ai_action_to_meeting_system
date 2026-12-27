"""Entry point.   python main.py   ->   http://127.0.0.1:5000/

Production:  gunicorn main:app            (Linux / macOS)
             waitress-serve main:app      (Windows)
"""
import os
import sys

from app import create_app
from app.db_check import SETUP_COMMAND, DatabaseStartupError

try:
    app = create_app()
except (DatabaseStartupError, RuntimeError) as exc:
    sys.exit(f"\nNEXUS AI could not start.\n{exc}\n")

if __name__ == "__main__":
    if not app.config["SCHEMA_READY"]:
        sys.exit(f"\nNEXUS AI could not start: the database tables are not set up.\nRun:  {SETUP_COMMAND}\n")
    debug = os.environ.get("FLASK_DEBUG", "").strip().lower() in {"1", "true", "yes", "on"}
    app.run(host=os.getenv("HOST", "127.0.0.1"), port=int(os.getenv("PORT", "5000")), debug=debug)
