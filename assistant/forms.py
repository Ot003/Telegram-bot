"""Form filling: read any form the user sends or the assistant downloads, fill it with the user's
details, and hand back the filled copy, but only after the user approves exactly what goes in.

Supported documents
- PDFs with fillable fields (most government and official forms): the fields are filled in place.
- "Flat" PDFs, scans and photos of paper forms: text is stamped onto the page at positions the
  assistant picks. Positions use a 0-1000 grid over each page, measured from the top-left corner,
  the same way Gemini reports positions in images.
- Word documents (.docx): text is replaced in paragraphs and written into table cells.

The flow is always: inspect_form -> prepare_fill (the user sees every value and taps Approve)
-> the bot writes the file and sends it. Nothing is filled without that tap.
"""

from __future__ import annotations

import io
import ipaddress
import json
import logging
import re
import socket
from dataclasses import dataclass
from pathlib import Path
from typing import Any
from urllib.parse import urlparse

import httpx

from .storage import Storage

log = logging.getLogger(__name__)

MAX_DOWNLOAD_BYTES = 25 * 1024 * 1024
PDF_MIME = "application/pdf"
DOCX_MIME = "application/vnd.openxmlformats-officedocument.wordprocessingml.document"
IMAGE_MIMES = {"image/jpeg", "image/png", "image/webp", "image/gif"}
FORM_MIMES = {PDF_MIME, DOCX_MIME, *IMAGE_MIMES}
CHECK_WORDS = {"yes", "true", "on", "x", "checked", "check", "1", "✓", "✔", "selected"}
UNCHECK_WORDS = {"no", "false", "off", "", "0", "unchecked", "none"}
# Shown masked in /profile so a glance over your shoulder doesn't leak them.
SENSITIVE_WORDS = ("ssn", "social security", "tax id", "tin", "ein", "itin", "passport", "license", "licence",
                   "account", "routing", "card", "pin", "password", "a-number", "alien")


class FormError(Exception):
    """A problem the assistant should see and can fix (wrong field name, bad document id, ...)."""


def is_sensitive(field: str) -> bool:
    f = field.lower()
    return any(w in f for w in SENSITIVE_WORDS)


def mask(value: str) -> str:
    v = str(value)
    return "•" * max(len(v) - 4, 3) + v[-4:] if len(v) > 4 else "•" * len(v)


def kind_for(mime: str, name: str) -> str | None:
    name = name.lower()
    if mime == PDF_MIME or name.endswith(".pdf"):
        return "pdf"
    if mime == DOCX_MIME or name.endswith(".docx"):
        return "docx"
    if mime in IMAGE_MIMES or name.endswith((".jpg", ".jpeg", ".png", ".webp")):
        return "image"
    return None


def safe_name(name: str, default: str = "form") -> str:
    stem = re.sub(r"[^\w.\- ]+", "", name).strip(" .")[:80]
    return stem or default


# ---------------------------------------------------------------- PDF reading

def _pdf_field_states(field: dict[str, Any]) -> list[str]:
    states = field.get("/_States_") or []
    return [str(s) for s in states]


