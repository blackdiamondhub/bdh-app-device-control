"""Decode and re-encode tracing photos within the app's memory budget.

No Django here, so the memory tests can run this module on its own.

- JPEG: at most 8000 px a side and 40 MP. Decoded with ``draft()``, which
  lets libjpeg scale by 1/2, 1/4 or 1/8 while decoding.
- PNG: at most 8 MP. PNG can't be decoded at reduced size, so the whole
  image is in memory once.

Both limits are checked from the header, before any pixels are decoded.
The result is at most 3000 px on its longer side, with no metadata.
"""

import io

MAX_UPLOAD_BYTES = 8 * 1024 * 1024
MAX_JPEG_SIDE = 8000
MAX_JPEG_PIXELS = 40_000_000
MAX_PNG_PIXELS = 8_000_000
MAX_OUTPUT_SIDE = 3000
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


def reencode(fileobj):
    """Return ``(bytes, content_type, width, height)`` of the re-encoded photo."""
    Image, ImageOps = _pillow()
    im = check_header(fileobj)
    fmt = im.format
    try:
        if fmt == "JPEG":
            # Let libjpeg drop resolution while decoding; the result is
            # still at least MAX_OUTPUT_SIDE on its longer side.
            im.draft("RGB", (MAX_OUTPUT_SIDE, MAX_OUTPUT_SIDE))
        im.load()
        try:
            im = ImageOps.exif_transpose(im)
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
            im.save(out, "JPEG", quality=JPEG_QUALITY, optimize=True)
            ctype = "image/jpeg"
        else:
            im.save(out, "PNG")
            ctype = "image/png"
    except MediaError:
        raise
    except Exception:  # noqa: BLE001 - truncated or corrupt data
        raise MediaError(BAD_PHOTO)
    return out.getvalue(), ctype, im.size[0], im.size[1]
