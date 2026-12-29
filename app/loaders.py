import tempfile
import csv
import io
import json
import re
import zipfile
from pathlib import Path
from urllib.parse import parse_qs, urlparse

import httpx
import numpy as np
import trafilatura
from bs4 import BeautifulSoup
from docx import Document
from ebooklib import ITEM_DOCUMENT, epub
from openpyxl import load_workbook
from pptx import Presentation
from pypdf import PdfReader
from youtube_transcript_api import YouTubeTranscriptApi

from app.config import get_settings

# (page label, text). Label is a page number, a file path, a title, or None.
Pages = list[tuple[int | str | None, str]]
USER_AGENT = "RAGIngest/0.1 (personal learning project; contact: umeristephen@yahoo.com) httpx"


# ---------- PDF (with OCR fallback) ----------

def ocr_pdf_pages(path: Path, page_numbers: list[int]) -> dict[int, str]:
    import fitz  # PyMuPDF
    from rapidocr import RapidOCR

    engine = RapidOCR()
    out = {}
    with fitz.open(str(path)) as doc:
        for n in page_numbers:
            pix = doc[n - 1].get_pixmap(dpi=200, alpha=False)
            img = np.frombuffer(pix.samples, dtype=np.uint8).reshape(
                pix.height, pix.width, 3
            )
            result = engine(np.ascontiguousarray(img[:, :, ::-1]))
            out[n] = "\n".join(result.txts) if result.txts else ""
    return out


def load_pdf(path: Path) -> Pages:
    reader = PdfReader(str(path))
    pages = {i: (p.extract_text() or "") for i, p in enumerate(reader.pages, 1)}
    blank = [i for i, t in pages.items() if len(t.strip()) < 30]
    if blank:
        print(f"  running OCR on {len(blank)} page(s), this is slow...")
        pages.update(ocr_pdf_pages(path, blank))
    return sorted(pages.items())


def load_pdf_url(url: str) -> Pages:
    resp = httpx.get(
        url,
        follow_redirects=True,
        timeout=120,
        headers={"User-Agent": USER_AGENT},
    )
    resp.raise_for_status()
    with tempfile.TemporaryDirectory() as tmp:
        path = Path(tmp) / "doc.pdf"
        path.write_bytes(resp.content)
        return load_pdf(path)


# ---------- Office and text files ----------

def load_text(path: Path) -> Pages:
    return [(None, path.read_text(encoding="utf-8", errors="ignore"))]


def load_docx(path: Path) -> Pages:
    doc = Document(str(path))
    parts = [p.text for p in doc.paragraphs if p.text.strip()]
    for table in doc.tables:
        for row in table.rows:
            parts.append(" | ".join(c.text.strip() for c in row.cells))
    return [(None, "\n".join(parts))]


def load_pptx(path: Path) -> Pages:
    pages = []
    for i, slide in enumerate(Presentation(str(path)).slides, 1):
        texts = [
            sh.text_frame.text
            for sh in slide.shapes
            if sh.has_text_frame and sh.text_frame.text.strip()
        ]
        if slide.has_notes_slide:
            notes = slide.notes_slide.notes_text_frame.text
            if notes.strip():
                texts.append("Notes: " + notes)
        pages.append((i, "\n".join(texts)))
    return pages


def rows_to_text(header, rows) -> str:
    lines = []
    for row in rows:
        pairs = [f"{h}: {v}" for h, v in zip(header, row) if v not in (None, "")]
        if pairs:
            lines.append("; ".join(pairs))
    return "\n".join(lines)


def load_xlsx(path: Path) -> Pages:
    wb = load_workbook(path, read_only=True, data_only=True)
    pages = []
    for i, ws in enumerate(wb.worksheets, 1):
        rows = ws.iter_rows(values_only=True)
        header = next(rows, None)
        if not header:
            continue
        header = [
            str(h) if h is not None else f"col{j + 1}" for j, h in enumerate(header)
        ]
        pages.append((i, f"Sheet: {ws.title}\n" + rows_to_text(header, rows)))
    return pages


def load_csv(path: Path) -> Pages:
    with open(path, newline="", encoding="utf-8", errors="ignore") as f:
        reader = csv.reader(f)
        header = next(reader, None)
        if not header:
            return []
        return [(None, rows_to_text(header, reader))]


def load_html(path: Path) -> Pages:
    html = path.read_text(encoding="utf-8", errors="ignore")
    return [(None, trafilatura.extract(html, include_tables=True) or "")]


def load_json(path: Path) -> Pages:
    data = json.loads(path.read_text(encoding="utf-8", errors="ignore"))
    return [(None, json.dumps(data, indent=2, ensure_ascii=False))]


def load_epub(path: Path) -> Pages:
    book = epub.read_epub(str(path), options={"ignore_ncx": True})
    pages = []
    for i, item in enumerate(book.get_items_of_type(ITEM_DOCUMENT), 1):
        text = BeautifulSoup(item.get_content(), "html.parser").get_text("\n").strip()
        if text:
            pages.append((i, text))
    return pages


LOADERS = {
    ".pdf": load_pdf,
    ".txt": load_text,
    ".md": load_text,
    ".docx": load_docx,
    ".pptx": load_pptx,
    ".xlsx": load_xlsx,
    ".csv": load_csv,
    ".html": load_html,
    ".htm": load_html,
    ".json": load_json,
    ".epub": load_epub,
}
SUPPORTED = set(LOADERS)


def load_file(path: Path) -> Pages:
    loader = LOADERS.get(path.suffix.lower())
    if loader is None:
        raise ValueError(f"Unsupported file type: {path.suffix}")
    return loader(path)