def inspect_pdf(path: Path, max_lines: int = 220) -> dict[str, Any]:
    from pypdf import PdfReader

    reader = PdfReader(str(path))
    out: dict[str, Any] = {"type": "pdf", "pages": len(reader.pages)}
    fields = []
    for name, f in (reader.get_fields() or {}).items():
        ftype = {"/Tx": "text", "/Btn": "checkbox", "/Ch": "choice", "/Sig": "signature"}.get(str(f.get("/FT")), "other")
        states = _pdf_field_states(f)
        if ftype == "checkbox" and len([s for s in states if s != "/Off"]) > 1:
            ftype = "radio"
        if ftype == "other" and not f.get("/FT"):
            continue  # a parent node with no value of its own
        entry: dict[str, Any] = {"name": name, "type": ftype}
        if f.get("/TU"):
            entry["label"] = str(f["/TU"])[:200]
        if f.get("/V") not in (None, "", "/Off"):
            entry["current"] = str(f["/V"])[:100]
        if ftype in ("checkbox", "radio"):
            entry["options"] = [s.lstrip("/") for s in states if s != "/Off"]
        elif ftype == "choice" and f.get("/Opt"):
            entry["options"] = [str(o[-1] if isinstance(o, list) else o) for o in f["/Opt"]][:60]
        if f.get("/MaxLen"):
            entry["max_length"] = int(f["/MaxLen"])
        fields.append(entry)
    out["fillable_fields"] = fields

    # Text with positions, so the assistant can place answers on flat pages and match fields to
    # their printed labels. Coordinates are 0-1000 from the top-left of each page.
    lines: list[dict[str, Any]] = []
    blanks: list[dict[str, Any]] = []
    try:
        import pdfplumber

        with pdfplumber.open(str(path)) as pdf:
            for pno, page in enumerate(pdf.pages, 1):
                w, h = float(page.width), float(page.height)

                def n(v: float, size: float) -> int:
                    return round(1000 * v / size)

                for ln in page.extract_text_lines(return_chars=False) or []:
                    text = ln["text"].strip()
                    if text:
                        lines.append({"page": pno, "text": text[:160], "x0": n(ln["x0"], w), "x1": n(ln["x1"], w),
                                      "top": n(ln["top"], h), "bottom": n(ln["bottom"], h)})
                # Underlines and thin boxes are where handwriting would go.
                for obj in list(page.lines) + list(page.rects):
                    x0, x1, top, bottom = obj["x0"], obj["x1"], obj["top"], obj["bottom"]
                    if x1 - x0 > 25 and bottom - top < 3:
                        blanks.append({"page": pno, "kind": "line", "x0": n(x0, w), "x1": n(x1, w), "y": n(bottom, h)})
                    elif 6 < x1 - x0 < 14 and 6 < bottom - top < 14:
                        blanks.append({"page": pno, "kind": "box", "x0": n(x0, w), "x1": n(x1, w),
                                       "top": n(top, h), "bottom": n(bottom, h)})
    except Exception as e:  # damaged or unusual PDFs still fill through their fields
        log.info("pdfplumber could not read %s: %s", path, e)
    has_text = bool(lines)
    if len(lines) > max_lines:
        out["note_text_truncated"] = f"showing the first {max_lines} of {len(lines)} text lines"
        lines = lines[:max_lines]
    out["text_lines"] = lines
    out["blanks"] = blanks[:250]
    if fields:
        out["how_to_fill"] = "Fill with `fields` (exact field names). Use `placements` only for spots with no field."
    elif has_text:
        out["how_to_fill"] = ("No fillable fields: use `placements`. Put each answer just right of its label "
                              "(x = label x1 + 8, y = label bottom - 4) or on its blank line (x = line x0 + 5, "
                              "y = line y - 4). Coordinates are 0-1000 from the page's top-left.")
    else:
        out["how_to_fill"] = ("This is a scan with no text layer. Look at the page image and use `placements` "
                              "with 0-1000 coordinates from the top-left, y being where the writing's baseline goes.")
    return out


# ---------------------------------------------------------------- DOCX reading

def _docx_blank(text: str) -> bool:
    return bool(re.search(r"_{3,}|\.{5,}|\[\s*\]|☐|\(\s*\)|:\s*$", text))


def inspect_docx(path: Path, max_items: int = 300) -> dict[str, Any]:
    import docx

    d = docx.Document(str(path))
    paragraphs = [{"index": i, "text": p.text[:300], **({"blank": True} if _docx_blank(p.text) else {})}
                  for i, p in enumerate(d.paragraphs) if p.text.strip()]
    tables = []
    for t_i, table in enumerate(d.tables):
        rows = []
        for r_i, row in enumerate(table.rows):
            cells = []
            seen = set()
            for c_i, cell in enumerate(row.cells):
                if id(cell._tc) in seen:  # merged cells repeat
                    continue
                seen.add(id(cell._tc))
                cells.append({"col": c_i, "text": cell.text[:150]})
            rows.append({"row": r_i, "cells": cells})
        tables.append({"table": t_i, "rows": rows[:80]})
    return {"type": "docx", "paragraphs": paragraphs[:max_items], "tables": tables[:20],
            "how_to_fill": ("Use `replacements` [{find, replace}] to swap exact text (e.g. a run of underscores "
                            "after a label, or '☐' -> '☒'); make `find` long enough to be unique. Use `cells` "
                            "[{table, row, col, text}] to write into empty table cells.")}


