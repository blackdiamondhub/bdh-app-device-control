"""Floor plan views: the Settings card, the editor page, the admin API and
the guest plan API.

Every editor view and endpoint checks :func:`bdh_sdk.is_admin`. Guests
reach devices only by ``{device_id, plan_revision}`` and only those in the
published plan's guest set (see :func:`store.guest_devices`).
"""

import functools
import json
import logging
import time

from bdh_sdk import is_admin
from django.conf import settings
from django.http import FileResponse, HttpResponse, JsonResponse
from django.shortcuts import render
from django.views.decorators.http import require_GET, require_http_methods, require_POST

from . import appliances
from .device_config import BLIND_DEVICES, LIGHT_DEVICES
from .ha_client import HA_ERRORS, call_service, get_all_states, get_entity_states
from .models import PlanMedia
from .plan import archive, schema, store
from .plan import media as plan_media

logger = logging.getLogger(__name__)

STALE_SAVE = "This plan was changed in another window. Reload to see the latest version."
STALE_GUEST = "Plan updated, try again"
ACTION_DEADLINE = 8.0
FLOOR_OFF_DEADLINE = 15.0
ENTITY_DOMAINS = ("light", "cover", "fan")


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
                 "kind_domains": schema.KIND_DOMAINS},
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
        d = store.save_draft(body["doc"], base, request.user)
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


def _catalog_lights_shades():
    out = {}
    for catalog in (LIGHT_DEVICES, BLIND_DEVICES):
        for group in catalog.values():
            for d in group:
                name = d.get("name") or d["entity_id"]
                room = d.get("room")
                out[d["entity_id"]] = f"{room} {name}" if room and room not in name else name
    return out


@admin_only
@require_GET
def api_publish_check(request):
    d = store.ensure_draft(request.user)
    pub = store.published()
    live, ha_ok = None, True
    ids = sorted(store.bound_entities(d.doc))
    if ids:
        try:
            live = set(get_entity_states(ids))
        except HA_ERRORS:
            ha_ok = False
        if live is not None and not live and ids:
            # An empty answer for a non-empty ask means HA didn't answer.
            live, ha_ok = None, False
    check = store.publish_check(d.doc, pub.doc if pub else None, _catalog_lights_shades(), live)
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


@admin_only
@require_POST
def api_media_upload(request):
    try:
        tmp = plan_media.read_limited(request, request.META.get("CONTENT_LENGTH"))
    except plan_media.MediaError as exc:
        return JsonResponse({"error": str(exc)}, status=400)
    try:
        with tmp:
            m = plan_media.store(tmp)
    except plan_media.MediaError as exc:
        return JsonResponse({"error": str(exc)}, status=400)
    return JsonResponse({"media_id": str(m.pk), "width": m.width, "height": m.height,
                         "content_type": m.content_type})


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
    resp = FileResponse(f, content_type=m.content_type)
    resp["Cache-Control"] = "private, max-age=86400"
    resp["X-Content-Type-Options"] = "nosniff"
    return resp


@admin_only
@require_GET
def api_export(request):
    d = store.ensure_draft(request.user)
    resp = HttpResponse(archive.export_zip(d.doc), content_type="application/zip")
    resp["Content-Disposition"] = 'attachment; filename="floor-plan.zip"'
    return resp


@admin_only
@require_POST
def api_import(request):
    try:
        base = int(request.GET.get("base_revision", ""))
    except ValueError:
        return JsonResponse({"error": "base_revision is required"}, status=400)
    try:
        tmp = plan_media.read_limited(request, request.META.get("CONTENT_LENGTH"),
                                      archive.MAX_ARCHIVE_BYTES, archive.TOO_BIG)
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


def _entity_row(s):
    attrs = s.get("attributes") or {}
    eid = s.get("entity_id", "")
    return {"entity_id": eid, "domain": eid.split(".", 1)[0],
            "name": attrs.get("friendly_name") or eid, "state": s.get("state"),
            "area": attrs.get("area_id") or "",
            "icon": schema.guess_icon(attrs.get("friendly_name") or "", attrs.get("area_id") or "", eid)}


