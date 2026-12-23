"""Read a PDF with PDFium: every stretch of text with its place and style, every picture, and the
lines and boxes drawn on each page. PDFium never runs the PDF's scripts here."""

from __future__ import annotations

import ctypes
import hashlib
import io
import math
import unicodedata

import pypdfium2 as pdfium
import pypdfium2.raw as c
from PIL import Image as PILImage

from worker.pdfword import fonts
from worker.pdfword.model import Item, Page, Picture, Shape

MAX_PAGES = 2000
MAX_CHARS = 4_000_000            # in the whole document
MAX_IMAGES = 400
MAX_IMAGE_SIDE = 2000
MAX_IMAGE_PIXELS = 60_000_000    # as stored in the PDF
MAX_SHAPES = 20000               # per page
MAX_SEGMENTS = 4000              # per path
MAX_DEPTH = 12                   # form XObjects inside one another

_IDENTITY = (1.0, 0.0, 0.0, 1.0, 0.0, 0.0)


class PdfError(Exception):
    pass


class PasswordRequired(PdfError):
    pass


def _mul(first, then):
    a1, b1, c1, d1, e1, f1 = first
    a2, b2, c2, d2, e2, f2 = then
    return (a2 * a1 + c2 * b1, b2 * a1 + d2 * b1, a2 * c1 + c2 * d1, b2 * c1 + d2 * d1,
            a2 * e1 + c2 * f1 + e2, b2 * e1 + d2 * f1 + f2)


def _apply(m, x, y):
    return m[0] * x + m[2] * y + m[4], m[1] * x + m[3] * y + m[5]


def _matrix(obj):
    m = c.FS_MATRIX()
    if not c.FPDFPageObj_GetMatrix(obj, m):
        return _IDENTITY
    return (m.a, m.b, m.c, m.d, m.e, m.f)


class View:
    """From PDF space (origin bottom left, unrotated) to the page as displayed (origin top left)."""

    def __init__(self, box, rotation):
        self.left, self.bottom, self.right, self.top = box
        self.rotation = rotation % 360
        w, h = self.right - self.left, self.top - self.bottom
        self.width, self.height = (h, w) if self.rotation in (90, 270) else (w, h)

    def point(self, x, y):
        if self.rotation == 90:
            return y - self.bottom, x - self.left
        if self.rotation == 180:
            return self.right - x, y - self.bottom
        if self.rotation == 270:
            return self.top - y, self.right - x
        return x - self.left, self.top - y

    def vector(self, x, y):
        ox, oy = self.point(0, 0)
        px, py = self.point(x, y)
        return px - ox, py - oy

    def box(self, x0, y0, x1, y1, matrix=_IDENTITY):
        points = [self.point(*_apply(matrix, x, y)) for x, y in ((x0, y0), (x1, y0), (x0, y1), (x1, y1))]
        xs, ys = [p[0] for p in points], [p[1] for p in points]
        return min(xs), min(ys), max(xs), max(ys)


# ------------------------------------------------------------------------------------- text

def _colour(getter, *args):
    """(hex, is_white, is_invisible) from one of PDFium's colour getters."""
    r, g, b, a = (ctypes.c_uint() for _ in range(4))
    if not getter(*args, r, g, b, a):
        return None, False, False
    return (f"{r.value & 255:02X}{g.value & 255:02X}{b.value & 255:02X}",
            min(r.value, g.value, b.value) >= 250, a.value == 0)


def _text_colour(textpage, index):
    """A colour worth keeping: anything but black or nearly so."""
    hexed, _white, _clear = _colour(c.FPDFText_GetFillColor, textpage, index)
    if not hexed:
        return None
    r, g, b = int(hexed[:2], 16), int(hexed[2:4], 16), int(hexed[4:], 16)
    return None if max(r, g, b) < 64 else hexed


def _style(textpage, index, view):
    """(size, upright, font, colour) shared by the characters of one text object."""
    matrix = c.FS_MATRIX()
    c.FPDFText_GetMatrix(textpage, index, matrix)
    size = c.FPDFText_GetFontSize(textpage, index) * math.hypot(matrix.c, matrix.d)
    dx, dy = view.vector(matrix.a, matrix.b)
    upright = dx > 0 and abs(dy) <= 0.05 * dx
    name = ctypes.create_string_buffer(256)
    flags = ctypes.c_int()
    c.FPDFText_GetFontInfo(textpage, index, name, len(name), ctypes.byref(flags))
    font = fonts.from_name(name.value.decode("utf-8", "replace"), flags.value, c.FPDFText_GetFontWeight(textpage, index))
    return size, upright, font, _text_colour(textpage, index)


