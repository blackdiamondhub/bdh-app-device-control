"""Tests for the Controls floor plan (issue #22): validator, draft and
publish, the guest set, guest actions, floor off, the pre-plan routes,
photos and Download/Import."""

import copy
import io
import json
import os
import shutil
import subprocess
import sys
import tempfile
import uuid
import zipfile
from unittest.mock import patch

from django.conf import settings as django_settings
from django.contrib.auth import get_user_model
from django.contrib.staticfiles.testing import StaticLiveServerTestCase
from django.test import TestCase, override_settings, tag
from django.urls import reverse

from .device_config import get_all_entity_ids
from .models import Plan, PlanCounter, PlanMedia, PlanRevision
from .plan import archive, imaging, schema, store
from .plan import media as plan_media


def U():
    return str(uuid.uuid4())


CATALOG_LIGHT = "light.master_bedroom_main_lights"
CATALOG_SWITCH = sorted(e for e in get_all_entity_ids() if e.startswith("switch."))[0]


class Doc:
    """A small plan: two rooms sharing part of a wall (the long wall of A is
    split where B's wall meets it), a window with a shade, a door, furniture
    and a set of devices that covers every guest-set case."""

    def __init__(self):
        self.floor = U()
        self.floor2 = U()
        v = {k: U() for k in "abcdefg"}
        self.v = v
        pts = {"a": (0, 0), "b": (120, 0), "c": (120, 60), "d": (120, 120), "e": (0, 120),
               "f": (240, 0), "g": (240, 60)}
        self.vertices = [{"id": v[k], "floor": self.floor, "x": x, "y": y} for k, (x, y) in pts.items()]
        e = {k: U() for k in ("ab", "bc", "cd", "de", "ea", "bf", "fg", "gc")}
        self.e = e
        self.edges = [{"id": e[k], "floor": self.floor, "v1": v[k[0]], "v2": v[k[1]], "kind": "wall"}
                      for k in e]
        self.room_a, self.room_b = U(), U()
        self.rooms = [
            {"id": self.room_a, "floor": self.floor, "name": "Living", "outdoor": False,
             "loop": [{"edge": e[k], "reversed": False} for k in ("ab", "bc", "cd", "de", "ea")]},
            {"id": self.room_b, "floor": self.floor, "name": "Office", "outdoor": False,
             "loop": [{"edge": e["bf"], "reversed": False}, {"edge": e["fg"], "reversed": False},
                      {"edge": e["gc"], "reversed": False}, {"edge": e["bc"], "reversed": True}]},
        ]
        self.dev = {k: U() for k in ("light", "hidden", "nopin", "more", "shade", "switch_hidden",
                                     "dup", "unlinked", "other_floor", "heater")}
        d = self.dev

        def device(key, entity, kind="light", **kw):
            base = {"id": d[key], "entity_id": entity, "label": key.title(), "icon": None,
                    "kind": kind, "floor": self.floor, "counts_as": "inside", "in_floor_off": True,
                    "hidden": False, "in_more_controls": False}
            base.update(kw)
            return base

        self.devices = [
            device("light", CATALOG_LIGHT, icon="ceiling"),
            device("hidden", "light.hidden_lamp", hidden=True),
            device("nopin", "light.no_pin"),
            device("more", "light.in_more", in_more_controls=True),
            device("shade", "cover.living_shade", kind="shade", icon="shade", in_floor_off=False),
            device("switch_hidden", CATALOG_SWITCH, kind="switch", hidden=True),
            device("dup", CATALOG_LIGHT),
            device("unlinked", None),
            device("other_floor", "light.upstairs", floor=self.floor2),
            device("heater", "switch.patio_deck_heaters", kind="heater", in_floor_off=False),
        ]
        self.window = U()
        self.openings = [
            {"id": self.window, "edge": e["ab"], "offset": 60, "width": 36, "kind": "window",
             "hinge": "start", "swing": "left", "opens_into": None, "device": d["shade"]},
            {"id": U(), "edge": e["bc"], "offset": 30, "width": 32, "kind": "door",
             "hinge": "end", "swing": "right", "opens_into": self.room_b, "device": None},
        ]
        self.furniture = [{"id": U(), "floor": self.floor, "kind": "sofa", "x": 10, "y": 90,
                           "w": 84, "h": 36, "rotation": 0, "mirror": False}]

        def pin(key, floor=None, x=50, y=50):
            return {"id": U(), "device": d[key], "floor": floor or self.floor, "x": x, "y": y}

        self.pins = [pin("light"), pin("hidden"), pin("shade"), pin("switch_hidden"), pin("dup", x=70),
                     pin("unlinked"), pin("other_floor", floor=self.floor2), pin("heater")]

    def build(self):
        return copy.deepcopy({
            "schema_version": 1,
            "floors": [{"id": self.floor, "name": "Main floor", "order": 1, "kind": "indoor"},
                       {"id": self.floor2, "name": "Upper floor", "order": 2, "kind": "indoor"}],
            "vertices": self.vertices, "edges": self.edges, "rooms": self.rooms,
            "openings": self.openings, "furniture": self.furniture, "devices": self.devices,
            "pins": self.pins,
        })


def device_by(doc, did):
    return next(d for d in doc["devices"] if d["id"] == did)


class IconGuessTests(TestCase):
    """The server's keyword table decides default icons (single source)."""

    def test_table(self):
        cases = [
            ("Kitchen island pendants", "", "light.k", "pendant"),
            ("Dining chandelier", "", "light.d", "chandelier"),
            ("Hall wall lights", "", "light.h", "sconce"),
            ("Hallway", "", "light.hw", "ceiling"),      # "wall" is a whole word only
            ("Track", "", "light.t", "track"),
            ("Under-cabinet", "", "light.u", "strip"),
            ("Under cabinet lights", "", "light.u2", "strip"),
            ("Stair steps", "", "light.s", "strip"),
            ("Reading lamp", "", "light.l", "lamp"),
            ("Fireplace embers", "", "light.f", "fireplace"),
            ("Porch", "", "light.p", "flood"),
            ("Porch fan", "", "switch.pf", "fan"),
            ("Patio heaters", "", "switch.ph", "heater"),
            ("Bath exhaust", "", "switch.bx", "fan"),
            ("Great room", "", "cover.gr", "shade"),
            ("Ceiling", "", "fan.c", "fan"),
            ("Garage outlet", "", "switch.g", "switch"),
            ("Main lights", "", "light.m", "ceiling"),
            ("Lights", "exterior", "light.e", "flood"),
            ("Lampshade", "", "light.x", "ceiling"),    # no partial words
        ]
        for name, area, eid, want in cases:
            with self.subTest(name=name):
                self.assertEqual(schema.guess_icon(name, area, eid), want)

    def test_every_guess_is_a_valid_icon(self):
        for icon, _words in schema.ICON_KEYWORDS:
            self.assertIn(icon, schema.ICONS)
        for eid in ("light.a", "switch.a", "cover.a", "fan.a"):
            self.assertIn(schema.guess_icon("x", "", eid), schema.ICONS)

