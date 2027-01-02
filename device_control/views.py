"""
Views for the device_control app.

Provides:
  - device_control_view: renders the main page shell with tabs
  - device_control_states: AJAX endpoint returning current entity states as JSON
  - device_control_action: AJAX endpoint to toggle/control a device
"""

import json
import logging

from bdh_sdk import is_admin
from django.http import JsonResponse
from django.shortcuts import render
from django.views.decorators.http import require_POST

from . import appliances, usa
from .device_config import TABS, USA_TV_KEYS, get_all_entity_ids, usa_tv_key
from .ha_client import (
    HA_ERRORS,
    BrokerError,
    HAError,
    call_service,
    get_all_states,
    get_entity_states,
)
from .plan import reach as plan_reach
from .plan import store as plan_store
from .scenes import activate_scene, get_scenes

logger = logging.getLogger(__name__)

# Maps device type to the HA domain / service names
SERVICE_MAP = {
    "switch": {
        "on": ("switch", "turn_on"),
        "off": ("switch", "turn_off"),
        "toggle": ("switch", "toggle"),
    },
    "light": {
        "on": ("light", "turn_on"),
        "off": ("light", "turn_off"),
        "toggle": ("light", "toggle"),
    },
    "cover": {
        "open": ("cover", "open_cover"),
        "close": ("cover", "close_cover"),
        "stop": ("cover", "stop_cover"),
        "set_position": ("cover", "set_cover_position"),
    },
    "media_player": {
        "on": ("media_player", "turn_on"),
        "off": ("media_player", "turn_off"),
        "toggle": ("media_player", "toggle"),
    },
}


def _catalog_ids_for_guests():
    """The catalog entities these pre-plan routes may touch: everything in
    the catalog except what a published floor plan binds (the plan route
    owns those; see plan.store.old_route_ids)."""
    return plan_store.old_route_ids(get_all_entity_ids())



def plan_tabs(tabs, doc):
    """The tabs to show with ``doc`` (the plan guests see) on the Lights
    tab. See :func:`plan.reach.tabs_for`: a card whose entity the plan
    binds is hidden on every tab, and a tab left empty goes away."""
    return plan_reach.tabs_for(tabs, doc)


def with_usa_rows(tabs):
    """For an admin: ``tabs`` with every TV room back on the TVs tab, so its
    "Internet via USA" row shows even when a published plan binds all of the
    room's HA cards (or every room's, which drops the tab). Only the rooms
    come back, with the cards still left on them (none, if the plan binds
    them all): the plan's cards stay hidden, and guests never get this."""
    full = next((t for t in TABS if t["key"] == "tvs"), None)
    if full is None:
        return tabs
    shown = next((t for t in tabs if t["key"] == "tvs"), None)
    have = shown["devices"] if shown else {}
    groups = {name: have.get(name, []) for name in full["devices"]
              if name in have or usa_tv_key(name) in USA_TV_KEYS}
    by_key = {t["key"]: t for t in tabs}
    by_key["tvs"] = {**full, "devices": groups}
    return [by_key[t["key"]] for t in TABS if t["key"] in by_key]


def device_control_view(request):
    """Render the device control page shell with tab definitions. With a
    published floor plan the Lights tab shows the plan (plan-view.js, never
    the editor) and the page opens on it. An admin's ``?plan_preview=1``
    shows the draft the same way, published or not, with the tabs guests
    would get if it were published."""
    preview = request.GET.get("plan_preview") == "1" and is_admin(request)
    # One read of the published plan: the tabs, the plan and the shell's
    # fingerprint all come from this snapshot, so a publish landing
    # mid-request can't pair one plan's tabs with another's fingerprint.
    pub = plan_store.published()
    shown = plan_store.ensure_draft().doc if preview else (pub.doc if pub else None)
    tabs = plan_tabs(TABS, shown)
    usa_admin = usa.admin(request)
    if usa_admin:
        tabs = with_usa_rows(tabs)
    show_plan = shown is not None
    return render(request, "device_control/device_control.html", {
        "tabs": tabs,
        "initial_tab": "lights" if show_plan else tabs[0]["key"],
        "plan_published": pub is not None,
        "plan_preview": preview,
        "show_plan": show_plan,
        "tabs_sig": "" if preview else _tabs_sig(pub),
        "press_ms": json.dumps(press_feedback_ms()),
        # The TVs tab's "Internet via USA" rows (usa.py): admins only.
        "usa_admin": usa_admin,
        "usa_cfg": usa.page_config(request) if usa_admin else None,
    })


