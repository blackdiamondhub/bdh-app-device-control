"""Floor plan views: the Settings card, the editor page, the admin API and
the guest plan API.

Every editor view and endpoint checks :func:`bdh_sdk.is_admin`. Guests
reach devices only by ``{device_id, plan_revision}`` and only those in the
published plan's guest set (see :func:`store.guest_devices`).
"""

import functools
import json
import logging
import os
import time

from asgiref.sync import sync_to_async
from bdh_sdk import is_admin
from django.conf import settings
from django.http import HttpResponse, JsonResponse, StreamingHttpResponse
from django.shortcuts import render
from django.views.decorators.http import require_GET, require_http_methods, require_POST

from . import appliances
from .device_config import TABS
from .ha_client import HA_ERRORS, call_service, get_all_states, get_entity_states, get_registry
from .models import PlanMedia
from .plan import archive, schema, store
from .plan import media as plan_media

try:
    from bdh_sdk.ha_scope import SERVICES as _SDK_SERVICES
except ImportError:  # pragma: no cover - older SDKs
    _SDK_SERVICES = {("light", "turn_off"), ("switch", "turn_off"), ("cover", "open_cover")}
try:
    from bdh_sdk.rpc import PermissionDenied
except ImportError:  # pragma: no cover
    class PermissionDenied(Exception):
        pass

logger = logging.getLogger(__name__)


def writable(entity_id):
    """True if the hub's scoped service table lets an app control this
    entity's domain. Native ``fan.*`` isn't in it yet (bdh-sdk), so those
    devices show "needs permission" and nothing is sent; fans on
    ``switch.*`` work."""
    domain = schema.entity_domain(entity_id)
    return (domain, "turn_off") in _SDK_SERVICES or (domain, "open_cover") in _SDK_SERVICES

STALE_SAVE = "This plan was changed in another window. Reload to see the latest version."
STALE_GUEST = "Plan updated, try again"
ACTION_DEADLINE = 8.0
#: Turning a heater off again when its auto-off couldn't be saved: a fresh budget.
UNDO_DEADLINE = 8.0
FLOOR_OFF_DEADLINE = 15.0
ENTITY_DOMAINS = ("light", "cover", "fan")
ENTITY_LIST_CAP = 500


def _forbidden():
    return JsonResponse({"error": "Admins only"}, status=403)


def admin_only(view):
    """JSON endpoints: 403 for anyone but an admin."""
    @functools.wraps(view)
    def wrapped(request, *args, **kwargs):
        if not is_admin(request):
            return _forbidden()
        return view(request, *args, **kwargs)

    return wrapped


def admin_page(view):
    """Pages: 403 for anyone but an admin."""
    @functools.wraps(view)
    def wrapped(request, *args, **kwargs):
        if not is_admin(request):
            return HttpResponse("Admins only", status=403, content_type="text/plain")
        return view(request, *args, **kwargs)

    return wrapped


def _json_body(request):
    try:
        body = json.loads(request.body or b"{}")
    except (json.JSONDecodeError, ValueError):
        return None
    return body if isinstance(body, dict) else None


def _int(value):
    if isinstance(value, bool) or not isinstance(value, int):
        return None
    return value


def _stale(exc, message=STALE_SAVE):
    return JsonResponse({"error": message, "stale": True, "current_revision": exc.current},
                        status=409)


def _invalid(exc):
    return JsonResponse({"error": "The plan has problems", "errors": exc.as_json()}, status=400)


# --- pages -----------------------------------------------------------------


@admin_page
@require_GET
def plan_settings(request):
    """The Settings card: status, Open editor, History, Download/Import, Remove."""
    store.ensure_draft(request.user)
    return render(request, "device_control/plan_settings.html", {
        "status": store.status(),
        "history": store.history(),
        "tz": settings.TIME_ZONE,
    })


@admin_page
@require_GET
def plan_editor(request):
    """The full-screen editor."""
    d = store.ensure_draft(request.user)
    return render(request, "device_control/plan_editor.html", {
        "boot": {"revision": d.revision, "status": store.status(),
                 "icons": schema.ICONS, "furniture": schema.FURNITURE_KINDS,
                 "kind_domains": schema.KIND_DOMAINS, "icon_keywords": schema.ICON_KEYWORDS},
    })


