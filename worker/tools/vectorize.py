"""Trace a bitmap into an SVG with VTracer. Runs inside the sandbox."""

import os
import sys

import vtracer
from PIL import Image, ImageOps


# Tracing takes minutes and a gigabyte of memory at a phone photo's full size, so bigger pictures are
# traced smaller. The drawing keeps the original size, and being vectors it scales cleanly.
LARGEST = 2048


def upright_png(image, path):
    """Save the picture as VTracer can read it: a plain PNG, the right way up and not too large."""
    image = ImageOps.exif_transpose(image)
    size = image.size
    if image.mode.startswith("I"):  # 16 bits a channel, which would otherwise turn white
        image = image.convert("I").point(lambda value: value * (1 / 256)).convert("L")
    elif image.mode == "CMYK":
        image = image.convert("RGB")
    image = image.convert("RGBA")
    image.thumbnail((LARGEST, LARGEST))
    image.save(path)
    return size, image.size


def full_size(path, size, traced):
    with open(path, encoding="utf-8") as file:
        svg = file.read()
    svg = svg.replace(f'width="{traced[0]}" height="{traced[1]}"',
                      f'width="{size[0]}" height="{size[1]}" viewBox="0 0 {traced[0]} {traced[1]}"', 1)
    with open(path, "w", encoding="utf-8") as file:
        file.write(svg)


def main():
    source, output = sys.argv[1:3]
    plain = sizes = None
    with Image.open(source) as image:
        # VTracer ignores the orientation tag, so a phone photo would be traced lying on its side,
        # and it can't open some kinds of TIFF at all.
        if image.format not in ("PNG", "JPEG") or image.getexif().get(0x0112, 1) != 1 or max(image.size) > LARGEST:
            plain = f"{output}.plain.png"
            sizes = upright_png(image, plain)
    vtracer.convert_image_to_svg_py(plain or source, output)
    if plain:
        os.unlink(plain)
        if sizes[0] != sizes[1]:
            full_size(output, *sizes)


main()