# ---------------------------------------------------------------- writing

def _truthy(value: str) -> bool | None:
    v = str(value).strip().lower()
    if v in CHECK_WORDS:
        return True
    if v in UNCHECK_WORDS:
        return False
    return None


def fill_pdf(src: Path, dst: Path, fields: dict[str, str], placements: list[dict[str, Any]]) -> None:
    from pypdf import PdfReader, PdfWriter

    reader = PdfReader(str(src))
    writer = PdfWriter(clone_from=reader)
    if fields:
        known = reader.get_fields() or {}
        values: dict[str, Any] = {}
        for name, value in fields.items():
            f = known[name]
            if str(f.get("/FT")) == "/Btn":
                states = [s for s in _pdf_field_states(f) if s != "/Off"]
                wanted = str(value).strip()
                match = next((s for s in states if s.lstrip("/").lower() == wanted.lstrip("/").lower()), None)
                if match is None:
                    truth = _truthy(wanted)
                    match = (states[0] if states else "/Yes") if truth else "/Off"
                values[name] = match
            else:
                values[name] = str(value)
        writer.update_page_form_field_values(None, values, auto_regenerate=False)  # None = every page
        writer.set_need_appearances_writer(True)
    if placements:
        _stamp(writer, placements)
    with open(dst, "wb") as f:
        writer.write(f)


def _stamp(writer: Any, placements: list[dict[str, Any]]) -> None:
    """Draw text on pages. x/y are 0-1000 from the top-left; y is the baseline."""
    from pypdf import PdfReader
    from reportlab.pdfgen import canvas

    by_page: dict[int, list[dict[str, Any]]] = {}
    for p in placements:
        by_page.setdefault(int(p["page"]), []).append(p)
    for pno, items in by_page.items():
        page = writer.pages[pno - 1]
        box = page.cropbox
        left, bottom = float(box.left), float(box.bottom)
        width, height = float(box.width), float(box.height)
        rotation = int(page.get("/Rotate", 0) or 0) % 360
        vw, vh = (height, width) if rotation in (90, 270) else (width, height)  # page as the user sees it
        buf = io.BytesIO()
        c = canvas.Canvas(buf, pagesize=(float(page.mediabox.width) + float(page.mediabox.left),
                                          float(page.mediabox.height) + float(page.mediabox.bottom)))
        for item in items:
            vx = vw * float(item["x"]) / 1000
            vy = vh * (1 - float(item["y"]) / 1000)
            # map from the upright view back to the page's own coordinates
            if rotation == 90:
                px, py = width - vy, vx
            elif rotation == 180:
                px, py = width - vx, height - vy
            elif rotation == 270:
                px, py = vy, height - vx
            else:
                px, py = vx, vy
            size = float(item.get("size") or 10)
            c.saveState()
            c.translate(left + px, bottom + py)
            c.rotate(rotation)  # keep text upright for the reader
            c.setFont("Helvetica", size)
            for i, line in enumerate(str(item["text"]).split("\n")):
                c.drawString(0, -i * size * 1.15, line)
            c.restoreState()
        c.save()
        buf.seek(0)
        page.merge_page(PdfReader(buf).pages[0])


def _replace_in_paragraph(paragraph: Any, find: str, replace: str) -> int:
    """Replace text that may be split across runs, keeping the first run's formatting."""
    full = paragraph.text
    if find not in full:
        return 0
    count = full.count(find)
    runs = paragraph.runs
    if not runs:
        return 0
    for run in runs:  # simple case: it sits inside one run
        if find in run.text:
            run.text = run.text.replace(find, replace)
            if find not in paragraph.text:
                return count
    new = paragraph.text.replace(find, replace)
    runs[0].text = new
    for run in runs[1:]:
        run.text = ""
    return count


def _all_paragraphs(d: Any):
    yield from d.paragraphs
    for table in d.tables:
        for row in table.rows:
            for cell in row.cells:
                yield from cell.paragraphs
    for section in d.sections:
        for part in (section.header, section.footer):
            yield from part.paragraphs