# --- admin API ---------------------------------------------------------------


@admin_only
@require_GET
def api_status(request):
    return JsonResponse({"status": store.status(), "history": store.history()})


@admin_only
@require_http_methods(["GET", "PUT"])
def api_draft(request):
    if request.method == "GET":
        d = store.ensure_draft(request.user)
        return JsonResponse({"revision": d.revision, "doc": d.doc, "status": store.status()})
    body = _json_body(request)
    if body is None or "doc" not in body:
        return JsonResponse({"error": "Send {base_revision, doc}"}, status=400)
    base = _int(body.get("base_revision"))
    try:
        d = store.save_draft(body["doc"], base, request.user, fence=body.get("fence") is True)
    except schema.PlanInvalid as exc:
        return _invalid(exc)
    except store.Stale as exc:
        return _stale(exc)
    return JsonResponse({"revision": d.revision, "status": store.status()})


@admin_only
@require_POST
def api_publish(request):
    body = _json_body(request) or {}
    try:
        pub = store.publish(_int(body.get("draft_revision")), request.user)
    except store.Stale as exc:
        return _stale(exc)
    except schema.PlanInvalid as exc:
        return _invalid(exc)
    return JsonResponse({"published_revision": pub.revision, "status": store.status()})


@admin_only
@require_GET
def api_publish_check(request):
    """The Publish check for the draft at ``?revision=`` (the revision the
    editor last saved). Another revision is a 409: the sheet must describe
    the draft that Publish will then send, never a newer one from another
    window."""
    try:
        want = int(request.GET.get("revision", ""))
    except ValueError:
        return JsonResponse({"error": "Send ?revision=<the editor's saved revision>"}, status=400)
    d = store.ensure_draft(request.user)
    if d.revision != want:
        return _stale(store.Stale(d.revision))
    pub = store.published()
    live, ha_ok = None, True
    ids = sorted(store.bound_entities(d.doc))
    if ids:
        reading = _read(ids)
        if reading.unreachable:
            ha_ok = False
        else:
            # Only entities HA said it doesn't have are broken; a refused
            # read (no grant) isn't a broken link.
            live = set(reading.states) | reading.denied
    check = store.publish_check(d.doc, pub.doc if pub else None, TABS, live)
    check["ha_ok"] = ha_ok
    check["draft_revision"] = d.revision
    return JsonResponse(check)


@admin_only
@require_POST
def api_restore(request):
    body = _json_body(request) or {}
    try:
        d = store.restore(_int(body.get("revision")), _int(body.get("base_revision")), request.user)
    except store.NotFound:
        return JsonResponse({"error": "That version is no longer kept"}, status=404)
    except store.Stale as exc:
        return _stale(exc)
    return JsonResponse({"revision": d.revision, "status": store.status()})


@admin_only
@require_POST
def api_discard(request):
    body = _json_body(request) or {}
    try:
        d = store.discard(_int(body.get("base_revision")), request.user)
    except store.Stale as exc:
        return _stale(exc)
    return JsonResponse({"revision": d.revision, "status": store.status()})


@admin_only
@require_POST
def api_remove(request):
    store.remove(request.user)
    return JsonResponse({"status": store.status()})


def _read_body(request, *limits):
    """Copy the upload to a file under /data, then close the request's own
    copy at once: under ASGI, Django spools the body into /tmp, a tmpfs
    that counts against the app's 96 MB, and would otherwise hold it (up to
    20 MB) while the photos are decoded."""
    try:
        return plan_media.read_limited(request, request.META.get("CONTENT_LENGTH"), *limits)
    finally:
        request.close()


