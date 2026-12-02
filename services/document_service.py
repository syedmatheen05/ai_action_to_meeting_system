import logging
import re
import zipfile
from html import unescape

logger = logging.getLogger(__name__)
MAX_EXTRACT_CHARS = 60_000


def extract_text(path, extension):
    """Best-effort text extraction (PDF, DOCX, PPTX, TXT, MD). Returns '' when nothing can be read."""
    try:
        if extension == "pdf":
            from pypdf import PdfReader
            reader = PdfReader(path)
            if reader.is_encrypted:
                return ""
            text = "\n".join((page.extract_text() or "") for page in reader.pages)
        elif extension == "docx":
            from docx import Document as DocxDocument
            doc = DocxDocument(path)
            parts = [p.text for p in doc.paragraphs]
            for table in doc.tables:
                for row in table.rows:
                    parts.append(" | ".join(cell.text for cell in row.cells))
            text = "\n".join(parts)
        elif extension == "pptx":
            with zipfile.ZipFile(path) as archive:
                slides = sorted((n for n in archive.namelist() if re.match(r"ppt/slides/slide\d+\.xml$", n)),
                                key=lambda n: int(re.search(r"(\d+)", n.rsplit("/", 1)[1]).group(1)))
                chunks = []
                for name in slides:
                    xml = archive.read(name).decode("utf-8", errors="replace")
                    chunks.append(" ".join(unescape(t) for t in re.findall(r"<a:t>(.*?)</a:t>", xml, flags=re.S)))
            text = "\n".join(chunks)
        elif extension in ("txt", "md"):
            with open(path, "r", encoding="utf-8", errors="replace") as handle:
                text = handle.read()
        else:
            return ""
    except Exception:  # noqa: BLE001 - a corrupt document must not break the upload
        logger.exception("Could not extract text from %s", path)
        return ""
    return re.sub(r"\n{3,}", "\n\n", text).strip()[:MAX_EXTRACT_CHARS]


def delete_document_files(documents):
    """Remove the stored files of Document rows (DB rows are removed by the caller / cascade)."""
    from app.utils.uploads import remove_file, resolve_upload_path
    from services.pipeline_service import upload_dir
    for doc in documents:
        folder = upload_dir("audio" if doc.kind == "audio" else "documents")
        path = resolve_upload_path(folder, doc.stored_name)
        if path:
            remove_file(path)