#: How long a cover panel button shows each result of a press (#80): green
#: "Sent", then red "Not sent" or amber "Not confirmed", and how long it
#: waits for a reply before saying "Not confirmed". Tests shorten or
#: lengthen them with the DC_PRESS_FEEDBACK setting ("poll", the page's
#: regular states read, lets a test tell it apart from a press's own read).
PRESS_FEEDBACK_MS = {"sent": 1500, "result": 3000, "no_reply": 8000, "poll": 5000}


def press_feedback_ms():
    from django.conf import settings
    out = dict(PRESS_FEEDBACK_MS)
    out.update(getattr(settings, "DC_PRESS_FEEDBACK", None) or {})
    return out


def _tabs_sig(pub):
    """The guest tab shell's fingerprint for the published-plan snapshot
    ``pub`` (or None; see plan.reach.tabs_signature)."""
    return plan_reach.tabs_signature(TABS, pub.doc if pub else None)


def device_control_scenes(request):
    """AJAX endpoint: the scenes for the Scenes tab, or 502 when HA is down."""
    try:
        return JsonResponse({"scenes": get_scenes()})
    except HA_ERRORS as exc:
        logger.warning("Scenes fetch failed: %s", exc)
        return JsonResponse({"error": str(exc)}, status=502)


@require_POST
def device_control_scene_action(request):
    """AJAX endpoint: activate a scene. Expects JSON body: { scene_id }."""
    try:
        body = json.loads(request.body)
    except (json.JSONDecodeError, ValueError):
        return JsonResponse({"error": "Invalid JSON"}, status=400)
    scene_id = body.get("scene_id") if isinstance(body, dict) else None
    if not isinstance(scene_id, str) or not scene_id.startswith("scene."):
        return JsonResponse({"error": "Invalid scene_id"}, status=400)
    try:
        if scene_id not in {s["id"] for s in get_scenes()}:
            return JsonResponse({"error": "Unknown scene"}, status=400)
        activate_scene(scene_id)
    except (HAError, BrokerError, RuntimeError) as exc:
        return JsonResponse({"ok": False, "error": str(exc)}, status=502)
    return JsonResponse({"ok": True})


def device_control_states(request):
    """
    AJAX endpoint: fetch current states for all configured entities.

    Returns JSON: { entity_id: { state, friendly_name, current_position? } }
    """
    # The entity list and the X-DC-Tabs fingerprint from one snapshot.
    pub = plan_store.published()
    all_ids = plan_store.old_route_ids(get_all_entity_ids(), pub)
    try:
        raw_states = get_entity_states(all_ids)
    except HA_ERRORS as exc:
        logger.warning("States fetch failed: %s", exc)
        response = JsonResponse({"error": str(exc)}, status=502)
        response["X-DC-Tabs"] = _tabs_sig(pub)
        return response

    result = {}
    due = appliances.pending_for_display(raw_states)
    for eid, data in raw_states.items():
        attrs = data.get("attributes", {})
        entry = {
            "state": data.get("state", "unknown"),
            "friendly_name": attrs.get("friendly_name", eid),
        }
        # A heater on a guest's auto-off: when it goes off ("8:25 PM", hub time).
        off_at = appliances.off_at(eid, data, due)
        if off_at:
            entry["off_at"] = off_at
            entry["until"] = appliances.until(off_at)
        # Include position for covers
        pos = attrs.get("current_position")
        if pos is not None:
            entry["current_position"] = pos
        # Include brightness info for lights
        brightness = attrs.get("brightness")
        if brightness is not None:
            entry["brightness"] = brightness  # 0-255
        color_modes = attrs.get("supported_color_modes")
        if color_modes:
            entry["supported_color_modes"] = color_modes
        result[eid] = entry

    response = JsonResponse(result)
    response["X-DC-Tabs"] = _tabs_sig(pub)
    return response


