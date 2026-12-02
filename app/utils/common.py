import json
import re


def load_json_list(raw):
    """Decode a JSON list stored in a text column; return [] for anything unusable."""
    try:
        value = json.loads(raw or "[]")
    except (TypeError, ValueError):
        return []
    return [str(item) for item in value] if isinstance(value, list) else []


def dump_json_list(values):
    return json.dumps([str(v) for v in (values or [])], ensure_ascii=False)


def escape_like(term):
    """Escape LIKE wildcards in user search text (use with escape='\\\\')."""
    return term.replace("\\", "\\\\").replace("%", r"\%").replace("_", r"\_")


def like_pattern(term):
    return f"%{escape_like(term.strip())}%"


def snippet(text, term, radius=80):
    text = " ".join((text or "").split())
    if not text:
        return ""
    idx = text.lower().find((term or "").lower()) if term else -1
    if idx < 0:
        return text[: radius * 2] + ("…" if len(text) > radius * 2 else "")
    start, end = max(0, idx - radius), min(len(text), idx + len(term) + radius)
    return ("…" if start else "") + text[start:end] + ("…" if end < len(text) else "")


def slugify(value, default="file"):
    value = re.sub(r"[^A-Za-z0-9._-]+", "_", (value or "").strip()).strip("._")
    return value[:80] or default
