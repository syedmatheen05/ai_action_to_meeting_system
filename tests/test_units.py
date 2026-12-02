"""Pure-logic tests (no Flask app, database or network needed)."""
import io
import os
import zipfile
from datetime import datetime
from types import SimpleNamespace

import pytest
from werkzeug.datastructures import FileStorage

from app.utils import uploads, validators
from app.utils.common import dump_json_list, escape_like, load_json_list, snippet
from services import document_service, meeting_analysis_service as mas, transcription_service as ts
from services.gemini_service import AIResponseError, AIServiceError, GeminiService, parse_json_object


# ------------------------------------------------------------------ JSON / analysis validation
def test_parse_json_object_variants():
    assert parse_json_object('{"a": 1}') == {"a": 1}
    assert parse_json_object('```json\n{"a": 1}\n```') == {"a": 1}
    assert parse_json_object('Here you go: {"a": {"b": 2}} thanks') == {"a": {"b": 2}}
    for bad in ("", "   ", "not json", "[1, 2]", "{broken"):
        with pytest.raises(AIResponseError):
            parse_json_object(bad)


def _raw(**over):
    base = {"summary": "S", "decisions": ["d"], "topics": [], "action_items": []}
    base.update(over)
    return base


def test_normalize_analysis_rejects_bad_shapes():
    for bad in (None, [], "x", {}, {"summary": ""}, {"summary": 5}, {"summary": "   "}):
        with pytest.raises(AIResponseError):
            mas.normalize_analysis(bad)


def test_normalize_action_items_never_invents_owner_or_deadline():
    items = [
        {"description": "Do X", "assignee": "N/A", "deadline": "soon", "priority": "urgent", "category": "design"},
        {"description": "Do X", "assignee": "unassigned", "deadline": "", "priority": "", "category": ""},   # duplicate
        {"description": "  ", "assignee": "Bob", "deadline": "2030-01-01"},                                    # empty
        {"description": "Do Y", "assignee": "Bob", "deadline": "31/12/2030", "priority": "weird", "category": "nope"},
        "garbage", {"assignee": "Bob"},
    ]
    out = mas.normalize_analysis(_raw(action_items=items))["action_items"]
    assert len(out) == 2
    assert out[0] == {"description": "Do X", "assignee": "Unassigned", "deadline": "", "priority": "Urgent",
                      "category": "Design"}
    assert out[1]["assignee"] == "Bob" and out[1]["deadline"] == "2030-12-31"
    assert out[1]["priority"] == "Medium" and out[1]["category"] == "General"


def test_normalize_lists_tone_and_category():
    data = mas.normalize_analysis(_raw(decisions=["a", "A", " b ", 5, None], tone="Positive", suggested_category="planning",
                                       risks="not a list"), categories=["Planning"])
    assert data["decisions"] == ["a", "b"] and data["risks"] == [] and data["tone"] == "positive"
    assert data["suggested_category"] == "Planning"
    assert mas.normalize_analysis(_raw(tone="ecstatic", suggested_category="Unknown"), ["Planning"])["tone"] == ""
    assert mas.normalize_analysis(_raw(suggested_category="Unknown"), ["Planning"])["suggested_category"] == ""
    assert mas.normalize_analysis(_raw())["executive_summary"] == "S"


def test_parse_deadline_formats():
    assert mas.parse_deadline("2030-05-06") == datetime(2030, 5, 6)
    assert mas.parse_deadline("06/05/2030") == datetime(2030, 5, 6)
    for bad in ("", None, "tomorrow", "2030-13-45", 5):
        assert mas.parse_deadline(bad) is None


# ------------------------------------------------------------------ transcription helpers
def test_parse_timestamp():
    assert ts.parse_timestamp("01:23") == 83 and ts.parse_timestamp("1:02:03") == 3723 and ts.parse_timestamp("42") == 42
    assert ts.parse_timestamp("") is None and ts.parse_timestamp("ab:cd") is None and ts.parse_timestamp(None) is None
    assert ts.format_timestamp(83) == "01:23" and ts.format_timestamp(3723) == "1:02:03" and ts.format_timestamp(None) == ""


