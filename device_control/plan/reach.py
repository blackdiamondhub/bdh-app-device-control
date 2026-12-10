"""What guests can reach on the Controls page, with or without a plan.

One place decides it, for the page and for the Publish check:

* **No plan:** every card of every tab (the catalog in ``device_config``).
* **A plan:** the plan's guest set (:func:`store.guest_devices`, every kind)
  on the Lights tab, plus the cards left on the other tabs. A card whose
  entity the plan binds is hidden on every tab (TVs and Sonos too): the old
  routes refuse a bound entity, so its card could only fail. A tab whose
  cards are all hidden goes away. The Lights tab's old list is replaced by
  the plan, so its cards aren't reachable.
"""

from . import store

PLAN_TAB = "lights"


def tabs_for(tabs, doc):
    """The tabs to show with ``doc`` (the plan guests see, or None)."""
    if doc is None:
        return list(tabs)
    bound = store.bound_entities(doc)
    out = []
    for tab in tabs:
        if tab["key"] == PLAN_TAB or not tab["devices"]:
            out.append(tab)
            continue
        groups = {}
        for name, devices in tab["devices"].items():
            left = [d for d in devices if d["entity_id"] not in bound]
            if left:
                groups[name] = left
        if groups:
            out.append({**tab, "devices": groups})
    return out


def tabs_signature(tabs, doc):
    """A short fingerprint of the tab shell guests get with ``doc``: which
    tabs exist and which cards each holds, and whether the plan is shown.
    A page compares it with the server's on every states poll and reloads
    when it differs (a plan published, removed or re-bound since it loaded),
    so it never shows a card the server now refuses."""
    import hashlib
    import json

    shape = [doc is not None] + [
        [t["key"], sorted(d["entity_id"] for ds in t["devices"].values() for d in ds)]
        for t in tabs_for(tabs, doc)]
    return hashlib.sha1(json.dumps(shape).encode()).hexdigest()[:12]


def card_entities(tabs, doc):
    """``{entity_id: name}`` of the cards guests see with ``doc``."""
    out = {}
    for tab in tabs_for(tabs, doc):
        if doc is not None and tab["key"] == PLAN_TAB:
            continue
        for group, devices in tab["devices"].items():
            for d in devices:
                name = d.get("name") or d["entity_id"]
                where = d.get("room") or group
                out.setdefault(d["entity_id"], name if where in name else f"{where} {name}")
    return out


def reachable(tabs, doc):
    """``{entity_id: name}`` guests can control with ``doc`` published (None:
    no plan), every kind."""
    out = card_entities(tabs, doc)
    if doc is not None:
        for d in store.guest_devices(doc).values():
            out.setdefault(d["entity_id"], d["label"])
    return out


def losing(tabs, current_doc, draft_doc):
    """What guests reach now and won't after ``draft_doc`` is published,
    sorted by name: ``[{entity_id, name}]``."""
    before = reachable(tabs, current_doc)
    after = reachable(tabs, draft_doc)
    return [{"entity_id": e, "name": n} for e, n in sorted(before.items(), key=lambda kv: (kv[1], kv[0]))
            if e not in after]