class ValidatorTests(TestCase):
    def setUp(self):
        self.p = Doc()
        self.doc = self.p.build()

    def assertInvalid(self, doc, path_part, media_exists=lambda m: False):
        with self.assertRaises(schema.PlanInvalid) as cm:
            schema.validate(doc, media_exists)
        paths = " ".join(p + " " + m for p, m in cm.exception.errors)
        self.assertIn(path_part, paths)
        return cm.exception

    def test_valid_plan_with_partly_shared_wall(self):
        self.assertIs(schema.validate(self.doc), self.doc)

    def test_empty_doc_is_valid(self):
        schema.validate(schema.empty_doc())

    def test_unknown_icon_rejected(self):
        self.doc["devices"][0]["icon"] = "disco_ball"
        self.assertInvalid(self.doc, "$.devices[0].icon")

    def test_every_icon_accepted(self):
        for icon in schema.ICONS:
            self.doc["devices"][0]["icon"] = icon
            schema.validate(self.doc)

    def test_unknown_field_rejected(self):
        self.doc["devices"][0]["onclick"] = "x"
        self.assertInvalid(self.doc, "$.devices[0].onclick")

    def test_hidden_and_more_controls_rejected(self):
        self.doc["devices"][1]["in_more_controls"] = True
        self.assertInvalid(self.doc, "hidden and in More controls")

    def test_kind_domain_map(self):
        ok = [("light", "light.x"), ("light", "switch.x"), ("fan", "fan.x"), ("fan", "switch.x"),
              ("heater", "switch.x"), ("switch", "switch.x"), ("shade", "cover.x")]
        bad = [("shade", "light.x"), ("heater", "fan.x"), ("light", "cover.x"), ("switch", "light.x")]
        for kind, eid in ok:
            self.doc["devices"][0].update(kind=kind, entity_id=eid)
            schema.validate(self.doc)
        for kind, eid in bad:
            self.doc["devices"][0].update(kind=kind, entity_id=eid)
            self.assertInvalid(self.doc, "$.devices[0].entity_id")

    def test_entity_domain_outside_the_app_rejected(self):
        self.doc["devices"][0]["entity_id"] = "lock.front_door"
        self.assertInvalid(self.doc, "$.devices[0].entity_id")

    def test_edge_in_three_rooms_rejected(self):
        e = self.p.e
        third = {"id": U(), "floor": self.p.floor, "name": "Ghost", "outdoor": False,
                 "loop": [{"edge": e["bf"], "reversed": False}, {"edge": e["fg"], "reversed": False},
                          {"edge": e["gc"], "reversed": False}, {"edge": e["bc"], "reversed": True}]}
        self.doc["rooms"].append(third)
        self.assertInvalid(self.doc, "at most 2 can share a wall")

    def test_open_loop_rejected(self):
        self.doc["rooms"][0]["loop"].pop()
        self.assertInvalid(self.doc, "$.rooms[0].loop")

    def test_self_crossing_loop_rejected(self):
        # A bow tie: a(0,0) -> b(120,0) -> e(0,120) -> d(120,120) -> a
        v, f = self.p.v, self.p.floor
        e1, e2, e3, e4 = U(), U(), U(), U()
        self.doc["edges"] += [
            {"id": e1, "floor": f, "v1": v["b"], "v2": v["e"], "kind": "wall"},
            {"id": e2, "floor": f, "v1": v["d"], "v2": v["a"], "kind": "wall"},
        ]
        self.doc["rooms"].append({"id": U(), "floor": f, "name": "Bow", "outdoor": False, "loop": [
            {"edge": self.p.e["ab"], "reversed": False}, {"edge": e1, "reversed": False},
            {"edge": self.p.e["de"], "reversed": True}, {"edge": e2, "reversed": False}]})
        self.assertInvalid(self.doc, "crosses itself")

    def test_reference_to_other_floor_rejected(self):
        self.doc["edges"][0]["floor"] = self.p.floor2
        self.assertInvalid(self.doc, "is on another floor")

    def test_dangling_references_rejected(self):
        self.doc["pins"][0]["device"] = U()
        self.assertInvalid(self.doc, "$.pins[0].device")
        doc = self.p.build()
        doc["openings"][0]["edge"] = U()
        self.assertInvalid(doc, "$.openings[0].edge")

    def test_window_device_must_be_shade(self):
        self.doc["openings"][0]["device"] = self.p.dev["light"]
        self.assertInvalid(self.doc, "only a shade")

    def test_opening_must_fit_its_wall(self):
        self.doc["openings"][0]["offset"] = 110
        self.assertInvalid(self.doc, "doesn't fit")

    def test_markup_and_urls_rejected(self):
        for bad in ("<b>x</b>", "http://evil", "javascript:alert(1)", "a\x00b", "x" * 81, " "):
            doc = self.p.build()
            doc["rooms"][0]["name"] = bad if bad != " " else "<"
            self.assertInvalid(doc, "$.rooms[0].name")

    def test_bounds(self):
        self.doc["vertices"][0]["x"] = 100_001
        self.assertInvalid(self.doc, "$.vertices[0].x")
        doc = self.p.build()
        doc["vertices"][0]["x"] = True
        self.assertInvalid(doc, "$.vertices[0].x")
        doc = self.p.build()
        doc["vertices"][0]["x"] = 1.5
        self.assertInvalid(doc, "$.vertices[0].x")

    def test_limits(self):
        doc = self.p.build()
        doc["floors"] = [{"id": U(), "name": f"F{i}", "order": i, "kind": "indoor"} for i in range(11)]
        self.assertInvalid(doc, "at most 10 floors")
        doc = schema.empty_doc()
        doc["furniture"] = [{}] * (schema.MAX_ELEMENTS + 1)
        self.assertInvalid(doc, "limit is 5000")
        doc = schema.empty_doc()
        doc["floors"] = [{"id": U(), "name": "x" * 80, "order": 1, "kind": "indoor"}]
        doc["junk"] = "x" * (schema.MAX_DOC_BYTES + 1)
        self.assertInvalid(doc, "the limit is")

    def test_duplicate_ids_rejected(self):
        self.doc["furniture"][0]["id"] = self.p.floor
        self.assertInvalid(self.doc, "used twice")

    def test_floor_kind(self):
        self.doc["floors"][0]["kind"] = "basement"
        self.assertInvalid(self.doc, "$.floors[0].kind")
        doc = self.p.build()
        doc["floors"][0]["kind"] = "outside"
        schema.validate(doc)

    def test_background_media_must_exist(self):
        mid = U()
        self.doc["floors"][0]["background"] = {"media_id": mid, "x": 0, "y": 0, "w": 100, "h": 100,
                                               "rotation": 0, "opacity": 0.5, "locked": True,
                                               "visible": True}
        self.assertInvalid(self.doc, "not an uploaded photo")
        schema.validate(self.doc, lambda m: m == mid)