@admin_only
@require_POST
def api_media_upload(request):
    try:
        tmp = _read_body(request)
    except plan_media.MediaError as exc:
        return JsonResponse({"error": str(exc)}, status=400)
    try:
        with tmp:
            m = plan_media.store(tmp)
    except plan_media.MediaError as exc:
        return JsonResponse({"error": str(exc)}, status=400)
    return JsonResponse({"media_id": str(m.pk), "width": m.width, "height": m.height,
                         "content_type": m.content_type})


STREAM_CHUNK = 64 * 1024


class FileStream(StreamingHttpResponse):
    """Sends an open file a chunk at a time under ASGI (the app runtime is
    uvicorn) as well as WSGI. Django serves a plain ``FileResponse`` under
    ASGI by reading the whole file into a list first, which a 20 MB plan
    download can't afford in 96 MB."""

    def __init__(self, f, content_type, filename=None, attachment=False):
        self._file = f
        super().__init__(self._chunks(), content_type=content_type)
        self._resource_closers.append(f.close)
        try:
            self["Content-Length"] = str(os.fstat(f.fileno()).st_size - f.tell())
        except (OSError, AttributeError, ValueError):
            pass
        if filename:
            self["Content-Disposition"] = f'{"attachment" if attachment else "inline"}; filename="{filename}"'

    def _chunks(self):
        while True:
            b = self._file.read(STREAM_CHUNK)
            if not b:
                return
            yield b

    async def __aiter__(self):
        read = sync_to_async(self._file.read, thread_sensitive=False)
        while True:
            b = await read(STREAM_CHUNK)
            if not b:
                return
            yield b


@admin_only
@require_GET
def api_media(request, media_id):
    m = PlanMedia.objects.filter(pk=media_id).first()
    if m is None:
        return JsonResponse({"error": "Not found"}, status=404)
    try:
        f = open(plan_media.path_for(m), "rb")
    except FileNotFoundError:
        return JsonResponse({"error": "Not found"}, status=404)
    resp = FileStream(f, m.content_type)
    # A tracing photo can show the inside of the house: never kept by a
    # browser or proxy cache.
    resp["Cache-Control"] = "no-store, private"
    resp["X-Content-Type-Options"] = "nosniff"
    return resp


@admin_only
@require_GET
def api_export(request):
    d = store.ensure_draft(request.user)
    resp = FileStream(archive.export_zip(d.doc), "application/zip",
                      filename="floor-plan.zip", attachment=True)
    resp["Cache-Control"] = "no-store, private"
    return resp


@admin_only
@require_POST
def api_import(request):
    try:
        base = int(request.GET.get("base_revision", ""))
    except ValueError:
        return JsonResponse({"error": "base_revision is required"}, status=400)
    try:
        tmp = _read_body(request, archive.MAX_ARCHIVE_BYTES, archive.TOO_BIG)
    except plan_media.MediaError as exc:
        return JsonResponse({"error": str(exc)}, status=400)
    try:
        with tmp:
            d = archive.import_zip(tmp, base, request.user)
    except store.Stale as exc:
        return _stale(exc)
    except schema.PlanInvalid as exc:
        return _invalid(exc)
    except (archive.ArchiveError, plan_media.MediaError) as exc:
        return JsonResponse({"error": str(exc)}, status=400)
    return JsonResponse({"revision": d.revision, "status": store.status()})


def _entity_row(s, areas=None):
    attrs = s.get("attributes") or {}
    eid = s.get("entity_id", "")
    area = (areas or {}).get(eid) or attrs.get("area_id") or ""
    # The icon guess reads the name (and the rarely set state attribute) as
    # before; the registry area is for the area filter only, so a plain
    # switch in "Porch" isn't guessed a flood light and placed as one (#55).
    return {"entity_id": eid, "domain": eid.split(".", 1)[0],
            "name": attrs.get("friendly_name") or eid, "state": s.get("state"),
            "area": area,
            "icon": schema.guess_icon(attrs.get("friendly_name") or "", attrs.get("area_id") or "", eid)}


AREA_TTL = 300
_area_cache = {"at": 0.0, "map": {}}