def _text(textpage, view) -> tuple[list[Item], int]:
    """Characters joined into stretches of one style along one line, in the order the PDF draws them."""
    items: list[Item] = []
    current: Item | None = None
    pending_space = False
    rotated = 0
    last_object = None
    style = None
    high = 0
    x, y = ctypes.c_double(), ctypes.c_double()
    rect = c.FS_RECTF()
    for i in range(c.FPDFText_CountChars(textpage)):
        code = c.FPDFText_GetUnicode(textpage, i)
        if c.FPDFText_IsGenerated(textpage, i) == 1:  # a space or line end PDFium worked out
            pending_space = True
            continue
        if 0xD800 <= code < 0xDC00:
            high = code
            continue
        if 0xDC00 <= code < 0xE000:
            if not high:
                continue
            code, high = 0x10000 + ((high - 0xD800) << 10) + (code - 0xDC00), 0
        if code in (2, 0xAD) or c.FPDFText_IsHyphen(textpage, i) == 1:
            code = ord("-")
        if code in (9, 10, 13, 32, 0xA0):
            pending_space = True
            continue
        if code < 32 or 0x7F <= code < 0xA0 or code in (0xFFFE, 0xFFFF) or code > 0x10FFFF:
            continue

        pointer = c.FPDFText_GetTextObject(textpage, i)
        key = ctypes.cast(pointer, ctypes.c_void_p).value
        if key != last_object or style is None:
            style, last_object = _style(textpage, i, view), key
        size, upright, font, colour = style
        if size < 1:
            continue
        if not upright:
            rotated += 1
            current = None
            continue

        c.FPDFText_GetCharOrigin(textpage, i, x, y)
        ox, baseline = view.point(x.value, y.value)
        if c.FPDFText_GetLooseCharBox(textpage, i, rect):
            left, _t, right, _b = view.box(rect.left, rect.bottom, rect.right, rect.top)
        else:
            left, right = ox, ox + 0.5 * size
        if right < -1 or left > view.width + 1 or baseline < -1 or baseline > view.height + size:
            continue  # outside the visible page: crop marks and the like

        char = chr(code)
        if 0xFB00 <= code <= 0xFB06:  # ligatures: "fi" must be searchable as two letters
            char = unicodedata.normalize("NFKC", char)
        rtl = unicodedata.bidirectional(char[0]) in ("R", "AL")

        if current is not None:
            gap = max(left - current.right, current.x - right)
            if (current.font == font and current.color == colour and abs(current.size - size) <= 0.25
                    and abs(current.baseline - baseline) <= 0.15 * size and -0.6 * size <= gap <= 0.6 * size):
                if gap > 0.18 * size or (pending_space and gap > 0.05 * size):
                    current.text += " "
                    current.offsets.append(current.right)
                current.text += char
                current.offsets += [left] * len(char)
                new_right = max(current.right, right)
                current.x = min(current.x, left)
                current.width = new_right - current.x
                current.rtl = current.rtl or rtl
                pending_space = False
                continue
        current = Item(char, left, baseline, max(0.0, right - left), size, font, colour, rtl, pending_space, [left] * len(char))
        items.append(current)
        pending_space = False
    return items, rotated


# ------------------------------------------------------------------------------------- pictures

_TRANSPOSE = {
    ((1, 0), (0, 1)): None,
    ((-1, 0), (0, 1)): PILImage.Transpose.FLIP_LEFT_RIGHT,
    ((1, 0), (0, -1)): PILImage.Transpose.FLIP_TOP_BOTTOM,
    ((-1, 0), (0, -1)): PILImage.Transpose.ROTATE_180,
    ((0, 1), (-1, 0)): PILImage.Transpose.ROTATE_270,
    ((0, -1), (1, 0)): PILImage.Transpose.ROTATE_90,
    ((0, 1), (1, 0)): PILImage.Transpose.TRANSPOSE,
    ((0, -1), (-1, 0)): PILImage.Transpose.TRANSVERSE,
}


def _turn(image, parent, view):
    """PDFium renders a picture by its own matrix. Add the turning its enclosing forms and the page do."""
    def outer(x, y):
        px, py = parent[0] * x + parent[2] * y, parent[1] * x + parent[3] * y
        # The page's rotation, in PDF space.
        return {90: (py, -px), 180: (-px, -py), 270: (-py, px)}.get(view.rotation, (px, py))

    def snap(vx, vy):
        if abs(vx) >= abs(vy):
            return (1 if vx >= 0 else -1), 0
        return 0, (1 if vy >= 0 else -1)

    ax, ay = outer(1, 0)     # where the picture's right goes (image rows run downwards)
    bx, by = outer(0, -1)    # where the picture's down goes
    op = _TRANSPOSE.get((snap(ax, -ay), snap(bx, -by)))
    return image if op is None else image.transpose(op)


