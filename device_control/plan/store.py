"""Draft, publish, history and the guest rules for the floor plan.

Every write runs in one transaction (the runtime's SQLite opens write
transactions IMMEDIATE, so two writers queue rather than interleave) and
takes the next number from the app-wide :class:`PlanCounter`.
"""

import copy
import logging

from django.db import transaction
from django.db.models import Subquery
from django.utils import timezone

from ..models import Plan, PlanCounter, PlanMedia, PlanRevision
from . import schema

logger = logging.getLogger(__name__)

KEEP_REVISIONS = 20


class Stale(Exception):
    """The caller's revision isn't the current one (HTTP 409)."""

    def __init__(self, current):
        self.current = current
        super().__init__(f"stale; current revision is {current}")


class NotFound(Exception):
    pass


def _next_revision():
    counter, _ = PlanCounter.objects.select_for_update().get_or_create(pk=1)
    counter.value += 1
    counter.save(update_fields=["value"])
    return counter.value


def _user(user):
    return getattr(user, "username", "") or ""


def media_exists(media_id):
    return PlanMedia.objects.filter(pk=media_id).exists()


def published():
    return Plan.objects.filter(state=Plan.PUBLISHED).first()


def draft():
    return Plan.objects.filter(state=Plan.DRAFT).first()


def ensure_draft(user=None):
    """The draft, made from the published plan (or empty) the first time."""
    d = draft()
    if d is not None:
        return d
    with transaction.atomic():
        d = draft()
        if d is None:
            pub = published()
            d = Plan.objects.create(
                state=Plan.DRAFT,
                doc=copy.deepcopy(pub.doc) if pub else schema.empty_doc(),
                revision=_next_revision(),
                updated_by=_user(user),
            )
    return d


def save_draft(doc, base_revision, user=None):
    """Replace the draft. Raises PlanInvalid (nothing changes) or Stale."""
    schema.validate(doc, media_exists)
    with transaction.atomic():
        # Don't load the stored doc (up to 1 MB of JSON, several times that
        # as objects); SQLite compares it for the no-op check.
        d = Plan.objects.select_for_update().filter(state=Plan.DRAFT).defer("doc").first()
        current = d.revision if d else None
        if d is None or base_revision != current:
            raise Stale(current)
        if Plan.objects.filter(pk=d.pk, doc=doc).exists():
            # Nothing changed: keep the revision and the row as they are.
            return d
        d.doc = doc
        d.schema_version = schema.SCHEMA_VERSION
        d.revision = _next_revision()
        d.updated_by = _user(user)
        d.save(update_fields=["doc", "schema_version", "revision", "updated_by", "updated_at"])
    return d


def publish(draft_revision, user=None):
    """Copy the draft to published. Raises Stale or PlanInvalid."""
    with transaction.atomic():
        d = Plan.objects.select_for_update().filter(state=Plan.DRAFT).first()
        if d is None or d.revision != draft_revision:
            raise Stale(d.revision if d else None)
        schema.validate(d.doc, media_exists)
        rev = _next_revision()
        now = timezone.now()
        Plan.objects.update_or_create(
            state=Plan.PUBLISHED,
            defaults={"doc": d.doc, "schema_version": d.schema_version,
                      "revision": rev, "updated_by": _user(user)},
        )
        PlanRevision.objects.create(revision=rev, doc=d.doc,
                                    schema_version=d.schema_version,
                                    published_at=now, published_by=_user(user))
        old = list(PlanRevision.objects.order_by("-revision")
                   .values_list("pk", flat=True)[KEEP_REVISIONS:])
        if old:
            PlanRevision.objects.filter(pk__in=old).delete()
    transaction.on_commit(_collect_media_safely)
    return Plan.objects.filter(state=Plan.PUBLISHED).defer("doc").first()


def restore(revision, base_revision, user=None):
    """Load a saved version into the draft (it isn't published)."""
    with transaction.atomic():
        old = PlanRevision.objects.filter(revision=revision).first()
        if old is None:
            raise NotFound(revision)
        d = Plan.objects.select_for_update().filter(state=Plan.DRAFT).first()
        if d is None or d.revision != base_revision:
            raise Stale(d.revision if d else None)
        d.doc = copy.deepcopy(old.doc)
        d.revision = _next_revision()
        d.updated_by = _user(user)
        d.save()
    return d


def discard(base_revision, user=None):
    """Throw the draft's changes away: the draft becomes the published plan."""
    with transaction.atomic():
        d = Plan.objects.select_for_update().filter(state=Plan.DRAFT).first()
        if d is None or d.revision != base_revision:
            raise Stale(d.revision if d else None)
        pub = published()
        d.doc = copy.deepcopy(pub.doc) if pub else schema.empty_doc()
        d.revision = _next_revision()
        d.updated_by = _user(user)
        d.save()
    return d


def remove(user=None):
    """Unpublish: guests get the list again. The draft and history stay, so
    the plan can be published again; the counter moves on either way."""
    with transaction.atomic():
        Plan.objects.filter(state=Plan.PUBLISHED).delete()
        _next_revision()


def has_unpublished_changes():
    """Compared in the database: the docs are up to 1 MB of JSON each, and
    this runs after every save."""
    drafts = Plan.objects.filter(state=Plan.DRAFT)
    if not drafts.exists():
        return False
    pub = Plan.objects.filter(state=Plan.PUBLISHED).values("doc")[:1]
    if not pub.exists():
        return not drafts.filter(doc=schema.empty_doc()).exists()
    return not drafts.filter(doc=Subquery(pub)).exists()


