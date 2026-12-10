"""Download plan and Import plan: a zip of ``plan.json`` and its photos.

The archive holds exactly ``plan.json`` (the draft document) and
``media/<uuid>.(jpg|png)`` for each photo it uses. Import never extracts
anything to a path taken from the archive: entries are read into memory
one by one (with limits), every photo goes through the normal decode and
re-encode under a new id, every reference is resolved, and only then is
the draft replaced and the photo rows created, in one transaction. A
failed import leaves the draft, the published plan and the stored photos
as they were.
"""

import io
import json
import re
import shutil
import struct
import tempfile
import zipfile
import zlib

from django.db import transaction

from ..models import Plan, PlanMedia
from . import media as plan_media
from . import schema, store

MAX_ARCHIVE_BYTES = 20 * 1024 * 1024
MAX_EXPANDED_BYTES = 20 * 1024 * 1024
MAX_ENTRIES = 30
# Every name we accept is at most 46 characters ("media/<uuid>.jpg"); a
# central-directory record is 46 bytes plus its name, extra and comment.
# 30 entries fit easily in 64 KB.
MAX_DIRECTORY_BYTES = 64 * 1024
_EOCD_SIG = b"PK\x05\x06"
_ZIP64_LOCATOR_SIG = b"PK\x06\x07"
_EOCD_SIZE = 22
_ZIP64_LOCATOR_SIZE = 20
MAX_PLAN_JSON_BYTES = 4 * schema.MAX_DOC_BYTES
TOO_BIG = "Use a plan download under 20 MB"
_MEDIA_NAME = re.compile(
    r"^media/([0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12})\.(jpg|png)$")


class ArchiveError(ValueError):
    """The archive was refused; ``str()`` is the message for the admin."""


def export_zip(doc):
    """The archive for ``doc`` as an open temporary file, rewound.

    Built on disk under /data, a photo at a time, so its size doesn't count
    against the app's memory (photos can total far more than the 96 MB)."""
    out = tempfile.TemporaryFile(dir=plan_media.media_root())
    try:
        with zipfile.ZipFile(out, "w", zipfile.ZIP_DEFLATED) as zf:
            # Compact, the same form the validator measures, so a plan at
            # the size limit still imports.
            zf.writestr("plan.json", json.dumps(doc, separators=(",", ":"), sort_keys=True))
            for mid in sorted(schema.media_ids(doc)):
                m = PlanMedia.objects.filter(pk=mid).first()
                if m is None:
                    continue
                name = f"media/{m.pk}.{plan_media.EXTENSIONS[m.content_type]}"
                with open(plan_media.path_for(m), "rb") as src, \
                        zf.open(zipfile.ZipInfo(name), "w") as dst:
                    shutil.copyfileobj(src, dst, 64 * 1024)
    except BaseException:
        out.close()
        raise
    out.seek(0)
    return out


def _read_entry(zf, info, limit):
    """The entry's bytes, or ArchiveError: too big, truncated, a bad CRC,
    a compression we can't read, or anything else a damaged zip throws."""
    if info.file_size > limit:
        raise ArchiveError(f"{info.filename} is too large")
    try:
        with zf.open(info) as f:
            data = f.read(limit + 1)
    except (zipfile.BadZipFile, zlib.error, EOFError, OSError, NotImplementedError,
            RuntimeError, ValueError):
        raise ArchiveError(f"{info.filename} is damaged")
    if len(data) > limit or len(data) != info.file_size:
        raise ArchiveError(f"{info.filename} is damaged")
    return data


def _precheck_directory(fileobj):
    """Refuse an archive by its end-of-central-directory record, before
    ``zipfile.ZipFile`` reads and parses the whole central directory (a
    crafted 20 MB upload can declare hundreds of thousands of entries, each
    becoming a ZipInfo). Finds the record the same way zipfile does."""
    fileobj.seek(0, io.SEEK_END)
    size = fileobj.tell()
    if size < _EOCD_SIZE:
        raise ArchiveError("That isn't a plan download (not a zip file)")
    tail_len = min(size, _EOCD_SIZE + 0xFFFF)
    fileobj.seek(size - tail_len)
    tail = fileobj.read(tail_len)
    fileobj.seek(0)
    if tail[-_EOCD_SIZE:-_EOCD_SIZE + 4] == _EOCD_SIG and tail[-2:] == b"\0\0":
        at = len(tail) - _EOCD_SIZE
    else:
        at = tail.rfind(_EOCD_SIG)
    if at < 0 or len(tail) - at < _EOCD_SIZE:
        raise ArchiveError("That isn't a plan download (not a zip file)")
    (_sig, disk, cd_disk, here, total, cd_size, cd_offset, _clen) = struct.unpack(
        "<4s4H2LH", tail[at:at + _EOCD_SIZE])
    eocd_pos = size - tail_len + at
    # The ZIP64 locator sits right before the record. Read it at its
    # absolute offset, as zipfile does: with a long archive comment the
    # record starts the tail buffer and the locator lies before it.
    locator = b""
    if eocd_pos >= _ZIP64_LOCATOR_SIZE:
        fileobj.seek(eocd_pos - _ZIP64_LOCATOR_SIZE)
        locator = fileobj.read(_ZIP64_LOCATOR_SIZE)
        fileobj.seek(0)
    zip64 = locator[:4] == _ZIP64_LOCATOR_SIG or \
        0xFFFF in (disk, cd_disk, here, total) or 0xFFFFFFFF in (cd_size, cd_offset)
    if zip64 or disk or cd_disk or here != total:
        raise ArchiveError("That isn't a plan download (unsupported zip format)")
    if total > MAX_ENTRIES:
        raise ArchiveError(f"The archive has {total} files; the limit is {MAX_ENTRIES}")
    if cd_size > MAX_DIRECTORY_BYTES or cd_size > eocd_pos:
        raise ArchiveError("That isn't a plan download (its file list is too large)")


