"""PDF to Word as flowing, editable text.

LibreOffice's PDF import keeps the look of each page by putting every line in an invisible, floating
text box, which Word and other editors can't edit properly. This rebuilds the document instead:
extract (PDFium) -> layout (paragraphs, headings, lists, tables) -> docx.

Runs inside the sandbox, started by worker/tools/pdf_to_word.py.
"""

from __future__ import annotations

import hashlib
import re

from worker.pdfword import extract, regions
from worker.pdfword.docx import write_docx
from worker.pdfword.layout import layout
from worker.pdfword.model import Picture

MAX_DRAWINGS = 200


class NothingToConvert(Exception):
    pass


def _within(x, y, box) -> bool:
    return box[0] <= x <= box[2] and box[1] <= y <= box[3]


def _running_items(pages) -> list[set[int]]:
    """Per page, the text that repeats on other pages in the top or bottom margin."""
    seen: dict[tuple, set] = {}
    places = []
    for number, page in enumerate(pages):
        found = []
        for item in page.items:
            band = item.baseline < 0.09 * page.height or item.baseline > 0.91 * page.height
            if band:
                key = (item.baseline < page.height / 2, re.sub(r"\d+", "#", item.text.strip().lower()))
                seen.setdefault(key, set()).add(number)
                found.append((id(item), key))
        places.append(found)
    return [{ident for ident, key in found if len(seen[key]) > 1} for found in places]


def convert(source, target) -> None:
    pdf = extract.open_pdf(source)
    pages, title = extract.extract(pdf)
    tables, drawings = [], 0
    running = _running_items(pages)
    for number, page in enumerate(pages):
        page_tables = regions.find_tables(page)
        boxes = regions.find_drawings(page, page_tables)
        if page.shapes and not page.images and not any(i.text.strip() for i in page.items):
            # Nothing but line art, however little: keep it all as one picture.
            boxes, page_tables = [(min(s.x0 for s in page.shapes) - 1, min(s.y0 for s in page.shapes) - 1,
                                   max(s.x1 for s in page.shapes) + 1, max(s.y1 for s in page.shapes) + 1)], []
        for box in boxes:
            if drawings >= MAX_DRAWINGS:
                break
            box = (max(0, box[0]), max(0, box[1]), min(page.width, box[2]), min(page.height, box[3]))
            if box[2] - box[0] < 8 or box[3] - box[1] < 8:
                continue
            drawings += 1
            data, ext = extract.render_region(pdf, number, box, page.width)
            # Its words and pictures are part of the drawing now.
            page.items = [i for i in page.items if not _within(i.x + i.width / 2, i.baseline - 0.3 * i.size, box)]
            page.images = [p for p in page.images if not _within(p.x + p.width / 2, p.top + p.height / 2, box)]
            page.images.append(Picture(box[0], box[1], box[2] - box[0], box[3] - box[1], data, ext,
                                       hashlib.sha1(data).hexdigest()[:16]))
        regions.take_bullets(page)
        regions.mark_underlines(page)
        # A page that is one big sheet of values, or else whatever tables stand among its text.
        sheet = None if page_tables else regions.sheet_grid(page)
        tables.append([sheet] if sheet else page_tables + regions.aligned_tables(page, page_tables, running[number]))
    if not any(page.items or page.images for page in pages):
        raise NothingToConvert
    document = layout(pages, tables, title)
    if not (document.blocks or document.header or document.footer):
        raise NothingToConvert
    write_docx(document, target)