def test_normalize_structured_transcript():
    res = ts.normalize_structured({"language": "Hindi", "segments": [
        {"speaker": "Speaker 1", "start": "00:00", "text": "Hello  there"},
        {"speaker": "", "start": "00:10", "text": "Hi"}, {"speaker": "x", "start": "00:20", "text": "  "}, "junk"]})
    assert res.language == "Hindi" and len(res.segments) == 2 and res.has_timestamps
    assert res.segments[0]["end"] == 10 and res.segments[0]["text"] == "Hello there" and res.segments[1]["speaker"] is None
    assert res.text == "Speaker 1: Hello there\n\nHi"
    assert ts.normalize_structured({"segments": []}) is None and ts.normalize_structured({"segments": "x"}) is None
    with pytest.raises(AIResponseError):
        ts.normalize_structured({"no_speech": True, "segments": []})


def test_parse_plain_transcript_speakers():
    segs = ts.parse_plain_transcript("Speaker 1: Hello\n\nSpeaker 2: Hi there\nSpeaker 1: Bye\n\nunlabelled text")
    assert [s["speaker"] for s in segs] == ["Speaker 1", "Speaker 2", "Speaker 1", None]
    assert segs[1]["text"] == "Hi there"


# ------------------------------------------------------------------ gemini wrapper (no network)
class _FakeModels:
    def __init__(self, text=None, exc=None):
        self.text, self.exc, self.calls = text, exc, []

    def generate_content(self, **kwargs):
        self.calls.append(kwargs)
        if self.exc:
            raise self.exc
        return SimpleNamespace(text=self.text, candidates=[SimpleNamespace(finish_reason="STOP")], prompt_feedback=None)


def _svc(models):
    return GeminiService("key", "m-text", "m-audio", client_factory=lambda t: SimpleNamespace(models=models, files=None))


def test_gemini_service_configuration_errors():
    svc = GeminiService("", "m", "m", client_factory=lambda t: None)
    with pytest.raises(AIServiceError) as exc:
        svc.generate_text("hi")
    assert "GEMINI_API_KEY" in exc.value.user_message and exc.value.status_code == 503


def test_gemini_service_error_translation_and_empty_responses():
    import services.gemini_service as g
    if g.types is None:
        pytest.skip("google-genai is not installed in this environment")
    assert _svc(_FakeModels(text="  ")).generate_text  # constructed
    with pytest.raises(AIResponseError):
        _svc(_FakeModels(text="")).generate_json("p", {}, None)
    err = GeminiService.translate_error(TimeoutError("slow"))
    assert err.status_code == 504 and "timed out" in err.user_message
    assert GeminiService.translate_error(ConnectionError("x")).status_code == 503
    assert GeminiService.translate_error(AIServiceError("keep", 418)).status_code == 418