def admin_client(test):
    user = get_user_model().objects.create_user("plan_admin", password="x", is_staff=True)
    test.client.force_login(user)
    return user


class PlanTestBase(TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, self.tmp, True)
        o = override_settings(DATA_DIR=self.tmp)
        o.enable()
        self.addCleanup(o.disable)
        self.p = Doc()
        self.doc = self.p.build()

    def publish_doc(self, doc=None, user=None):
        d = store.ensure_draft(user)
        d = store.save_draft(doc or self.doc, d.revision, user)
        return store.publish(d.revision, user)

    def post(self, name, body, **kw):
        return self.client.post(reverse(name), json.dumps(body), content_type="application/json", **kw)


class AdminOnlyTests(PlanTestBase):
    ADMIN_GETS = ["device_control_plan_settings", "device_control_plan_editor",
                  "device_control_plan_status", "device_control_plan_draft",
                  "device_control_plan_publish_check", "device_control_plan_export",
                  "device_control_plan_entities"]
    ADMIN_POSTS = ["device_control_plan_publish", "device_control_plan_restore",
                   "device_control_plan_discard", "device_control_plan_remove",
                   "device_control_plan_media_upload", "device_control_plan_import"]

    def test_every_editor_route_refuses_guests_and_non_staff(self):
        for login in (False, True):
            if login:
                user = get_user_model().objects.create_user("guest", password="x")
                self.client.force_login(user)
            for name in self.ADMIN_GETS:
                self.assertEqual(self.client.get(reverse(name)).status_code, 403, name)
            for name in self.ADMIN_POSTS:
                self.assertEqual(self.post(name, {}).status_code, 403, name)
            r = self.client.put(reverse("device_control_plan_draft"), "{}", content_type="application/json")
            self.assertEqual(r.status_code, 403)
            r = self.client.get(reverse("device_control_plan_media", args=[U()]))
            self.assertEqual(r.status_code, 403)
        self.assertFalse(Plan.objects.filter(state=Plan.PUBLISHED).exists())

    def test_preview_is_admin_only(self):
        r = self.client.get(reverse("device_control_plan") + "?preview=1")
        self.assertEqual(r.status_code, 403)
        admin_client(self)
        r = self.client.get(reverse("device_control_plan") + "?preview=1")
        self.assertEqual(r.status_code, 200)

    def test_settings_page_renders_for_admin(self):
        admin_client(self)
        r = self.client.get(reverse("device_control_plan_settings"))
        self.assertEqual(r.status_code, 200)
        self.assertContains(r, "No plan yet: guests see the list")
        self.assertContains(r, "Edit on a computer or tablet.")

    def test_settings_page_is_registered(self):
        from .plugin import spec
        self.assertEqual([p.url_name for p in spec.settings_pages], ["device_control_plan_settings"])
        for perm in ("ha.read:fan.*", "ha.call:fan.turn_on", "ha.call:fan.turn_off"):
            self.assertIn(perm, spec.permissions)


class DraftPublishTests(PlanTestBase):
    def setUp(self):
        super().setUp()
        self.user = admin_client(self)

    def get_draft(self):
        return self.client.get(reverse("device_control_plan_draft")).json()

    def put(self, doc, base):
        return self.client.put(reverse("device_control_plan_draft"),
                               json.dumps({"doc": doc, "base_revision": base}),
                               content_type="application/json")

    def test_save_reload(self):
        d = self.get_draft()
        r = self.put(self.doc, d["revision"])
        self.assertEqual(r.status_code, 200)
        again = self.get_draft()
        self.assertEqual(again["doc"], self.doc)
        self.assertEqual(again["revision"], r.json()["revision"])

    def test_editor_produced_doc_saves_and_publishes(self):
        """A plan written by the editor's adapter (captured from the gate run:
        rooms drawn as rects and a polygon, a shared wall, a door, a window
        with a bound shade, furniture and pinned lights) passes the validator
        and survives save, reload and publish unchanged."""
        path = os.path.join(os.path.dirname(__file__), "testdata", "adapter_doc.json")
        with open(path, encoding="utf-8") as f:
            doc = json.load(f)
        schema.validate(copy.deepcopy(doc))
        d = self.get_draft()
        r = self.put(doc, d["revision"])
        self.assertEqual(r.status_code, 200, r.content)
        self.assertEqual(self.get_draft()["doc"], doc)
        p = self.post("device_control_plan_publish", {"draft_revision": r.json()["revision"]})
        self.assertEqual(p.status_code, 200, p.content)
    def test_stale_save_is_409_and_changes_nothing(self):
        d = self.get_draft()
        first = self.put(self.doc, d["revision"]).json()["revision"]
        other = self.p.build()
        other["rooms"][0]["name"] = "Changed elsewhere"
        r = self.put(other, d["revision"])
        self.assertEqual(r.status_code, 409)
        self.assertIn("changed in another window", r.json()["error"])
        self.assertEqual(r.json()["current_revision"], first)
        self.assertEqual(self.get_draft()["doc"]["rooms"][0]["name"], "Living")

    def test_invalid_save_is_400_with_paths_and_changes_nothing(self):
        d = self.get_draft()
        self.put(self.doc, d["revision"])
        before = self.get_draft()
        bad = self.p.build()
        bad["devices"][0]["icon"] = "nope"
        r = self.put(bad, before["revision"])
        self.assertEqual(r.status_code, 400)
        self.assertIn("$.devices[0].icon", [e["path"] for e in r.json()["errors"]])
        self.assertEqual(self.get_draft(), before)

    def test_publish_and_stale_publish(self):
        d = self.get_draft()
        rev = self.put(self.doc, d["revision"]).json()["revision"]
        r = self.post("device_control_plan_publish", {"draft_revision": rev - 1})
        self.assertEqual(r.status_code, 409)
        self.assertFalse(Plan.objects.filter(state=Plan.PUBLISHED).exists())
        r = self.post("device_control_plan_publish", {"draft_revision": rev})
        self.assertEqual(r.status_code, 200)
        pub = store.published()
        self.assertEqual(pub.doc, self.doc)
        self.assertGreater(pub.revision, rev)
        self.assertEqual(PlanRevision.objects.count(), 1)
        self.assertEqual(pub.updated_by, "plan_admin")

    def test_keeps_last_20_revisions(self):
        for i in range(23):
            doc = self.p.build()
            doc["rooms"][0]["name"] = f"Living {i}"
            self.publish_doc(doc, self.user)
        self.assertEqual(PlanRevision.objects.count(), 20)
        names = [r.doc["rooms"][0]["name"] for r in PlanRevision.objects.order_by("revision")]
        self.assertEqual(names[0], "Living 3")
        self.assertEqual(names[-1], "Living 22")

    def test_restore_loads_into_draft_without_publishing(self):
        self.publish_doc()
        old_rev = PlanRevision.objects.get().revision
        doc2 = self.p.build()
        doc2["rooms"][0]["name"] = "Second"
        pub2 = self.publish_doc(doc2)
        d = store.draft()
        r = self.post("device_control_plan_restore", {"revision": old_rev, "base_revision": d.revision})
        self.assertEqual(r.status_code, 200)
        self.assertEqual(store.draft().doc["rooms"][0]["name"], "Living")
        self.assertEqual(store.published().doc["rooms"][0]["name"], "Second")
        self.assertEqual(store.published().revision, pub2.revision)
        self.assertTrue(store.status()["unpublished_changes"])
        # And a stale restore is refused.
        r = self.post("device_control_plan_restore", {"revision": old_rev, "base_revision": d.revision})
        self.assertEqual(r.status_code, 409)

    def test_discard_resets_draft_to_published(self):
        self.publish_doc()
        doc2 = self.p.build()
        doc2["rooms"][0]["name"] = "Unpublished"
        d = store.save_draft(doc2, store.draft().revision)
        r = self.post("device_control_plan_discard", {"base_revision": d.revision})
        self.assertEqual(r.status_code, 200)
        self.assertEqual(store.draft().doc, store.published().doc)
        self.assertFalse(store.status()["unpublished_changes"])

    def test_revision_counter_only_goes_up(self):
        seen = []
        seen.append(store.ensure_draft().revision)
        pub = self.publish_doc()
        seen.append(pub.revision)
        store.remove()
        counter_after_remove = PlanCounter.objects.get().value
        self.assertGreater(counter_after_remove, pub.revision)
        pub2 = store.publish(store.draft().revision)
        seen.append(pub2.revision)
        self.assertEqual(seen, sorted(set(seen)))
        self.assertGreater(pub2.revision, counter_after_remove)


