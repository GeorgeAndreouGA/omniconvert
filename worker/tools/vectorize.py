"""Trace a bitmap into an SVG with VTracer. Runs inside the sandbox."""

import os
import sys

import vtracer
from PIL import Image, ImageOps


def main():
    source, output = sys.argv[1:3]
    with Image.open(source) as image:
        # VTracer ignores the orientation tag, so a phone photo would be traced lying on its side.
        if image.getexif().get(0x0112, 1) != 1:
            upright = f"{output}.upright.png"
            ImageOps.exif_transpose(image).convert("RGBA").save(upright)
            source = upright
    vtracer.convert_image_to_svg_py(source, output)
    if source.endswith(".upright.png"):
        os.unlink(source)


main()
