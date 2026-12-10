"""Decode and re-encode tracing photos within the app's memory budget.

No Django here, so the memory tests can run this module on its own.

The app runs in 96 MB and sits at about 66 MB with the editor open, so a
photo may add only about 20 MB while it is decoded and re-encoded
(measured in the real runtime image).

- JPEG: at most 8000 px a side and 40 MP. Decoded with ``draft()``, which
  lets libjpeg scale by 1/2, 1/4 or 1/8 while decoding; the scale is the
  smallest that keeps the decoded image within MAX_DECODE_PIXELS.
- PNG: at most MAX_PNG_PIXELS. PNG can't be decoded at reduced size, so the
  whole image is in memory once.
- No full-size copies: EXIF rotation is applied in place, and the JPEG
  encoder runs without ``optimize`` (which holds every DCT coefficient).

Both limits are checked from the header, before any pixels are decoded.
The result is at most MAX_OUTPUT_SIDE px on its longer side, with no
metadata. The editor shrinks photos to that size before uploading.
"""

import io

MAX_UPLOAD_BYTES = 8 * 1024 * 1024
MAX_JPEG_SIDE = 8000
MAX_JPEG_PIXELS = 40_000_000
MAX_PNG_PIXELS = 4_200_000
MAX_DECODE_PIXELS = 4_200_000
MAX_OUTPUT_SIDE = 2048
JPEG_QUALITY = 85

BAD_PHOTO = "Use a JPEG or PNG under 8 MB"


class MediaError(ValueError):
    """The photo was refused; ``str()`` is the message for the admin."""


def _pillow():
    from PIL import Image, ImageOps

    # Belt and braces: Pillow refuses anything bigger than our largest limit.
    Image.MAX_IMAGE_PIXELS = MAX_JPEG_PIXELS
    return Image, ImageOps


def check_header(fileobj):
    """Open lazily (header only) and apply the size limits. Returns the
    image, not yet decoded."""
    Image, _ = _pillow()
    try:
        im = Image.open(fileobj, formats=("JPEG", "PNG"))
    except Exception:  # noqa: BLE001 - anything Pillow can't open is refused
        raise MediaError(BAD_PHOTO)
    w, h = im.size
    if w < 1 or h < 1:
        raise MediaError(BAD_PHOTO)
    if im.format == "JPEG":
        if w > MAX_JPEG_SIDE or h > MAX_JPEG_SIDE or w * h > MAX_JPEG_PIXELS:
            raise MediaError("That photo is too large. " + BAD_PHOTO)
    elif im.format == "PNG":
        if w * h > MAX_PNG_PIXELS:
            raise MediaError("That PNG is too large. " + BAD_PHOTO)
    else:
        raise MediaError(BAD_PHOTO)
    return im


def decode_scale(w, h):
    """The smallest JPEG decode scale (1, 2, 4 or 8) that keeps the decoded
    image within MAX_DECODE_PIXELS."""
    for s in (1, 2, 4, 8):
        if -(-w // s) * -(-h // s) <= MAX_DECODE_PIXELS:
            return s
    return 8


def reencode(fileobj):
    """Return ``(bytes, content_type, width, height)`` of the re-encoded photo."""
    Image, ImageOps = _pillow()
    im = check_header(fileobj)
    fmt = im.format
    try:
        if fmt == "JPEG":
            # Let libjpeg drop resolution while decoding.
            w, h = im.size
            s = decode_scale(w, h)
            if s > 1:
                im.draft("RGB", (w // s, h // s))
        im.load()
        try:
            ImageOps.exif_transpose(im, in_place=True)
        except Exception:  # noqa: BLE001 - a broken EXIF block isn't fatal
            pass
        if fmt == "PNG" and im.mode not in ("RGB", "RGBA", "L", "LA", "P"):
            im = im.convert("RGBA")
        # reducing_gap lets Pillow shrink by whole factors first, which
        # keeps the intermediate copies small.
        im.thumbnail((MAX_OUTPUT_SIDE, MAX_OUTPUT_SIDE), Image.Resampling.LANCZOS,
                     reducing_gap=2.0)
        out = io.BytesIO()
        if fmt == "JPEG":
            if im.mode != "RGB":
                im = im.convert("RGB")
            im.save(out, "JPEG", quality=JPEG_QUALITY)
            ctype = "image/jpeg"
        else:
            im.save(out, "PNG")
            ctype = "image/png"
    except MediaError:
        raise
    except Exception:  # noqa: BLE001 - truncated or corrupt data
        raise MediaError(BAD_PHOTO)
    return out.getvalue(), ctype, im.size[0], im.size[1]