def _entity_areas():
    """entity_id -> Home Assistant area name, from the registry (an entity's
    own area, else its device's). State attributes carry no area, so the
    editor's Not placed list needs this for its area filter (#55). Cached
    for AREA_TTL; an empty map when the registry can't be read."""
    now = time.monotonic()
    if _area_cache["at"] and now - _area_cache["at"] < AREA_TTL:
        return _area_cache["map"]
    try:
        reg = get_registry() or {}
    except HA_ERRORS as exc:
        logger.warning("Area lookup failed: %s", exc)
        return _area_cache["map"]
    names = {a.get("area_id"): a.get("name") or a.get("area_id") for a in reg.get("areas") or () if a.get("area_id")}
    dev_area = {d.get("id"): d.get("area_id") for d in reg.get("devices") or ()}
    out = {}
    for e in reg.get("entities") or ():
        aid = e.get("area_id") or dev_area.get(e.get("device_id"))
        if e.get("entity_id") and aid:
            out[e["entity_id"]] = names.get(aid, aid)
    _area_cache.update(at=now, map=out)
    return out


@admin_only
@require_GET
def api_entities(request):
    """Lights, shades and fans; switches only when searched for, plus
    every entity the draft already links (so a linked switch isn't shown
    as missing). Rows for those carry ``bound: true``."""
    q = (request.GET.get("q") or "").strip().lower()[:80]
    try:
        states = get_all_states()
    except HA_ERRORS as exc:
        logger.warning("Entity list failed: %s", exc)
        return JsonResponse({"entities": [], "ha_ok": False})
    d = store.draft() or store.published()
    bound = store.bound_entities(d.doc) if d else set()
    areas = _entity_areas()
    out = []
    for s in states:
        eid = s.get("entity_id", "")
        domain = eid.split(".", 1)[0]
        if eid in bound and not q:
            row = _entity_row(s, areas)
            row["bound"] = True
            out.append(row)
            continue
        if domain in ENTITY_DOMAINS or (domain == "switch" and q):
            row = _entity_row(s, areas)
            if q and q not in eid.lower() and q not in row["name"].lower():
                continue
            out.append(row)
    # The cap trims the browsable list only: a linked entity cut off by it
    # would show as "missing in Home Assistant" in the editor.
    linked = [r for r in out if r.get("bound")]
    rest = sorted((r for r in out if not r.get("bound")), key=lambda r: (r["domain"], r["name"].lower()))
    out = sorted(linked + rest[:ENTITY_LIST_CAP], key=lambda r: (r["domain"], r["name"].lower()))
    return JsonResponse({"entities": out, "ha_ok": True})


# --- guest API ---------------------------------------------------------------


def _guest_doc(doc, revision):
    """What a guest page gets: geometry, and only guest-set devices with
    their pins. No entity ids, no photos, nothing hidden."""
    devices = store.guest_devices(doc)
    floors = [{**{k: f[k] for k in ("id", "name", "order", "kind")},
               "wall_screen": f.get("wall_screen")}
              for f in sorted(doc["floors"], key=lambda f: f["order"])]
    return {
        "revision": revision,
        "floors": floors,
        "vertices": doc["vertices"],
        "edges": doc["edges"],
        "rooms": doc["rooms"],
        # A shade guests don't get leaves no moved-button offset behind.
        "openings": [{**{k: v for k, v in o.items() if k != "shade_offset" or o["device"] in devices},
                      "device": o["device"] if o["device"] in devices else None}
                     for o in doc["openings"]],
        "furniture": doc["furniture"],
        # A device left on its suggested icon (null) gets that suggestion
        # here, worked out as the editor does; guests used to get null and
        # drew a plain ceiling light (#71).
        "devices": [{**{k: d[k] for k in ("id", "label", "kind", "floor", "counts_as",
                                          "in_floor_off", "in_more_controls")},
                     "icon": d["icon"] if d.get("icon") in schema.ICONS
                     else schema.suggested_icon(d["kind"], d.get("label") or "", d.get("entity_id") or "")}
                    for d in devices.values()],
        "pins": [p for p in doc["pins"] if p["device"] in devices],
    }