# ------------------------------------------------------------------ validators
def test_validators():
    assert validators.validate_email_address(" A@Example.com ")[0] == "a@example.com"
    assert validators.validate_email_address("nope")[1] and validators.validate_email_address("", required=False) == (None, None)
    assert validators.validate_password("short1")[1] and validators.validate_password("12345678")[1]
    assert validators.validate_password("abcdefgh")[1] and validators.validate_password("abcd1234")[1] is None
    assert validators.validate_title("  x  ")[0] == "x" and validators.validate_title("")[1]
    assert validators.validate_title("", required=False) == ("", None)
    assert validators.validate_transcript("short", 20, 100)[1] and validators.validate_transcript("x" * 200, 20, 100)[1]
    assert validators.validate_transcript("x" * 50, 20, 100)[1] is None
    assert validators.validate_priority("high")[0] == "High" and validators.validate_priority("zzz")[1]
    assert validators.validate_priority("")[0] == "Medium"
    assert validators.validate_task_status("in progress")[0] == "In Progress" and validators.validate_task_status("x")[1]
    assert validators.parse_datetime("2030-01-02T03:04")[0] == datetime(2030, 1, 2, 3, 4)
    assert validators.parse_datetime("garbage")[1] and validators.parse_datetime("") == (None, None)
    assert validators.parse_deadline("2030-01-02")[0] == datetime(2030, 1, 2) and validators.parse_deadline("x")[1]
    assert validators.validate_duration("45") == (45, None) and validators.validate_duration("-1")[1]
    assert validators.validate_duration("abc")[1] and validators.validate_duration("5000")[1]
    assert validators.validate_url("https://x.example/a")[1] is None and validators.validate_url("javascript:alert(1)")[1]
    assert validators.parse_tags("a, B ,a;;c") == ["a", "B", "c"]
    assert validators.validate_chat_message("  hi ", 10) == ("hi", None) and validators.validate_chat_message(None, 10)[1]
    assert validators.validate_chat_message("x" * 11, 10)[1]


def test_parse_participant_lines():
    out = validators.parse_participant_lines("Asha, asha@x.com\nRavi <ravi@x.com>\nsam.lee@x.com\nSolo\nasha@x.com\n\n")
    assert out == [("Asha", "asha@x.com"), ("Ravi", "ravi@x.com"), ("Sam Lee", "sam.lee@x.com"), ("Solo", None)]
    with pytest.raises(ValueError):
        validators.parse_participant_lines("Bad <nope>")


def test_common_helpers():
    assert load_json_list('["a", 1]') == ["a", "1"] and load_json_list("garbage") == [] and load_json_list('{"a":1}') == []
    assert load_json_list(None) == [] and dump_json_list(["é"]) == '["é"]'
    assert escape_like("50%_x\\") == "50\\%\\_x\\\\"
    assert "needle" in snippet("a" * 200 + " needle " + "b" * 200, "needle") and snippet("", "x") == ""


# ------------------------------------------------------------------ uploads
def _fs(data, name, ctype="application/octet-stream"):
    return FileStorage(stream=io.BytesIO(data), filename=name, content_type=ctype)


def test_detect_audio_mime():
    wav = b"RIFF\x00\x00\x00\x00WAVEfmt "
    assert uploads.detect_audio_mime(wav, "wav") == "audio/wav"
    assert uploads.detect_audio_mime(b"ID3\x03" + b"\x00" * 12, "mp3") == "audio/mp3"
    assert uploads.detect_audio_mime(b"OggS" + b"\x00" * 12, "ogg") == "audio/ogg"
    assert uploads.detect_audio_mime(b"fLaC" + b"\x00" * 12, "flac") == "audio/flac"
    assert uploads.detect_audio_mime(b"\x00\x00\x00\x18ftypM4A ", "m4a") == "audio/m4a"
    assert uploads.detect_audio_mime(b"\x00\x00\x00\x18ftypmp42", "mp4") == "video/mp4"
    assert uploads.detect_audio_mime(b"plain text file....", "mp3") is None


def test_save_audio_validation(tmp_path):
    wav = b"RIFF\x00\x00\x00\x00WAVEfmt " + b"\x00" * 100
    saved = uploads.save_audio_upload(_fs(wav, "My Meeting!.WAV", "audio/wav"), str(tmp_path), 10_000)
    assert saved.mime_type == "audio/wav" and os.path.exists(saved.path) and saved.stored_name != "My Meeting!.WAV"
    assert saved.original_name.endswith(".WAV") or saved.original_name.endswith(".wav")
    for bad, name in ((wav, "x.exe"), (b"hello world not audio", "x.mp3"), (wav, "noext"), (b"", "empty.wav")):
        with pytest.raises(uploads.UploadError):
            uploads.save_audio_upload(_fs(bad, name, "audio/wav"), str(tmp_path), 10_000)
    before = set(os.listdir(tmp_path))
    with pytest.raises(uploads.UploadError):                       # too large -> file is removed again
        uploads.save_audio_upload(_fs(wav + b"\x00" * 20_000, "big.wav", "audio/wav"), str(tmp_path), 10_000)
    assert set(os.listdir(tmp_path)) == before
    with pytest.raises(uploads.UploadError):                       # a video container with a non-audio declared type
        uploads.save_audio_upload(_fs(wav, "a.wav", "text/html"), str(tmp_path), 10_000)