# ---------- Web sources ----------

def load_url(url: str) -> Pages:
    resp = httpx.get(
        url,
        follow_redirects=True,
        timeout=30,
        headers={"User-Agent": USER_AGENT},
                
        
    )
    resp.raise_for_status()
    text = trafilatura.extract(
        resp.text, include_comments=False, include_tables=True, favor_precision=True
    )
    return [(None, text or "")]


def youtube_id(url: str) -> str | None:
    u = urlparse(url)
    host = u.netloc.lower().removeprefix("www.")
    if host == "youtu.be":
        return u.path.strip("/") or None
    if u.path == "/watch":
        return parse_qs(u.query).get("v", [None])[0]
    m = re.match(r"/(?:shorts|embed|live)/([\w-]+)", u.path)
    return m.group(1) if m else None


def load_youtube(url: str) -> Pages:
    vid = youtube_id(url)
    if not vid:
        raise ValueError("Could not find a video ID in that URL")
    snippets = YouTubeTranscriptApi().fetch(vid, languages=["en"])
    return [(None, " ".join(s.text for s in snippets))]


REPO_EXT = {
    ".py", ".md", ".txt", ".js", ".ts", ".tsx", ".jsx", ".java", ".go", ".rs",
    ".c", ".cpp", ".h", ".cs", ".rb", ".php", ".sh", ".sql", ".yaml", ".yml",
    ".toml", ".json", ".html", ".css",
}
SKIP_DIRS = {
    "node_modules", ".git", "dist", "build", "__pycache__", ".venv", "vendor", ".next",
}
MAX_REPO_FILE = 200_000  # bytes


def load_github(url: str) -> Pages:
    m = re.match(r"https?://github\.com/([^/]+)/([^/#?]+)", url)
    if not m:
        raise ValueError("Not a valid GitHub repo URL")
    owner, repo = m.group(1), m.group(2).removesuffix(".git")
    headers = {"Accept": "application/vnd.github+json"}
    token = get_settings().github_token
    if token:
        headers["Authorization"] = f"Bearer {token}"
    resp = httpx.get(
        f"https://api.github.com/repos/{owner}/{repo}/zipball",
        headers=headers,
        follow_redirects=True,
        timeout=120,
    )
    resp.raise_for_status()
    pages = []
    with zipfile.ZipFile(io.BytesIO(resp.content)) as zf:
        for info in zf.infolist():
            if info.is_dir() or info.file_size > MAX_REPO_FILE:
                continue
            rel = info.filename.split("/", 1)[-1]
            parts = rel.split("/")
            name = parts[-1]
            if any(p in SKIP_DIRS for p in parts[:-1]):
                continue
            if Path(name).suffix.lower() not in REPO_EXT or name.endswith("-lock.json"):
                continue
            text = zf.read(info).decode("utf-8", errors="ignore").strip()
            if text:
                pages.append((rel, text))
    pages.sort(key=lambda p: p[0])
    return pages


def _notion_text(block: dict) -> str:
    t = block["type"]
    data = block.get(t, {})
    if t == "child_page":
        return data.get("title", "")
    if t == "table_row":
        return " | ".join(
            "".join(x["plain_text"] for x in cell) for cell in data.get("cells", [])
        )
    return "".join(x["plain_text"] for x in data.get("rich_text", []))


def _notion_blocks(block_id: str, headers: dict, depth: int = 0) -> list[str]:
    lines, cursor = [], None
    while True:
        params = {"page_size": 100}
        if cursor:
            params["start_cursor"] = cursor
        r = httpx.get(
            f"https://api.notion.com/v1/blocks/{block_id}/children",
            headers=headers,
            params=params,
            timeout=30,
        )
        r.raise_for_status()
        data = r.json()
        for b in data["results"]:
            text = _notion_text(b)
            if text:
                lines.append("  " * min(depth, 3) + text)
            if b.get("has_children") and depth < 4:
                lines.extend(_notion_blocks(b["id"], headers, depth + 1))
        if not data.get("has_more"):
            return lines
        cursor = data["next_cursor"]


def load_notion(url: str) -> Pages:
    token = get_settings().notion_token
    if not token:
        raise ValueError("Add NOTION_TOKEN to .env")
    seg = urlparse(url).path.rstrip("/").split("/")[-1].replace("-", "")[-32:]
    if not re.fullmatch(r"[0-9a-f]{32}", seg):
        raise ValueError("Could not find a Notion page ID in that URL")
    headers = {"Authorization": f"Bearer {token}", "Notion-Version": "2022-06-28"}
    info = httpx.get(
        f"https://api.notion.com/v1/pages/{seg}", headers=headers, timeout=30
    )
    info.raise_for_status()
    title = next(
        (
            "".join(x["plain_text"] for x in v["title"])
            for v in info.json()["properties"].values()
            if v["type"] == "title"
        ),
        "Untitled",
    )
    return [(title, "\n".join(_notion_blocks(seg, headers)))]


def load_source(url: str) -> Pages:
    parsed = urlparse(url)
    host = parsed.netloc.lower().removeprefix("www.")
    path = parsed.path.lower()
    if path.endswith(".pdf") or (host == "arxiv.org" and path.startswith("/pdf/")):
        return load_pdf_url(url)
    if host in {"youtube.com", "m.youtube.com", "youtu.be"}:
        return load_youtube(url)
    if host == "github.com":
        return load_github(url)
    if host.endswith("notion.so"):
        return load_notion(url)
    return load_url(url)