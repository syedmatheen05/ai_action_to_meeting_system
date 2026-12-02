from datetime import datetime
from typing import Optional

from sqlalchemy import Boolean, CheckConstraint, ForeignKey, Integer, String, Text, UniqueConstraint
from sqlalchemy.orm import Mapped, mapped_column, relationship

from app.extensions import db
from app.utils.timeutil import utcnow


class ChatMessage(db.Model):
    """Per-meeting assistant conversation (table unchanged from the original app)."""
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


class WorkspaceMessage(db.Model):
    """Cross-meeting workspace assistant conversation (private to the user)."""
    __tablename__ = "workspace_message"
    __table_args__ = (CheckConstraint("role IN ('user', 'assistant')", name="ck_workspace_message_role"),)
    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    user_id: Mapped[int] = mapped_column(ForeignKey("user.id", ondelete="CASCADE"), nullable=False, index=True)
    role: Mapped[str] = mapped_column(String(20), nullable=False)
    content: Mapped[str] = mapped_column(Text, nullable=False)
    created_at: Mapped[Optional[datetime]] = mapped_column(db.DateTime, default=utcnow)


class Notification(db.Model):
    __tablename__ = "notification"
    __table_args__ = (UniqueConstraint("user_id", "dedupe_key", name="uq_notification_dedupe"),)
    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    user_id: Mapped[int] = mapped_column(ForeignKey("user.id", ondelete="CASCADE"), nullable=False, index=True)
    kind: Mapped[str] = mapped_column(String(30), default="info")
    title: Mapped[str] = mapped_column(String(200), nullable=False)
    message: Mapped[Optional[str]] = mapped_column(String(600))
    link: Mapped[Optional[str]] = mapped_column(String(300))
    is_read: Mapped[bool] = mapped_column(Boolean, default=False, index=True)
    dedupe_key: Mapped[Optional[str]] = mapped_column(String(150))
    email_status: Mapped[str] = mapped_column(String(10), default="none")  # none | pending | sent | failed
    email_attempts: Mapped[int] = mapped_column(Integer, default=0)
    created_at: Mapped[Optional[datetime]] = mapped_column(db.DateTime, default=utcnow, index=True)

    user = relationship("User", back_populates="notifications")


class Document(db.Model):
    """Meeting attachments and (kind='audio') the stored meeting recording."""
    __tablename__ = "document"
    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    meeting_id: Mapped[int] = mapped_column(ForeignKey("meeting.id", ondelete="CASCADE"), nullable=False, index=True)
    user_id: Mapped[int] = mapped_column(ForeignKey("user.id", ondelete="CASCADE"), nullable=False, index=True)
    kind: Mapped[str] = mapped_column(String(12), default="attachment")  # attachment | audio
    original_name: Mapped[str] = mapped_column(String(255), nullable=False)
    stored_name: Mapped[str] = mapped_column(String(255), nullable=False, unique=True)
    mime_type: Mapped[Optional[str]] = mapped_column(String(120))
    size_bytes: Mapped[Optional[int]] = mapped_column(Integer)
    extracted_text: Mapped[Optional[str]] = mapped_column(Text)
    summary: Mapped[Optional[str]] = mapped_column(Text)
    key_points_json: Mapped[Optional[str]] = mapped_column(Text, default="[]")
    created_at: Mapped[Optional[datetime]] = mapped_column(db.DateTime, default=utcnow)

    meeting = relationship("Meeting", back_populates="documents")

    @property
    def key_points(self):
        from app.utils.common import load_json_list
        return load_json_list(self.key_points_json)


class ActivityLog(db.Model):
    __tablename__ = "activity_log"
    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    user_id: Mapped[Optional[int]] = mapped_column(ForeignKey("user.id", ondelete="SET NULL"), index=True)
    action: Mapped[str] = mapped_column(String(60), nullable=False, index=True)
    entity_type: Mapped[Optional[str]] = mapped_column(String(40))
    entity_id: Mapped[Optional[int]] = mapped_column(Integer)
    details: Mapped[Optional[str]] = mapped_column(String(500))
    ip_address: Mapped[Optional[str]] = mapped_column(String(64))
    created_at: Mapped[Optional[datetime]] = mapped_column(db.DateTime, default=utcnow, index=True)

    user = relationship("User")


class AIOperation(db.Model):
    """Every Gemini operation, successful or not, so failures can be monitored by administrators."""
    __tablename__ = "ai_operation"
    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    user_id: Mapped[Optional[int]] = mapped_column(ForeignKey("user.id", ondelete="SET NULL"), index=True)
    meeting_id: Mapped[Optional[int]] = mapped_column(ForeignKey("meeting.id", ondelete="SET NULL"), index=True)
    operation: Mapped[str] = mapped_column(String(30), nullable=False, index=True)
    status: Mapped[str] = mapped_column(String(10), nullable=False, index=True)  # success | failed
    error_message: Mapped[Optional[str]] = mapped_column(String(500))
    model_name: Mapped[Optional[str]] = mapped_column(String(80))
    duration_ms: Mapped[Optional[int]] = mapped_column(Integer)
    created_at: Mapped[Optional[datetime]] = mapped_column(db.DateTime, default=utcnow, index=True)

    user = relationship("User")
    meeting = relationship("Meeting")


class IssueReport(db.Model):
    __tablename__ = "issue_report"
    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    user_id: Mapped[Optional[int]] = mapped_column(ForeignKey("user.id", ondelete="SET NULL"), index=True)
    subject: Mapped[str] = mapped_column(String(150), nullable=False)
    description: Mapped[str] = mapped_column(Text, nullable=False)
    status: Mapped[str] = mapped_column(String(15), default="Open", index=True)
    admin_note: Mapped[Optional[str]] = mapped_column(Text)
    created_at: Mapped[Optional[datetime]] = mapped_column(db.DateTime, default=utcnow)
    updated_at: Mapped[Optional[datetime]] = mapped_column(db.DateTime, default=utcnow, onupdate=utcnow)

    user = relationship("User")
