"""File helpers: reading PDFs and text files, and fingerprinting the data set."""

import hashlib
import logging
import os

from pypdf import PdfReader

log = logging.getLogger(__name__)

SUPPORTED_EXTENSIONS = (".pdf", ".txt")


def extract_text_from_pdf(pdf_path):
    """Return the text of a PDF, or "" if it cannot be read."""
    try:
        reader = PdfReader(pdf_path)
        return "\n".join((page.extract_text() or "") for page in reader.pages)
    except Exception as exc:  # pypdf raises several error types
        log.warning("Could not read PDF %s: %s", pdf_path, exc)
        return ""


def read_text_file(file_path):
    try:
        with open(file_path, "r", encoding="utf-8", errors="ignore") as f:
            return f.read()
    except OSError as exc:
        log.warning("Could not read %s: %s", file_path, exc)
        return ""


def list_documents(directory):
    """Supported files in a directory, sorted, as full paths."""
    if not os.path.isdir(directory):
        return []
    return [
        os.path.join(directory, name)
        for name in sorted(os.listdir(directory))
        if name.lower().endswith(SUPPORTED_EXTENSIONS)
        and os.path.isfile(os.path.join(directory, name))
    ]


def read_document(path):
    if path.lower().endswith(".pdf"):
        return extract_text_from_pdf(path)
    return read_text_file(path)


def load_documents(directory):
    """Map each readable file in `directory` to its text."""
    docs = {}
    for path in list_documents(directory):
        text = read_document(path)
        if text.strip():
            docs[path] = text
            log.info("Read %s (%d chars)", os.path.basename(path), len(text))
        else:
            log.warning(
                "No text extracted from %s (scanned image PDFs need OCR first)",
                os.path.basename(path),
            )
    return docs


def fingerprint(paths, *extra):
    """A hash that changes when any file is added, removed or modified."""
    h = hashlib.sha256()
    for path in sorted(paths):
        st = os.stat(path)
        h.update(f"{os.path.basename(path)}|{st.st_size}|{int(st.st_mtime)}\n".encode())
    for item in extra:
        h.update(f"{item}\n".encode())
    return h.hexdigest()[:16]