def _check_archive(fileobj):
    _precheck_directory(fileobj)
    try:
        zf = zipfile.ZipFile(fileobj)
    except (zipfile.BadZipFile, OSError, ValueError):
        raise ArchiveError("That isn't a plan download (not a zip file)")
    infos = zf.infolist()
    if len(infos) > MAX_ENTRIES:
        raise ArchiveError(f"The archive has {len(infos)} files; the limit is {MAX_ENTRIES}")
    if sum(i.file_size for i in infos) > MAX_EXPANDED_BYTES:
        raise ArchiveError("The archive is larger than 20 MB when expanded")
    names, plan_info, media_infos = set(), None, {}
    for info in infos:
        name = info.filename
        if name in names:
            raise ArchiveError(f"{name} appears twice")
        names.add(name)
        if info.is_dir():
            if name == "media/":
                continue
            raise ArchiveError(f"Unexpected folder {name}")
        if info.flag_bits & 0x1:
            raise ArchiveError("Encrypted archives aren't supported")
        if name == "plan.json":
            plan_info = info
            continue
        m = _MEDIA_NAME.match(name)
        if not m:
            raise ArchiveError(f"Unexpected file {name}")
        media_infos[m.group(1)] = info
    if plan_info is None:
        raise ArchiveError("plan.json is missing")
    return zf, plan_info, media_infos


def _parse_plan(raw):
    try:
        doc = json.loads(raw.decode("utf-8"))
    except (UnicodeDecodeError, json.JSONDecodeError):
        raise ArchiveError("plan.json isn't valid JSON")
    if not isinstance(doc, dict) or not isinstance(doc.get("floors"), list):
        raise ArchiveError("plan.json isn't a floor plan")
    return doc


def import_zip(fileobj, base_revision, user=None):
    """Replace the draft with the archive's plan. Returns the new draft.

    Raises ArchiveError, schema.PlanInvalid, plan_media.MediaError or
    store.Stale; in every case nothing has changed.
    """
    zf, plan_info, media_infos = _check_archive(fileobj)
    # Room for a hand-formatted plan.json; validate() then applies the
    # real (compact) size limit.
    raw = _read_entry(zf, plan_info, MAX_PLAN_JSON_BYTES)
    doc = _parse_plan(raw)

    # Resolve every reference before touching any photo.
    wanted = set()
    for i, f in enumerate(doc["floors"]):
        bg = f.get("background") if isinstance(f, dict) else None
        if bg:
            mid = bg.get("media_id") if isinstance(bg, dict) else None
            if not isinstance(mid, str) or mid not in media_infos:
                raise ArchiveError(f"Floor {i + 1}'s photo is missing from the archive")
            wanted.add(mid)
    extra = sorted(set(media_infos) - wanted)
    if extra:
        raise ArchiveError(f"media/{extra[0]} isn't used by the plan")
    # The parsed plan is several times its JSON size; don't hold it while
    # photos are decoded (96 MB app). It's parsed again afterwards.
    del doc

    written, rows, mapping = [], [], {}
    try:
        for old_id in sorted(wanted):
            info = media_infos[old_id]
            data = _read_entry(zf, info, plan_media.MAX_UPLOAD_BYTES)
            out, ctype, w, h = plan_media.reencode(io.BytesIO(data))
            del data
            row = plan_media.write_new(out, ctype, w, h)
            del out
            written.append(plan_media.path_for(row))
            rows.append(row)
            mapping[old_id] = str(row.pk)
        if plan_media.total_bytes() + sum(r.size for r in rows) > plan_media.MAX_TOTAL_BYTES:
            raise plan_media.MediaError(plan_media.STORAGE_FULL)
        doc = _parse_plan(raw)
        del raw
        for f in doc["floors"]:
            if isinstance(f, dict) and f.get("background"):
                f["background"]["media_id"] = mapping[f["background"]["media_id"]]
        new_ids = set(mapping.values())
        schema.validate(doc, lambda mid: mid in new_ids)
        with transaction.atomic():
            d = Plan.objects.select_for_update().filter(state=Plan.DRAFT).defer("doc").first()
            if d is None or d.revision != base_revision:
                raise store.Stale(d.revision if d else None)
            for row in rows:
                row.save(force_insert=True)
            d.doc = doc
            d.schema_version = schema.SCHEMA_VERSION
            d.revision = store._next_revision()
            d.updated_by = store._user(user)
            d.save(update_fields=["doc", "schema_version", "revision", "updated_by", "updated_at"])
    except BaseException:
        for path in written:
            plan_media.unlink(path)
        raise
    return d