class GuestSetTests(PlanTestBase):
    def test_guest_set(self):
        g = store.guest_devices(self.doc)
        d = self.p.dev
        self.assertEqual(set(g), {d["light"], d["more"], d["shade"], d["dup"], d["other_floor"],
                                  d["heater"]})

    def test_floor_off_targets_filtered_then_deduplicated(self):
        targets = store.floor_off_targets(self.doc, self.p.floor)
        # light and dup share an entity: once. nopin (no pin, not in More
        # controls, floor off on) is not targeted; hidden isn't either; the
        # More-controls light is; the upstairs light is on another floor.
        self.assertEqual(targets, [CATALOG_LIGHT, "light.in_more"])

    def test_a_pin_on_a_floor_that_is_not_in_the_plan_does_not_count(self):
        doc = self.p.build()
        self.assertIn(self.p.dev["other_floor"], store.guest_devices(doc))
        doc["floors"] = doc["floors"][:1]
        self.assertNotIn(self.p.dev["other_floor"], store.guest_devices(doc))

    def test_a_shade_on_its_window_is_placed_without_a_pin(self):
        doc = self.p.build()
        shade = self.p.dev["shade"]
        doc["pins"] = [p for p in doc["pins"] if p["device"] != shade]
        self.assertIn(shade, store.guest_devices(doc))
        self.assertNotIn(shade, [x["device_id"] for x in
                                 store.publish_check(doc, None, {})["not_placed"]])
        for o in doc["openings"]:
            o["device"] = None
        self.assertNotIn(shade, store.guest_devices(doc))
    def test_publish_check_lists_lost_access(self):
        catalog = {CATALOG_LIGHT: "Main Lights", "light.kitchen": "Kitchen"}
        check = store.publish_check(self.doc, None, catalog, live_entity_ids={CATALOG_LIGHT})
        self.assertEqual([x["entity_id"] for x in check["losing_access"]], ["light.kitchen"])
        self.assertEqual([x["device_id"] for x in check["not_linked"]], [self.p.dev["unlinked"]])
        self.assertEqual([x["device_id"] for x in check["not_placed"]], [self.p.dev["nopin"]])
        self.assertIn("light.in_more", [x["entity_id"] for x in check["broken_links"]])
        # Against a published plan: the shade loses its pin and its window,
        # and isn't in More controls.
        draft = self.p.build()
        draft["pins"] = [p for p in draft["pins"] if p["device"] != self.p.dev["shade"]]
        for o in draft["openings"]:
            o["device"] = None
        check = store.publish_check(draft, self.doc, catalog)
        self.assertEqual([x["entity_id"] for x in check["losing_access"]], ["cover.living_shade"])
        self.assertEqual(check["broken_links"], [])


