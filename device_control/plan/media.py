"""Tracing photos for the floor plan editor.

Photos live in ``<data dir>/plan_media/<uuid>.(jpg|png)``, are served only
to admins and are never shown to guests. Every upload goes through
:func:`imaging.reencode` (header limits first, then a reduced-size decode
and a re-encode), so what is stored is always our own encoding.

The upload body is limited to 8 MB, checked against Content-Length and
against the bytes actually read. All stored photos together are limited
to 200 MB.
"""

import logging
import os
import tempfile
import uuid
from datetime import timedelta

from django.conf import settings
from django.utils import timezone

from ..models import PlanMedia
from .imaging import BAD_PHOTO, MAX_UPLOAD_BYTES, MediaError, reencode  # noqa: F401

logger = logging.getLogger(__name__)

MAX_TOTAL_BYTES = 200 * 1024 * 1024
# A photo uploaded moments ago may not be in a saved draft yet.
GRACE = timedelta(hours=1)
EXTENSIONS = {"image/jpeg": "jpg", "image/png": "png"}
STORAGE_FULL = "Photo storage is full. Remove unused floor photos first."


def media_root():
    base = getattr(settings, "DATA_DIR", None) or os.environ.get("BDH_DATA_DIR", "/data")
    path = os.path.join(str(base), "plan_media")
    os.makedirs(path, exist_ok=True)
    return path


def path_for(media):
    return os.path.join(media_root(), f"{media.pk}.{EXTENSIONS[media.content_type]}")


def read_limited(stream, declared_length, limit=MAX_UPLOAD_BYTES, message=BAD_PHOTO):
    """Copy at most ``limit`` bytes of ``stream`` to an anonymous temporary
    file. Refuses a declared Content-Length over the limit before reading,
    and a body that turns out longer while reading."""
    try:
        declared = int(declared_length or 0)
    except (TypeError, ValueError):
        declared = 0
    if declared > limit:
        raise MediaError(message)
    tmp = tempfile.TemporaryFile(dir=media_root())
    total = 0
    try:
        while True:
            chunk = stream.read(64 * 1024)
            if not chunk:
                break
            total += len(chunk)
            if total > limit:
                raise MediaError(message)
            tmp.write(chunk)
        if total == 0:
            raise MediaError(message)
    except BaseException:
        tmp.close()
        raise
    tmp.seek(0)
    return tmp


def total_bytes():
    return sum(PlanMedia.objects.values_list("size", flat=True))


def write_new(data, ctype, w, h):
    """Write re-encoded bytes under a new id. Returns the unsaved row; the
    caller saves it (and removes the file with :func:`unlink` on failure)."""
    row = PlanMedia(id=uuid.uuid4(), content_type=ctype, size=len(data), width=w, height=h)
    path = path_for(row)
    tmp = path + ".part"
    with open(tmp, "wb") as f:
        f.write(data)
    os.replace(tmp, path)
    return row


def store(fileobj):
    """Re-encode and save one photo. Returns the PlanMedia row."""
    data, ctype, w, h = reencode(fileobj)
    if total_bytes() + len(data) > MAX_TOTAL_BYTES:
        raise MediaError(STORAGE_FULL)
    row = write_new(data, ctype, w, h)
    try:
        row.save(force_insert=True)
    except BaseException:
        unlink(path_for(row))
        raise
    return row


def unlink(path):
    try:
        os.unlink(path)
    except FileNotFoundError:
        pass


def delete(media):
    unlink(path_for(media))
    media.delete()


def collect(used_ids):
    """Delete photos no stored plan uses (once past the grace period), and
    leftover files with no row."""
    used = {str(u) for u in used_ids}
    cutoff = timezone.now() - GRACE
    for media in PlanMedia.objects.filter(created_at__lt=cutoff):
        if str(media.pk) not in used:
            delete(media)
    known = {f"{m.pk}.{EXTENSIONS[m.content_type]}" for m in PlanMedia.objects.all()}
    root = media_root()
    for name in os.listdir(root):
        full = os.path.join(root, name)
        if name in known or not os.path.isfile(full):
            continue
        if os.path.getmtime(full) < cutoff.timestamp():
            unlink(full)