def test_document_validation(tmp_path):
    ok = uploads.save_document_upload(_fs(b"%PDF-1.4 fake", "a.pdf"), str(tmp_path), 10_000)
    assert ok.mime_type == "application/pdf"
    assert uploads.save_document_upload(_fs("héllo".encode(), "n.txt"), str(tmp_path), 10_000).mime_type == "text/plain"
    for data, name in ((b"MZ", "a.exe"), (b"hello", "a.pdf"), (b"\x00\x01binary", "a.txt"), (b"PK\x03\x04bad", "a.docx")):
        with pytest.raises(uploads.UploadError):
            uploads.save_document_upload(_fs(data, name), str(tmp_path), 10_000)
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as z:
        z.writestr("word/document.xml", "<w/>")
    assert uploads.save_document_upload(_fs(buf.getvalue(), "r.docx"), str(tmp_path), 10_000).extension == "docx"
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as z:
        z.writestr("other.xml", "<x/>")
    with pytest.raises(uploads.UploadError):                       # a zip renamed to .pptx
        uploads.save_document_upload(_fs(buf.getvalue(), "r.pptx"), str(tmp_path), 10_000)


def test_avatar_validation(tmp_path):
    png = b"\x89PNG\r\n\x1a\n" + b"\x00" * 20
    assert uploads.save_avatar_upload(_fs(png, "me.png"), str(tmp_path), 10_000).mime_type == "image/png"
    with pytest.raises(uploads.UploadError):
        uploads.save_avatar_upload(_fs(b"<svg onload=alert(1)>", "me.png"), str(tmp_path), 10_000)
    with pytest.raises(uploads.UploadError):
        uploads.save_avatar_upload(_fs(png, "me.svg"), str(tmp_path), 10_000)


def test_resolve_upload_path_blocks_traversal(tmp_path):
    (tmp_path / "ok.txt").write_text("x")
    assert uploads.resolve_upload_path(str(tmp_path), "ok.txt")
    for evil in ("../ok.txt", "/etc/passwd", "a/../ok.txt", "", None, "..\\ok.txt"):
        assert uploads.resolve_upload_path(str(tmp_path), evil) is None


# ------------------------------------------------------------------ documents + reports
def test_extract_text_from_all_supported_types(tmp_path):
    (tmp_path / "a.txt").write_text("plain text content", encoding="utf-8")
    assert "plain text" in document_service.extract_text(str(tmp_path / "a.txt"), "txt")
    from docx import Document
    d = Document()
    d.add_paragraph("Docx paragraph")
    d.save(tmp_path / "a.docx")
    assert "Docx paragraph" in document_service.extract_text(str(tmp_path / "a.docx"), "docx")
    with zipfile.ZipFile(tmp_path / "a.pptx", "w") as z:
        z.writestr("ppt/presentation.xml", "<p/>")
        z.writestr("ppt/slides/slide1.xml", "<a:t>Slide one &amp; title</a:t>")
        z.writestr("ppt/slides/slide10.xml", "<a:t>Tenth</a:t>")
        z.writestr("ppt/slides/slide2.xml", "<a:t>Second</a:t>")
    text = document_service.extract_text(str(tmp_path / "a.pptx"), "pptx")
    assert text.index("Slide one & title") < text.index("Second") < text.index("Tenth")
    (tmp_path / "bad.pdf").write_bytes(b"%PDF-broken")
    assert document_service.extract_text(str(tmp_path / "bad.pdf"), "pdf") == ""      # corrupt -> '' not an exception
    assert document_service.extract_text(str(tmp_path / "a.txt"), "exe") == ""


