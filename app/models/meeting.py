import json
from datetime import datetime
from typing import Optional

from sqlalchemy import Boolean, ForeignKey, Integer, String, Text, UniqueConstraint
from sqlalchemy.orm import Mapped, mapped_column, relationship

from app.extensions import db
from app.utils.common import dump_json_list, load_json_list
from app.utils.timeutil import utcnow

SUMMARY_LIST_FIELDS = ("topics", "discussion_points", "keywords", "outcomes", "questions", "unresolved", "risks",
                       "follow_ups", "next_steps", "repeated", "next_agenda", "objectives", "agenda")


class MeetingCategory(db.Model):
    __tablename__ = "meeting_category"
    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    name: Mapped[str] = mapped_column(String(80), unique=True, nullable=False)
    color: Mapped[str] = mapped_column(String(9), default="#7f8ba2")
    is_active: Mapped[bool] = mapped_column(Boolean, default=True)
    created_at: Mapped[Optional[datetime]] = mapped_column(db.DateTime, default=utcnow)


class Meeting(db.Model):
    __tablename__ = "meeting"
    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    user_id: Mapped[int] = mapped_column(ForeignKey("user.id", ondelete="CASCADE"), nullable=False, index=True)
    title: Mapped[str] = mapped_column(String(200), nullable=False)
    meeting_date: Mapped[Optional[datetime]] = mapped_column(db.DateTime, default=utcnow, index=True)
    audio_filename: Mapped[Optional[str]] = mapped_column(String(255))
    transcript: Mapped[Optional[str]] = mapped_column(Text, default="")  # current transcript text
    summary: Mapped[Optional[str]] = mapped_column(Text, default="")
    decisions_json: Mapped[Optional[str]] = mapped_column(Text, default="[]")  # legacy; see MeetingDecision
    topics_json: Mapped[Optional[str]] = mapped_column(Text, default="[]")  # legacy; see MeetingSummary
    ai_status: Mapped[Optional[str]] = mapped_column(String(40), default="none")
    created_at: Mapped[Optional[datetime]] = mapped_column(db.DateTime, default=utcnow, index=True)
    # --- added by the enhanced version ---
    description: Mapped[Optional[str]] = mapped_column(Text)
    category_id: Mapped[Optional[int]] = mapped_column(ForeignKey("meeting_category.id", ondelete="SET NULL"),
                                                       index=True)
    meeting_type: Mapped[Optional[str]] = mapped_column(String(40), default="Other")
    status: Mapped[Optional[str]] = mapped_column(String(20), default="Completed", index=True,
                                                  info={"legacy_default": "Completed"})
    duration_minutes: Mapped[Optional[int]] = mapped_column(Integer)
    location: Mapped[Optional[str]] = mapped_column(String(255))
    meeting_link: Mapped[Optional[str]] = mapped_column(String(500))
    tags: Mapped[Optional[str]] = mapped_column(String(500), default="")
    is_archived: Mapped[Optional[bool]] = mapped_column(Boolean, default=False, index=True,
                                                        info={"legacy_default": False})
    auto_title: Mapped[Optional[bool]] = mapped_column(Boolean, default=False)
    ai_error: Mapped[Optional[str]] = mapped_column(Text)
    ai_updated_at: Mapped[Optional[datetime]] = mapped_column(db.DateTime)
    updated_at: Mapped[Optional[datetime]] = mapped_column(db.DateTime, default=utcnow, onupdate=utcnow)
    completion_notified: Mapped[Optional[bool]] = mapped_column(Boolean, default=False)

    owner = relationship("User", back_populates="meetings")
    category = relationship("MeetingCategory")
    tasks = relationship("Task", back_populates="meeting", cascade="all, delete-orphan", passive_deletes=True,
                         order_by="Task.id")
    chat_messages = relationship("ChatMessage", back_populates="meeting", cascade="all, delete-orphan",
                                 passive_deletes=True, order_by="ChatMessage.id")
    links = relationship("MeetingParticipant", back_populates="meeting", cascade="all, delete-orphan",
                         passive_deletes=True)
    transcripts = relationship("Transcript", back_populates="meeting", cascade="all, delete-orphan",
                               passive_deletes=True, order_by="Transcript.version")
    decision_rows = relationship("MeetingDecision", back_populates="meeting", cascade="all, delete-orphan",
                                 passive_deletes=True, order_by="MeetingDecision.id")
    summary_record = relationship("MeetingSummary", back_populates="meeting", uselist=False,
                                  cascade="all, delete-orphan", passive_deletes=True)
    minutes = relationship("MeetingMinutes", back_populates="meeting", uselist=False, cascade="all, delete-orphan",
                           passive_deletes=True)
    documents = relationship("Document", back_populates="meeting", cascade="all, delete-orphan",
                             passive_deletes=True, order_by="Document.id")

    @property
    def decisions(self):
        return [d.text for d in self.decision_rows]

    @property
    def topics(self):
        return self.summary_record.lst("topics") if self.summary_record else load_json_list(self.topics_json)

    @property
    def tag_list(self):
        return [t for t in (self.tags or "").split(",") if t.strip()]

    @property
    def participants(self):
        return [link.participant for link in self.links]

    @property
    def audio_document(self):
        audio = [d for d in self.documents if d.kind == "audio"]
        return audio[-1] if audio else None

    @property
    def attachments(self):
        return [d for d in self.documents if d.kind != "audio"]

    @property
    def current_transcript(self):
        current = [t for t in self.transcripts if t.is_current]
        return current[-1] if current else None

    @property
    def has_transcript(self):
        return bool((self.transcript or "").strip())

    @property
    def is_busy(self):
        return self.ai_status in ("transcribing", "analyzing")


