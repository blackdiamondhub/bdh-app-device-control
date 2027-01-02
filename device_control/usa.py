"""TVs tab: "Internet via USA" (issue #82). Admins only.

The hub owns the route: the UniFi console, its key, the pinned traffic route and which UniFi client
each TV is (hub Settings -> Network routes). This app only shows the hub's answer and forwards an
admin's change with the action ticket the page got from the hub (``bdh.actionTicket``) for exactly
``{route, tv, on}``. The hub re-checks the admin, the grant and the mapping before it touches UniFi;
a guest can't get a ticket, so these views refusing guests is only the first of those checks.

A ``set`` is never retried here: ``unconfirmed`` means the write may or may not have landed, and the
page reads the status again instead.
"""
import json
import logging

from bdh_sdk import is_admin
from bdh_sdk import network_routes as nr
from bdh_sdk.appliances import ticket as request_ticket
from bdh_sdk.identity import signed_admin
from django.http import JsonResponse
from django.views.decorators.http import require_GET, require_POST

from .device_config import USA_TV_KEYS

log = logging.getLogger(__name__)

ROUTE = "tvs_via_usa"


def admin(request):
    """An admin, by the hub's signature when there is one: in a container every request carries the
    hub-signed identity, and only a staff user in *admin mode* counts (a staff user viewing in guest
    mode is not). Without the hub's middleware (dev runserver, unit tests) the Django user decides."""
    identity = getattr(request, "bdh_identity", None)
    if identity is not None:
        return signed_admin(identity)
    return is_admin(request)


#: What the page says for a refusal (``RouteError.code``); anything else gets DEFAULT_MESSAGE.
MESSAGES = {
    "admin_only": "Only an admin can change this.",
    "not_admitted": "Only an admin can change this.",
    "forbidden": "This app isn't allowed to change the USA route. Check its permissions in Settings.",
    "bad_ticket": "That took too long. Try again.",
    "authority_changed": "Your sign-in or the app's access changed. Reload and try again.",
    "config_changed": "The USA settings changed. Try again.",
    "busy": "Another change is in progress. Try again in a moment.",
    "route_invalid": "The route was changed in UniFi. Fix it in Settings\u00a0\u2192 Network\u00a0routes.",
    "stopped": "Changes are stopped in Settings\u00a0\u2192 Network\u00a0routes.",
    "not_configured": "Not set up yet (Settings\u00a0\u2192 Network\u00a0routes).",
    "unifi_error": "UniFi didn't take the change, so nothing changed. Try again.",
    "invalid": "That TV can't be changed here.",
    # From the hub's ticket mint (bdh.actionTicket), before anything is sent.
    "not_found": "That TV isn't set up. Pick it in Settings\u00a0\u2192 Network\u00a0routes.",
    "not_granted": "This app isn't allowed to change the USA route. Check its permissions in Settings.",
    "rate_limited": "Too many changes at once. Wait a moment and try again.",
    "no_shell": "Open Controls on the hub to change this.",
}
DEFAULT_MESSAGE = "Couldn't change it. Try again."

#: HTTP status for a refused ``set`` (anything else: 409).
HTTP = {"invalid": 400, "bad_ticket": 400, "forbidden": 403, "authority_changed": 403,
        "admin_only": 403, "unifi_error": 502, "unavailable": 502}

STATUS_KEYS = ("seq", "route_state", "tunnel", "stop_state")
TV_KEYS = ("key", "label", "mode", "state")


def page_config(request):
    """What usa.js needs (the admin's page only)."""
    from django.middleware.csrf import get_token
    from django.urls import reverse

    return {"status_url": reverse("device_control_usa"), "set_url": reverse("device_control_usa_set"),
            "csrf": get_token(request), "messages": MESSAGES, "default_message": DEFAULT_MESSAGE}


def _no(code, status):
    return JsonResponse({"ok": False, "error": code, "message": MESSAGES.get(code, DEFAULT_MESSAGE)},
                        status=status)


def _public(answer):
    """Only the fields the page draws (no surprises if the hub adds more)."""
    out = {k: answer.get(k) for k in STATUS_KEYS}
    out["tvs"] = [{k: tv.get(k) for k in TV_KEYS} for tv in answer.get("tvs") or () if isinstance(tv, dict)]
    return out


@require_GET
def usa_status(request):
    if not admin(request):
        return _no("admin_only", 403)
    try:
        answer = nr.status(ROUTE)
    except nr.RouteError as exc:
        log.warning("USA route status: %s", exc.code)
        return _no(exc.code, 502)
    resp = JsonResponse({"ok": True, **_public(answer)})
    resp["Cache-Control"] = "no-store"
    return resp


@require_POST
def usa_set(request):
    if not admin(request):
        return _no("admin_only", 403)
    try:
        body = json.loads(request.body or b"{}")
    except (ValueError, TypeError):
        return _no("invalid", 400)
    if not isinstance(body, dict):
        return _no("invalid", 400)
    tv, on, rid = body.get("tv"), body.get("on"), body.get("request_id")
    # Only this app's own TV keys, and never anything that looks like an address: which UniFi
    # client a TV is lives in the hub (Settings), not here.
    if not isinstance(tv, str) or tv not in USA_TV_KEYS or not isinstance(on, bool):
        return _no("invalid", 400)
    ticket = request_ticket(request)
    if ticket is None:
        return _no("bad_ticket", 400)
    try:
        answer = nr.set(ROUTE, tv, on, ticket=ticket, request_id=rid)
    except ValueError:
        return _no("invalid", 400)
    except nr.RouteError as exc:
        log.warning("USA route %s -> %s: refused (%s)", tv, on, exc.code)
        return _no(exc.code, HTTP.get(exc.code, 409))
    # Only the outcome: the page reads the status again (no stale TV list from the write path).
    return JsonResponse({"ok": True, "result": answer.get("result"), "seq": answer.get("seq")})
