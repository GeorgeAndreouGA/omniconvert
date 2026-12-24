"""Sound to WAV, AIFF or AU at the depth it already has. Runs inside the sandbox.

Run as:  pcm_convert.py <format whitelist> <source> <target> <threads>

ffmpeg writes 16-bit PCM unless told otherwise, which silently throws away part of a 24-bit recording.
"""

import json
import os
import subprocess
import sys


def depth(source, guard):
    """"s16", "s24", "s32" or "f32": the smallest PCM that holds everything in the file."""
    out = subprocess.run(["ffprobe", "-v", "error", *guard, "-select_streams", "a:0", "-show_entries",
                          "stream=codec_name,sample_fmt,bits_per_raw_sample,bits_per_sample", "-of", "json", f"file:{source}"],
                         capture_output=True, timeout=120, check=False, stdin=subprocess.DEVNULL).stdout
    try:
        stream = json.loads(out)["streams"][0]
    except (ValueError, KeyError, IndexError):
        return "s16"  # no sound stream to ask about, and ffmpeg will say so
    codec = str(stream.get("codec_name", ""))
    sample = str(stream.get("sample_fmt", ""))
    bits = int(stream.get("bits_per_raw_sample") or stream.get("bits_per_sample") or 0)
    # Lossy codecs decode to floating point whatever went in, so there's no depth to keep.
    lossless = codec.startswith(("pcm_", "flac", "alac", "wavpack", "tta", "ape", "mlp", "truehd"))
    if not lossless:
        return "s16"
    if sample.startswith(("flt", "dbl")):
        return "f32"
    if bits > 24:
        return "s32"
    if bits > 16 or (sample.startswith("s32") and not bits):
        return "s24"
    return "s16"


def main():
    whitelist, source, target, threads = sys.argv[1:5]
    guard = ["-protocol_whitelist", "file,pipe", "-format_whitelist", whitelist]
    kind = os.path.splitext(target)[1].lower()
    # WAV holds little-endian samples; AIFF and AU big-endian. AU has floats, AIFF writes them as AIFF-C.
    order = "le" if kind == ".wav" else "be"
    codec = f"pcm_{depth(source, guard)}{order}"
    os.execvp("ffmpeg", ["ffmpeg", "-nostdin", "-hide_banner", "-loglevel", "error", *guard, "-i", f"file:{source}",
                         "-vn", "-c:a", codec, "-threads", threads, "-y", target])


main()
