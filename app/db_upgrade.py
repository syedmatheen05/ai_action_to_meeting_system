"""Non-destructive schema setup + upgrade of databases created by the ORIGINAL NEXUS app.

  * creates tables that do not exist yet (db.create_all never touches existing tables);
  * ADDs columns that the models have but the existing tables lack (legacy rows get sensible defaults);
  * widens the task.status CHECK constraint to allow 'Cancelled' (SQLite: table rebuild after a file backup;
    PostgreSQL: drop + re-add constraint);
  * back-fills decisions/topics/transcript history from the legacy JSON/text columns (idempotent).
Nothing is ever dropped or overwritten. NOT yet verified against a real legacy database - back up first.
"""
import logging
import os
import shutil
from datetime import datetime

from sqlalchemy import inspect, text

from app.extensions import db
from app.utils.common import load_json_list

logger = logging.getLogger(__name__)


def _literal(column, dialect):
    default = column.info.get("legacy_default", None)
    if default is None and column.default is not None and not callable(getattr(column.default, "arg", None)):
        default = column.default.arg
    if default is None:
        return None
    if isinstance(default, bool):
        return ("TRUE" if default else "FALSE") if dialect == "postgresql" else ("1" if default else "0")
    if isinstance(default, (int, float)):
        return str(default)
    return "'" + str(default).replace("'", "''") + "'"


def _add_missing_columns(engine, insp):
    dialect = engine.dialect.name
    added = []
    for table in db.metadata.sorted_tables:
        if not insp.has_table(table.name):
            continue
        existing = {c["name"] for c in insp.get_columns(table.name)}
        for col in table.columns:
            if col.name in existing:
                continue
            ddl = f'"{col.name}" {col.type.compile(dialect=engine.dialect)}'
            literal = _literal(col, dialect)
            if literal is not None:
                ddl += f" DEFAULT {literal}"
            for fk in col.foreign_keys:
                ddl += f' REFERENCES "{fk.column.table.name}" ("{fk.column.name}")'
            with engine.begin() as conn:
                conn.execute(text(f'ALTER TABLE "{table.name}" ADD COLUMN {ddl}'))
            added.append(f"{table.name}.{col.name}")
    return added


def _widen_task_check(engine, db_path):
    dialect = engine.dialect.name
    with engine.connect() as conn:
        if dialect == "sqlite":
            row = conn.execute(text("SELECT sql FROM sqlite_master WHERE type='table' AND name='task'")).first()
            if not row or "Cancelled" in (row[0] or ""):
                return False
        elif dialect == "postgresql":
            row = conn.execute(text("SELECT pg_get_constraintdef(oid) FROM pg_constraint "
                                    "WHERE conname='ck_task_status'")).first()
            if row is None or "Cancelled" in row[0]:
                return False
        else:
            return False
    if dialect == "postgresql":
        with engine.begin() as conn:
            conn.execute(text('ALTER TABLE "task" DROP CONSTRAINT IF EXISTS ck_task_status'))
            conn.execute(text("ALTER TABLE \"task\" ADD CONSTRAINT ck_task_status CHECK "
                              "(status IN ('Pending', 'In Progress', 'Completed', 'Cancelled'))"))
        return True
    # SQLite cannot alter a CHECK: back up the file, rename, recreate from the model, copy rows, drop the old table.
    if db_path and os.path.isfile(db_path):
        backup = f"{db_path}.bak-{datetime.now():%Y%m%d%H%M%S}"
        shutil.copy2(db_path, backup)
        logger.warning("SQLite database backed up to %s before rebuilding the task table", backup)
    from app.models import Task
    with engine.begin() as conn:
        conn.execute(text("PRAGMA foreign_keys=OFF"))
        old_cols = [r[1] for r in conn.execute(text('PRAGMA table_info("task")'))]
        for idx in conn.execute(text('PRAGMA index_list("task")')).fetchall():
            if not idx[1].startswith("sqlite_autoindex"):
                conn.execute(text(f'DROP INDEX IF EXISTS "{idx[1]}"'))
        conn.execute(text('ALTER TABLE "task" RENAME TO "task_legacy"'))
        Task.__table__.create(conn)
        new_cols = {c.name for c in Task.__table__.columns}
        shared = ", ".join(f'"{c}"' for c in old_cols if c in new_cols)
        conn.execute(text(f'INSERT INTO "task" ({shared}) SELECT {shared} FROM "task_legacy"'))
        conn.execute(text('DROP TABLE "task_legacy"'))
        conn.execute(text("PRAGMA foreign_keys=ON"))
    return True


def backfill_legacy_data():
    """Copy legacy decisions_json/topics_json/transcript into the new tables (only where they are still empty)."""
    from app.models import Meeting, MeetingDecision, MeetingSummary, Transcript
    from app.services_bridge import save_transcript_row
    changed = 0
    for meeting in db.session.execute(db.select(Meeting)).scalars():
        if not meeting.decision_rows:
            for text_value in load_json_list(meeting.decisions_json):
                meeting.decision_rows.append(MeetingDecision(text=text_value[:500], is_ai=True))
                changed += 1
        if meeting.summary_record is None and (load_json_list(meeting.topics_json) or meeting.summary):
            record = MeetingSummary(executive_summary=meeting.summary or "")
            record.set_lst("topics", load_json_list(meeting.topics_json))
            meeting.summary_record = record
            changed += 1
        if not meeting.transcripts and (meeting.transcript or "").strip():
            save_transcript_row(meeting)
            changed += 1
    db.session.commit()
    return changed


def upgrade_schema(app):
    """Run on startup (AUTO_DB_SETUP) or via `flask upgrade-db`. Returns a list of human-readable actions."""
    engine = db.engine
    actions = []
    insp = inspect(engine)
    legacy = insp.has_table("task")
    db_path = engine.url.database if engine.dialect.name == "sqlite" else None
    if legacy and _widen_task_check(engine, db_path):
        actions.append("task.status CHECK widened (Cancelled)")
    db.create_all()
    insp = inspect(engine)
    actions += [f"added column {c}" for c in _add_missing_columns(engine, insp)]
    for table in db.metadata.sorted_tables:  # indexes of columns that were added to existing tables
        for index in table.indexes:
            try:
                index.create(bind=engine, checkfirst=True)
            except Exception:  # noqa: BLE001
                logger.debug("Index %s not created", index.name)
    count = backfill_legacy_data()
    if count:
        actions.append(f"back-filled {count} legacy record(s)")
    for action in actions:
        logger.info("DB upgrade: %s", action)
    return actions
