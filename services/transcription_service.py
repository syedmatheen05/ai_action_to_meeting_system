"""Audio -> transcript.

What is genuinely done by the model vs. by this module:
  * speech-to-text, spoken-language detection, speaker turns ("Speaker 1") and approximate timestamps are all
    produced by Gemini from the audio in ONE request (structured JSON). They are model estimates, not acoustic
    ground truth - speaker labels can be wrong and timestamps are approximate.
  * if the structured answer cannot be used, the audio is transcribed again with a plain-text prompt and the
    "Speaker N:" prefixes are parsed locally (no timestamps in that case).
  * speaker-wise organisation, search, editing, download and history are done here, without AI.
"""
import logging
import re
from dataclasses import dataclass, field

from services.gemini_service import AIResponseError, AIServiceError, get_gemini_service, parse_json_object

logger = logging.getLogger(__name__)

NO_SPEECH = "[NO_SPEECH]"

STRUCTURED_PROMPT = (
    "Transcribe this meeting recording word for word, in the language(s) that are spoken. Return JSON with: "
    "'language' (the main spoken language, e.g. 'English'), 'no_speech' (true only if there is no intelligible "
    "speech) and 'segments': one entry per speaker turn in order, each with 'speaker' (use 'Speaker 1', "
    "'Speaker 2'... when you can tell speakers apart; use real names only if a person is addressed by name in the "
    "audio; otherwise 'Speaker 1'), 'start' (approximate start time as MM:SS or H:MM:SS) and 'text'. "
    "Do not summarize, translate or add commentary."
)
PLAIN_PROMPT = (
    "Transcribe this meeting recording word for word, in the language(s) that are spoken. Write one paragraph per "
    "speaker turn. When you can clearly tell speakers apart, prefix turns with 'Speaker 1:', 'Speaker 2:', and so "
    "on; never guess real names unless a person is addressed by name in the audio. Do not summarize, translate or "
    f"add commentary. If the recording contains no intelligible speech, reply with exactly: {NO_SPEECH}"
)
STRUCTURED_SCHEMA = {
    "type": "object",
    "properties": {
        "language": {"type": "string"},
        "no_speech": {"type": "boolean"},
        "segments": {
            "type": "array",
            "items": {
                "type": "object",
                "properties": {"speaker": {"type": "string"}, "start": {"type": "string"}, "text": {"type": "string"}},
                "required": ["speaker", "start", "text"],
            },
        },
    },
    "required": ["language", "segments"],
}


@dataclass
class TranscriptionResult:
    text: str
    language: str = ""
    segments: list = field(default_factory=list)  # [{speaker, start, end, text}]
    structured: bool = False

    @property
    def has_timestamps(self):
        return any(s.get("start") is not None for s in self.segments)


def parse_timestamp(value):
    """'01:23' / '1:02:03' / '83' -> seconds, or None."""
    text = str(value or "").strip()
    if not text:
        return None
    parts = text.split(":")
    try:
        numbers = [int(float(p)) for p in parts]
    except ValueError:
        return None
    if len(numbers) == 1:
        return max(numbers[0], 0)
    if len(numbers) == 2:
        return max(numbers[0] * 60 + numbers[1], 0)
    if len(numbers) == 3:
        return max(numbers[0] * 3600 + numbers[1] * 60 + numbers[2], 0)
    return None


def format_timestamp(seconds):
    if seconds is None:
        return ""
    h, rem = divmod(int(seconds), 3600)
    m, s = divmod(rem, 60)
    return f"{h:d}:{m:02d}:{s:02d}" if h else f"{m:02d}:{s:02d}"


SPEAKER_LINE = re.compile(r"^\s*((?:Speaker|Spreker|Orador|Intervenant)\s*\d+|[A-Z][\w .'-]{0,40}?)\s*:\s*(.+)$")


def parse_plain_transcript(text):
    """Split 'Speaker 1: ...' paragraphs into segments (no timestamps)."""
    segments = []
    for block in re.split(r"\n\s*\n|\n(?=\s*Speaker\s*\d+\s*:)", text.strip()):
        block = block.strip()
        if not block:
            continue
        match = re.match(r"^\s*(Speaker\s*\d+)\s*:\s*(.+)$", block, flags=re.IGNORECASE | re.DOTALL)
        if match:
            segments.append({"speaker": re.sub(r"\s+", " ", match.group(1)).title(), "start": None, "end": None,
                             "text": " ".join(match.group(2).split())})
        else:
            segments.append({"speaker": None, "start": None, "end": None, "text": " ".join(block.split())})
    return segments


def segments_to_text(segments):
    lines = []
    for seg in segments:
        prefix = f"{seg['speaker']}: " if seg.get("speaker") else ""
        lines.append(f"{prefix}{seg['text']}")
    return "\n\n".join(lines)


def normalize_structured(data):
    """Validate Gemini's structured transcript. Returns a TranscriptionResult or None if unusable."""
    if not isinstance(data, dict):
        return None
    if data.get("no_speech") is True and not data.get("segments"):
        raise AIResponseError("No speech could be detected in this recording.")
    raw_segments = data.get("segments")
    if not isinstance(raw_segments, list):
        return None
    segments = []
    for raw in raw_segments:
        if not isinstance(raw, dict):
            continue
        text = " ".join(str(raw.get("text") or "").split())
        if not text:
            continue
        speaker = " ".join(str(raw.get("speaker") or "").split())[:80] or None
        segments.append({"speaker": speaker, "start": parse_timestamp(raw.get("start")), "end": None, "text": text})
    if not segments:
        return None
    for current, following in zip(segments, segments[1:]):
        if current["start"] is not None and following["start"] is not None and following["start"] >= current["start"]:
            current["end"] = following["start"]
    language = " ".join(str(data.get("language") or "").split())[:40]
    return TranscriptionResult(text=segments_to_text(segments), language=language, segments=segments, structured=True)


def transcribe_file(path, mime_type):
    """Transcribe an audio file. Raises AIServiceError (with a user-safe message) on failure."""
    gemini = get_gemini_service()
    try:
        raw = gemini.transcribe_audio(path, mime_type, STRUCTURED_PROMPT, STRUCTURED_SCHEMA)
        result = normalize_structured(parse_json_object(raw))
        if result is not None:
            return result
        logger.warning("Structured transcript unusable; falling back to plain transcription")
    except AIResponseError as exc:
        if "No speech" in exc.user_message:
            raise
        logger.warning("Structured transcription failed (%s); falling back to plain transcription", exc.user_message)
    # A transient/config/quota error (non-response error) propagates; only unusable *answers* reach this fallback.
    text = (gemini.transcribe_audio(path, mime_type, PLAIN_PROMPT) or "").strip()
    if not text or text == NO_SPEECH:
        raise AIResponseError("No speech could be detected in this recording.")
    segments = parse_plain_transcript(text)
    return TranscriptionResult(text=text, language="", segments=segments, structured=False)