def fill_docx(src: Path, dst: Path, replacements: list[dict[str, str]], cells: list[dict[str, Any]]) -> None:
    import docx

    d = docx.Document(str(src))
    for r in replacements:
        done = 0
        seen: set[int] = set()
        for p in _all_paragraphs(d):
            if id(p._p) in seen:
                continue
            seen.add(id(p._p))
            done += _replace_in_paragraph(p, r["find"], r["replace"])
            if done:
                break  # one replacement per entry; repeat the entry for repeats
        if not done:
            raise FormError(f"Text not found: {r['find']!r}")
    for c in cells:
        cell = d.tables[int(c["table"])].rows[int(c["row"])].cells[int(c["col"])]
        para = cell.paragraphs[0]
        if para.runs:
            para.runs[0].text = str(c["text"])
            for run in para.runs[1:]:
                run.text = ""
        else:
            para.add_run(str(c["text"]))
    d.save(str(dst))


def image_to_pdf(data: bytes, dst: Path) -> None:
    from PIL import Image, ImageOps

    img = ImageOps.exif_transpose(Image.open(io.BytesIO(data))).convert("RGB")
    img.save(dst, "PDF", resolution=150.0)


# ---------------------------------------------------------------- the desk

@dataclass
class Outgoing:
    kind: str  # "approval"
    fill_id: int
    text: str