@require_POST
def device_control_action(request):
    """
    AJAX endpoint: perform an action on a device.

    Expects JSON body: { entity_id, action, type }
      - entity_id: e.g. "switch.living_room_tv_socket_1"
      - action: e.g. "on", "off", "toggle", "open", "close", "stop"
      - type: e.g. "switch", "light", "cover", "media_player"
    """
    try:
        body = json.loads(request.body)
    except (json.JSONDecodeError, ValueError):
        return JsonResponse({"error": "Invalid JSON"}, status=400)

    entity_id = body.get("entity_id", "") if isinstance(body, dict) else ""
    action = body.get("action", "") if isinstance(body, dict) else ""

    # Validate entity is in our config (and not owned by a published floor plan)
    allowed = _catalog_ids_for_guests()
    if not isinstance(entity_id, str) or entity_id not in allowed:
        return JsonResponse({"error": "Entity not allowed"}, status=403)

    # The service domain comes from the authorised entity, never from the
    # request's "type" (a light id with type "switch" mustn't reach switch.*).
    device_type = entity_id.split(".", 1)[0]
    type_map = SERVICE_MAP.get(device_type)
    if not type_map:
        return JsonResponse({"error": f"Unknown device type: {device_type}"}, status=400)

    service_info = type_map.get(action) if isinstance(action, str) else None
    if not service_info:
        return JsonResponse({"error": f"Unknown action: {action}"}, status=400)

    domain, service = service_info

    # Pass brightness for light dimming
    extra_data = None
    try:
        if device_type == "light" and action == "on":
            brightness = body.get("brightness")
            if brightness is not None:
                extra_data = {"brightness": max(0, min(255, int(brightness)))}
        elif device_type == "cover" and action == "set_position":
            position = body.get("position")
            if position is not None:
                extra_data = {"position": max(0, min(100, int(position)))}
    except (TypeError, ValueError):
        return JsonResponse({"error": "Invalid value"}, status=400)

    timed = entity_id in appliances.AUTO_OFF_IDS
    if timed and action not in ("on", "off"):
        # A toggle's direction isn't known until HA has acted, so it can't
        # start or clear the auto-off; the page only sends on and off.
        return JsonResponse({"error": "That device only turns on or off"}, status=400)

    def send(turn_on):
        if timed:
            svc = type_map["on" if turn_on else "off"][1]
        else:
            svc = service
        return call_service(domain, svc, entity_id, extra_data=extra_data)

    try:
        # The same rule as voice: on by anyone but an admin starts the
        # auto-off countdown; off (or an admin's on) clears it.
        success, error, at = appliances.switch_timed(entity_id, action == "on",
                                                     is_admin(request), send)
    except HA_ERRORS as exc:
        success, error, at = False, str(exc), None

    if success:
        body = {"ok": True, "entity_id": entity_id, "action": action}
        if at is not None:
            body["off_at"] = appliances.clock(at)
            body["until"] = appliances.until(at)
        return JsonResponse(body)
    else:
        # 500: Home Assistant did its part; the auto-off couldn't be saved.
        code = appliances.timer_code(error)
        if code in appliances.TIMER_ERRORS:
            # "on": the device is on after all (the page shows it, and the
            # message), with the off time still pending in memory, if any.
            body = {"ok": False, "error": error, "on": code in appliances.STILL_ON}
            if at is not None:
                body["off_at"] = appliances.clock(at)
                body["until"] = appliances.until(at)
            return JsonResponse(body, status=500)
        return JsonResponse({"ok": False, "error": error}, status=502)