def _plan_for(request, preview):
    """``(doc, revision)`` the request may use, or None. Preview (the draft)
    is admin only."""
    if preview:
        if not is_admin(request):
            return None
        d = store.ensure_draft(request.user)
        return d.doc, d.revision
    pub = store.published()
    if pub is None:
        return None
    return pub.doc, pub.revision


@require_GET
def guest_plan(request):
    preview = request.GET.get("preview") == "1"
    found = _plan_for(request, preview)
    if found is None:
        if preview:
            return _forbidden()
        return JsonResponse({"published": False})
    doc, rev = found
    return JsonResponse({"published": True, "preview": preview, **_guest_doc(doc, rev)})


class Reading:
    """What a Home Assistant read found, entity by entity.

    ``states`` holds the entities HA returned. The others are ``denied``
    (the admin hasn't granted that domain's read), ``unreachable`` (HA or
    the hub didn't answer for them) or missing (HA answered and doesn't
    have them). One refused domain never fails the rest."""

    def __init__(self):
        self.states, self.denied, self.unreachable = {}, set(), set()

    def status(self, eid):
        if eid in self.states:
            return "ok"
        if eid in self.denied:
            return "denied"
        if eid in self.unreachable:
            return "unreachable"
        return "missing"

    @property
    def all_failed(self):
        return not self.states and bool(self.unreachable)


def _read(entity_ids):
    """Read ``entity_ids`` one domain at a time (the broker refuses a whole
    batch if any id in it isn't granted), telling apart permission denied,
    missing and unreachable."""
    out = Reading()
    by_domain = {}
    for eid in dict.fromkeys(entity_ids):
        by_domain.setdefault(schema.entity_domain(eid), []).append(eid)
    for _domain, ids in sorted(by_domain.items()):
        try:
            got = get_entity_states(ids) or {}
        except PermissionDenied:
            out.denied.update(ids)
            continue
        except HA_ERRORS as exc:
            logger.warning("HA read failed for %s: %s", ids[:3], exc)
            out.unreachable.update(ids)
            continue
        out.states.update({k: v for k, v in got.items() if k in ids})
    # The SDK answers {} when HA itself doesn't answer, so an empty result
    # for everything readable is "unreachable", not "all missing".
    asked = [e for e in dict.fromkeys(entity_ids) if e not in out.denied]
    if asked and not out.states:
        out.unreachable.update(asked)
    return out


def _supports_brightness(attrs):
    modes = attrs.get("supported_color_modes") or []
    return any(m != "onoff" for m in modes)


def _supports_position(attrs):
    return bool(int(attrs.get("supported_features") or 0) & 4)


def _device_state(device, reading, due=None):
    """A guest-facing state. ``needs_permission``: the admin hasn't granted
    the read (or the app can't write that domain yet); ``missing``: HA
    doesn't have it; ``offline``: HA didn't answer for it. ``off_at``: a
    heater on a guest's auto-off, when it goes off ("8:25 PM", hub time);
    ``due`` is :func:`appliances.pending`."""
    eid = device["entity_id"]
    status = reading.status(eid)
    if not writable(eid):
        return {"state": "needs_permission"}
    if status == "denied":
        return {"state": "needs_permission"}
    if status == "unreachable":
        return {"state": "offline"}
    if status == "missing":
        return {"state": "missing"}
    data = reading.states[eid]
    attrs = data.get("attributes") or {}
    st = data.get("state", "unknown")
    out = {"state": "unavailable" if st in ("unavailable", "unknown") else st}
    domain = schema.entity_domain(eid)
    if domain == "light":
        out["dimmable"] = _supports_brightness(attrs)
        b = attrs.get("brightness")
        if b is not None:
            out["brightness"] = round(int(b) * 100 / 255)
    elif domain == "cover":
        out["positionable"] = _supports_position(attrs)
        pos = attrs.get("current_position")
        if pos is not None:
            out["position"] = int(pos)
    off_at = appliances.off_at(eid, data, due) if due else None
    if off_at:
        out["off_at"] = off_at
        out["until"] = appliances.until(off_at)
    return out


