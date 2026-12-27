"""Baseline schema for NEXUS AI (all tables).

Creates every table that does not exist yet (checkfirst) and never touches existing ones, so it is safe on an empty
database. A database created by the ORIGINAL app must be upgraded with `flask --app main init-db`, which also records
this revision. Later schema changes use `flask --app main db migrate` (autogenerate).

Revision ID: 0001_baseline
Revises:
"""
from alembic import op

revision = "0001_baseline"
down_revision = None
branch_labels = None
depends_on = None


def upgrade():
    import app.models  # noqa: F401  (registers the tables on the metadata)
    from app.extensions import db
    db.metadata.create_all(bind=op.get_bind(), checkfirst=True)


def downgrade():
    raise NotImplementedError("The baseline migration cannot be downgraded (it would drop all data).")