class GuestApiTests(PlanTestBase):
    def setUp(self):
        super().setUp()
        self.pub = self.publish_doc()

    def act(self, key, action="on", value=None, revision=None):
        body = {"device_id": self.p.dev[key] if key in self.p.dev else key,
                "plan_revision": self.pub.revision if revision is None else revision,
                "action": action}
        if value is not None:
            body["value"] = value
        return self.post("device_control_plan_action", body)

    def test_guest_plan_hides_entities_photos_and_non_guest_devices(self):
        r = self.client.get(reverse("device_control_plan")).json()
        self.assertTrue(r["published"])
        self.assertEqual(r["revision"], self.pub.revision)
        text = json.dumps(r)
        self.assertNotIn("entity_id", text)
        self.assertNotIn(CATALOG_LIGHT, text)
        self.assertNotIn("background", text)
        ids = {d["id"] for d in r["devices"]}
        for gone in ("hidden", "nopin", "switch_hidden", "unlinked"):
            self.assertNotIn(self.p.dev[gone], ids)
            self.assertNotIn(self.p.dev[gone], {p["device"] for p in r["pins"]})

    def test_no_plan(self):
        store.remove()
        self.assertEqual(self.client.get(reverse("device_control_plan")).json(), {"published": False})

    @patch("device_control.plan_views.call_service", return_value=(True, None))
    def test_action_by_device_id(self, call):
        r = self.act("light", "off")
        self.assertEqual(r.status_code, 200)
        call.assert_called_once()
        self.assertEqual(call.call_args.args[:3], ("light", "turn_off", CATALOG_LIGHT))

    @patch("device_control.plan_views.get_entity_states")
    @patch("device_control.plan_views.call_service", return_value=(True, None))
    def test_brightness_and_position(self, call, states):
        states.return_value = {CATALOG_LIGHT: {"state": "on", "attributes": {
            "supported_color_modes": ["brightness"]}}}
        r = self.act("light", "on", 40)
        self.assertEqual(r.status_code, 200)
        self.assertEqual(call.call_args.kwargs["extra_data"], {"brightness_pct": 40})
        states.return_value = {"cover.living_shade": {"state": "open", "attributes": {
            "supported_features": 15}}}
        r = self.act("shade", "set_position", 30)
        self.assertEqual(r.status_code, 200)
        self.assertEqual(call.call_args.args[:2], ("cover", "set_cover_position"))
        self.assertEqual(call.call_args.kwargs["extra_data"], {"position": 30})

    @patch("device_control.plan_views.get_entity_states")
    @patch("device_control.plan_views.call_service", return_value=(True, None))
    def test_capabilities_enforced(self, call, states):
        states.return_value = {CATALOG_LIGHT: {"state": "on", "attributes": {
            "supported_color_modes": ["onoff"]}}}
        self.assertEqual(self.act("light", "on", 40).status_code, 400)
        self.assertEqual(self.act("light", "on", 140).status_code, 400)
        self.assertEqual(self.act("shade", "on").status_code, 400)
        self.assertEqual(self.act("heater", "on", 50).status_code, 400)
        self.assertEqual(self.act("light", "open").status_code, 400)
        call.assert_not_called()

    @patch("device_control.plan_views.call_service", return_value=(True, None))
    def test_non_guest_devices_refused(self, call):
        for key in ("hidden", "nopin", "switch_hidden", "unlinked"):
            self.assertEqual(self.act(key).status_code, 403, key)
        self.assertEqual(self.act(U()).status_code, 403)
        call.assert_not_called()

    @patch("device_control.plan_views.call_service", return_value=(True, None))
    def test_draft_only_device_refused(self, call):
        doc = self.p.build()
        new = U()
        doc["devices"].append({**device_by(doc, self.p.dev["light"]), "id": new,
                               "entity_id": "light.draft_only"})
        doc["pins"].append({"id": U(), "device": new, "floor": self.p.floor, "x": 1, "y": 1})
        store.save_draft(doc, store.draft().revision)
        self.assertEqual(self.act(new).status_code, 403)
        call.assert_not_called()

    @patch("device_control.plan_views.call_service", return_value=(True, None))
    def test_stale_revision_is_409(self, call):
        r = self.act("light", revision=self.pub.revision - 1)
        self.assertEqual(r.status_code, 409)
        self.assertEqual(r.json()["error"], "Plan updated, try again")
        call.assert_not_called()

    @patch("device_control.plan_views.call_service", return_value=(True, None))
    def test_remove_and_republish_rejects_old_revision(self, call):
        old = self.pub.revision
        store.remove()
        self.assertEqual(self.act("light", revision=old).status_code, 409)
        store.publish(store.draft().revision)
        self.assertEqual(self.act("light", revision=old).status_code, 409)
        call.assert_not_called()

    @patch("device_control.plan_views.appliances.cancel_off")
    @patch("device_control.plan_views.call_service", return_value=(True, None))
    def test_heater_clears_auto_off_like_today(self, call, cancel):
        r = self.act("heater", "off")
        self.assertEqual(r.status_code, 200)
        self.assertEqual(call.call_args.args[:3], ("switch", "turn_off", "switch.patio_deck_heaters"))
        cancel.assert_called_once_with("switch.patio_deck_heaters")

    @patch("device_control.plan_views.get_entity_states")
    def test_states(self, states):
        states.return_value = {
            CATALOG_LIGHT: {"state": "on", "attributes": {"brightness": 128,
                                                          "supported_color_modes": ["brightness"]}},
            "cover.living_shade": {"state": "unavailable", "attributes": {}},
        }
        r = self.client.get(reverse("device_control_plan_states") + f"?revision={self.pub.revision}")
        s = r.json()["states"]
        self.assertEqual(s[self.p.dev["light"]], {"state": "on", "dimmable": True, "brightness": 50})
        self.assertEqual(s[self.p.dev["shade"]]["state"], "unavailable")
        self.assertEqual(s[self.p.dev["more"]], {"state": "missing"})
        self.assertNotIn(self.p.dev["hidden"], s)
        r = self.client.get(reverse("device_control_plan_states") + "?revision=1")
        self.assertEqual(r.status_code, 409)

    @patch("device_control.plan_views.get_entity_states")
    @patch("device_control.plan_views.call_service", return_value=(True, None))
    def test_floor_off(self, call, states):
        states.return_value = {CATALOG_LIGHT: {"state": "on", "attributes": {}}}
        r = self.post("device_control_plan_floor_off",
                      {"floor_id": self.p.floor, "plan_revision": self.pub.revision})
        out = r.json()
        self.assertEqual(r.status_code, 200)
        self.assertTrue(out["ok"])
        # The More-controls light is missing from HA: skipped, not a failure.
        self.assertEqual(out["failed"], [])
        self.assertEqual(len(out["skipped"]), 1)
        called = [c.args[2] for c in call.call_args_list]
        self.assertEqual(called, [CATALOG_LIGHT])
        for eid in ("light.no_pin", "light.hidden_lamp", "light.upstairs"):
            self.assertNotIn(eid, called)

    @patch("device_control.plan_views.get_entity_states", return_value={})
    @patch("device_control.plan_views.call_service", return_value=(True, None))
    def test_floor_off_takes_no_list_from_the_client(self, call, _states):
        r = self.post("device_control_plan_floor_off",
                      {"floor_id": self.p.floor, "plan_revision": self.pub.revision,
                       "entity_ids": ["light.hidden_lamp"]})
        self.assertEqual(r.status_code, 200)
        self.assertNotIn("light.hidden_lamp", [c.args[2] for c in call.call_args_list])

    def test_floor_off_stale_and_unknown_floor(self):
        r = self.post("device_control_plan_floor_off", {"floor_id": self.p.floor, "plan_revision": 1})
        self.assertEqual(r.status_code, 409)
        r = self.post("device_control_plan_floor_off",
                      {"floor_id": U(), "plan_revision": self.pub.revision})
        self.assertEqual(r.status_code, 400)


class OldRouteScopingTests(PlanTestBase):
    def old_action(self, eid, kind):
        return self.post("device_control_action", {"entity_id": eid, "action": "off", "type": kind})

    @patch("device_control.views.call_service", return_value=(True, None))
    def test_before_publishing_nothing_changes(self, call):
        self.assertEqual(self.old_action(CATALOG_LIGHT, "light").status_code, 200)
        self.assertEqual(self.old_action(CATALOG_SWITCH, "switch").status_code, 200)

    @patch("device_control.views.call_service", return_value=(True, None))
    def test_after_publishing(self, call):
        self.publish_doc()
        # In the guest set: still works.
        self.assertEqual(self.old_action(CATALOG_LIGHT, "light").status_code, 200)
        # A switch the plan binds but hides: refused (rev 4).
        self.assertEqual(self.old_action(CATALOG_SWITCH, "switch").status_code, 403)
        # A catalog light the plan doesn't place: plan-managed, refused.
        other = sorted(e for e in get_all_entity_ids() if e.startswith("light.") and e != CATALOG_LIGHT)[0]
        self.assertEqual(self.old_action(other, "light").status_code, 403)
        # A catalog cover not in the plan: refused.
        cover = sorted(e for e in get_all_entity_ids() if e.startswith("cover."))[0]
        self.assertEqual(self.old_action(cover, "cover").status_code, 403)

    @patch("device_control.views.call_service", return_value=(True, None))
    def test_draft_only_and_hidden_are_refused(self, call):
        self.publish_doc()
        other = sorted(e for e in get_all_entity_ids() if e.startswith("light.") and e != CATALOG_LIGHT)[0]
        doc = self.p.build()
        doc["devices"][2]["entity_id"] = other  # nopin -> in the draft only, and still unplaced
        doc["devices"][2]["in_more_controls"] = True
        store.save_draft(doc, store.draft().revision)
        self.assertEqual(self.old_action(other, "light").status_code, 403)

    @patch("device_control.views.get_entity_states", return_value={})
    def test_states_scoped(self, states):
        self.publish_doc()
        self.client.get(reverse("device_control_states"))
        asked = set(states.call_args.args[0])
        self.assertIn(CATALOG_LIGHT, asked)
        self.assertNotIn(CATALOG_SWITCH, asked)
        self.assertFalse({e for e in asked if e.startswith("cover.")})
        # Unbound, non-light switches (TV sockets and the like) stay.
        others = {e for e in get_all_entity_ids() if e.startswith("switch.") and e != CATALOG_SWITCH
                  and e != "switch.patio_deck_heaters"}
        self.assertTrue(others <= asked)