def _meeting_stub():
    task = SimpleNamespace(description="Ship <b>it</b>", status="Pending", assignee_name="Asha",
                           deadline=datetime(2030, 1, 5))
    return SimpleNamespace(title="Plan & <Review>", meeting_date=datetime(2030, 1, 1, 9, 30), duration_minutes=30,
                           location="Room 1", meeting_link=None, tasks=[task],
                           participants=[SimpleNamespace(name="Asha")], transcript="x", current_transcript=None)


def test_minutes_pdf_escapes_markup_and_is_valid():
    from services import report_service
    minutes = SimpleNamespace(objectives="Goal <1>", agenda="A", discussion="Line1\nLine2 & more", decisions="D",
                              action_items="", next_meeting="")
    pdf = report_service.minutes_pdf(_meeting_stub(), minutes)
    assert pdf.startswith(b"%PDF") and len(pdf) > 1500 and pdf.rstrip().endswith(b"%%EOF")


def test_analytics_pdf_csv_and_transcript_text():
    from services import report_service
    empty = {"labels": [], "values": []}
    series = {"labels": ["2030-01"], "values": [2]}
    stats = {"totals": {"meetings": 2, "tasks": 3, "completed": 1, "pending": 1, "in_progress": 1, "cancelled": 0,
                        "overdue": 1, "completion_pct": 33, "meetings_this_month": 1},
             "meetings_by_month": series, "by_priority": series, "by_category": empty, "by_type": series,
             "by_status": series, "completed_per_week": empty, "duration": {"average": 0, "total_hours": 0, "count": 0, "by_month": empty},
             "assignees": [{"name": "Asha", "assigned": 2, "completed": 1, "overdue": 0, "rate": 50}]}
    assert report_service.analytics_pdf("Test", stats, "All time").startswith(b"%PDF")
    csv = report_service.analytics_csv(stats)
    assert "Totals,meetings,2" in csv.replace("\r", "") and "Asha,2,1,0,50" in csv.replace("\r", "")
    seg = SimpleNamespace(start_label="00:05", speaker="Speaker 1", text="Hello")
    m = _meeting_stub()
    m.current_transcript = SimpleNamespace(segments=[seg])
    assert "[00:05] Speaker 1: Hello" in report_service.transcript_text(m)


# ------------------------------------------------------------------ template regression (no Flask app needed)
def test_chart_macro_renders_dict_with_values_key():
    """Regression: in Jinja `cfg.values` is dict.values(); the macro must use cfg['values']."""
    import json
    import re
    from jinja2 import Environment, FileSystemLoader
    env = Environment(loader=FileSystemLoader(os.path.join(os.path.dirname(__file__), "..", "templates")),
                      autoescape=True)
    env.filters["slug"] = lambda v: str(v or "").lower().replace(" ", "-")   # app-registered filter used by badge()
    html = env.from_string('{% from "_macros.html" import chart %}{{ chart(series, "bar", "Meetings") }}').render(
        series={"labels": ["2026-11", "2026-12"], "values": [3, 5]})
    payload = json.loads(re.search(r"data-chart='([^']*)'", html).group(1).replace("\\u0027", "'"))
    assert payload["labels"] == ["2026-11", "2026-12"] and payload["values"] == [3, 5] and payload["type"] == "bar"
    empty = env.from_string('{% from "_macros.html" import chart %}{{ chart(series) }}').render(
        series={"labels": [], "values": []})
    assert json.loads(re.search(r"data-chart='([^']*)'", empty).group(1))["values"] == []