def _stale_guest(rev=None):
    body = {"error": STALE_GUEST, "stale": True}
    if rev is not None:
        body["current_revision"] = rev
    return JsonResponse(body, status=409)


@require_GET
def guest_states(request):
    preview = request.GET.get("preview") == "1"
    found = _plan_for(request, preview)
    if preview and found is None:
        return _forbidden()
    try:
        asked = int(request.GET.get("revision", ""))
    except ValueError:
        asked = None
    if found is None:
        return _stale_guest()
    doc, rev = found
    if asked != rev:
        return _stale_guest(rev)
    devices = store.guest_devices(doc)
    reading = _read(sorted({d["entity_id"] for d in devices.values()}))
    if reading.all_failed:
        return JsonResponse({"error": "Home Assistant isn't answering", "ha_ok": False},
                            status=502)
    due = appliances.pending_for_display({d["entity_id"] for d in devices.values()})
    return JsonResponse({"revision": rev, "ha_ok": True,
                         "states": {did: _device_state(d, reading, due)
                                    for did, d in devices.items()}})


def _bad(msg):
    return JsonResponse({"error": msg}, status=400)


def _service_for(device, action, value, attrs):
    """``(domain, service, extra)`` for a guest action, or a string error.
    ``attrs`` are the entity's attributes as just read (never None here)."""
    kind, eid = device["kind"], device["entity_id"]
    domain = schema.entity_domain(eid)
    if not schema.kind_allows(kind, eid):
        return "That device can't be controlled"
    if kind == "shade":
        if action == "open":
            return "cover", "open_cover", None
        if action == "close":
            return "cover", "close_cover", None
        if action == "stop":
            return "cover", "stop_cover", None
        if action == "set_position":
            if _int(value) is None or not 0 <= value <= 100:
                return "Position must be 0 to 100"
            if not _supports_position(attrs):
                return "That shade can only open and close"
            return "cover", "set_cover_position", {"position": value}
        return "Unknown action"
    if action not in ("on", "off"):
        return "Unknown action"
    service = "turn_on" if action == "on" else "turn_off"
    if domain == "light" and action == "on" and value is not None:
        if _int(value) is None or not 0 <= value <= 100:
            return "Brightness must be 0 to 100"
        if not _supports_brightness(attrs):
            return "That light can only turn on and off"
        return "light", "turn_on", {"brightness_pct": value}
    if value is not None:
        return "That device can only turn on and off"
    return domain, service, None


REFUSED = {
    "denied": (403, "This app needs permission for that device"),
    "missing": (409, "Not available"),
    "unreachable": (502, "Home Assistant isn't answering"),
    "unavailable": (409, "Not responding right now"),
    "unsupported": (403, "This app can't control that kind of device yet"),
}


def _refuse(why):
    status, msg = REFUSED[why]
    return JsonResponse({"ok": False, "error": msg, "reason": why}, status=status)


def _guest_request(request, body):
    """``(doc, rev)`` for a guest POST, or a response to return. Preview
    (the draft) is admin only; anything else uses the published plan."""
    preview = bool(body.get("preview"))
    found = _plan_for(request, preview)
    if preview and found is None:
        return _forbidden()
    if found is None:
        return _stale_guest()
    doc, rev = found
    if _int(body.get("plan_revision")) != rev:
        return _stale_guest(rev)
    return doc, rev


