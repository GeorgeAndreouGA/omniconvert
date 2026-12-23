"""Turns a text file into the plain UTF-8 the converters expect. Runs inside the sandbox.

Run as:  normalize_text.py <source> <target> <format>

FFmpeg, pandoc and pandas only read UTF-8, but a lot of real files aren't: Greek subtitles and Excel
exports are usually Windows-1253, and some are UTF-16 or start with a byte order mark. A CSV from a
Greek or German Excel also separates its columns with semicolons, which would otherwise be read as
one column, or split at the decimal commas.

A file that needs no change is linked, not copied, so it takes no extra memory. The formats that just
wrap a file (ZIP, base64 and so on) are never given this: they keep the original bytes.
"""

import codecs
import csv
import os
import re
import sys

CHUNK = 1024 * 1024
BOMS = (
    (codecs.BOM_UTF32_LE, "utf-32"), (codecs.BOM_UTF32_BE, "utf-32"), (codecs.BOM_UTF8, "utf-8-sig"),
    (codecs.BOM_UTF16_LE, "utf-16"), (codecs.BOM_UTF16_BE, "utf-16"),
)
DECLARED = re.compile(rb"""(<meta[^>]{0,200}?charset\s*=\s*["']?)([A-Za-z0-9_.:-]+)""", re.I)
# Browsers read these names as Windows-1252, and pages that declare them expect that.
HTML_ALIASES = {"iso-8859-1": "cp1252", "latin1": "cp1252", "latin-1": "cp1252", "us-ascii": "cp1252", "ascii": "cp1252"}
DELIMITERS = (",", ";", "\t", "|")
SAMPLE = 64 * 1024


def is_utf8(path):
    decoder = codecs.getincrementaldecoder("utf-8")()
    try:
        with open(path, "rb") as fh:
            while chunk := fh.read(CHUNK):
                decoder.decode(chunk)
            decoder.decode(b"", final=True)
    except UnicodeDecodeError:
        return False
    return True


def guess_single_byte(data):
    """Which Windows code page non-UTF-8 text is most likely in: Greek, Cyrillic or Western.

    Greek and Cyrillic words are made entirely of high bytes, while accented Western words are mostly
    plain ASCII letters with the odd high byte among them.
    """
    words = [w for w in re.findall(rb"[A-Za-z\x80-\xff]+", data) if any(b >= 0xC0 for b in w)]
    native = [w for w in words if len(w) > 1 and sum(b >= 0x80 for b in w) >= 0.8 * len(w)]
    if not words or len(native) <= 0.5 * len(words):
        return "cp1252"
    high = [b for w in native for b in w if b >= 0xC0]
    # 0xE0 is Russian's commonest letter and a very rare one in Greek. 0xFF isn't Greek at all.
    if high.count(0xE0) > 0.03 * len(high) or 0xFF in high:
        return "cp1251"
    # The older Greek standard differs where it matters most: a capital alpha with an accent.
    if re.search(rb"(?<![A-Za-z\x80-\xff])\xb6[\xc0-\xfe]", data) and 0xA2 not in data:
        return "iso-8859-7"
    return "cp1253"


def detect(path):
    """The file's encoding, or None for something that isn't text after all."""
    with open(path, "rb") as fh:
        head = fh.read(CHUNK)
    for bom, name in BOMS:
        if head.startswith(bom):
            return name
    if b"\0" in head:
        # UTF-16 without a mark: for Latin or Greek text every other byte is nearly constant.
        even, odd = head[0:SAMPLE:2], head[1:SAMPLE:2]
        if odd.count(0) + odd.count(3) > 0.7 * len(odd):
            return "utf-16-le"
        if even.count(0) + even.count(3) > 0.7 * len(even):
            return "utf-16-be"
        return None
    if is_utf8(path):
        return "utf-8"
    # Look where the high bytes are, which may be far into the file.
    with open(path, "rb") as fh:
        while chunk := fh.read(CHUNK):
            if not chunk.isascii():
                return guess_single_byte(chunk)
    return "utf-8"


def declared_charset(path):
    with open(path, "rb") as fh:
        found = DECLARED.search(fh.read(4096))
    if not found:
        return None
    name = found.group(2).decode("ascii").lower()
    name = HTML_ALIASES.get(name, name)
    try:
        return codecs.lookup(name).name
    except LookupError:
        return None


def delimiter_of(text):
    """The column separator of a CSV, judged by which one splits its first lines evenly."""
    lines = text.splitlines(keepends=True)
    if len(text) >= SAMPLE and len(lines) > 1:
        lines = lines[:-1]  # cut off mid-line
    best, best_score = ",", (0.0, 0)
    for candidate in DELIMITERS:
        try:
            rows = [row for row in csv.reader(lines[:100], delimiter=candidate) if row]
        except csv.Error:
            continue
        if not rows or len(rows[0]) < 2:
            continue
        width = len(rows[0])
        score = (sum(len(row) == width for row in rows) / len(rows), width)
        if score > best_score:
            best, best_score = candidate, score
    return best


def rewrite_csv(path, target, encoding):
    """Comma-separated UTF-8, with every value exactly as it was."""
    csv.field_size_limit(1 << 30)
    with open(path, encoding=encoding, errors="replace", newline="") as fh:
        sample = fh.read(SAMPLE)
    # Excel's own hint, on a line of its own.
    hint = re.match(r"sep=(.)\r?\n", sample)
    delimiter = hint.group(1) if hint else delimiter_of(sample)
    if delimiter == "," and not hint:
        return False
    with open(path, encoding=encoding, errors="replace", newline="") as fh, open(target, "w", encoding="utf-8", newline="") as out:
        if hint:
            fh.readline()
        csv.writer(out, lineterminator="\n").writerows(csv.reader(fh, delimiter=delimiter))
    return True


def rewrite_text(path, target, encoding):
    with open(path, encoding=encoding, errors="replace", newline="") as fh, open(target, "w", encoding="utf-8", newline="") as out:
        while chunk := fh.read(CHUNK):
            out.write(chunk)


def rewrite_html(path, target, encoding):
    """As UTF-8, and saying so: otherwise the page's own declaration would now be wrong."""
    with open(path, "rb") as fh:
        text = fh.read().decode(encoding, "replace").encode("utf-8")
    head = DECLARED.sub(lambda m: m.group(1) + b"utf-8", text[:8192])
    if not DECLARED.search(head):
        head = b'<meta charset="utf-8">\n' + head
    with open(target, "wb") as out:
        out.write(head + text[8192:])


def main():
    source, target, fmt = sys.argv[1:4]
    encoding = detect(source)
    if fmt == "html" and encoding in ("utf-8", "cp1252", "cp1251", "cp1253", "iso-8859-7"):
        declared = declared_charset(source)
        if declared and declared != "utf-8" and encoding != "utf-8":
            encoding = declared
    if encoding is not None:
        if fmt == "csv" and rewrite_csv(source, target, encoding):
            return
        if encoding != "utf-8":
            (rewrite_html if fmt == "html" else rewrite_text)(source, target, encoding)
            return
    os.symlink(os.path.realpath(source), target)


if __name__ == "__main__":
    main()