class MeetingSummary(db.Model):
    __tablename__ = "meeting_summary"
    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    meeting_id: Mapped[int] = mapped_column(ForeignKey("meeting.id", ondelete="CASCADE"), unique=True, nullable=False)
    executive_summary: Mapped[Optional[str]] = mapped_column(Text, default="")
    tone: Mapped[Optional[str]] = mapped_column(String(20))
    tone_notes: Mapped[Optional[str]] = mapped_column(Text)
    topics_json: Mapped[Optional[str]] = mapped_column(Text, default="[]")
    discussion_points_json: Mapped[Optional[str]] = mapped_column(Text, default="[]")
    keywords_json: Mapped[Optional[str]] = mapped_column(Text, default="[]")
    outcomes_json: Mapped[Optional[str]] = mapped_column(Text, default="[]")
    questions_json: Mapped[Optional[str]] = mapped_column(Text, default="[]")
    unresolved_json: Mapped[Optional[str]] = mapped_column(Text, default="[]")
    risks_json: Mapped[Optional[str]] = mapped_column(Text, default="[]")
    follow_ups_json: Mapped[Optional[str]] = mapped_column(Text, default="[]")
    next_steps_json: Mapped[Optional[str]] = mapped_column(Text, default="[]")
    repeated_json: Mapped[Optional[str]] = mapped_column(Text, default="[]")
    next_agenda_json: Mapped[Optional[str]] = mapped_column(Text, default="[]")
    objectives_json: Mapped[Optional[str]] = mapped_column(Text, default="[]")
    agenda_json: Mapped[Optional[str]] = mapped_column(Text, default="[]")
    model_name: Mapped[Optional[str]] = mapped_column(String(80))
    is_edited: Mapped[Optional[bool]] = mapped_column(Boolean, default=False)
    generated_at: Mapped[Optional[datetime]] = mapped_column(db.DateTime, default=utcnow)

    meeting = relationship("Meeting", back_populates="summary_record")

    def lst(self, field):
        return load_json_list(getattr(self, f"{field}_json"))

    def set_lst(self, field, values):
        setattr(self, f"{field}_json", dump_json_list(values))


