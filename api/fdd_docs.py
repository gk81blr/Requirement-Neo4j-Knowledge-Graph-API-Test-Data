"""FDD documents kept in fdd/: list, read as text, save uploads.

Supported: .md, .txt (as is), .docx (paragraph text, stdlib only), .pdf (pypdf).
The original file is saved; text is extracted on every read.
"""
from __future__ import annotations

import io
import re
import zipfile
from pathlib import Path
from xml.etree import ElementTree

from kg import config

FDD_DIR = config.ROOT / "fdd"
TYPES = {".md", ".txt", ".docx", ".pdf"}
MAX_BYTES = 10 * 1024 * 1024
_W = "{http://schemas.openxmlformats.org/wordprocessingml/2006/main}"


def safe_name(name: str) -> str:
    """File name only, no folders; letters, digits, space, dot, dash, underscore."""
    base = Path(name or "").name.strip()
    if not base or not re.fullmatch(r"[\w .\-()]+", base) or base.startswith("."):
        raise ValueError(f"invalid file name {name!r}")
    if Path(base).suffix.lower() not in TYPES:
        raise ValueError(f"unsupported file type {Path(base).suffix!r}; use {', '.join(sorted(TYPES))}")
    return base


def list_docs() -> list[dict]:
    FDD_DIR.mkdir(exist_ok=True)
    return [{"name": p.name, "type": p.suffix.lower().lstrip("."), "bytes": p.stat().st_size}
            for p in sorted(FDD_DIR.iterdir()) if p.is_file() and p.suffix.lower() in TYPES]


def to_text(name: str, data: bytes) -> str:
    ext = Path(name).suffix.lower()
    if ext in {".md", ".txt"}:
        return data.decode("utf-8-sig", errors="replace")
    if ext == ".docx":
        try:
            with zipfile.ZipFile(io.BytesIO(data)) as z:
                root = ElementTree.fromstring(z.read("word/document.xml"))
        except (zipfile.BadZipFile, KeyError, ElementTree.ParseError) as e:
            raise ValueError(f"not a readable .docx file: {e}")
        paras = []
        for p in root.iter(f"{_W}p"):
            text = "".join(t.text or "" for t in p.iter(f"{_W}t"))
            style = p.find(f"{_W}pPr/{_W}pStyle")
            level = re.match(r"Heading(\d)", style.get(f"{_W}val", "")) if style is not None else None
            paras.append(("#" * int(level.group(1)) + " " + text) if level and text else text)
        return "\n".join(paras).strip()
    if ext == ".pdf":
        from pypdf import PdfReader
        try:
            reader = PdfReader(io.BytesIO(data))
            return "\n\n".join((page.extract_text() or "").strip() for page in reader.pages).strip()
        except Exception as e:
            raise ValueError(f"not a readable .pdf file: {e}")
    raise ValueError(f"unsupported file type {ext!r}")


def read(name: str) -> str:
    path = FDD_DIR / safe_name(name)
    if not path.is_file():
        raise FileNotFoundError(name)
    return to_text(path.name, path.read_bytes())


def save(name: str, data: bytes, overwrite: bool = False) -> tuple[str, str]:
    """Validate, extract text (fails before saving if unreadable), then save. Returns (name, text)."""
    base = safe_name(name)
    if len(data) > MAX_BYTES:
        raise ValueError(f"file too large ({len(data)} bytes, max {MAX_BYTES})")
    text = to_text(base, data)
    if not text.strip():
        raise ValueError("no text found in the document (scanned PDF?)")
    path = FDD_DIR / base
    if path.exists() and not overwrite:
        raise FileExistsError(base)
    FDD_DIR.mkdir(exist_ok=True)
    path.write_bytes(data)
    return base, text