def floors_summary(doc):
    """'3 floors and Outside', as the Settings card and Publish say it."""
    floors = (doc or {}).get("floors", [])
    indoor = sum(1 for f in floors if f.get("kind") != "outside")
    text = f"{indoor} floor" + ("" if indoor == 1 else "s")
    return text + (" and Outside" if len(floors) > indoor else "")


def status():
    pub = Plan.objects.filter(state=Plan.PUBLISHED).first()
    d = Plan.objects.filter(state=Plan.DRAFT).defer("doc").first()
    return {
        "published": bool(pub),
        "published_revision": pub.revision if pub else None,
        "published_at": pub.updated_at.isoformat() if pub else None,
        "published_by": pub.updated_by if pub else None,
        "published_summary": floors_summary(pub.doc) if pub else "",
        "draft_revision": d.revision if d else None,
        "draft_saved_at": d.updated_at.isoformat() if d else None,
        "unpublished_changes": has_unpublished_changes(),
    }


def history():
    return [{"revision": r.revision, "published_at": r.published_at.isoformat(),
             "published_by": r.published_by}
            for r in PlanRevision.objects.order_by("-revision")[:KEEP_REVISIONS]]


# --- the guest rules -------------------------------------------------------


def placed_devices(doc):
    """Device ids drawn on a floor: a pin on one of the plan's floors, or a
    shade bound to a window or door (its button sits on the opening)."""
    floors = {f["id"] for f in doc.get("floors", [])}
    placed = {p["device"] for p in doc.get("pins", []) if p["floor"] in floors}
    placed |= {o["device"] for o in doc.get("openings", []) if o.get("device")}
    return placed


def guest_devices(doc):
    """The one guest-eligibility rule: devices that are linked, not hidden,
    and are placed on a floor (see :func:`placed_devices`) or are in More
    controls. Returns ``{device_id: device}`` in document order."""
    if not doc:
        return {}
    pinned = placed_devices(doc)
    return {d["id"]: d for d in doc.get("devices", [])
            if d.get("entity_id") and not d.get("hidden")
            and (d["id"] in pinned or d.get("in_more_controls"))}


def guest_entities(doc):
    return {d["entity_id"] for d in guest_devices(doc).values()}


def bound_entities(doc):
    return {d["entity_id"] for d in (doc or {}).get("devices", []) if d.get("entity_id")}


def floor_off_targets(doc, floor_id):
    """Entity ids Floor off turns off: lights whose home floor is
    ``floor_id``, with floor off on, filtered to the guest set first and
    then de-duplicated by entity (document order)."""
    out, seen = [], set()
    for d in guest_devices(doc).values():
        if d["kind"] != "light" or d.get("floor") != floor_id or not d.get("in_floor_off"):
            continue
        if d["entity_id"] in seen:
            continue
        seen.add(d["entity_id"])
        out.append(d["entity_id"])
    return out


def old_route_ids(catalog_ids):
    """The entities the pre-plan ``/api/states/`` and ``/api/action/`` may
    touch: the catalog, minus every entity the published plan binds. A
    bound entity belongs to the plan and only the plan route (which carries
    ``plan_revision``) controls it, whether or not guests can reach it there.
    Unbound catalog controls (TV, Sonos, the tabs we keep) work as before."""
    catalog_ids = set(catalog_ids)
    pub = published()
    if pub is None:
        return catalog_ids
    return catalog_ids - bound_entities(pub.doc)

def guest_set_names(doc, catalog=None):
    """``{entity_id: name}`` guests can reach with ``doc`` published, or
    with no plan (``doc`` None) the catalog's lights and shades."""
    if doc is None:
        return dict(catalog or {})
    return {d["entity_id"]: d["label"] for d in guest_devices(doc).values()
            if d["kind"] in ("light", "shade")}


def publish_check(doc, current_doc, catalog_lights_shades, live_entity_ids=None):
    """What the Publish check sheet lists for the draft ``doc``.

    ``current_doc`` is the published plan (None when nothing is published,
    in which case guests use ``catalog_lights_shades``, ``{entity_id: name}``).
    ``live_entity_ids`` is the set of entities Home Assistant has now (None
    when it couldn't be asked).
    """
    devices = doc.get("devices", [])
    pinned = placed_devices(doc)
    broken = []
    if live_entity_ids is not None:
        broken = [{"device_id": d["id"], "label": d["label"], "entity_id": d["entity_id"]}
                  for d in devices if d.get("entity_id") and d["entity_id"] not in live_entity_ids]
    not_linked = [{"device_id": d["id"], "label": d["label"]}
                  for d in devices if not d.get("entity_id") and not d.get("hidden")]
    nowhere = [{"device_id": d["id"], "label": d["label"]}
               for d in devices if d.get("entity_id") and not d.get("hidden")
               and d["id"] not in pinned and not d.get("in_more_controls")]
    before = guest_set_names(current_doc, catalog_lights_shades)
    after = guest_set_names(doc)
    lost = [{"entity_id": e, "name": n} for e, n in sorted(before.items(), key=lambda kv: kv[1])
            if e not in after]
    return {"broken_links": broken, "not_linked": not_linked, "not_placed": nowhere,
            "losing_access": lost}


# --- media garbage collection ---------------------------------------------


def media_in_use():
    used = set()
    for p in Plan.objects.all():
        used |= schema.media_ids(p.doc)
    for r in PlanRevision.objects.all():
        used |= schema.media_ids(r.doc)
    return used


def _collect_media_safely():
    from . import media

    try:
        media.collect(media_in_use())
    except Exception:  # noqa: BLE001 - cleanup must never break a publish
        logger.warning("Plan photo cleanup failed", exc_info=True)
