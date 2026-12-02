"""Secure upload handling: extension allow-lists, magic-byte checks, random stored names, path-safe lookup."""
import logging
import os
import uuid
import zipfile
from dataclasses import dataclass

from werkzeug.utils import secure_filename

logger = logging.getLogger(__name__)

ALLOWED_AUDIO_EXTENSIONS = {"mp3", "wav", "m4a", "aac", "ogg", "oga", "opus", "flac", "webm", "mp4", "mpeg", "mpga",
                            "aif", "aiff"}
SUPPORTED_AUDIO_TEXT = "mp3, wav, m4a, aac, ogg, flac, aiff, webm, mp4"
ALLOWED_DOCUMENT_EXTENSIONS = {"pdf", "docx", "pptx", "txt", "md"}
ALLOWED_IMAGE_EXTENSIONS = {"png", "jpg", "jpeg", "gif", "webp"}


class UploadError(Exception):
    """An upload was rejected. The message is safe to show to the user."""


AudioUploadError = UploadError


@dataclass
class SavedFile:
    path: str
    stored_name: str
    original_name: str
    mime_type: str
    size_bytes: int
    extension: str


SavedAudio = SavedFile


def remove_file(path):
    try:
        os.remove(path)
    except FileNotFoundError:
        pass
    except OSError:
        logger.warning("Could not delete file %s", path)


def subfolder(upload_folder, name):
    path = os.path.join(upload_folder, name)
    os.makedirs(path, exist_ok=True)
    return path


def resolve_upload_path(folder, stored_name):
    """Absolute path of a stored file, refusing anything that escapes `folder`."""
    safe = os.path.basename(stored_name or "")
    if not safe or safe != stored_name:
        return None
    full = os.path.abspath(os.path.join(folder, safe))
    if os.path.commonpath([os.path.abspath(folder), full]) != os.path.abspath(folder):
        return None
    return full if os.path.isfile(full) else None


def detect_audio_mime(header, extension):
    """Identify the audio container from its first bytes. Returns a Gemini MIME type or None."""
    if header[:3] == b"ID3":
        return "audio/mp3"
    if len(header) > 1 and header[0] == 0xFF and (header[1] & 0xE0) == 0xE0:
        return "audio/aac" if (header[1] & 0xF6) == 0xF0 else "audio/mp3"
    if header[:4] == b"RIFF" and header[8:12] == b"WAVE":
        return "audio/wav"
    if header[:4] == b"OggS":
        return "audio/ogg"
    if header[:4] == b"fLaC":
        return "audio/flac"
    if header[:4] == b"FORM" and header[8:12] in (b"AIFF", b"AIFC"):
        return "audio/aiff"
    if header[:4] == b"\x1a\x45\xdf\xa3":
        return "audio/webm"
    if header[4:8] == b"ftyp":
        return "video/mp4" if extension == "mp4" else "audio/m4a"
    return None


def _clean_name_and_ext(file_storage, allowed, what):
    original = secure_filename(file_storage.filename or "")
    if not original or "." not in original:
        raise UploadError(f"The {what} needs a valid name and extension.")
    ext = original.rsplit(".", 1)[1].lower()
    if ext not in allowed:
        raise UploadError(f"Unsupported {what} format. Allowed: {', '.join(sorted(allowed))}.")
    return original[:255], ext


def _save_stream(file_storage, folder, ext, max_bytes, what):
    os.makedirs(folder, exist_ok=True)
    stored = f"{uuid.uuid4().hex}.{ext}"
    path = os.path.join(folder, stored)
    try:
        file_storage.save(path)
        size = os.path.getsize(path)
    except OSError as exc:
        remove_file(path)
        raise UploadError(f"The {what} could not be saved. Please try again.") from exc
    if size == 0:
        remove_file(path)
        raise UploadError(f"The uploaded {what} is empty.")
    if size > max_bytes:
        remove_file(path)
        raise UploadError(f"The {what} is too large (maximum {max_bytes // (1024 * 1024)} MB).")
    return stored, path, size


def save_audio_upload(file_storage, folder, max_bytes):
    original, ext = _clean_name_and_ext(file_storage, ALLOWED_AUDIO_EXTENSIONS, "audio file")
    declared = (file_storage.mimetype or "").lower()
    if declared and not (declared.startswith(("audio/", "video/mp4", "video/webm"))
                         or declared == "application/octet-stream"):
        raise UploadError("The uploaded file is not an audio recording.")
    header = file_storage.stream.read(16)
    file_storage.stream.seek(0)
    mime = detect_audio_mime(header, ext)
    if mime is None:
        raise UploadError("The file does not look like a valid audio recording.")
    stored, path, size = _save_stream(file_storage, folder, ext, max_bytes, "audio file")
    return SavedFile(path, stored, original, mime, size, ext)


def _validate_document_content(path, ext):
    with open(path, "rb") as handle:
        head = handle.read(4096)
    if ext == "pdf":
        return "application/pdf" if head.startswith(b"%PDF") else None
    if ext in ("docx", "pptx"):
        if not head.startswith(b"PK\x03\x04"):
            return None
        try:
            with zipfile.ZipFile(path) as archive:
                names = set(archive.namelist())
        except zipfile.BadZipFile:
            return None
        marker = "word/document.xml" if ext == "docx" else "ppt/presentation.xml"
        if marker not in names:
            return None
        return {"docx": "application/vnd.openxmlformats-officedocument.wordprocessingml.document",
                "pptx": "application/vnd.openxmlformats-officedocument.presentationml.presentation"}[ext]
    if ext in ("txt", "md"):
        if b"\x00" in head:
            return None
        try:
            head.decode("utf-8")
        except UnicodeDecodeError as exc:
            if exc.start < len(head) - 4:  # a multi-byte char cut at the buffer end is fine
                return None
        return "text/plain"
    return None


def save_document_upload(file_storage, folder, max_bytes):
    original, ext = _clean_name_and_ext(file_storage, ALLOWED_DOCUMENT_EXTENSIONS, "document")
    stored, path, size = _save_stream(file_storage, folder, ext, max_bytes, "document")
    mime = _validate_document_content(path, ext)
    if mime is None:
        remove_file(path)
        raise UploadError("The file content does not match its extension.")
    return SavedFile(path, stored, original, mime, size, ext)


def save_avatar_upload(file_storage, folder, max_bytes):
    original, ext = _clean_name_and_ext(file_storage, ALLOWED_IMAGE_EXTENSIONS, "image")
    stored, path, size = _save_stream(file_storage, folder, ext, max_bytes, "image")
    with open(path, "rb") as handle:
        head = handle.read(16)
    ok = (head.startswith(b"\x89PNG\r\n\x1a\n") or head.startswith(b"\xff\xd8\xff") or head[:6] in (b"GIF87a", b"GIF89a")
          or (head[:4] == b"RIFF" and head[8:12] == b"WEBP"))
    if not ok:
        remove_file(path)
        raise UploadError("The file is not a valid image.")
    mime = {"png": "image/png", "jpg": "image/jpeg", "jpeg": "image/jpeg", "gif": "image/gif",
            "webp": "image/webp"}[ext]
    return SavedFile(path, stored, original, mime, size, ext)