class GuestPageTests(PlanTestBase):
    def test_guest_page_never_loads_the_editor(self):
        self.publish_doc()
        r = self.client.get(reverse("device_control"))
        self.assertEqual(r.status_code, 200)
        html = r.content.decode()
        self.assertIn("plan/plan-view.js", html)
        for editor in ("plan/editor.js", "plan/fps/", "floorplan-studio"):
            self.assertNotIn(editor, html)

    def test_guest_page_without_plan_has_no_plan_script(self):
        r = self.client.get(reverse("device_control"))
        self.assertNotIn("plan/plan-view.js", r.content.decode())


def make_image(fmt, size, noise=False):
    from PIL import Image
    im = Image.new("RGB", size, (40, 80, 120))
    if noise:
        im = Image.effect_noise(size, 60).convert("RGB")
    out = io.BytesIO()
    kw = {"quality": 92} if fmt == "JPEG" else {"compress_level": 1}
    if fmt == "JPEG":
        exif = Image.Exif()
        exif[0x010F] = "SecretCam"
        kw["exif"] = exif
    im.save(out, fmt, **kw)
    return out.getvalue()


def png_header_only(w, h):
    """A PNG whose header claims w x h (no pixel data): the header check
    must refuse it before decoding."""
    import struct
    import zlib

    def chunk(t, data):
        return struct.pack(">I", len(data)) + t + data + struct.pack(">I", zlib.crc32(t + data) & 0xffffffff)
    return (b"\x89PNG\r\n\x1a\n" + chunk(b"IHDR", struct.pack(">IIBBBBB", w, h, 8, 2, 0, 0, 0))
            + chunk(b"IEND", b""))