@admin_only
@require_GET
def api_entities(request):
    """Lights, shades and fans; switches only when searched for."""
    q = (request.GET.get("q") or "").strip().lower()[:80]
    try:
        states = get_all_states()
    except HA_ERRORS as exc:
        logger.warning("Entity list failed: %s", exc)
        return JsonResponse({"entities": [], "ha_ok": False})
    out = []
    for s in states:
        eid = s.get("entity_id", "")
        domain = eid.split(".", 1)[0]
        if domain in ENTITY_DOMAINS or (domain == "switch" and q):
            row = _entity_row(s)
            if q and q not in eid.lower() and q not in row["name"].lower():
                continue
            out.append(row)
    out.sort(key=lambda r: (r["domain"], r["name"].lower()))
    return JsonResponse({"entities": out[:500], "ha_ok": True})


# --- guest API ---------------------------------------------------------------


def _guest_doc(doc, revision):
    """What a guest page gets: geometry, and only guest-set devices with
    their pins. No entity ids, no photos, nothing hidden."""
    devices = store.guest_devices(doc)
    floors = [{k: f[k] for k in ("id", "name", "order", "kind")}
              for f in sorted(doc["floors"], key=lambda f: f["order"])]
    return {
        "revision": revision,
        "floors": floors,
        "vertices": doc["vertices"],
        "edges": doc["edges"],
        "rooms": doc["rooms"],
        "openings": [{**o, "device": o["device"] if o["device"] in devices else None}
                     for o in doc["openings"]],
        "furniture": doc["furniture"],
        "devices": [{k: d[k] for k in ("id", "label", "icon", "kind", "floor", "counts_as",
                                       "in_floor_off", "in_more_controls")}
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


def _supports_brightness(attrs):
    modes = attrs.get("supported_color_modes") or []
    return any(m != "onoff" for m in modes)


def _supports_position(attrs):
    return bool(int(attrs.get("supported_features") or 0) & 4)


def _device_state(device, data):
    if data is None:
        return {"state": "missing"}
    attrs = data.get("attributes") or {}
    st = data.get("state", "unknown")
    out = {"state": "unavailable" if st in ("unavailable", "unknown") else st}
    domain = schema.entity_domain(device["entity_id"])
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
    return out


@require_GET
def guest_states(request):
    preview = request.GET.get("preview") == "1"
    found = _plan_for(request, preview)
    try:
        asked = int(request.GET.get("revision", ""))
    except ValueError:
        asked = None
    if found is None:
        return JsonResponse({"error": STALE_GUEST, "stale": True}, status=409)
    doc, rev = found
    if asked != rev:
        return JsonResponse({"error": STALE_GUEST, "stale": True, "current_revision": rev},
                        status=409)
    devices = store.guest_devices(doc)
    ids = sorted({d["entity_id"] for d in devices.values()})
    try:
        raw = get_entity_states(ids) if ids else {}
    except HA_ERRORS as exc:
        logger.warning("Plan states failed: %s", exc)
        return JsonResponse({"error": "Home Assistant isn't answering", "ha_ok": False},
                            status=502)
    if ids and not raw:
        return JsonResponse({"error": "Home Assistant isn't answering", "ha_ok": False},
                            status=502)
    return JsonResponse({"revision": rev, "ha_ok": True,
                         "states": {did: _device_state(d, raw.get(d["entity_id"]))
                                    for did, d in devices.items()}})


def _bad(msg):
    return JsonResponse({"error": msg}, status=400)


def _service_for(device, action, value, attrs):
    """``(domain, service, extra)`` for a guest action, or a string error."""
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
            if attrs is not None and not _supports_position(attrs):
                return "That shade can only open and close"
            return "cover", "set_cover_position", {"position": value}
        return "Unknown action"
    if action not in ("on", "off"):
        return "Unknown action"
    service = "turn_on" if action == "on" else "turn_off"
    if domain == "light" and action == "on" and value is not None:
        if _int(value) is None or not 0 <= value <= 100:
            return "Brightness must be 0 to 100"
        if attrs is not None and not _supports_brightness(attrs):
            return "That light can only turn on and off"
        return "light", "turn_on", {"brightness_pct": value}
    if value is not None:
        return "That device can only turn on and off"
    return domain, service, None


def _after_success(entity_id):
    if entity_id in appliances.AUTO_OFF_IDS:
        # Someone used the Controls page: they decide now, not a guest's voice auto-off.
        try:
            appliances.cancel_off(entity_id)
        except Exception:  # noqa: BLE001
            logger.warning("Couldn't clear the auto-off of %s", entity_id, exc_info=True)


@require_POST
def guest_action(request):
    body = _json_body(request)
    if body is None:
        return _bad("Invalid JSON")
    found = _plan_for(request, bool(body.get("preview")))
    if found is None:
        return JsonResponse({"error": STALE_GUEST, "stale": True}, status=409)
    doc, rev = found
    if _int(body.get("plan_revision")) != rev:
        return JsonResponse({"error": STALE_GUEST, "stale": True, "current_revision": rev},
                            status=409)
    device = store.guest_devices(doc).get(body.get("device_id"))
    if device is None:
        return JsonResponse({"error": "That device isn't on this plan"}, status=403)
    action, value = body.get("action"), body.get("value")
    attrs = None
    if value is not None:
        try:
            data = get_entity_states([device["entity_id"]]).get(device["entity_id"])
        except HA_ERRORS:
            data = None
        attrs = (data or {}).get("attributes") if data else None
    svc = _service_for(device, action, value, attrs)
    if isinstance(svc, str):
        return _bad(svc)
    domain, service, extra = svc
    try:
        ok, error = call_service(domain, service, device["entity_id"], extra_data=extra,
                                 deadline=time.monotonic() + ACTION_DEADLINE)
    except HA_ERRORS as exc:
        ok, error = False, str(exc)
    if not ok:
        logger.warning("Plan action %s on %s failed: %s", action, device["entity_id"], error)
        return JsonResponse({"ok": False, "error": "Not responding right now"}, status=502)
    _after_success(device["entity_id"])
    return JsonResponse({"ok": True})


@require_POST
def guest_floor_off(request):
    body = _json_body(request)
    if body is None:
        return _bad("Invalid JSON")
    found = _plan_for(request, bool(body.get("preview")))
    if found is None:
        return JsonResponse({"error": STALE_GUEST, "stale": True}, status=409)
    doc, rev = found
    if _int(body.get("plan_revision")) != rev:
        return JsonResponse({"error": STALE_GUEST, "stale": True, "current_revision": rev},
                            status=409)
    floor_id = body.get("floor_id")
    if floor_id not in {f["id"] for f in doc["floors"]}:
        return _bad("Unknown floor")
    targets = store.floor_off_targets(doc, floor_id)
    deadline = time.monotonic() + FLOOR_OFF_DEADLINE
    try:
        states = get_entity_states(targets) if targets else {}
    except HA_ERRORS:
        states = {}
    succeeded, failed, skipped = [], [], []
    for eid in targets:
        st = states.get(eid)
        if states and (st is None or st.get("state") in ("unavailable", "unknown")):
            skipped.append(eid)
            continue
        if st is not None and st.get("state") == "off":
            succeeded.append(eid)
            continue
        domain = schema.entity_domain(eid)
        try:
            ok, _err = call_service(domain, "turn_off", eid, deadline=deadline)
        except HA_ERRORS:
            ok = False
        (succeeded if ok else failed).append(eid)
        if ok:
            _after_success(eid)
    names = {d["entity_id"]: d["label"] for d in doc["devices"] if d.get("entity_id")}
    return JsonResponse({"ok": not failed,
                         "succeeded": [names.get(e, e) for e in succeeded],
                         "failed": [names.get(e, e) for e in failed],
                         "skipped": [names.get(e, e) for e in skipped]})

