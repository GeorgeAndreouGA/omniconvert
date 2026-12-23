"""Base64, a hex dump, or the readable strings from any file. Runs inside the sandbox."""

import base64
import re
import sys

CHUNK_B64 = 57 * 1024     # a multiple of 3, so chunks join into one valid stream
CHUNK = 1024 * 1024
STRING = re.compile(rb"[\x20-\x7e\t]{6,}")
PRINTABLE = bytes(range(0x20, 0x7F)) + b"\t"


def to_base64(src, out):
    while chunk := src.read(CHUNK_B64):
        encoded = base64.encodebytes(chunk)
        out.write(encoded)


def to_hex(src, out):
    offset = 0
    while line := src.read(16):
        parts = " ".join(f"{b:02x}" for b in line)
        text = "".join(chr(b) if 0x20 <= b < 0x7f else "." for b in line)
        out.write(f"{offset:08x}  {parts:<47}  {text}\n".encode("ascii"))
        offset += len(line)


def to_strings(src, out):
    found = open_run = False  # open_run: a long string is partly written, and may go on
    tail = b""
    while chunk := src.read(CHUNK):
        data = tail + chunk
        # What's printable at the very end may continue in the next chunk.
        cut = len(data.rstrip(PRINTABLE))
        head, tail = data[:cut], data[cut:]
        if open_run and head:
            lead = len(head) - len(head.lstrip(PRINTABLE))
            out.write(head[:lead] + b"\n")
            head = head[lead:]
            open_run = False
        for match in STRING.finditer(head):
            out.write(match.group() + b"\n")
            found = True
        # A very long one is written as it arrives, so it's neither cut short nor held in memory.
        if open_run or len(tail) >= CHUNK:
            out.write(tail)
            found = open_run = True
            tail = b""
    if open_run:
        out.write(tail + b"\n")
    elif len(tail) >= 6:
        out.write(tail + b"\n")
        found = True
    if not found:
        sys.exit(79)


def main():
    source, output, mode = sys.argv[1:4]
    worker = {"b64": to_base64, "hex": to_hex, "strings": to_strings}[mode]
    with open(source, "rb") as src, open(output, "wb") as out:
        worker(src, out)


main()
