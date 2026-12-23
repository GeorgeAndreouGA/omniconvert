"""PDF to Word: the result is ordinary flowing text that any editor can work with."""

import hashlib
import re
import subprocess
import sys
import zipfile
from pathlib import Path
from xml.dom import minidom

import pytest

pytest.importorskip("pypdfium2")
pytest.importorskip("PIL")

from worker.engines.base import Step  # noqa: E402
from worker.engines.documents import PdfReflow  # noqa: E402
from worker.pdfword import NothingToConvert, convert  # noqa: E402
from worker.pdfword.extract import PasswordRequired  # noqa: E402

TOOL = Path(__file__).resolve().parents[2] / "worker" / "tools" / "pdf_to_word.py"
HEIGHT = 842


# ------------------------------------------------------------------------------ small PDFs

def text(x, baseline, words, size=11, bold=False):
    escaped = words.replace("\\", "\\\\").replace("(", "\\(").replace(")", "\\)")
    return f"BT /F{2 if bold else 1} {size} Tf 1 0 0 1 {x} {HEIGHT - baseline} Tm ({escaped}) Tj ET\n"


def line(x0, y0, x1, y1):
    return f"0.8 w {x0} {HEIGHT - y0} m {x1} {HEIGHT - y1} l S\n"


def picture(x, top, width, height):
    return f"q {width} 0 0 {height} {x} {HEIGHT - top - height} cm /Im Do Q\n"


def make_pdf(path, pages, trailer=""):
    pixels = bytes([200, 40, 40, 40, 200, 40, 40, 40, 200, 200, 200, 40])
    kids = " ".join(f"{6 + 2 * n} 0 R" for n in range(len(pages)))
    objects = [
        b"<< /Type /Catalog /Pages 2 0 R >>",
        f"<< /Type /Pages /Kids [{kids}] /Count {len(pages)} >>".encode(),
        b"<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica /Encoding /WinAnsiEncoding >>",
        b"<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica-Bold /Encoding /WinAnsiEncoding >>",
        b"<< /Type /XObject /Subtype /Image /Width 2 /Height 2 /ColorSpace /DeviceRGB /BitsPerComponent 8 "
        b"/Length 12 >>\nstream\n" + pixels + b"\nendstream",
    ]
    for n, content in enumerate(pages):
        stream = content.encode("latin-1")
        objects.append(f"<< /Type /Page /Parent 2 0 R /MediaBox [0 0 595 {HEIGHT}] /Contents {7 + 2 * n} 0 R "
                       "/Resources << /Font << /F1 3 0 R /F2 4 0 R >> /XObject << /Im 5 0 R >> >> >>".encode())
        objects.append(f"<< /Length {len(stream)} >>\nstream\n".encode() + stream + b"\nendstream")
    out, offsets = bytearray(b"%PDF-1.6\n"), []
    for number, body in enumerate(objects, 1):
        offsets.append(len(out))
        out += f"{number} 0 obj\n".encode() + body + b"\nendobj\n"
    table = len(out)
    out += f"xref\n0 {len(objects) + 1}\n0000000000 65535 f \n".encode()
    out += b"".join(f"{offset:010d} 00000 n \n".encode() for offset in offsets)
    out += f"trailer\n<< /Size {len(objects) + 1} /Root 1 0 R {trailer} >>\nstartxref\n{table}\n%%EOF\n".encode()
    path.write_bytes(out)
    return path


def locked(path):
    """A PDF that needs a password to open (standard security handler, revision 2)."""
    pad = bytes.fromhex("28BF4E5E4E758A4164004E56FFFA01082E2E00B6D0683E802F0CA9FE6453697A")

    def rc4(key, data):
        state, j = list(range(256)), 0
        for i in range(256):
            j = (j + state[i] + key[i % len(key)]) % 256
            state[i], state[j] = state[j], state[i]
        out, i, j = bytearray(), 0, 0
        for byte in data:
            i = (i + 1) % 256
            j = (j + state[i]) % 256
            state[i], state[j] = state[j], state[i]
            out.append(byte ^ state[(state[i] + state[j]) % 256])
        return bytes(out)

    user, ident = (b"secret" + pad)[:32], b"0123456789abcdef"
    owner = rc4(hashlib.md5(user).digest()[:5], user)
    key = hashlib.md5(user + owner + (-4).to_bytes(4, "little", signed=True) + ident).digest()[:5]
    crypt = (f"/Encrypt << /Filter /Standard /V 1 /R 2 /P -4 /O <{owner.hex()}> /U <{rc4(key, pad).hex()}> >> "
             f"/ID [<{ident.hex()}> <{ident.hex()}>]")
    return make_pdf(path, [text(72, 72, "hidden")], trailer=crypt)


# --------------------------------------------------------------------------------- reading

def converted(tmp_path, *pages):
    target = tmp_path / "out.docx"
    convert(make_pdf(tmp_path / "in.pdf", list(pages)), target)
    with zipfile.ZipFile(target) as docx:
        parts = {name: docx.read(name) for name in docx.namelist()}
    for name, data in parts.items():
        if name.endswith((".xml", ".rels")):
            minidom.parseString(data)  # well formed
    return {name: data.decode("utf-8") if name.endswith((".xml", ".rels")) else data for name, data in parts.items()}


def paragraphs(xml):
    """(text, properties) of every paragraph."""
    found = []
    for body in re.findall(r"<w:p>(.*?)</w:p>", xml, re.S):
        properties = re.search(r"<w:pPr>(.*?)</w:pPr>", body, re.S)
        found.append(("".join(re.findall(r"<w:t(?: [^>]*)?>([^<]*)</w:t>", body)), properties[1] if properties else ""))
    return found


