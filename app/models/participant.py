from datetime import datetime
from typing import Optional

from sqlalchemy import Boolean, ForeignKey, Integer, String, UniqueConstraint
from sqlalchemy.orm import Mapped, mapped_column, relationship

from app.extensions import db
from app.utils.timeutil import utcnow


class Participant(db.Model):
    """A person who attends the owner's meetings. Private to the owner (user_id)."""
    __tablename__ = "participant"
    __table_args__ = (UniqueConstraint("user_id", "email", name="uq_participant_user_email"),)
    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    user_id: Mapped[int] = mapped_column(ForeignKey("user.id", ondelete="CASCADE"), nullable=False, index=True)
    name: Mapped[str] = mapped_column(String(150), nullable=False)
    email: Mapped[Optional[str]] = mapped_column(String(255))
    created_at: Mapped[Optional[datetime]] = mapped_column(db.DateTime, default=utcnow)

    links = relationship("MeetingParticipant", back_populates="participant", cascade="all, delete-orphan",
                         passive_deletes=True)


class MeetingParticipant(db.Model):
    __tablename__ = "meeting_participant"
    __table_args__ = (UniqueConstraint("meeting_id", "participant_id", name="uq_meeting_participant"),)
    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    meeting_id: Mapped[int] = mapped_column(ForeignKey("meeting.id", ondelete="CASCADE"), nullable=False, index=True)
    participant_id: Mapped[int] = mapped_column(ForeignKey("participant.id", ondelete="CASCADE"), nullable=False,
                                                index=True)
    role: Mapped[Optional[str]] = mapped_column(String(80), default="Attendee")
    responsibility: Mapped[Optional[str]] = mapped_column(String(300))

    meeting = relationship("Meeting", back_populates="links")
    participant = relationship("Participant", back_populates="links")
