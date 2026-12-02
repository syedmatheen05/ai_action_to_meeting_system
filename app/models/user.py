from datetime import datetime
from typing import Optional

from flask_login import UserMixin
from sqlalchemy import Boolean, ForeignKey, Integer, String, Text
from sqlalchemy.orm import Mapped, mapped_column, relationship
from werkzeug.security import check_password_hash, generate_password_hash

from app.extensions import db
from app.utils.timeutil import utcnow


class User(UserMixin, db.Model):
    __tablename__ = "user"  # unchanged from the original app so existing data keeps working
    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    name: Mapped[str] = mapped_column(String(120), nullable=False)
    email: Mapped[str] = mapped_column(String(255), unique=True, nullable=False, index=True)
    password_hash: Mapped[str] = mapped_column(String(255), nullable=False)
    created_at: Mapped[Optional[datetime]] = mapped_column(db.DateTime, default=utcnow)
    # --- added by the enhanced version (legacy rows get the legacy_default values) ---
    role: Mapped[Optional[str]] = mapped_column(String(20), default="user", index=True, info={"legacy_default": "user"})
    is_active_account: Mapped[Optional[bool]] = mapped_column(Boolean, default=True, info={"legacy_default": True})
    email_verified: Mapped[Optional[bool]] = mapped_column(Boolean, default=False, info={"legacy_default": True})
    job_title: Mapped[Optional[str]] = mapped_column(String(120))
    avatar_filename: Mapped[Optional[str]] = mapped_column(String(255))
    last_login_at: Mapped[Optional[datetime]] = mapped_column(db.DateTime)
    session_nonce: Mapped[Optional[str]] = mapped_column(String(32), default="", info={"legacy_default": ""})

    meetings = relationship("Meeting", back_populates="owner", cascade="all, delete-orphan", passive_deletes=True)
    chat_messages = relationship("ChatMessage", back_populates="author", cascade="all, delete-orphan",
                                 passive_deletes=True)
    preferences = relationship("UserPreference", back_populates="user", uselist=False, cascade="all, delete-orphan",
                               passive_deletes=True)
    notifications = relationship("Notification", back_populates="user", cascade="all, delete-orphan",
                                 passive_deletes=True)

    # Flask-Login
    def get_id(self):
        return f"{self.id}.{self.session_nonce or ''}"

    @property
    def is_active(self):  # type: ignore[override]
        return bool(self.is_active_account) if self.is_active_account is not None else True

    @property
    def is_admin(self):
        return self.role == "admin"

    @property
    def initials(self):
        parts = [p for p in (self.name or "?").split() if p]
        return "".join(p[0] for p in parts[:2]).upper() or "?"

    def set_password(self, password):
        self.password_hash = generate_password_hash(password)

    def check_password(self, password):
        return check_password_hash(self.password_hash, password)


class UserPreference(db.Model):
    __tablename__ = "user_preference"
    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    user_id: Mapped[int] = mapped_column(ForeignKey("user.id", ondelete="CASCADE"), unique=True, nullable=False)
    email_notifications: Mapped[bool] = mapped_column(Boolean, default=True)
    notify_meeting_reminders: Mapped[bool] = mapped_column(Boolean, default=True)
    notify_task_deadlines: Mapped[bool] = mapped_column(Boolean, default=True)
    notify_task_assignments: Mapped[bool] = mapped_column(Boolean, default=True)
    notify_meeting_completed: Mapped[bool] = mapped_column(Boolean, default=True)
    reminder_minutes: Mapped[int] = mapped_column(Integer, default=60)
    deadline_reminder_hours: Mapped[int] = mapped_column(Integer, default=24)

    user = relationship("User", back_populates="preferences")


class PasswordResetToken(db.Model):
    """Single-use tokens for password reset and email verification. Only a SHA-256 hash is stored."""
    __tablename__ = "password_reset_token"
    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    user_id: Mapped[int] = mapped_column(ForeignKey("user.id", ondelete="CASCADE"), nullable=False, index=True)
    token_hash: Mapped[str] = mapped_column(String(64), unique=True, nullable=False)
    purpose: Mapped[str] = mapped_column(String(20), default="reset")  # reset | verify
    expires_at: Mapped[datetime] = mapped_column(db.DateTime, nullable=False)
    used_at: Mapped[Optional[datetime]] = mapped_column(db.DateTime)
    created_at: Mapped[Optional[datetime]] = mapped_column(db.DateTime, default=utcnow)

    user = relationship("User")