class MediaTests(PlanTestBase):
    def setUp(self):
        super().setUp()
        admin_client(self)

    def upload(self, data, ctype="image/jpeg", **extra):
        return self.client.generic("POST", reverse("device_control_plan_media_upload"), data,
                                   content_type=ctype, **extra)

    def test_jpeg_is_shrunk_and_reencoded_without_metadata(self):
        data = make_image("JPEG", (4000, 3000))
        r = self.upload(data)
        self.assertEqual(r.status_code, 200, r.content)
        m = PlanMedia.objects.get(pk=r.json()["media_id"])
        self.assertEqual((m.width, m.height), (2000, 1500))
        with open(plan_media.path_for(m), "rb") as f:
            stored = f.read()
        self.assertNotIn(b"SecretCam", stored)
        got = self.client.get(reverse("device_control_plan_media", args=[m.pk]))
        self.assertEqual(got.status_code, 200)
        self.assertEqual(got["Content-Type"], "image/jpeg")

    def test_too_large_body(self):
        r = self.upload(b"\xff" * (imaging.MAX_UPLOAD_BYTES + 1))
        self.assertEqual(r.status_code, 400)
        self.assertIn("Use a JPEG or PNG under 8 MB", r.json()["error"])

    def test_declared_length_checked_before_reading(self):
        class Boom(io.BytesIO):
            def read(self, *a):
                raise AssertionError("read the body")
        with self.assertRaises(imaging.MediaError):
            plan_media.read_limited(Boom(), str(imaging.MAX_UPLOAD_BYTES + 1))

    def test_streamed_length_checked_even_if_declared_small(self):
        with self.assertRaises(imaging.MediaError):
            plan_media.read_limited(io.BytesIO(b"x" * (imaging.MAX_UPLOAD_BYTES + 1)), "10")

    def test_not_an_image(self):
        self.assertEqual(self.upload(b"GIF89a....").status_code, 400)
        self.assertEqual(self.upload(b"<svg></svg>", "image/svg+xml").status_code, 400)
        self.assertEqual(PlanMedia.objects.count(), 0)

    def test_png_over_the_pixel_cap_is_refused_from_the_header(self):
        with patch("PIL.ImageFile.ImageFile.load", side_effect=AssertionError("decoded")):
            with self.assertRaises(imaging.MediaError):
                imaging.reencode(io.BytesIO(png_header_only(2048, 2051)))
        self.assertEqual(self.upload(png_header_only(2048, 2051), "image/png").status_code, 400)

    def test_jpeg_side_and_pixel_caps(self):
        # 8001 px wide: refused from the header.
        from PIL import Image
        out = io.BytesIO()
        Image.new("RGB", (8001, 8), 0).save(out, "JPEG")
        with self.assertRaises(imaging.MediaError):
            imaging.check_header(io.BytesIO(out.getvalue()))

    def test_largest_png_is_accepted(self):
        data = make_image("PNG", (2048, 2048))
        self.assertLessEqual(2048 * 2048, imaging.MAX_PNG_PIXELS)
        r = self.upload(data, "image/png")
        self.assertEqual(r.status_code, 200, r.content)
        self.assertEqual((r.json()["width"], r.json()["height"]), (2048, 2048))
        wide = self.upload(make_image("PNG", (4096, 1024)), "image/png")
        self.assertEqual((wide.json()["width"], wide.json()["height"]), (2048, 512))

    def test_jpeg_decode_scale_keeps_decoded_size_bounded(self):
        # Every accepted JPEG decodes to at most MAX_DECODE_PIXELS.
        for w in range(64, imaging.MAX_JPEG_SIDE + 1, 61):
            for h in (w, w * 3 // 4, w // 2, max(1, w // 5)):
                if w * h > imaging.MAX_JPEG_PIXELS:
                    continue
                s = imaging.decode_scale(w, h)
                self.assertLessEqual(-(-w // s) * -(-h // s), imaging.MAX_DECODE_PIXELS, (w, h, s))

    def test_cleanup_keeps_photos_in_use(self):
        keep = plan_media.store(io.BytesIO(make_image("JPEG", (100, 100))))
        drop = plan_media.store(io.BytesIO(make_image("JPEG", (100, 100))))
        fresh = plan_media.store(io.BytesIO(make_image("JPEG", (100, 100))))
        old = plan_media.timezone.now() - plan_media.GRACE * 2
        PlanMedia.objects.filter(pk__in=[keep.pk, drop.pk]).update(created_at=old)
        plan_media.collect({str(keep.pk)})
        self.assertTrue(PlanMedia.objects.filter(pk=keep.pk).exists())
        self.assertFalse(PlanMedia.objects.filter(pk=drop.pk).exists())
        self.assertFalse(os.path.exists(plan_media.path_for(drop)))
        self.assertTrue(PlanMedia.objects.filter(pk=fresh.pk).exists())

    def test_publish_collects_unused_photos(self):
        m = plan_media.store(io.BytesIO(make_image("JPEG", (100, 100))))
        PlanMedia.objects.filter(pk=m.pk).update(created_at=plan_media.timezone.now() - plan_media.GRACE * 2)
        with self.captureOnCommitCallbacks(execute=True):
            self.publish_doc()
        self.assertFalse(PlanMedia.objects.filter(pk=m.pk).exists())


MAKE_SCRIPT = r"""
import sys
from PIL import Image
fmt, w, h, path = sys.argv[1], int(sys.argv[2]), int(sys.argv[3]), sys.argv[4]
g = Image.linear_gradient("L").resize((w, h))
n = Image.effect_noise((w, h), 24 if fmt == "JPEG" else 6)
Image.merge("RGB", (g, n, Image.blend(g, n, 0.5))).save(
    path, fmt, **({"quality": 85} if fmt == "JPEG" else {"compress_level": 1}))
"""

MEASURE_SCRIPT = r"""
import io, resource, sys, importlib.util
spec = importlib.util.spec_from_file_location("imaging", sys.argv[1])
imaging = importlib.util.module_from_spec(spec); spec.loader.exec_module(imaging)
with open(sys.argv[2], "rb") as f:
    data = f.read()
base = resource.getrusage(resource.RUSAGE_SELF).ru_maxrss
ok = "ok"
try:
    imaging.reencode(io.BytesIO(data))
except imaging.MediaError:
    ok = "refused"
print(ok, resource.getrusage(resource.RUSAGE_SELF).ru_maxrss - base)
"""


class PhotoMemoryTests(TestCase):
    """A photo upload must fit in what the app has left of its 96 MB.

    Measured in the real runtime image (96 MB, no network), the app sits at
    about 47 MB with the editor open, so one upload may add at most 32 MB,
    Pillow's own import included (the app imports it on the first upload).

    The image is made in one process and measured in a fresh one that has
    done nothing else: a high-water mark (ru_maxrss) taken after building the
    test image in the same process hides the decode's growth, which is how a
    12 MP JPEG that grew 114 MB passed this test before."""

    BUDGET_KB = 32 * 1024

    def measure(self, fmt, w, h):
        here = os.path.dirname(os.path.abspath(__file__))
        tmp = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, tmp, True)
        path = os.path.join(tmp, "photo")
        subprocess.run([sys.executable, "-c", MAKE_SCRIPT, fmt, str(w), str(h), path],
                       check=True, timeout=300)
        out = subprocess.run(
            [sys.executable, "-c", MEASURE_SCRIPT, os.path.join(here, "plan", "imaging.py"), path],
            capture_output=True, text=True, timeout=300)
        self.assertEqual(out.returncode, 0, out.stderr)
        ok, grew = out.stdout.split()
        return ok, int(grew)

    def test_12mp_jpeg(self):
        ok, grew = self.measure("JPEG", 4000, 3000)
        self.assertEqual(ok, "ok")
        self.assertLess(grew, self.BUDGET_KB, f"grew {grew} KB")

    def test_jpeg_decoded_at_full_size(self):
        # The largest JPEG that libjpeg can't shrink while decoding.
        ok, grew = self.measure("JPEG", 2048, 2048)
        self.assertEqual(ok, "ok")
        self.assertLess(grew, self.BUDGET_KB, f"grew {grew} KB")

    def test_largest_accepted_png(self):
        ok, grew = self.measure("PNG", 2048, 2048)
        self.assertEqual(ok, "ok")
        self.assertLess(grew, self.BUDGET_KB, f"grew {grew} KB")

    def test_oversized_png_refused_cheaply(self):
        ok, grew = self.measure("PNG", 2048, 2051)
        self.assertEqual(ok, "refused")
        self.assertLess(grew, 12 * 1024, f"grew {grew} KB")

class ArchiveTests(PlanTestBase):
    def setUp(self):
        super().setUp()
        admin_client(self)
        self.photo = plan_media.store(io.BytesIO(make_image("JPEG", (200, 100))))
        self.doc["floors"][0]["background"] = {
            "media_id": str(self.photo.pk), "x": 0, "y": 0, "w": 240, "h": 120, "rotation": 0,
            "opacity": 0.4, "locked": True, "visible": True}
        self.publish_doc()

    def snapshot(self):
        return (copy.deepcopy(store.draft().doc), store.draft().revision,
                copy.deepcopy(store.published().doc), store.published().revision,
                sorted(str(m.pk) for m in PlanMedia.objects.all()),
                sorted(os.listdir(plan_media.media_root())))

    def do_import(self, data, base=None):
        base = store.draft().revision if base is None else base
        return self.client.generic("POST", reverse("device_control_plan_import") + f"?base_revision={base}",
                                   data, content_type="application/zip")

    def zip_of(self, entries):
        out = io.BytesIO()
        with zipfile.ZipFile(out, "w") as zf:
            for name, data in entries:
                zf.writestr(name, data)
        return out.getvalue()

    def test_round_trip(self):
        resp = self.client.get(reverse("device_control_plan_export"))
        # Streamed from a file on disk, never built in memory: photos can
        # total far more than the app's 96 MB.
        self.assertTrue(resp.streaming)
        self.assertIn("floor-plan.zip", resp["Content-Disposition"])
        with patch.object(io, "BytesIO", side_effect=AssertionError("archive built in memory")):
            archive.export_zip(self.doc).close()
        data = b"".join(resp.streaming_content)
        names = zipfile.ZipFile(io.BytesIO(data)).namelist()
        self.assertEqual(sorted(names), ["media/%s.jpg" % self.photo.pk, "plan.json"])
        r = self.do_import(data)
        self.assertEqual(r.status_code, 200, r.content)
        new_doc = store.draft().doc
        new_mid = new_doc["floors"][0]["background"]["media_id"]
        self.assertNotEqual(new_mid, str(self.photo.pk))
        self.assertTrue(PlanMedia.objects.filter(pk=new_mid).exists())
        new_doc["floors"][0]["background"]["media_id"] = str(self.photo.pk)
        self.assertEqual(new_doc, self.doc)

    def test_failed_imports_change_nothing(self):
        good_plan = json.dumps(self.doc)
        mid = str(self.photo.pk)
        good_photo = make_image("JPEG", (50, 50))
        cases = {
            "bad json": [("plan.json", "{nope")],
            "bad image": [("plan.json", good_plan), (f"media/{mid}.jpg", b"\xff\xd8\xffjunk")],
            "path traversal": [("plan.json", good_plan), (f"media/{mid}.jpg", good_photo),
                               ("../../etc/evil.jpg", good_photo)],
            "absolute path": [("plan.json", good_plan), ("/tmp/evil", b"x")],
            "too many entries": [("plan.json", good_plan), (f"media/{mid}.jpg", good_photo)]
            + [(f"media/{U()}.jpg", good_photo) for _ in range(30)],
            "missing photo": [("plan.json", good_plan)],
            "invalid plan": [("plan.json", good_plan.replace('"ceiling"', '"disco"')),
                             (f"media/{mid}.jpg", good_photo)],
            "not a zip": None,
        }
        before = self.snapshot()
        for label, entries in cases.items():
            data = b"PK not really" if entries is None else self.zip_of(entries)
            r = self.do_import(data)
            self.assertEqual(r.status_code, 400, label)
            self.assertEqual(self.snapshot(), before, label)

    def test_expanded_size_limit(self):
        before = self.snapshot()
        out = io.BytesIO()
        with zipfile.ZipFile(out, "w", zipfile.ZIP_DEFLATED) as zf:
            zf.writestr("plan.json", json.dumps(self.doc))
            zf.writestr(f"media/{self.photo.pk}.jpg", b"\0" * (archive.MAX_EXPANDED_BYTES + 1))
        r = self.do_import(out.getvalue())
        self.assertEqual(r.status_code, 400)
        self.assertIn("20 MB", r.json()["error"])
        self.assertEqual(self.snapshot(), before)

    def test_stale_import(self):
        data = b"".join(self.client.get(reverse("device_control_plan_export")).streaming_content)
        before = self.snapshot()
        r = self.do_import(data, base=store.draft().revision - 1)
        self.assertEqual(r.status_code, 409)
        self.assertEqual(self.snapshot(), before)

    def test_failure_after_photos_written_removes_them(self):
        data = b"".join(self.client.get(reverse("device_control_plan_export")).streaming_content)
        before = self.snapshot()
        with patch("device_control.plan.archive.schema.validate", side_effect=schema.PlanInvalid([("$", "x")])):
            r = self.do_import(data)
        self.assertEqual(r.status_code, 400)
        self.assertEqual(self.snapshot(), before)


@tag("selenium")
class EditorBrowserTests(StaticLiveServerTestCase):
    """Bug classes in the editor's own JS, checked in a real browser."""

    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        from selenium import webdriver
        from tests.selenium_helpers import get_chrome_options
        cls.browser = webdriver.Chrome(options=get_chrome_options())

    @classmethod
    def tearDownClass(cls):
        cls.browser.quit()
        super().tearDownClass()

    def setUp(self):
        self.tmp = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, self.tmp, True)
        o = override_settings(DATA_DIR=self.tmp)
        o.enable()
        self.addCleanup(o.disable)
        user = get_user_model().objects.create_user("plan_admin", password="x", is_staff=True)
        self.client.force_login(user)
        sid = self.client.cookies[django_settings.SESSION_COOKIE_NAME].value
        self.browser.get(self.live_server_url + "/static/device_control/plan/fps/css/bdh-editor.css")
        self.browser.add_cookie({"name": django_settings.SESSION_COOKIE_NAME, "value": sid, "path": "/"})

    def open_editor(self, width, height):
        from selenium.webdriver.support.ui import WebDriverWait
        self.browser.execute_cdp_cmd("Emulation.setDeviceMetricsOverride", {
            "width": width, "height": height, "deviceScaleFactor": 1, "mobile": False})
        self.browser.get(self.live_server_url + reverse("device_control_plan_editor"))
        WebDriverWait(self.browser, 15).until(
            lambda b: b.execute_script("return !!(window.BDHSnap && document.querySelector('.statusbar'))"))

    def test_furniture_hugs_inner_wall_face(self):
        """A square-on piece dropped near a wall lands on the wall's inner face,
        not on its centreline (it used to end up half inside the wall)."""
        self.open_editor(1920, 1080)
        r = self.browser.execute_script("""
            const wall = (a, b, n) => ({a, b, normal: n, band: [-0.25, 0.25], hub: false});
            const walls = [wall([0, 0], [0, 12], [1, 0]), wall([0, 0], [16, 0], [0, 1]),
                           wall([16, 0], [16, 12], [-1, 0])];
            const sofa = {props: {w: 7, h: 3, rot: 0}};
            const rot = {props: {w: 7, h: 3, rot: 90}};
            const H = window.BDHSnap.hug;
            return {
              left: H(sofa, 0.1, 4, walls, 22),
              top: H(sofa, 5, 0.4, walls, 22),
              right: H(sofa, 16 - 7 - 0.2, 4, walls, 22),
              far: H(sofa, 5, 5, walls, 22),
              rotated: H(rot, -1.6, 4, walls, 22),
              angled: H({props: {w: 7, h: 3, rot: 45}}, 0.1, 4, walls, 22),
            };""")
        self.assertAlmostEqual(r["left"]["x"], 0.25)
        self.assertAlmostEqual(r["top"]["y"], 0.25)
        self.assertAlmostEqual(r["right"]["x"], 16 - 0.25 - 7)
        self.assertFalse(r["far"]["hit"])
        # Turned 90 degrees, the 3 ft side faces the wall: its left edge is at cx - 1.5.
        self.assertAlmostEqual(r["rotated"]["x"] + 3.5 - 1.5, 0.25)
        self.assertFalse(r["angled"]["hit"])
        canvas = os.path.join(os.path.dirname(__file__), "static", "device_control", "plan", "fps", "js", "canvas.js")
        with open(canvas, encoding="utf-8") as f:
            self.assertIn("BDHSnap.hug(", f.read(), "canvas.js no longer calls BDHSnap.hug while dragging furniture")

    def test_status_readouts_never_resize_the_canvas(self):
        """The coordinate and room readouts change on every pointer move. A long
        value must not wrap the status bar, or the canvas re-fits and jumps
        under the pointer (seen at 1440 px)."""
        for width, height in ((1180, 820), (1440, 900), (1920, 1080)):
            with self.subTest(width=width):
                self.open_editor(width, height)
                r = self.browser.execute_script("""
                    const bar = document.querySelector('.statusbar');
                    const svg = document.getElementById('canvas');
                    const size = () => [bar.offsetHeight, svg.getBoundingClientRect().height];
                    document.getElementById('coordReadout').textContent = '\\u2014';
                    document.getElementById('roomReadout').textContent = '';
                    const before = size();
                    document.getElementById('coordReadout').textContent = "x 123' 11\\" , y 123' 11\\"";
                    document.getElementById('roomReadout').textContent =
                      'Great room and kitchen, 24\\' 6" \\u00d7 31\\' 0", 760 sq ft, 4 walls';
                    return {before, after: size()};""")
                self.assertEqual(r["before"], r["after"])
