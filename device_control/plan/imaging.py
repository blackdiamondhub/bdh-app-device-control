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
The result is at most MAX_OUTPUT_SIDE px on its longer side and at most
MAX_STORED_BYTES (1.5 MB), with no metadata: a PNG that would be bigger is
stored as a JPEG, and a JPEG steps down in quality and then in size. Ten
floors' photos plus the largest plan therefore always fit in a plan
download that imports again. The editor shrinks photos to 2048 px before
uploading.
"""

import io

MAX_UPLOAD_BYTES = 8 * 1024 * 1024
MAX_JPEG_SIDE = 8000
MAX_JPEG_PIXELS = 40_000_000
MAX_PNG_PIXELS = 4_200_000
MAX_DECODE_PIXELS = 4_200_000
MAX_OUTPUT_SIDE = 2048
MAX_STORED_BYTES = 1536 * 1024
JPEG_QUALITY = 85
JPEG_QUALITIES = (JPEG_QUALITY, 75, 60, 45)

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
        data, ctype = _encode_within(im, fmt, Image)
    except MediaError:
        raise
    except Exception:  # noqa: BLE001 - truncated or corrupt data
        raise MediaError(BAD_PHOTO)
    return data, ctype, im.size[0], im.size[1]


def _flatten(im, Image):
    if im.mode == "RGB":
        return im
    if im.mode in ("RGBA", "LA", "P"):
        im = im.convert("RGBA")
        bg = Image.new("RGB", im.size, (255, 255, 255))
        bg.paste(im, mask=im.getchannel("A"))
        return bg
    return im.convert("RGB")


class _TooBig(Exception):
    pass


class _CappedBuffer(io.BytesIO):
    """Stops an encode as soon as it passes MAX_STORED_BYTES, so a photo
    that would be too big never sits in memory at full encoded size."""

    def write(self, b):
        if self.tell() + len(b) > MAX_STORED_BYTES:
            raise _TooBig()
        return super().write(b)


def _strip(im):
    """Drop everything but the pixels: EXIF, ICC profiles, XMP, comments and
    PNG text chunks. A palette PNG keeps its transparency entry."""
    keep = {"transparency": im.info["transparency"]} if "transparency" in im.info else {}
    im.info = keep
    return im


# Passed on every save, so nothing is carried over from the source even by
# Pillow versions that copy ``im.info`` into the output.
NO_METADATA = {"icc_profile": None, "exif": b""}


def _try_save(im, *args, **kw):
    out = _CappedBuffer()
    _strip(im)
    try:
        im.save(out, *args, **NO_METADATA, **kw)
    except _TooBig:
        return None
    return out.getvalue()


def _encode_within(im, fmt, Image):
    """Encode ``im`` in at most MAX_STORED_BYTES, so ten floors' photos
    always fit in a plan download that imports again. A PNG that is too big
    becomes a JPEG; a JPEG steps down in quality, then in size."""
    if fmt == "PNG":
        data = _try_save(im, "PNG")
        if data is not None:
            return data, "image/png"
    im = _flatten(im, Image)
    while True:
        for q in JPEG_QUALITIES:
            data = _try_save(im, "JPEG", quality=q)
            if data is not None:
                return data, "image/jpeg"
        w, h = im.size
        if max(w, h) <= 256:
            raise MediaError(BAD_PHOTO)
        im = im.resize((max(1, w * 3 // 4), max(1, h * 3 // 4)), Image.Resampling.LANCZOS)
