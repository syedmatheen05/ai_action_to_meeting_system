"""Tiny helper used by the DB upgrade so it does not import the services package (avoids import cycles)."""
from app.models import Transcript


def save_transcript_row(meeting):
    meeting.transcripts.append(Transcript(version=1, content=meeting.transcript, source="legacy", is_current=True,
                                          language=None))