def encode_picture(image, prefer_jpeg: bool) -> tuple[bytes, str]:
    if max(image.size) > MAX_IMAGE_SIDE:
        image.thumbnail((MAX_IMAGE_SIDE, MAX_IMAGE_SIDE), PILImage.Resampling.LANCZOS)
    if image.mode in ("RGBA", "LA"):
        if image.getchannel("A").getextrema()[0] == 255:
            image = image.convert("RGB" if image.mode == "RGBA" else "L")
    elif image.mode not in ("RGB", "L", "1"):
        image = image.convert("RGB")
    opaque = image.mode in ("RGB", "L")
    out = io.BytesIO()
    if prefer_jpeg and opaque:
        image.save(out, "JPEG", quality=90)
        return out.getvalue(), "jpeg"
    image.save(out, "PNG")
    if opaque and out.tell() > 1_500_000:  # a photo stored without compression loss
        out = io.BytesIO()
        image.save(out, "JPEG", quality=90)
        return out.getvalue(), "jpeg"
    return out.getvalue(), "png"


def _picture(obj, page, parent, total, view) -> Picture | None:
    left, top, right, bottom = view.box(0, 0, 1, 1, total)
    if right - left < 6 or bottom - top < 6 or right <= 0 or bottom <= 0 or left >= view.width or top >= view.height:
        return None
    try:
        wrapped = pdfium.PdfObject(obj, page=page)
        width, height = wrapped.get_px_size()
        if width * height > MAX_IMAGE_PIXELS:
            return None
        bitmap = wrapped.get_bitmap(render=True)
        image = _turn(bitmap.to_pil(), parent, view)
        data, ext = encode_picture(image, "DCTDecode" in wrapped.get_filters())
    except (pdfium.PdfiumError, ValueError, OSError):
        return None  # one damaged picture doesn't stop the rest
    return Picture(left, top, right - left, bottom - top, data, ext, hashlib.sha1(data).hexdigest()[:16])


# ------------------------------------------------------------------------------------- shapes

def _shape(obj, matrix, view) -> Shape | None:
    fill_mode, stroke_mode = ctypes.c_int(), ctypes.c_int()
    if not c.FPDFPath_GetDrawMode(obj, fill_mode, stroke_mode):
        return None
    fill = None
    if fill_mode.value:
        hexed, white, clear = _colour(c.FPDFPageObj_GetFillColor, obj)
        fill = None if white or clear else hexed
    stroked = False
    if stroke_mode.value:
        _hexed, white, clear = _colour(c.FPDFPageObj_GetStrokeColor, obj)
        stroked = not (white or clear)
    if fill is None and not stroked:
        return None  # a clipping path, or white on white

    shape = Shape(math.inf, math.inf, -math.inf, -math.inf, fill, stroked)
    px, py = ctypes.c_float(), ctypes.c_float()
    start = previous = None

    def line(a, b):
        if math.dist(a, b) < 1:
            return
        if abs(a[0] - b[0]) <= 0.6 or abs(a[1] - b[1]) <= 0.6:
            if stroked:
                shape.rules.append((min(a[0], b[0]), min(a[1], b[1]), max(a[0], b[0]), max(a[1], b[1])))
        else:
            shape.diagonal += 1

    for k in range(min(c.FPDFPath_CountSegments(obj), MAX_SEGMENTS)):
        segment = c.FPDFPath_GetPathSegment(obj, k)
        if not c.FPDFPathSegment_GetPoint(segment, px, py):
            continue
        point = view.point(*_apply(matrix, px.value, py.value))
        shape.x0, shape.y0 = min(shape.x0, point[0]), min(shape.y0, point[1])
        shape.x1, shape.y1 = max(shape.x1, point[0]), max(shape.y1, point[1])
        kind = c.FPDFPathSegment_GetType(segment)
        if kind == c.FPDF_SEGMENT_MOVETO:
            start = point
        elif kind == c.FPDF_SEGMENT_LINETO and previous is not None:
            line(previous, point)
        elif kind == c.FPDF_SEGMENT_BEZIERTO:
            shape.curved += 1
        previous = point
        if c.FPDFPathSegment_GetClose(segment) and start is not None:
            line(previous, start)
            previous = start
    if shape.x0 > shape.x1:
        return None
    # Many writers draw borders as very thin filled boxes rather than as lines.
    if fill and not stroked:
        w, h = shape.x1 - shape.x0, shape.y1 - shape.y0
        if h <= 2.5 and w > 4:
            y = (shape.y0 + shape.y1) / 2
            shape.rules = [(shape.x0, y, shape.x1, y)]
        elif w <= 2.5 and h > 4:
            x = (shape.x0 + shape.x1) / 2
            shape.rules = [(x, shape.y0, x, shape.y1)]
    return shape