PROSE = [
    "The harbour survey was carried out over the whole of the past year and",
    "covered every berth, channel and mooring that the board had asked about,",
    "including the two that were added late in the spring.",
]


def prose(top):
    return "".join(text(72, top + 14 * k, words) for k, words in enumerate(PROSE))


# ----------------------------------------------------------------------------------- tests

def test_text_flows_in_ordinary_paragraphs_with_no_floating_boxes(tmp_path):
    parts = converted(tmp_path, text(72, 80, "Harbour survey", 22, bold=True) + prose(120) + prose(190) + prose(260))
    body = parts["word/document.xml"]
    for marking in ("wp:anchor", "txbxContent", "w:framePr", "wps:wsp", "v:textbox"):
        assert marking not in body
    texts = paragraphs(body)
    assert [t for t, _ in texts if t] == ["Harbour survey"] + [" ".join(PROSE)] * 3
    assert "Heading1" in texts[0][1]


def test_numbered_and_bulleted_lines_become_real_lists(tmp_path):
    page = prose(80) + "".join(text(90, 150 + 16 * k, f"{k + 1}. Step number {k + 1}") for k in range(3))
    items = [(t, p) for t, p in paragraphs(converted(tmp_path, page)["word/document.xml"]) if "w:numPr" in p]
    assert [t for t, _ in items] == ["Step number 1", "Step number 2", "Step number 3"]


def test_ruled_grid_becomes_a_table(tmp_path):
    xs, ys = (72, 200, 320, 440), (200, 224, 248, 272)
    page = prose(80)
    page += "".join(line(xs[0], y, xs[-1], y) for y in ys) + "".join(line(x, ys[0], x, ys[-1]) for x in xs)
    page += "".join(text(x + 6, y + 16, f"r{r}c{c}") for r, y in enumerate(ys[:-1]) for c, x in enumerate(xs[:-1]))
    body = converted(tmp_path, page)["word/document.xml"]
    assert body.count("<w:tbl>") == 1 and body.count("<w:tr>") == 3 and body.count("<w:tc>") == 9
    cells = re.findall(r"<w:tc>(.*?)</w:tc>", body, re.S)
    assert ["".join(t for t, _ in paragraphs(c)) for c in cells[:4]] == ["r0c0", "r0c1", "r0c2", "r1c0"]


def test_values_lined_up_without_ruling_become_a_borderless_table(tmp_path):
    rows = [("Item", "Qty", "Price"), ("Rope", "4", "12.50"), ("Buoy", "2", "80.00"), ("Chain", "9", "7.25")]
    page = "".join(text(x, 80 + 15 * r, value) for r, row in enumerate(rows) for x, value in zip((72, 220, 340), row))
    body = converted(tmp_path, page)["word/document.xml"]
    assert body.count("<w:tr>") == 4 and body.count("<w:tc>") == 12
    assert "FFFFFF" in body


def test_repeated_lines_become_header_and_footer_with_page_numbers(tmp_path):
    pages = [text(72, 40, "Harbour Board annual survey", 9) + prose(90) + prose(160)
             + text(280, 810, f"Page {n} of 3", 9) for n in (1, 2, 3)]
    parts = converted(tmp_path, *pages)
    headers = "".join(data for name, data in parts.items() if name.startswith("word/header"))
    footers = "".join(data for name, data in parts.items() if name.startswith("word/footer"))
    assert "Harbour Board annual survey" in "".join(t for t, _ in paragraphs(headers))
    assert "PAGE" in footers and "NUMPAGES" in footers
    assert "Harbour Board annual survey" not in parts["word/document.xml"]


def test_picture_is_kept_in_line_with_the_text(tmp_path):
    parts = converted(tmp_path, prose(80) + picture(72, 140, 200, 120) + prose(290))
    assert "<wp:inline" in parts["word/document.xml"] and "wp:anchor" not in parts["word/document.xml"]
    assert any(name.startswith("word/media/") for name in parts)


def test_line_art_alone_is_kept_as_a_picture(tmp_path):
    parts = converted(tmp_path, line(100, 100, 300, 220) + line(100, 220, 300, 100))
    assert "<wp:inline" in parts["word/document.xml"]
    assert any(name.startswith("word/media/") for name in parts)


def test_empty_and_locked_files_are_reported(tmp_path):
    with pytest.raises(NothingToConvert):
        convert(make_pdf(tmp_path / "blank.pdf", [""]), tmp_path / "a.docx")
    with pytest.raises(PasswordRequired):
        convert(locked(tmp_path / "locked.pdf"), tmp_path / "b.docx")


def test_tool_reports_why_it_stopped(tmp_path):
    def run(source):
        return subprocess.run([sys.executable, "-I", str(TOOL), str(source), str(tmp_path / "out.docx")],
                              capture_output=True, text=True, timeout=120, check=False)

    assert run(make_pdf(tmp_path / "blank.pdf", [""])).returncode == 79
    refused = run(locked(tmp_path / "locked.pdf"))
    assert refused.returncode == 1 and "password" in refused.stderr
    assert run(make_pdf(tmp_path / "fine.pdf", [prose(80)])).returncode == 0


def test_engine_goes_through_word_for_the_other_formats(tmp_path):
    def step(target):
        return Step(src=tmp_path / "input.pdf", src_fmt="pdf", dst_fmt=target, src_ext="pdf", out_ext=target,
                    out=tmp_path / "out", work=tmp_path, home=tmp_path, tmp=tmp_path, threads=1, max_bytes=1 << 20)

    engine = PdfReflow()
    [only] = engine.commands(step("docx"))
    assert only[-1] == str(tmp_path / "out" / "output.docx")
    first, second = engine.commands(step("odt"))
    assert first[-1] == str(tmp_path / "output.docx")
    assert second[0] == "soffice" and second[-1] == first[-1]