class MeetingDecision(db.Model):
    __tablename__ = "meeting_decision"
    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    meeting_id: Mapped[int] = mapped_column(ForeignKey("meeting.id", ondelete="CASCADE"), nullable=False, index=True)
    text: Mapped[str] = mapped_column(String(500), nullable=False)
    is_ai: Mapped[bool] = mapped_column(Boolean, default=True)
    is_edited: Mapped[bool] = mapped_column(Boolean, default=False)
    created_at: Mapped[Optional[datetime]] = mapped_column(db.DateTime, default=utcnow)

    meeting = relationship("Meeting", back_populates="decision_rows")


class Transcript(db.Model):
    """Every transcription / edit creates a new version, giving a transcription history."""
    __tablename__ = "transcript"
    __table_args__ = (UniqueConstraint("meeting_id", "version", name="uq_transcript_meeting_version"),)
    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    meeting_id: Mapped[int] = mapped_column(ForeignKey("meeting.id", ondelete="CASCADE"), nullable=False, index=True)
    version: Mapped[int] = mapped_column(Integer, default=1)
    content: Mapped[str] = mapped_column(Text, default="")
    language: Mapped[Optional[str]] = mapped_column(String(40))
    source: Mapped[str] = mapped_column(String(20), default="manual")  # audio | manual | edited | retranscribed
    model_name: Mapped[Optional[str]] = mapped_column(String(80))
    has_timestamps: Mapped[bool] = mapped_column(Boolean, default=False)
    is_current: Mapped[bool] = mapped_column(Boolean, default=True)
    created_at: Mapped[Optional[datetime]] = mapped_column(db.DateTime, default=utcnow)

    meeting = relationship("Meeting", back_populates="transcripts")
    segments = relationship("TranscriptSegment", back_populates="transcript", cascade="all, delete-orphan",
                            passive_deletes=True, order_by="TranscriptSegment.position")


class TranscriptSegment(db.Model):
    __tablename__ = "transcript_segment"
    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    transcript_id: Mapped[int] = mapped_column(ForeignKey("transcript.id", ondelete="CASCADE"), nullable=False,
                                               index=True)
    position: Mapped[int] = mapped_column(Integer, default=0)
    speaker: Mapped[Optional[str]] = mapped_column(String(80))
    start_seconds: Mapped[Optional[int]] = mapped_column(Integer)
    end_seconds: Mapped[Optional[int]] = mapped_column(Integer)
    text: Mapped[str] = mapped_column(Text, default="")

    transcript = relationship("Transcript", back_populates="segments")

    @property
    def start_label(self):
        if self.start_seconds is None:
            return ""
        h, rem = divmod(self.start_seconds, 3600)
        m, s = divmod(rem, 60)
        return f"{h:d}:{m:02d}:{s:02d}" if h else f"{m:02d}:{s:02d}"


class MeetingMinutes(db.Model):
    __tablename__ = "meeting_minutes"
    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    meeting_id: Mapped[int] = mapped_column(ForeignKey("meeting.id", ondelete="CASCADE"), unique=True, nullable=False)
    objectives: Mapped[Optional[str]] = mapped_column(Text, default="")
    agenda: Mapped[Optional[str]] = mapped_column(Text, default="")
    discussion: Mapped[Optional[str]] = mapped_column(Text, default="")
    decisions: Mapped[Optional[str]] = mapped_column(Text, default="")
    action_items: Mapped[Optional[str]] = mapped_column(Text, default="")
    next_meeting: Mapped[Optional[str]] = mapped_column(Text, default="")
    generated_from_data: Mapped[Optional[bool]] = mapped_column(Boolean, default=True)
    updated_at: Mapped[Optional[datetime]] = mapped_column(db.DateTime, default=utcnow, onupdate=utcnow)

    meeting = relationship("Meeting", back_populates="minutes")