# ------------------------------------------------------------------------------------- pages

def _objects(page, view, budget) -> tuple[list[Picture], list[Shape]]:
    pictures: list[Picture] = []
    shapes: list[Shape] = []

    def visit(obj, parent, depth):
        kind = c.FPDFPageObj_GetType(obj)
        if kind == c.FPDF_PAGEOBJ_FORM and depth < MAX_DEPTH:
            total = _mul(_matrix(obj), parent)
            for k in range(c.FPDFFormObj_CountObjects(obj)):
                visit(c.FPDFFormObj_GetObject(obj, k), total, depth + 1)
        elif kind == c.FPDF_PAGEOBJ_IMAGE and budget["images"] > 0:
            picture = _picture(obj, page, parent, _mul(_matrix(obj), parent), view)
            if picture:
                budget["images"] -= 1
                pictures.append(picture)
        elif kind == c.FPDF_PAGEOBJ_PATH and len(shapes) < MAX_SHAPES:
            shape = _shape(obj, _mul(_matrix(obj), parent), view)
            if shape:
                shapes.append(shape)

    for k in range(c.FPDFPage_CountObjects(page.raw)):
        visit(c.FPDFPage_GetObject(page.raw, k), _IDENTITY, 0)
    return pictures, shapes


def _upright(page, textpage):
    """The page's text, seen the way up that most of it reads. Some writers draw a landscape page as
    sideways text on an upright one, which would otherwise all be taken for watermarks."""
    view = View(page.get_bbox(), page.get_rotation())
    items, rotated = _text(textpage, view)
    if rotated > 40 and rotated > 2 * sum(len(i.text) for i in items):
        for turn in (90, 270, 180):
            turned = View(page.get_bbox(), page.get_rotation() + turn)
            other_items, other_rotated = _text(textpage, turned)
            if other_rotated < rotated / 2:
                return turned, other_items, other_rotated
    return view, items, rotated


def open_pdf(path):
    try:
        doc = pdfium.PdfDocument(str(path))
        if len(doc) > MAX_PAGES:
            raise PdfError(f"more than {MAX_PAGES} pages")
    except pdfium.PdfiumError as err:
        if "password" in str(err).lower():
            raise PasswordRequired("password required") from err
        raise PdfError("damaged or not a PDF") from err
    return doc


def extract(doc) -> tuple[list[Page], str | None]:
    """Every page's content, and the document's title if it has one."""
    # Values typed into a form are drawn over the page, not part of it, until they're flattened in.
    has_form = doc.get_formtype() != c.FORMTYPE_NONE
    if has_form:
        doc.init_forms()
    budget = {"images": MAX_IMAGES}
    chars = 0
    pages: list[Page] = []
    for n in range(len(doc)):
        page = doc[n]
        if has_form:
            page.flatten()
            page = doc[n]
        textpage = page.get_textpage()
        chars += c.FPDFText_CountChars(textpage.raw)
        if chars > MAX_CHARS:
            raise PdfError("too much text")
        view, items, rotated = _upright(page, textpage.raw)
        pictures, shapes = _objects(page, view, budget)
        pages.append(Page(view.width, view.height, items, pictures, shapes, rotated))
        textpage.close()
        page.close()
    try:
        title = (doc.get_metadata_dict().get("Title") or "").strip()[:200] or None
    except pdfium.PdfiumError:
        title = None
    return pages, title


def render_region(doc, number: int, box: tuple[float, float, float, float], width: float) -> tuple[bytes, str]:
    """A piece of a page as a picture, for drawings that have no Word equivalent."""
    page = doc[number]
    scale = min(200 / 72, 4000 / max(width, 1))
    image = page.render(scale=scale).to_pil()
    page.close()
    x0, y0, x1, y1 = box
    crop = image.crop((max(0, int(x0 * scale)), max(0, int(y0 * scale)),
                       min(image.width, math.ceil(x1 * scale)), min(image.height, math.ceil(y1 * scale))))
    return encode_picture(crop, False)