class FormDesk:
    """Documents, the user's form profile, and fill plans waiting for approval."""

    def __init__(self, storage: Storage, folder: str | Path, http: httpx.AsyncClient | None = None):
        self.storage = storage
        self.folder = Path(folder)
        self.folder.mkdir(parents=True, exist_ok=True)
        self.http = http or httpx.AsyncClient(timeout=httpx.Timeout(60.0, connect=15.0), follow_redirects=True,
                                              headers={"User-Agent": "Mozilla/5.0 (form assistant)"})
        self.outbox: dict[int, list[Outgoing]] = {}

    async def close(self) -> None:
        await self.http.aclose()

    # ---- documents ----
    def save_upload(self, chat_id: int, name: str, mime: str, data: bytes, source: str = "upload") -> dict[str, Any]:
        kind = kind_for(mime, name)
        if kind is None:
            raise FormError(f"I can fill PDFs, Word (.docx) files and photos of forms, not {mime or name}.")
        name = safe_name(name)
        doc_id = self.storage.add_document(chat_id, name, kind, "", source)
        folder = self.folder / str(chat_id)
        folder.mkdir(parents=True, exist_ok=True)
        if kind == "image":
            path = folder / f"{doc_id}-{Path(name).stem}.pdf"
            image_to_pdf(data, path)
            kind = "pdf"
        else:
            path = folder / f"{doc_id}-{name}"
            if kind == "docx" and not path.suffix:
                path = path.with_suffix(".docx")
            if kind == "pdf" and path.suffix.lower() != ".pdf":
                path = path.with_suffix(".pdf")
            path.write_bytes(data)
        self.storage.update_document(doc_id, path=str(path), kind=kind)
        return self.storage.get_document(chat_id, doc_id)

    def doc(self, chat_id: int, doc_id: int) -> dict[str, Any]:
        d = self.storage.get_document(chat_id, int(doc_id))
        if not d or not Path(d["path"]).is_file():
            raise FormError(f"No document #{doc_id}. Use list_documents to see what I have.")
        return d

    def inspect(self, chat_id: int, doc_id: int) -> dict[str, Any]:
        d = self.doc(chat_id, doc_id)
        path = Path(d["path"])
        info = inspect_pdf(path) if d["kind"] == "pdf" else inspect_docx(path)
        return {"document_id": d["id"], "name": d["name"], **info}

    async def download(self, chat_id: int, url: str, name: str | None = None) -> dict[str, Any]:
        parsed = urlparse(url)
        if parsed.scheme not in ("http", "https") or not parsed.hostname:
            raise FormError("Give a full http(s) link to the form.")
        await _check_public_host(parsed.hostname)
        async with self.http.stream("GET", url) as resp:
            if resp.status_code >= 400:
                raise FormError(f"The site answered {resp.status_code} for that link.")
            await _check_public_host(resp.url.host)  # redirects too
            mime = resp.headers.get("content-type", "").split(";")[0].strip().lower()
            chunks, size = [], 0
            async for chunk in resp.aiter_bytes():
                size += len(chunk)
                if size > MAX_DOWNLOAD_BYTES:
                    raise FormError("That file is over 25 MB, too big for me.")
                chunks.append(chunk)
            final = str(resp.url)
        data = b"".join(chunks)
        filename = name or Path(urlparse(final).path).name or "form"
        if data[:5] == b"%PDF-":
            mime = PDF_MIME
        elif data[:2] == b"PK" and (filename.lower().endswith(".docx") or mime == DOCX_MIME):
            mime = DOCX_MIME
        elif mime in ("text/html", "application/xhtml+xml"):
            raise FormError("That link is a web page, not a form file. Find the direct link to the PDF or "
                            ".docx (read_webpage on this page can help), or the form may be online-only.")
        if kind_for(mime, filename) is None:
            raise FormError(f"That link gave me a {mime or 'unknown'} file; I can fill PDFs, .docx and images.")
        if mime == PDF_MIME and not filename.lower().endswith(".pdf"):
            filename += ".pdf"
        return self.save_upload(chat_id, filename, mime, data, source=final)

    # ---- fill plans ----
    def prepare(self, chat_id: int, a: dict[str, Any]) -> str:
        d = self.doc(chat_id, int(a["document_id"]))
        fields = {str(f["name"]): str(f.get("value", "")) for f in a.get("fields") or []}
        placements = [dict(p) for p in a.get("placements") or []]
        replacements = [{"find": str(r["find"]), "replace": str(r.get("replace", ""))} for r in a.get("replacements") or []]
        cells = [dict(c) for c in a.get("cells") or []]
        if not (fields or placements or replacements or cells):
            raise FormError("Nothing to fill: give fields, placements, replacements or cells.")

        if d["kind"] == "pdf":
            if replacements or cells:
                raise FormError("replacements/cells are for Word documents; this is a PDF (use fields or placements).")
            from pypdf import PdfReader

            reader = PdfReader(d["path"])
            known = reader.get_fields() or {}
            unknown = [n for n in fields if n not in known]
            if unknown:
                close = [k for k in known if any(u.lower() in k.lower() or k.lower() in u.lower() for u in unknown)]
                raise FormError(f"No such fields: {unknown[:8]}. " + (f"Did you mean {close[:8]}?" if close else
                                "Use inspect_form for the exact names."))
            for n, v in fields.items():
                f = known[n]
                if str(f.get("/FT")) == "/Btn":
                    states = [s.lstrip("/").lower() for s in _pdf_field_states(f) if s != "/Off"]
                    if v.strip().lstrip("/").lower() not in states and _truthy(v) is None:
                        raise FormError(f"{n} is a checkbox/radio; use one of {states} or yes/no.")
            pages = len(reader.pages)
            for p in placements:
                for k in ("page", "x", "y", "text"):
                    if k not in p:
                        raise FormError(f"Each placement needs page, x, y and text (missing {k}).")
                if not 1 <= int(p["page"]) <= pages:
                    raise FormError(f"Page {p['page']} doesn't exist; the PDF has {pages} pages.")
                if not (0 <= float(p["x"]) <= 1000 and 0 <= float(p["y"]) <= 1000):
                    raise FormError("x and y are 0-1000 from the page's top-left corner.")
        else:
            if fields or placements:
                raise FormError("This is a Word document: use replacements and cells.")
            import docx

            doc = docx.Document(d["path"])
            text = "\n".join(p.text for p in _all_paragraphs(doc))
            missing = [r["find"] for r in replacements if r["find"] not in text]
            if missing:
                raise FormError(f"Text not found in the document: {missing[:5]}")
            for c in cells:
                try:
                    doc.tables[int(c["table"])].rows[int(c["row"])].cells[int(c["col"])]
                except (IndexError, KeyError, ValueError) as e:
                    raise FormError(f"No table cell {c}: {e}") from e

        plan = {"fields": fields, "placements": placements, "replacements": replacements, "cells": cells,
                "output_name": a.get("output_name") or "", "missing": [str(m) for m in a.get("still_needed") or []]}
        fill_id = self.storage.add_fill(chat_id, d["id"], json.dumps(plan))
        self.outbox.setdefault(chat_id, []).append(Outgoing("approval", fill_id, self.summary(d, plan, fill_id)))
        return (f"Fill #{fill_id} is ready and the user has been shown every value with Approve / Cancel buttons. "
                "Nothing is written until they tap Approve. Tell them briefly to check it; if they want changes, "
                "call prepare_fill again with the corrected values.")

    def summary(self, d: dict[str, Any], plan: dict[str, Any], fill_id: int) -> str:
        import html

        rows: list[str] = []
        for n, v in plan["fields"].items():
            rows.append(f"• {html.escape(n.split('.')[-1][:60])}: <b>{html.escape(v[:200])}</b>")
        for p in plan["placements"]:
            rows.append(f"• p{p['page']} ({int(float(p['x']))},{int(float(p['y']))}): <b>{html.escape(str(p['text'])[:200])}</b>")
        for r in plan["replacements"]:
            rows.append(f"• “{html.escape(r['find'][:50])}” → <b>{html.escape(r['replace'][:200])}</b>")
        for c in plan["cells"]:
            rows.append(f"• table {c['table']} row {c['row']} col {c['col']}: <b>{html.escape(str(c['text'])[:200])}</b>")
        if len(rows) > 80:
            rows = rows[:80] + [f"…and {len(rows) - 80} more"]
        text = f"📝 <b>Ready to fill {html.escape(d['name'])}</b> (fill #{fill_id})\n" + "\n".join(rows)
        if plan.get("missing"):
            text += "\n\n<i>Left blank (I don't have these):</i> " + html.escape(", ".join(plan["missing"])[:600])
        return text + "\n\nCheck it over. Tap <b>Approve</b> to write the file, or tell me what to change."

    def execute(self, chat_id: int, fill_id: int) -> tuple[Path, dict[str, Any]]:
        fill = self.storage.get_fill(chat_id, fill_id)
        if not fill:
            raise FormError(f"No fill #{fill_id}.")
        if fill["status"] != "pending":
            raise FormError(f"Fill #{fill_id} is already {fill['status']}.")
        d = self.doc(chat_id, fill["document_id"])
        plan = json.loads(fill["plan"])
        src = Path(d["path"])
        out_name = safe_name(plan.get("output_name") or f"{Path(d['name']).stem} - filled")
        suffix = ".docx" if d["kind"] == "docx" else ".pdf"
        if not out_name.lower().endswith(suffix):
            out_name += suffix
        dst = src.parent / f"{d['id']}-fill{fill_id}-{out_name}"
        if d["kind"] == "pdf":
            fill_pdf(src, dst, plan["fields"], plan["placements"])
        else:
            fill_docx(src, dst, plan["replacements"], plan["cells"])
        self.storage.set_fill_status(fill_id, "done")
        new_id = self.storage.add_document(chat_id, out_name, d["kind"], str(dst), f"filled from #{d['id']}")
        return dst, {"document_id": new_id, "name": out_name, "from": d["id"]}


async def _check_public_host(host: str | None) -> None:
    """Refuse links to this server's own network (localhost, private ranges)."""
    if not host:
        raise FormError("That link has no host.")
    import asyncio
    import os

    try:
        literal = ipaddress.ip_address(host.strip("[]"))
    except ValueError:
        literal = None
    if literal is not None and not literal.is_global or host.lower() in ("localhost",) \
            or host.lower().endswith((".local", ".internal", ".localhost")):
        raise FormError("I only download from public websites.")
    try:
        infos = await asyncio.get_running_loop().getaddrinfo(host, None)
    except socket.gaierror as e:
        if any(os.environ.get(k) for k in ("HTTPS_PROXY", "https_proxy", "HTTP_PROXY", "http_proxy")):
            return  # behind a proxy, which looks the name up itself
        raise FormError(f"Couldn't find the site {host}.") from e
    for info in infos:
        ip = ipaddress.ip_address(info[4][0])
        if not ip.is_global:
            raise FormError("I only download from public websites.")