@require_POST
def guest_action(request):
    body = _json_body(request)
    if body is None:
        return _bad("Invalid JSON")
    found = _guest_request(request, body)
    if isinstance(found, HttpResponse):
        return found
    doc, _rev = found
    device = store.guest_devices(doc).get(body.get("device_id"))
    if device is None:
        return JsonResponse({"error": "That device isn't on this plan"}, status=403)
    eid = device["entity_id"]
    if not writable(eid):
        return _refuse("unsupported")
    action, value = body.get("action"), body.get("value")
    # Read first: a missing, unavailable or unreadable target gets nothing
    # sent, and dim/position need its capabilities.
    reading = _read([eid])
    status = reading.status(eid)
    if status == "unreachable":
        # HA answers {} both when it's down and when it has no such entity.
        # If it answers for the plan's other entities of the same domain
        # (same grant), it's up and this one is missing.
        domain = schema.entity_domain(eid)
        others = sorted({d["entity_id"] for d in store.guest_devices(doc).values()
                         if d["entity_id"] != eid and schema.entity_domain(d["entity_id"]) == domain})
        if others and _read(others).states:
            status = "missing"
    if status != "ok":
        return _refuse(status)
    data = reading.states[eid]
    if data.get("state") in ("unavailable", "unknown"):
        return _refuse("unavailable")
    svc = _service_for(device, action, value, data.get("attributes") or {})
    if isinstance(svc, str):
        return _bad(svc)
    domain, service, extra = svc
    deadline = time.monotonic() + ACTION_DEADLINE

    def send(turn_on):
        name = service if eid not in appliances.AUTO_OFF_IDS else ("turn_on" if turn_on else "turn_off")
        return call_service(domain, name, eid, extra_data=extra, deadline=deadline)

    def undo():
        # Its own budget: the ON, the wait for the lock and the deadline
        # writes may have used up the action's.
        return call_service(domain, "turn_off", eid, deadline=time.monotonic() + UNDO_DEADLINE)

    try:
        # The same rule as voice and the Deck tab: on by anyone but an admin
        # starts the auto-off countdown; off (or an admin's on) clears it.
        ok, error, at = appliances.switch_timed(eid, action == "on", is_admin(request), send, undo)
    except HA_ERRORS as exc:
        ok, error, at = False, str(exc), None
    if not ok:
        logger.warning("Plan action %s on %s failed: %s", action, eid, error)
        code = appliances.timer_code(error)
        if code in appliances.TIMER_ERRORS:
            # "on": on after all, with the off time still pending in memory, if any.
            body = {"ok": False, "error": error, "on": code in appliances.STILL_ON}
            if at is not None:
                body.update(off_at=appliances.clock(at), until=appliances.until(at))
            return JsonResponse(body, status=500)
        return JsonResponse({"ok": False, "error": "Not responding right now"}, status=502)
    if at is not None:
        return JsonResponse({"ok": True, "off_at": appliances.clock(at), "until": appliances.until(at)})
    return JsonResponse({"ok": True})


@require_POST
def guest_floor_off(request):
    body = _json_body(request)
    if body is None:
        return _bad("Invalid JSON")
    found = _guest_request(request, body)
    if isinstance(found, HttpResponse):
        return found
    doc, _rev = found
    floor_id = body.get("floor_id")
    if floor_id not in {f["id"] for f in doc["floors"]}:
        return _bad("Unknown floor")
    targets = [e for e in store.floor_off_targets(doc, floor_id) if writable(e)]
    names = {d["entity_id"]: d["label"] for d in doc["devices"] if d.get("entity_id")}
    reading = _read(targets) if targets else Reading()
    if targets and not reading.states:
        # Couldn't read anything (HA down, or every read refused): send nothing.
        return JsonResponse({"ok": False, "error": "Home Assistant isn't answering",
                             "succeeded": [], "failed": [],
                             "skipped": [names.get(e, e) for e in targets]}, status=502)
    deadline = time.monotonic() + FLOOR_OFF_DEADLINE
    succeeded, failed, skipped = [], [], []
    for eid in targets:
        st = reading.states.get(eid)
        if st is None or st.get("state") in ("unavailable", "unknown"):
            skipped.append(eid)
            continue
        if st.get("state") == "off":
            succeeded.append(eid)
            continue

        def send(_turn_on, eid=eid):
            return call_service(schema.entity_domain(eid), "turn_off", eid, deadline=deadline)

        try:
            ok, _err, _at = appliances.switch_timed(eid, False, False, send)
        except HA_ERRORS:
            ok = False
        (succeeded if ok else failed).append(eid)
    return JsonResponse({"ok": not failed,
                         "succeeded": [names.get(e, e) for e in succeeded],
                         "failed": [names.get(e, e) for e in failed],
                         "skipped": [names.get(e, e) for e in skipped]})
