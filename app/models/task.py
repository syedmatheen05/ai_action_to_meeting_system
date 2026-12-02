from datetime import datetime
from typing import Optional

from sqlalchemy import Boolean, CheckConstraint, ForeignKey, Integer, String, Text
from sqlalchemy.orm import Mapped, mapped_column, relationship

from app.constants import ACTIVE_TASK_STATUSES, DEFAULT_ASSIGNEE, TASK_STATUSES
from app.extensions import db
from app.utils.timeutil import start_of_today, utcnow


class Task(db.Model):
    __tablename__ = "task"
    __table_args__ = (
        CheckConstraint("status IN ('Pending', 'In Progress', 'Completed', 'Cancelled')", name="ck_task_status"),
    )
    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    meeting_id: Mapped[int] = mapped_column(ForeignKey("meeting.id", ondelete="CASCADE"), nullable=False, index=True)
    description: Mapped[str] = mapped_column(String(700), nullable=False)
    assignee_name: Mapped[Optional[str]] = mapped_column(String(150), default=DEFAULT_ASSIGNEE)
    deadline: Mapped[Optional[datetime]] = mapped_column(db.DateTime)
    status: Mapped[Optional[str]] = mapped_column(String(30), default=TASK_STATUSES[0], index=True)
    reminder_sent: Mapped[Optional[bool]] = mapped_column(Boolean, default=False)
    created_at: Mapped[Optional[datetime]] = mapped_column(db.DateTime, default=utcnow)
    # --- added by the enhanced version ---
    details: Mapped[Optional[str]] = mapped_column(Text)
    category: Mapped[Optional[str]] = mapped_column(String(60), default="General")
    priority: Mapped[Optional[str]] = mapped_column(String(10), default="Medium", index=True,
                                                    info={"legacy_default": "Medium"})
    assignee_id: Mapped[Optional[int]] = mapped_column(ForeignKey("participant.id", ondelete="SET NULL"), index=True)
    source: Mapped[Optional[str]] = mapped_column(String(10), default="manual", info={"legacy_default": "ai"})
    is_edited: Mapped[Optional[bool]] = mapped_column(Boolean, default=False)
    completed_at: Mapped[Optional[datetime]] = mapped_column(db.DateTime)
    updated_at: Mapped[Optional[datetime]] = mapped_column(db.DateTime, default=utcnow, onupdate=utcnow)
    overdue_notified: Mapped[Optional[bool]] = mapped_column(Boolean, default=False)

    meeting = relationship("Meeting", back_populates="tasks")
    assignee = relationship("Participant")
    comments = relationship("TaskComment", back_populates="task", cascade="all, delete-orphan",
                            passive_deletes=True, order_by="TaskComment.id")
    history = relationship("TaskHistory", back_populates="task", cascade="all, delete-orphan",
                           passive_deletes=True, order_by="TaskHistory.id")

    @property
    def is_overdue(self):
        return bool(self.deadline and self.status in ACTIVE_TASK_STATUSES and self.deadline < start_of_today())

    @property
    def is_unassigned(self):
        return not self.assignee_name or self.assignee_name == DEFAULT_ASSIGNEE


class TaskComment(db.Model):
    __tablename__ = "task_comment"
    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    task_id: Mapped[int] = mapped_column(ForeignKey("task.id", ondelete="CASCADE"), nullable=False, index=True)
    user_id: Mapped[Optional[int]] = mapped_column(ForeignKey("user.id", ondelete="SET NULL"))
    content: Mapped[str] = mapped_column(Text, nullable=False)
    created_at: Mapped[Optional[datetime]] = mapped_column(db.DateTime, default=utcnow)

    task = relationship("Task", back_populates="comments")
    author = relationship("User")


class TaskHistory(db.Model):
    __tablename__ = "task_history"
    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    task_id: Mapped[int] = mapped_column(ForeignKey("task.id", ondelete="CASCADE"), nullable=False, index=True)
    user_id: Mapped[Optional[int]] = mapped_column(ForeignKey("user.id", ondelete="SET NULL"))
    field: Mapped[str] = mapped_column(String(40), nullable=False)
    old_value: Mapped[Optional[str]] = mapped_column(String(700))
    new_value: Mapped[Optional[str]] = mapped_column(String(700))
    created_at: Mapped[Optional[datetime]] = mapped_column(db.DateTime, default=utcnow)

    task = relationship("Task", back_populates="history")
    author = relationship("User")
