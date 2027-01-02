"""Tests for the Controls floor plan (issue #22): validator, draft and
publish, the guest set, guest actions, floor off, the pre-plan routes,
photos and Download/Import."""

import copy
import io
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import time
import uuid
import zipfile
from unittest.mock import ANY, patch

from django.conf import settings as django_settings
from django.contrib.auth import get_user_model
from django.contrib.staticfiles.testing import StaticLiveServerTestCase
from django.test import TestCase, modify_settings, override_settings, tag
from django.urls import reverse

from . import plan_views
from .device_config import TABS, TV_DEVICES, get_all_entity_ids
from .models import Plan, PlanCounter, PlanMedia, PlanRevision
from .plan import archive, imaging, schema, store
from .plan import media as plan_media
from .plan import reach as plan_reach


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


class IconAssetTests(TestCase):
    """One icon set: schema.ICONS, plan-icons.js, icons/glyphs.json, the
    adapter's list and the README's keyword table all agree."""

    STATIC = os.path.join(os.path.dirname(__file__), "static", "device_control", "plan")

    def _read(self, *parts):
        with open(os.path.join(self.STATIC, *parts), encoding="utf-8") as f:
            return f.read()

    def test_glyphs_match(self):
        glyphs = json.loads(self._read("icons", "glyphs.json"))
        self.assertEqual(tuple(glyphs), schema.ICONS)
        js = self._read("plan-icons.js")
        m = re.search(r"var GLYPHS = (\{.*?\n\});", js, re.S)
        self.assertEqual(json.loads(m.group(1)), glyphs)
        self.assertNotIn("Preliminary", js)
        sprite = self._read("icons", "bdh-glyphs.svg")
        for name in schema.ICONS:
            self.assertIn(f'id="bdh-glyph-{name}"', sprite)

    def test_adapter_list_matches(self):
        js = self._read("fps", "js", "bdh-adapter.js")
        m = re.search(r"const ICON_NAMES = \[(.*?)\];", js, re.S)
        self.assertEqual(tuple(re.findall(r"'([a-z_]+)'", m.group(1))), schema.ICONS)

    def test_readme_table_matches_keywords(self):
        md = self._read("icons", "README.md")
        table = md.split("<!-- keyword-table")[1].split("<!-- /keyword-table")[0]
        rows = [r for r in table.splitlines() if r.startswith("| ") and not r.startswith("| Words")]
        got = tuple((icon.strip(), tuple(w.strip() for w in words.split(",")))
                    for words, icon in (r.strip("| ").split(" | ") for r in rows))
        self.assertEqual(got, schema.ICON_KEYWORDS)

    def test_ring_chandelier_is_a_light_next_to_the_chandelier(self):
        """#55: the ring chandelier is a second chandelier style. It sits
        right after the chandelier in the server's list and the editor's
        light icons (so the picker shows them side by side), is named
        "Ring chandelier", and the editor draws a chandelier fixture for it
        (a light: round button, one of the floor's lights)."""
        i = schema.ICONS.index("chandelier")
        self.assertEqual(schema.ICONS[i + 1], "chandelier_ring")
        ed = self._read("fps", "js", "bdh-editor.js")
        m = re.search(r"const LIGHT_ICONS = \[(.*?)\];", ed, re.S)
        lights = re.findall(r"'([a-z_]+)'", m.group(1))
        self.assertEqual(lights[lights.index("chandelier") + 1], "chandelier_ring")
        self.assertIn("chandelier_ring: 'Ring chandelier'", ed)
        ad = self._read("fps", "js", "bdh-adapter.js")
        self.assertIn("chandelier_ring: 'chandelier'", ad)
        glyph = json.loads(self._read("icons", "glyphs.json"))["chandelier_ring"]
        self.assertEqual(glyph.count("<ellipse"), 2)

    def test_editor_kind_domains_match_the_schema(self):
        """The icon picker offers a switch.* device only the kinds the
        server accepts for it (#55): its copy of KIND_DOMAINS must agree."""
        ed = self._read("fps", "js", "bdh-editor.js")
        m = re.search(r"const KIND_DOMAINS = (\{.*?\});", ed)
        js = json.loads(re.sub(r"(\w+):", r'"\1":', m.group(1)).replace("'", '"'))
        self.assertEqual({k: set(v) for k, v in js.items()},
                         {k: set(v) for k, v in schema.KIND_DOMAINS.items()})


class IconGuessTests(TestCase):
    """The server's keyword table decides default icons (single source)."""

    CASES = [
            ("Kitchen island pendants", "", "light.k", "pendant"),
            ("Dining chandelier", "", "light.d", "chandelier"),
            ("Dining ring chandelier", "", "light.d2", "chandelier_ring"),
            ("Dining LED rings", "", "light.d3", "chandelier_ring"),
            ("Ring pendant", "", "light.rp", "chandelier_ring"),
            ("Ring doorbell", "", "switch.rd", "switch"),  # a bare "ring" is not a light
            ("Ring doorbell", "", "light.rd", "ceiling"),
            ("Spring garden", "", "light.sg", "ceiling"),
            ("Hall wall lights", "", "light.h", "sconce"),
            ("Hallway", "", "light.hw", "ceiling"),      # "wall" is a whole word only
            ("Track", "", "light.t", "track"),
            ("Under-cabinet", "", "light.u", "strip"),
            ("Under cabinet lights", "", "light.u2", "strip"),
            ("Stair steps", "", "light.s", "stair"),
            ("Stair", "", "light.s1", "stair"),
            ("Basement stairs", "", "light.s2", "stair"),
            ("Tread lights", "", "light.s3", "stair"),
            ("Step lights", "", "light.s4", "stair"),
            ("Shelf strip", "", "light.s5", "strip"),
            ("Lights", "stairs", "light.s6", "stair"),
            ("Stairwell", "", "light.s7", "ceiling"),    # whole words only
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

    def test_table(self):
        for name, area, eid, want in self.CASES:
            with self.subTest(name=name):
                self.assertEqual(schema.guess_icon(name, area, eid), want)

    def test_every_guess_is_a_valid_icon(self):
        for icon, _words in schema.ICON_KEYWORDS:
            self.assertIn(icon, schema.ICONS)
        for eid in ("light.a", "switch.a", "cover.a", "fan.a"):
            self.assertIn(schema.guess_icon("x", "", eid), schema.ICONS)

    def test_the_stair_tread_light_comes_before_the_strip(self):
        """#69: "step" was a strip word; the stair tread light has it now,
        and its rule runs first. The picker shows it after the strip as
        "Stair tread", as a light."""
        names = [icon for icon, _w in schema.ICON_KEYWORDS]
        self.assertLess(names.index("stair"), names.index("strip"))
        self.assertNotIn("step", dict(schema.ICON_KEYWORDS)["strip"])
        self.assertEqual(set(dict(schema.ICON_KEYWORDS)["stair"]), {"stair", "stairs", "tread", "step"})
        self.assertEqual(schema.ICONS[schema.ICONS.index("strip") + 1], "stair")
        ed = self._ed_src()
        self.assertIn("stair: 'Stair tread'", ed)
        lights = re.findall(r"'([a-z_]+)'", re.search(r"const LIGHT_ICONS = \[(.*?)\];", ed, re.S).group(1))
        self.assertEqual(lights[lights.index("strip") + 1], "stair")

    def _ed_src(self):
        p = os.path.join(os.path.dirname(__file__), "static", "device_control", "plan", "fps", "js", "bdh-editor.js")
        with open(p, encoding="utf-8") as f:
            return f.read()

    def test_a_device_keeps_the_icon_it_was_saved_with(self):
        """#69: a light saved with the strip icon (named "Step lights" before
        "step" moved to the stair tread) keeps it: guests get the stored icon."""
        p = Doc()
        doc = p.build()
        device_by(doc, p.dev["light"]).update(label="Step lights", icon="strip")
        schema.validate(doc)
        got = plan_views._guest_doc(doc, 1)
        self.assertEqual(next(d for d in got["devices"] if d["id"] == p.dev["light"])["icon"], "strip")

    def test_a_device_on_its_suggested_icon_gets_that_suggestion(self):
        """#71: a device left on its suggested icon is saved with ``icon:
        null``. Guests got that null and drew a plain ceiling light, while the
        editor drew the suggestion (sconce, shelf, stair tread, ...). Guests
        now get the suggestion, by the same rule the editor uses; a saved
        icon still wins."""
        doc, expect = every_icon_doc()
        schema.validate(doc)
        got = {d["id"]: d["icon"] for d in plan_views._guest_doc(doc, 1)["devices"]}
        self.assertEqual(got, expect)

    def test_suggested_icon_keeps_to_the_kind(self):
        """A light's suggestion is a light icon; a fan, heater, shade or
        switch gets its own kind's icon when its name suggests a light."""
        self.assertEqual(schema.suggested_icon("light", "Deck sconce lights", "light.a"), "sconce")
        self.assertEqual(schema.suggested_icon("light", "Garage outlet", "switch.a"), "ceiling")
        self.assertEqual(schema.suggested_icon("heater", "Porch heater", "switch.a"), "heater")
        self.assertEqual(schema.suggested_icon("heater", "Wall", "switch.a"), "heater")
        self.assertEqual(schema.suggested_icon("fan", "Bath exhaust", "fan.a"), "fan")
        self.assertEqual(schema.suggested_icon("switch", "Porch fan", "switch.a"), "fan")
        self.assertEqual(schema.suggested_icon("shade", "Deck", "cover.a"), "shade")
        with open(os.path.join(IconAssetTests.STATIC, "icons", "glyphs.json"), encoding="utf-8") as f:
            self.assertEqual(schema.LIGHT_ICONS, tuple(json.load(f))[:len(schema.LIGHT_ICONS)])

    def test_the_editor_suggests_what_the_server_does(self):
        """#71: the editor works the suggestion out itself (a renamed device
        updates at once); its copy of the rule must give the server's answer
        for every name, area and kind."""
        node = shutil.which("node")
        if not node:
            self.skipTest("node isn't installed; EditorBrowserTests checks the drawn icons")
        names = [n for n, *_r in IconGuessTests.CASES] + list(EVERY_ICON_NAME.values()) + [
            "Ring doorbell", "Lampshade", "Hall wall lights", "Stairwell", "Shelf_strip", "WALL SCONCES", "Plain"]
        areas = ["", "stairs", "exterior", "living_room"]
        cases = [(n, a, e, k) for n in names for a in areas
                 for e, k in (("light.x", "light"), ("switch.x", "switch"), ("switch.x", "heater"),
                              ("fan.x", "fan"), ("cover.x", "shade"), ("", "light"))]
        script = (
            "global.window = global;"
            "require(process.argv[1]);"
            "const [kw, cases] = JSON.parse(require('fs').readFileSync(0, 'utf8'));"
            "const G = window.BDHAdapter.iconGuesser(kw);"
            "console.log(JSON.stringify(cases.map(([n, a, e, k]) => [G.guess(n, a, e), G.suggest(k, n, e)])));"
        )
        out = subprocess.run([node, "-e", script, ADAPTER_JS], input=json.dumps([schema.ICON_KEYWORDS, cases]),
                             capture_output=True, text=True, timeout=60)
        self.assertEqual(out.returncode, 0, out.stderr)
        got = json.loads(out.stdout.strip().splitlines()[-1])
        want = [[schema.guess_icon(n, a, e), schema.suggested_icon(k, n, e)] for n, a, e, k in cases]
        bad = [(c, g, w) for c, g, w in zip(cases, got, want) if g != w]
        self.assertEqual(bad, [])


# #71: one device per glyph in glyphs.json, twice: once saved with that icon
# (under a name that suggests something else) and once left on its suggestion
# (icon null) under a name that suggests it, like Sun Peaks' lights.
EVERY_ICON_NAME = {
    "ceiling": "Main lights", "pendant": "Kitchen island pendants", "chandelier": "Front foyer chandelier",
    "chandelier_ring": "Dining ring chandelier", "sconce": "Exterior deck sconce lights",
    "track": "Gallery track lights", "strip": "Kitchen shelf lights", "stair": "Stairs upper step lights",
    "lamp": "Reading lamp", "fireplace": "Fireplace embers", "flood": "Porch lights",
    "shade": "Deck roller shade", "fan": "Porch fan", "heater": "Deck heaters", "switch": "Garage outlet",
}
EVERY_ICON_KIND = {"shade": ("shade", "cover"), "fan": ("fan", "fan"), "heater": ("heater", "switch"),
                   "switch": ("switch", "switch")}


def every_icon_doc():
    """``(doc, {device id: icon it must draw})`` on one floor: saved icons
    along the top, suggested ones along the bottom, 4 ft apart."""
    with open(os.path.join(IconAssetTests.STATIC, "icons", "glyphs.json"), encoding="utf-8") as f:
        glyphs = list(json.load(f))
    rows = [(g, saved) for saved in (True, False) for g in glyphs]
    pins = [("light.x%d" % i, 3 + 4 * (i % len(glyphs)), 5 if saved else 14) for i, (g, saved) in enumerate(rows)]
    doc = EditorBrowserTests.rooms_doc([("Great room", 0, 0, 4 * len(glyphs) + 2, 19)], pins=pins)
    expect = {}
    for d, (g, saved) in zip(doc["devices"], rows):
        kind, dom = EVERY_ICON_KIND.get(g, ("light", "light"))
        d.update(entity_id="%s.%s_%s" % (dom, "set" if saved else "sug", g), kind=kind, in_floor_off=kind == "light",
                 label="Plain" if saved else EVERY_ICON_NAME[g], icon=g if saved else None)
        expect[d["id"]] = g
    return doc, expect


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

    def test_a_shade_button_moved_off_its_window(self):
        """#67: a window's shade button can sit off the window: shade_offset,
        whole inches from the window's middle. Optional (old plans have
        none); only on a window with a shade; x and y only, integers."""
        op = next(o for o in self.doc["openings"] if o["id"] == self.p.window)
        i = self.doc["openings"].index(op)
        op["shade_offset"] = {"x": 18, "y": -24}
        schema.validate(self.doc)
        op["shade_offset"] = None
        schema.validate(self.doc)
        for bad, where in (({"x": 1.5, "y": 0}, ".shade_offset.x"), ({"x": 1}, ".shade_offset.y"),
                           ({"x": 1, "y": 2, "z": 3}, ".shade_offset.z"), ([1, 2], ".shade_offset")):
            with self.subTest(bad=bad):
                op["shade_offset"] = bad
                self.assertInvalid(copy.deepcopy(self.doc), "$.openings[%d]%s" % (i, where))
        op["shade_offset"] = {"x": 18, "y": 0}
        op["device"] = None
        self.assertInvalid(self.doc, "$.openings[%d].shade_offset" % i)

    def test_guests_get_a_moved_shade_button_only_with_its_shade(self):
        op = next(o for o in self.doc["openings"] if o["id"] == self.p.window)
        op["shade_offset"] = {"x": 18, "y": -24}
        got = next(o for o in plan_views._guest_doc(self.doc, 1)["openings"] if o["id"] == self.p.window)
        self.assertEqual(got["shade_offset"], {"x": 18, "y": -24})
        device_by(self.doc, self.p.dev["shade"])["hidden"] = True
        got = next(o for o in plan_views._guest_doc(self.doc, 1)["openings"] if o["id"] == self.p.window)
        self.assertIsNone(got["device"])
        self.assertNotIn("shade_offset", got)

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
        plan_views._area_cache.update(at=0.0, map={})
        self.addCleanup(plan_views._area_cache.update, at=0.0, map={})
        reg = patch("device_control.plan_views.get_registry", return_value={})
        reg.start()
        self.addCleanup(reg.stop)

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
        self.assertContains(r, "Open editor")
        self.assertContains(r, "Edit on a computer or tablet")
        self.assertContains(r, 'id="fp-discard"')
        self.assertContains(r, "Remove floor plan")

    def test_settings_status_summary(self):
        """The card says when it was published, by whom and what (the v3
        card), and when the draft was saved."""
        doc = copy.deepcopy(self.doc)
        d = store.ensure_draft()
        d = store.save_draft(doc, d.revision)
        store.publish(d.revision)
        s = store.status()
        self.assertTrue(s["published"])
        self.assertEqual(s["published_summary"], store.floors_summary(doc))
        self.assertTrue(s["draft_saved_at"])
        self.assertEqual(store.floors_summary({"floors": [{"kind": "indoor"}]}), "1 floor")
        self.assertEqual(store.floors_summary({"floors": [{"kind": "indoor"}, {"kind": "indoor"}, {"kind": "outside"}]}),
                         "2 floors and Outside")

    def test_settings_page_is_registered(self):
        from .plugin import spec
        self.assertEqual([p.url_name for p in spec.settings_pages], ["device_control_plan_settings"])
        self.assertIn("ha.read:fan.*", spec.permissions)
        # Not grantable as a scoped call until the SDK's table has fan services.
        from bdh_sdk.ha_scope import SERVICES
        for svc in ("turn_on", "turn_off"):
            self.assertEqual(f"ha.call:fan.{svc}" in spec.permissions, ("fan", svc) in SERVICES)


class EntityListTests(PlanTestBase):
    """The editor's entity list includes every entity the draft links, so a
    switch-bound device isn't drawn as missing just because switches are
    only listed when searched for."""

    STATES = [
        {"entity_id": "light.kitchen", "state": "on", "attributes": {"friendly_name": "Kitchen"}},
        {"entity_id": CATALOG_SWITCH, "state": "off", "attributes": {"friendly_name": "Fan switch"}},
        {"entity_id": "switch.unrelated", "state": "off", "attributes": {"friendly_name": "Pump"}},
    ]

    def test_bound_switch_listed_unsearched(self):
        admin_client(self)
        d = store.ensure_draft()
        store.save_draft(self.doc, d.revision)
        with patch("device_control.plan_views.get_all_states", return_value=self.STATES):
            rows = self.client.get(reverse("device_control_plan_entities")).json()["entities"]
        ids = {r["entity_id"]: r for r in rows}
        self.assertIn(CATALOG_SWITCH, ids)
        self.assertTrue(ids[CATALOG_SWITCH]["bound"])
        self.assertNotIn("switch.unrelated", ids)
        self.assertIn("light.kitchen", ids)
        with patch("device_control.plan_views.get_all_states", return_value=self.STATES):
            rows = self.client.get(reverse("device_control_plan_entities") + "?q=pump").json()["entities"]
        self.assertEqual([r["entity_id"] for r in rows], ["switch.unrelated"])

    def test_bound_entity_survives_the_list_cap(self):
        """A home with more lights than the cap: the linked switch sorts
        after them all, and must still be listed (or the editor calls it
        missing in Home Assistant)."""
        admin_client(self)
        d = store.ensure_draft()
        store.save_draft(self.doc, d.revision)
        many = [{"entity_id": f"light.l{i:04d}", "state": "off", "attributes": {"friendly_name": f"L{i:04d}"}}
                for i in range(plan_views.ENTITY_LIST_CAP + 20)]
        with patch("device_control.plan_views.get_all_states", return_value=many + self.STATES):
            rows = self.client.get(reverse("device_control_plan_entities")).json()["entities"]
        ids = {r["entity_id"] for r in rows}
        self.assertIn(CATALOG_SWITCH, ids)
        self.assertEqual(len(ids - {CATALOG_SWITCH}), plan_views.ENTITY_LIST_CAP)

    REGISTRY = {
        "entities": [{"entity_id": "light.kitchen", "area_id": "kitchen", "device_id": "d1"},
                     {"entity_id": CATALOG_SWITCH, "area_id": None, "device_id": "d2"},
                     {"entity_id": "switch.unrelated", "area_id": None, "device_id": None}],
        "devices": [{"id": "d1", "area_id": "garage"}, {"id": "d2", "area_id": "garage"}],
        "areas": [{"area_id": "kitchen", "name": "Kitchen"}, {"area_id": "garage", "name": "Garage"}],
    }

    def _rows(self, registry=None, q="", **kw):
        if not get_user_model().objects.filter(username="plan_admin").exists():
            admin_client(self)
        d = store.ensure_draft()
        store.save_draft(self.doc, d.revision)
        reg = patch("device_control.plan_views.get_registry", return_value=registry, **kw)
        with patch("device_control.plan_views.get_all_states", return_value=self.STATES), reg as got:
            r = self.client.get(reverse("device_control_plan_entities") + "?q=" + q)
            self.assertEqual(r.status_code, 200)
            return {x["entity_id"]: x for x in r.json()["entities"]}, got

    def test_area_names_never_change_the_icon_guess(self):
        """A plain switch in an area called Porch is still a switch: area
        names are for the filter, and "porch" would guess a flood light,
        which the editor then places as a light (#55 review)."""
        reg = {"entities": [{"entity_id": "switch.unrelated", "area_id": "porch", "device_id": None},
                            {"entity_id": "light.kitchen", "area_id": "porch", "device_id": None}],
               "devices": [], "areas": [{"area_id": "porch", "name": "Porch"}]}
        rows, _ = self._rows(reg, q="pump")
        self.assertEqual((rows["switch.unrelated"]["area"], rows["switch.unrelated"]["icon"]), ("Porch", "switch"))
        plan_views._area_cache.update(at=0.0, map={})
        rows, _ = self._rows(reg)
        self.assertEqual((rows["light.kitchen"]["area"], rows["light.kitchen"]["icon"]), ("Porch", "ceiling"))

    def test_rows_carry_home_assistant_area_names(self):
        """#55: the Not placed area filter needs each entity's area. States
        carry none, so it comes from the registry: the entity's own area,
        else its device's, by name; no area is ''."""
        rows, _ = self._rows(self.REGISTRY)
        self.assertEqual(rows["light.kitchen"]["area"], "Kitchen")
        self.assertEqual(rows[CATALOG_SWITCH]["area"], "Garage")

    def test_area_lookup_is_cached_and_never_breaks_the_list(self):
        _, first = self._rows(self.REGISTRY)
        _, second = self._rows(self.REGISTRY)
        self.assertEqual((first.call_count, second.call_count), (1, 0), "the registry is read once per AREA_TTL")
        plan_views._area_cache.update(at=0.0, map={})
        from .ha_client import HAError
        rows, _ = self._rows(side_effect=HAError("no registry"))
        self.assertEqual(rows["light.kitchen"]["area"], "")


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
                                 store.publish_check(doc, None, [])["not_placed"]])
        for o in doc["openings"]:
            o["device"] = None
        self.assertNotIn(shade, store.guest_devices(doc))

    def test_publish_check_rows(self):
        check = store.publish_check(self.doc, None, [], live_entity_ids={CATALOG_LIGHT})
        self.assertEqual([x["device_id"] for x in check["not_linked"]], [self.p.dev["unlinked"]])
        self.assertEqual([x["device_id"] for x in check["not_placed"]], [self.p.dev["nopin"]])
        self.assertIn("light.in_more", [x["entity_id"] for x in check["broken_links"]])


def card(eid, name, room=None):
    c = {"entity_id": eid, "name": name}
    if room:
        c["room"] = room
    return c


# A Controls catalog in the shape of device_config.TABS, small enough to
# reason about: the plan's fixture binds CATALOG_LIGHT, cover.living_shade,
# CATALOG_SWITCH (hidden) and the deck heater switch.
REACH_TABS = [
    {"key": "scenes", "label": "Scenes", "devices": {}},
    {"key": "lights", "label": "Lights", "devices": {
        "Bedroom": [card(CATALOG_LIGHT, "Main Lights")],
        "Kitchen": [card("light.kitchen", "Kitchen pendants")]}},
    {"key": "shades", "label": "Shades", "devices": {
        "Living": [card("cover.living_shade", "Shade"), card("cover.office_shade", "Office shade")]}},
    {"key": "deck", "label": "Deck", "devices": {
        "Deck": [card("switch.patio_deck_heaters", "Heaters")]}},
    {"key": "tvs", "label": "TVs", "devices": {
        "Living": [card(CATALOG_SWITCH, "TV socket", room="Living")],
        "Office": [card("switch.office_tv", "TV", room="Office")]}},
]


class ReachTests(PlanTestBase):
    """One rule decides what guests reach, before and after a publish: the
    plan's guest set plus the catalog cards it leaves visible, every kind
    (reviewer finding 2), and the same rule decides which cards the page
    shows (finding 3)."""

    def lost(self, current, draft, tabs=REACH_TABS):
        return [x["entity_id"] for x in store.publish_check(draft, current, tabs)["losing_access"]]

    def test_first_publish_loses_the_old_lights_tab_but_not_other_tabs(self):
        """With a plan the Lights tab is the plan, so an unbound catalog
        light is lost. The unbound shade and TV keep their tabs; the bound
        hidden TV switch is lost."""
        self.assertEqual(self.lost(None, self.doc), ["light.kitchen", CATALOG_SWITCH])

    def test_an_unbound_shade_is_not_lost(self):
        """A shade the draft stops binding goes back to its Shades card."""
        draft = self.p.build()
        draft["devices"] = [d for d in draft["devices"] if d["id"] != self.p.dev["shade"]]
        draft["pins"] = [p for p in draft["pins"] if p["device"] != self.p.dev["shade"]]
        for o in draft["openings"]:
            o["device"] = None
        self.assertEqual(self.lost(self.doc, draft), [])
        self.assertIn("cover.living_shade", plan_reach.reachable(REACH_TABS, draft))

    def test_an_unpinned_bound_shade_is_lost(self):
        draft = self.p.build()
        draft["pins"] = [p for p in draft["pins"] if p["device"] != self.p.dev["shade"]]
        for o in draft["openings"]:
            o["device"] = None
        self.assertEqual(self.lost(self.doc, draft), ["cover.living_shade"])

    def test_a_hidden_deck_heater_is_lost(self):
        """The heater's Deck card went when the plan bound it; hiding it now
        leaves guests no way to reach it."""
        draft = self.p.build()
        device_by(draft, self.p.dev["heater"])["hidden"] = True
        self.assertEqual(self.lost(self.doc, draft), ["switch.patio_deck_heaters"])
        self.assertNotIn("deck", [t["key"] for t in plan_reach.tabs_for(REACH_TABS, draft)])

    def test_a_bound_tv_switch_leaves_the_tvs_tab_and_is_lost_if_hidden(self):
        draft = self.p.build()
        tv = device_by(draft, self.p.dev["light"])
        tv["entity_id"], tv["kind"] = "switch.office_tv", "switch"
        keys = [t["key"] for t in plan_reach.tabs_for(REACH_TABS, draft)]
        # Both TV cards are now bound (the other one is the hidden switch),
        # so the TVs tab goes.
        self.assertNotIn("tvs", keys)
        self.assertIn("switch.office_tv", plan_reach.reachable(REACH_TABS, draft))
        self.assertEqual(self.lost(self.doc, draft), [])  # still reachable: its pin
        tv["hidden"] = True
        self.assertIn("switch.office_tv", self.lost(self.doc, draft))

    def test_unbound_cards_stay_and_an_empty_tab_disappears(self):
        keys = {t["key"]: t for t in plan_reach.tabs_for(REACH_TABS, self.doc)}
        self.assertEqual(list(keys), ["scenes", "lights", "shades", "tvs"])  # deck: all bound
        self.assertEqual([d["entity_id"] for ds in keys["shades"]["devices"].values() for d in ds],
                         ["cover.office_shade"])
        self.assertEqual([d["entity_id"] for ds in keys["tvs"]["devices"].values() for d in ds],
                         ["switch.office_tv"])
        self.assertEqual(plan_reach.tabs_for(REACH_TABS, None), REACH_TABS)

    def test_every_kind_counts(self):
        """Fans, heaters and switches in the guest set are reachable, not
        only lights and shades."""
        r = plan_reach.reachable(REACH_TABS, self.doc)
        self.assertIn("switch.patio_deck_heaters", r)
        self.assertIn("cover.living_shade", r)
        self.assertIn("light.in_more", r)
        self.assertNotIn(CATALOG_SWITCH, r)  # bound and hidden

    def test_the_real_catalog_has_no_bound_card_left(self):
        """Every visible card in the shipped catalog is one the old routes
        will serve: none is bound by the plan."""
        from .device_config import TABS
        bound = store.bound_entities(self.doc)
        for t in plan_reach.tabs_for(TABS, self.doc):
            if t["key"] == plan_reach.PLAN_TAB:
                continue
            for ds in t["devices"].values():
                for d in ds:
                    self.assertNotIn(d["entity_id"], bound, t["key"])

    def test_signature_changes_with_ownership(self):
        sig = lambda doc: plan_reach.tabs_signature(REACH_TABS, doc)  # noqa: E731
        none, plan = sig(None), sig(self.doc)
        self.assertNotEqual(none, plan)
        draft = self.p.build()
        device_by(draft, self.p.dev["light"])["entity_id"] = "switch.office_tv"
        self.assertNotEqual(sig(draft), plan)
        self.assertEqual(sig(self.p.build()), plan)  # deterministic


class PublishCheckApiTests(PlanTestBase):
    """Each row of the Publish window comes from data that triggers it: OK
    (nothing listed), missing (Fix), guests will lose (Review) and not
    linked (information); HA down lists no false 'missing' rows."""

    LIVE = (CATALOG_LIGHT, "light.hidden_lamp", "light.no_pin", "light.in_more", "cover.living_shade",
            CATALOG_SWITCH, "light.upstairs", "switch.patio_deck_heaters")

    def setUp(self):
        super().setUp()
        admin_client(self)
        self.publish_doc()

    def check(self, draft, live=LIVE, down=False):
        d = store.save_draft(draft, store.ensure_draft().revision)
        ha = FakeHA({e: on() for e in live}, down=down)
        with patch("device_control.plan_views.get_entity_states", side_effect=ha):
            r = self.client.get(reverse("device_control_plan_publish_check"), {"revision": d.revision})
        self.assertEqual(r.status_code, 200, r.content)
        return r.json()

    def clean(self):
        doc = self.p.build()
        drop = {self.p.dev["unlinked"], self.p.dev["nopin"]}
        doc["devices"] = [d for d in doc["devices"] if d["id"] not in drop]
        doc["pins"] = [p for p in doc["pins"] if p["device"] not in drop]
        return doc

    def test_ok(self):
        c = self.check(self.clean())
        self.assertTrue(c["ha_ok"])
        for row in ("broken_links", "not_linked", "not_placed", "losing_access"):
            self.assertEqual(c[row], [], row)

    def test_missing(self):
        c = self.check(self.clean(), live=[e for e in self.LIVE if e != "light.in_more"])
        self.assertEqual([x["entity_id"] for x in c["broken_links"]], ["light.in_more"])
        self.assertEqual(c["losing_access"], [])

    def test_guests_will_lose(self):
        doc = self.clean()
        device_by(doc, self.p.dev["more"])["in_more_controls"] = False
        device_by(doc, self.p.dev["more"])["hidden"] = True
        c = self.check(doc)
        self.assertEqual([x["entity_id"] for x in c["losing_access"]], ["light.in_more"])

    def test_not_linked(self):
        c = self.check(self.p.build())
        self.assertEqual([x["device_id"] for x in c["not_linked"]], [self.p.dev["unlinked"]])
        self.assertEqual([x["device_id"] for x in c["not_placed"]], [self.p.dev["nopin"]])

    def test_ha_down_is_not_missing(self):
        c = self.check(self.clean(), down=True)
        self.assertFalse(c["ha_ok"])
        self.assertEqual(c["broken_links"], [])

    def test_two_windows_publish_only_what_was_reviewed(self):
        """Window A saved revision N; window B then saved N+1. A's check for
        N is refused (409, with the newer revision), and A's Publish for N
        is refused, so the draft A never reviewed isn't published (reviewer
        finding 1)."""
        url = reverse("device_control_plan_publish_check")
        a = store.save_draft(self.clean(), store.ensure_draft().revision)
        other = self.clean()
        device_by(other, self.p.dev["light"])["label"] = "Renamed in window B"
        b = store.save_draft(other, a.revision)
        with patch("device_control.plan_views.get_entity_states", side_effect=FakeHA()):
            r = self.client.get(url, {"revision": a.revision})
            self.assertEqual(r.status_code, 409, r.content)
            self.assertEqual(r.json()["current_revision"], b.revision)
            self.assertEqual(self.client.get(url).status_code, 400)
            self.assertEqual(self.client.get(url, {"revision": "x"}).status_code, 400)
            before = store.published().revision
            r = self.post("device_control_plan_publish", {"draft_revision": a.revision})
            self.assertEqual(r.status_code, 409, r.content)
            self.assertEqual(store.published().revision, before)
            # B, which reviewed N+1, can.
            self.assertEqual(self.client.get(url, {"revision": b.revision}).status_code, 200)
            r = self.post("device_control_plan_publish", {"draft_revision": b.revision})
            self.assertEqual(r.status_code, 200, r.content)

    def test_editor_publishes_the_revision_it_checked(self):
        """The editor asks the check for its own saved revision and sends
        that same revision to Publish, never the one the check returns."""
        js = open(os.path.join(os.path.dirname(__file__), "static", "device_control", "plan",
                               "fps", "js", "bdh-editor.js"), encoding="utf-8").read()
        body = js[js.index("async function publish("):]
        body = body[:body.index("\n  async function ", 10) if "\n  async function " in body[10:] else len(body)]
        body = body[:body.index("\n  function ", 10)] if "\n  function " in body[10:] else body
        self.assertIn("const reviewed = API.state.revision", body)
        self.assertIn("'?revision=' + encodeURIComponent(reviewed)", body)
        self.assertIn("draft_revision: reviewed", body)
        self.assertNotIn("draft_revision: c.", body)


class FakeHA:
    """A stand-in for the SDK's ``get_entity_states`` that behaves like the
    hub broker: it answers only for the ids asked, refuses a whole call
    when any id in it is in a denied domain, and returns {} when HA is down."""

    def __init__(self, states=None, denied=(), down=False):
        self.states = dict(states or {})
        self.denied = set(denied)
        self.down = down
        self.calls = []

    def __call__(self, ids, *a, **kw):
        ids = list(ids)
        self.calls.append(ids)
        if any(schema.entity_domain(e) in self.denied for e in ids):
            from .plan_views import PermissionDenied
            raise PermissionDenied("ha.read not granted")
        if self.down:
            return {}
        return {e: self.states[e] for e in ids if e in self.states}


def on(**attrs):
    return {"state": "on", "attributes": attrs}


DIMMABLE = {"supported_color_modes": ["brightness"]}


# On a hub, the app's pages come through the hub's app proxy on the app's own
# port, and the proxy adds "frame-ancestors <hub origin>" to every response
# (BlackDiamondHub broker/proxy.response_headers). The editor's browser tests
# run behind the same header, with the hub on another origin, so anything the
# editor frames from the app is refused here as it is on a hub (#48).
HUB_PROXY_ORIGIN = "http://hub.invalid:8000"


class HubProxyFrameAncestors:
    """Test middleware: the hub app proxy's Content-Security-Policy."""

    def __init__(self, get_response):
        self.get_response = get_response

    def __call__(self, request):
        response = self.get_response(request)
        policy = "frame-ancestors " + HUB_PROXY_ORIGIN
        old = response.get("Content-Security-Policy")
        response["Content-Security-Policy"] = old + ", " + policy if old else policy
        return response


class GuestApiTests(PlanTestBase):
    def setUp(self):
        super().setUp()
        from device_control import appliances
        appliances._reset()  # a deadline a test left unsaved stays in memory
        self.addCleanup(appliances._reset)
        self.pub = self.publish_doc()
        self.ha = FakeHA({
            CATALOG_LIGHT: on(**DIMMABLE, brightness=128),
            "light.in_more": on(),
            "light.upstairs": on(),
            "cover.living_shade": {"state": "open", "attributes": {"supported_features": 15}},
            "switch.patio_deck_heaters": {"state": "off", "attributes": {}},
        })
        p = patch("device_control.plan_views.get_entity_states", side_effect=self.ha)
        p.start()
        self.addCleanup(p.stop)
        c = patch("device_control.plan_views.call_service", return_value=(True, None))
        self.call = c.start()
        self.addCleanup(c.stop)

    def act(self, key, action="on", value=None, revision=None, **extra):
        body = {"device_id": self.p.dev[key] if key in self.p.dev else key,
                "plan_revision": self.pub.revision if revision is None else revision,
                "action": action, **extra}
        if value is not None:
            body["value"] = value
        return self.post("device_control_plan_action", body)

    def floor_off(self, floor=None, revision=None, **extra):
        return self.post("device_control_plan_floor_off", {
            "floor_id": floor or self.p.floor,
            "plan_revision": self.pub.revision if revision is None else revision, **extra})

    def called(self):
        return [c.args[2] for c in self.call.call_args_list]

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

    def test_action_by_device_id(self):
        r = self.act("light", "off")
        self.assertEqual(r.status_code, 200)
        self.call.assert_called_once()
        self.assertEqual(self.call.call_args.args[:3], ("light", "turn_off", CATALOG_LIGHT))

    def test_brightness_and_position(self):
        r = self.act("light", "on", 40)
        self.assertEqual(r.status_code, 200)
        self.assertEqual(self.call.call_args.kwargs["extra_data"], {"brightness_pct": 40})
        r = self.act("shade", "set_position", 30)
        self.assertEqual(r.status_code, 200)
        self.assertEqual(self.call.call_args.args[:2], ("cover", "set_cover_position"))
        self.assertEqual(self.call.call_args.kwargs["extra_data"], {"position": 30})

    def test_capabilities_enforced(self):
        self.ha.states[CATALOG_LIGHT] = on(supported_color_modes=["onoff"])
        self.assertEqual(self.act("light", "on", 40).status_code, 400)
        self.assertEqual(self.act("light", "on", 140).status_code, 400)
        self.assertEqual(self.act("shade", "on").status_code, 400)
        self.assertEqual(self.act("heater", "on", 50).status_code, 400)
        self.assertEqual(self.act("light", "open").status_code, 400)
        self.call.assert_not_called()

    def test_dim_and_position_need_capability_data(self):
        """No capability attributes read: dim and position are refused, not
        sent blind. Plain on/off still works."""
        self.ha.states[CATALOG_LIGHT] = on()
        self.ha.states["cover.living_shade"] = {"state": "open", "attributes": {}}
        self.assertEqual(self.act("light", "on", 40).status_code, 400)
        self.assertEqual(self.act("shade", "set_position", 30).status_code, 400)
        self.call.assert_not_called()
        self.assertEqual(self.act("light", "on").status_code, 200)
        self.assertEqual(self.act("shade", "open").status_code, 200)

    def test_missing_unavailable_denied_and_unreachable_targets_send_nothing(self):
        scenarios = [
            ("missing", 409, lambda ha: ha.states.pop(CATALOG_LIGHT)),
            ("unavailable", 409, lambda ha: ha.states.__setitem__(
                CATALOG_LIGHT, {"state": "unavailable", "attributes": {}})),
            ("unavailable", 409, lambda ha: ha.states.__setitem__(
                CATALOG_LIGHT, {"state": "unknown", "attributes": {}})),
            ("denied", 403, lambda ha: ha.denied.add("light")),
            ("unreachable", 502, lambda ha: setattr(ha, "down", True)),
        ]
        for reason, status, setup in scenarios:
            with self.subTest(reason=reason):
                self.ha.states[CATALOG_LIGHT] = on(**DIMMABLE)
                self.ha.denied.clear()
                self.ha.down = False
                setup(self.ha)
                self.call.reset_mock()
                r = self.act("light", "off")
                self.assertEqual(r.status_code, status, r.content)
                self.assertEqual(r.json()["reason"], reason)
                self.call.assert_not_called()

    def test_ha_errors_while_reading_are_unreachable(self):
        from .ha_client import HAError
        with patch("device_control.plan_views.get_entity_states", side_effect=HAError("timeout")):
            r = self.act("light", "off")
            self.assertEqual(r.status_code, 502)
            self.assertEqual(r.json()["reason"], "unreachable")
            s = self.client.get(reverse("device_control_plan_states") + f"?revision={self.pub.revision}")
            self.assertEqual(s.status_code, 502)
        self.call.assert_not_called()

    def test_non_guest_devices_refused(self):
        for key in ("hidden", "nopin", "switch_hidden", "unlinked"):
            self.assertEqual(self.act(key).status_code, 403, key)
        self.assertEqual(self.act(U()).status_code, 403)
        self.call.assert_not_called()

    def test_draft_only_device_refused(self):
        doc = self.p.build()
        new = U()
        doc["devices"].append({**device_by(doc, self.p.dev["light"]), "id": new,
                               "entity_id": "light.draft_only"})
        doc["pins"].append({"id": U(), "device": new, "floor": self.p.floor, "x": 1, "y": 1})
        store.save_draft(doc, store.draft().revision)
        self.ha.states["light.draft_only"] = on()
        self.assertEqual(self.act(new).status_code, 403)
        self.call.assert_not_called()

    def test_guest_cannot_use_the_draft(self):
        """``preview`` is the admin's draft: a guest asking for it gets 403
        on every guest route and nothing is sent, even for a device that's
        only in the draft."""
        doc = self.p.build()
        new = U()
        doc["devices"].append({**device_by(doc, self.p.dev["light"]), "id": new,
                               "entity_id": "light.draft_only"})
        doc["pins"].append({"id": U(), "device": new, "floor": self.p.floor, "x": 1, "y": 1})
        d = store.save_draft(doc, store.draft().revision)
        self.ha.states["light.draft_only"] = on()
        for login in (False, True):
            if login:
                self.client.force_login(get_user_model().objects.create_user("guest", password="x"))
            self.assertEqual(self.act(new, revision=d.revision, preview=True).status_code, 403)
            self.assertEqual(self.floor_off(revision=d.revision, preview=True).status_code, 403)
            self.assertEqual(self.client.get(reverse("device_control_plan") + "?preview=1").status_code, 403)
            r = self.client.get(reverse("device_control_plan_states") + f"?revision={d.revision}&preview=1")
            self.assertEqual(r.status_code, 403)
        self.call.assert_not_called()
        # The admin can.
        admin_client(self)
        self.assertEqual(self.client.get(reverse("device_control_plan") + "?preview=1").status_code, 200)
        r = self.client.get(reverse("device_control_plan_states") + f"?revision={d.revision}&preview=1")
        self.assertEqual(r.status_code, 200)
        self.assertEqual(r.json()["states"][new]["state"], "on")
        self.assertEqual(self.act(new, revision=d.revision, preview=True).status_code, 200)
        self.assertEqual(self.called(), ["light.draft_only"])

    def test_stale_revision_is_409(self):
        r = self.act("light", revision=self.pub.revision - 1)
        self.assertEqual(r.status_code, 409)
        self.assertEqual(r.json()["error"], "Plan updated, try again")
        self.call.assert_not_called()

    def test_remove_and_republish_rejects_old_revision(self):
        old = self.pub.revision
        store.remove()
        self.assertEqual(self.act("light", revision=old).status_code, 409)
        store.publish(store.draft().revision)
        self.assertEqual(self.act("light", revision=old).status_code, 409)
        self.call.assert_not_called()

    @patch("device_control.plan_views.appliances.after_switch", return_value=None)
    def test_heater_off_clears_the_auto_off(self, after):
        r = self.act("heater", "off")
        self.assertEqual(r.status_code, 200)
        self.assertEqual(r.json(), {"ok": True})
        self.assertEqual(self.call.call_args.args[:3], ("switch", "turn_off", "switch.patio_deck_heaters"))
        after.assert_called_once_with("switch.patio_deck_heaters", False, admin=False, minutes=None, snap=ANY)

    def test_heater_on_starts_the_auto_off_for_guests_only(self):
        """#76: the plan's heater button gets the voice rule: a guest's on
        starts the countdown and the reply says when; an admin's doesn't."""
        import datetime as dt
        from zoneinfo import ZoneInfo
        at = dt.datetime(2026, 11, 27, 20, 25, tzinfo=ZoneInfo("America/Vancouver"))
        with override_settings(TIME_ZONE="America/Vancouver"), \
                patch("device_control.plan_views.appliances.after_switch", return_value=at) as after:
            r = self.act("heater", "on")
            self.assertEqual(r.json(), {"ok": True, "off_at": "8:25 PM", "until": "On until 8:25 PM"})
            after.assert_called_once_with("switch.patio_deck_heaters", True, admin=False, minutes=120, snap=ANY)
            after.reset_mock()
            after.return_value = None
            admin_client(self)
            # An admin's ON clears the old timer after the lock, store first.
            with patch("device_control.appliances._admin_clear", return_value=True) as clear:
                self.assertEqual(self.act("heater", "on").json(), {"ok": True})
            clear.assert_called_once_with("switch.patio_deck_heaters", ANY)
            after.assert_not_called()
            # Lights never touch the auto-off.
            after.reset_mock()
            self.act("light", "off")
            after.assert_not_called()

    def test_heater_on_without_a_saved_auto_off_is_turned_off_again(self):
        """#76 review: a guest's on that can't save its deadline isn't
        reported done. The store is what fails here (after_switch is real):
        it's retried once, then the heaters go off again and the guest is
        told; if that off fails too, they're told to turn them off."""
        from unittest.mock import MagicMock

        from device_control import appliances
        broken = MagicMock()
        broken.return_value.get.return_value = {}
        broken.return_value.set.side_effect = RuntimeError("state store down")
        with patch("device_control.appliances.app_state", broken), \
                patch("device_control.appliances.auto_off_minutes", return_value=120):
            r = self.act("heater", "on")
            self.assertEqual(r.status_code, 500)
            self.assertEqual(r.json(), {"ok": False, "error": "Couldn't start the auto-off timer, so they're off again. Try again in a minute.", "on": False})
            self.assertEqual([c.args[:3] for c in self.call.call_args_list],
                             [("switch", "turn_on", "switch.patio_deck_heaters"),
                              ("switch", "turn_off", "switch.patio_deck_heaters")])
            self.assertEqual(broken.return_value.set.call_count, 2)
            self.call.reset_mock()
            self.call.side_effect = [(True, None), (False, "boom")]
            r = self.act("heater", "on")
            self.assertEqual(r.status_code, 500)
            # Still on, its deadline kept in memory: the plan keeps the time.
            j = r.json()
            at = appliances.clock(appliances.pending()["switch.patio_deck_heaters"])
            self.assertEqual(j, {"ok": False, "on": True, "off_at": at, "until": "On until " + at,
                                 "error": "They're on and should still turn off at %s, but the auto-off timer "
                                          "couldn't be saved. To be sure, please turn them off when you're "
                                          "done." % at})

    def test_the_undo_off_gets_its_own_time(self):
        """#76 review: the ON, the wait for the lock and the deadline writes
        can use up the action's 8 s; turning the heaters off again still gets
        a fresh budget to reach HA (call_service refuses a passed deadline
        without sending)."""
        import time
        from unittest.mock import MagicMock

        from device_control import appliances
        sent = []

        def call(domain, service, eid, extra_data=None, deadline=None):
            if deadline is not None and time.monotonic() >= deadline:
                return False, "deadline passed"
            sent.append(service)
            return True, None

        def slow_set(*a, **k):
            time.sleep(0.15)
            raise RuntimeError("state store down")
        broken = MagicMock()
        broken.return_value.get.return_value = {}
        broken.return_value.set.side_effect = slow_set
        self.call.side_effect = call
        with patch("device_control.appliances.app_state", broken), \
                patch("device_control.appliances.auto_off_minutes", return_value=120), \
                patch("device_control.plan_views.ACTION_DEADLINE", 0.2):
            r = self.act("heater", "on")
        self.assertEqual(r.json(), {"ok": False, "error": "Couldn't start the auto-off timer, so they're off again. Try again in a minute.", "on": False})
        self.assertEqual(sent, ["turn_on", "turn_off"])

    def test_a_plan_off_reaches_ha_while_the_worker_reads(self):
        """#76 review: the worker's reads (deadlines, setting) happen outside
        the lock. Whichever of them hangs, a guest's off from the floor plan
        reaches HA within its budget, and the worker, once its read returns,
        finds the deadline gone and sends nothing."""
        import datetime as dt
        import threading

        from device_control import appliances
        heater = "switch.patio_deck_heaters"
        self.ha.states[heater] = on()
        stored = {}

        class Memory:  # the app's state, readable from the worker's thread
            def __init__(self, app):
                pass

            def get(self, key, default=None, deadline=None):
                gate()
                return dict(stored[key]) if key in stored else default

            def set(self, key, value):
                stored[key] = dict(value)

            def delete(self, key):
                stored.pop(key, None)

        def minutes():
            gate()
            return 120

        worker_sent = []
        self.addCleanup(lambda: hold.get("release") and hold["release"].set())
        hold = {}

        def gate():
            # The worker's n-th read hangs (a slow broker); nothing else does.
            if threading.current_thread() is not hold.get("thread"):
                return
            hold["reads"] += 1
            if hold["reads"] == hold["n"]:
                hold["entered"].set()
                hold["release"].wait(10)

        sent = []

        def call(domain, service, eid, extra_data=None, deadline=None):
            if deadline is not None and time.monotonic() >= deadline:
                return False, "deadline passed"
            sent.append(service)
            return True, None
        self.call.side_effect = call
        due = dt.datetime(2026, 11, 27, 21, 40, tzinfo=dt.timezone.utc)
        overlapped = 0
        with patch("device_control.appliances.app_state", Memory), \
                patch("device_control.appliances.auto_off_minutes", side_effect=minutes), \
                patch("device_control.appliances.call_service",
                      side_effect=lambda *a, **k: worker_sent.append(a[:3]) or (True, None)):
            for n in range(1, 6):
                appliances._reset()  # a fresh process: the worker reads the store
                stored[appliances.AUTO_OFF_KEY] = {heater: due.isoformat()}
                sent.clear()
                result = []
                hold.update(n=n, reads=0, entered=threading.Event(), release=threading.Event())
                t = threading.Thread(target=lambda: result.append(
                    appliances.enforce_auto_off(due + dt.timedelta(minutes=1))), daemon=True)
                hold["thread"] = t
                t.start()
                if not hold["entered"].wait(2):  # the worker has no n-th read
                    t.join(5)
                    break
                with self.subTest(read=n):
                    overlapped += 1
                    start = time.monotonic()
                    r = self.act("heater", "off")
                    waited = time.monotonic() - start
                    hold["release"].set()
                    t.join(5)
                    self.assertEqual(r.json(), {"ok": True})
                    self.assertEqual(sent, ["turn_off"])
                    self.assertLess(waited, 2, "the plan's off waited behind the worker's read")
                    self.assertEqual(result, [[]])
                    self.assertEqual(worker_sent, [])
                    self.assertEqual(stored, {})
        self.assertGreaterEqual(overlapped, 2)  # the deadlines' read and the setting's

    def test_a_plan_off_reaches_ha_during_a_slow_clear_at_setting_0(self):
        """#76 review: the setting went to 0 with a guest's timer pending, and
        the worker's clear of it hangs in the state store (up to the client's
        10 s). A guest's off from the floor plan still reaches HA at once,
        within its 8 s; the worker sends nothing."""
        import datetime as dt
        import threading

        from device_control import appliances
        heater = "switch.patio_deck_heaters"
        self.ha.states[heater] = on()
        stored = {}
        entered, release = threading.Event(), threading.Event()
        self.addCleanup(release.set)
        main = threading.current_thread()

        class Memory:  # the app's state, usable from the worker's thread
            def __init__(self, app):
                pass

            def get(self, key, default=None, deadline=None):
                return dict(stored[key]) if key in stored else default

            def set(self, key, value):
                stored[key] = dict(value)

            def delete(self, key):
                if threading.current_thread() is not main:  # the worker's saver
                    entered.set()
                    release.wait(10)   # the delete's reply stalls
                stored.pop(key, None)

        reached = []

        def call(domain, service, eid, extra_data=None, deadline=None):
            if deadline is not None and time.monotonic() >= deadline:
                return False, "deadline passed"
            reached.append((service, time.monotonic()))
            return True, None
        self.call.side_effect = call
        due = dt.datetime(2026, 11, 27, 21, 40, tzinfo=dt.timezone.utc)
        stored[appliances.AUTO_OFF_KEY] = {heater: due.isoformat()}
        worker_sent, result = [], []
        with patch("device_control.appliances.app_state", Memory), \
                patch("device_control.appliances.auto_off_minutes", return_value=0), \
                patch("device_control.appliances.call_service",
                      side_effect=lambda *a, **k: worker_sent.append(a[:3]) or (True, None)):
            worker = threading.Thread(target=lambda: result.append(
                appliances.enforce_auto_off(due - dt.timedelta(minutes=30))), daemon=True)
            worker.start()
            self.assertTrue(entered.wait(5))   # the worker is in its slow delete
            threading.Timer(3, release.set).start()
            start = time.monotonic()
            r = self.act("heater", "off")
            worker.join(5)
            if appliances._saver is not None:  # the worker's own saver
                appliances._saver.join(5)
        self.assertEqual(r.json(), {"ok": True})
        self.assertEqual([s for s, _ in reached], ["turn_off"])
        self.assertLess(reached[0][1] - start, 2, "the plan's off waited behind the worker's clear")
        self.assertEqual(result, [[]])
        self.assertEqual(worker_sent, [])
        self.assertEqual(stored, {})

    def test_a_plan_off_reaches_ha_while_another_switch_waits_on_its_write(self):
        """#76 review: the state store's writes stall (here behind the worker's
        clear at setting 0, up to the client's 10 s). A first switch (voice or
        the Deck tab turning the heaters on) has sent its command and waits
        for its deadline write; a guest's off from the floor plan right after
        it still reaches HA within its 8 s, and no timer is left behind."""
        import datetime as dt
        import threading

        from device_control import appliances
        heater = "switch.patio_deck_heaters"
        self.ha.states[heater] = on()
        stored = {}
        entered, release = threading.Event(), threading.Event()
        self.addCleanup(release.set)
        main = threading.current_thread()

        class Memory:  # the app's state, usable from the other threads
            def __init__(self, app):
                pass

            def get(self, key, default=None, deadline=None):
                return dict(stored[key]) if key in stored else default

            def set(self, key, value):
                stored[key] = dict(value)

            def delete(self, key):
                if threading.current_thread() is not main and not entered.is_set():  # the worker's saver
                    entered.set()
                    release.wait(10)   # the delete's reply stalls
                stored.pop(key, None)

        def minutes():
            # The worker's fresh read says 0; the setting is back at 120 for
            # the first switch's.
            return 0 if threading.current_thread() is worker else 120

        reached = []

        def call(domain, service, eid, extra_data=None, deadline=None):  # the plan's
            if deadline is not None and time.monotonic() >= deadline:
                return False, "deadline passed"
            reached.append((service, time.monotonic()))
            return True, None
        self.call.side_effect = call
        first_sent = threading.Event()

        def first_send(turn_on):
            first_sent.set()
            return True, None
        due = dt.datetime(2026, 11, 27, 21, 40, tzinfo=dt.timezone.utc)
        stored[appliances.AUTO_OFF_KEY] = {heater: due.isoformat()}
        worker_sent, result, first = [], [], []
        with patch("device_control.appliances.app_state", Memory), \
                patch("device_control.appliances.auto_off_minutes", side_effect=minutes), \
                patch("device_control.appliances.call_service",
                      side_effect=lambda *a, **k: worker_sent.append(a[:3]) or (True, None)):
            worker = threading.Thread(target=lambda: result.append(
                appliances.enforce_auto_off(due - dt.timedelta(minutes=30))), daemon=True)
            worker.start()
            self.assertTrue(entered.wait(5))   # the worker is in its slow delete
            switch = threading.Thread(target=lambda: first.append(
                appliances.switch_timed(heater, True, False, first_send)), daemon=True)
            switch.start()
            self.assertTrue(first_sent.wait(5))
            time.sleep(0.3)                    # the first switch is on to its write
            threading.Timer(3, release.set).start()
            start = time.monotonic()
            r = self.act("heater", "off")
            worker.join(5)
            switch.join(5)
            if appliances._saver is not None:  # the worker's own saver
                appliances._saver.join(5)
        self.assertEqual(r.json(), {"ok": True})
        self.assertEqual([s for s, _ in reached], ["turn_off"])
        self.assertLess(reached[0][1] - start, 2, "the plan's off waited behind the first switch's write")
        self.assertEqual(first[0][:2], (True, None))
        self.assertEqual(result, [[]])
        self.assertEqual(worker_sent, [])
        self.assertEqual(stored, {})

    def test_admin_on_that_cant_clear_a_guest_timer_says_so(self):
        """#76 review: with a guest's deadline stored and the store failing
        its write, an admin's on isn't reported as exempt: the heaters are on
        and may still go off on the old timer."""
        from unittest.mock import MagicMock

        from device_control import appliances
        broken = MagicMock()
        broken.return_value.get.return_value = {"switch.patio_deck_heaters": "2026-11-27T21:40:00-08:00"}
        broken.return_value.set.side_effect = RuntimeError("state store down")
        broken.return_value.delete.side_effect = RuntimeError("state store down")
        admin_client(self)
        with patch("device_control.appliances.app_state", broken):
            r = self.act("heater", "on")
        self.assertEqual(r.status_code, 500)
        self.assertEqual(r.json(), {"ok": False, "on": True, "error": "They're on, but an earlier auto-off timer "
                                    "couldn't be cleared, so they may still turn off on it. Try again in a minute."})
        self.assertEqual(self.called(), ["switch.patio_deck_heaters"])
        self.assertEqual(broken.return_value.delete.call_count, 2)
        # An off still is: a deadline left behind only turns off what's off.
        with patch("device_control.appliances.app_state", broken):
            self.assertEqual(self.act("heater", "off").json(), {"ok": True})

    def test_a_failed_deadline_read_shows_no_time_but_keeps_the_plan(self):
        """#76 review: the plan's poll answers with what HA said and no
        countdown when the deadlines can't be read."""
        url = reverse("device_control_plan_states") + f"?revision={self.pub.revision}"
        self.ha.states["switch.patio_deck_heaters"] = on()
        with patch("device_control.appliances._stored", side_effect=RuntimeError("state store down")), \
                patch("device_control.appliances.auto_off_minutes", return_value=120):
            r = self.client.get(url)
        self.assertEqual(r.status_code, 200)
        states = r.json()["states"]
        self.assertEqual(states[self.p.dev["heater"]], {"state": "on"})
        self.assertEqual(states[self.p.dev["light"]]["state"], "on")

    def test_heater_toggle_is_refused(self):
        """#76 review: a toggle can't start or clear the auto-off, so the
        heater only takes on and off."""
        for action in ("toggle", "open"):
            r = self.act("heater", action)
            self.assertEqual(r.status_code, 400, action)
        self.call.assert_not_called()

    def test_states_carry_the_heater_off_time(self):
        import datetime as dt
        from zoneinfo import ZoneInfo
        at = dt.datetime(2026, 11, 27, 20, 25, tzinfo=ZoneInfo("America/Vancouver"))
        heater, light = self.p.dev["heater"], self.p.dev["light"]
        url = reverse("device_control_plan_states") + f"?revision={self.pub.revision}"
        with override_settings(TIME_ZONE="America/Vancouver"), \
                patch("device_control.plan_views.appliances.pending",
                      return_value={"switch.patio_deck_heaters": at}):
            self.ha.states["switch.patio_deck_heaters"] = on()
            states = self.client.get(url).json()["states"]
            self.assertEqual(states[heater], {"state": "on", "off_at": "8:25 PM", "until": "On until 8:25 PM"})
            self.assertNotIn("off_at", states[light])
            # Off (at the switch, or by HA's own automation): no time.
            self.ha.states["switch.patio_deck_heaters"] = {"state": "off", "attributes": {}}
            self.assertEqual(self.client.get(url).json()["states"][heater], {"state": "off"})
        with patch("device_control.plan_views.appliances.pending", return_value={}):
            self.ha.states["switch.patio_deck_heaters"] = on()
            self.assertEqual(self.client.get(url).json()["states"][heater], {"state": "on"})

    def test_states(self):
        self.ha.states["cover.living_shade"] = {"state": "unavailable", "attributes": {}}
        del self.ha.states["light.in_more"]
        r = self.client.get(reverse("device_control_plan_states") + f"?revision={self.pub.revision}")
        s = r.json()["states"]
        self.assertEqual(s[self.p.dev["light"]], {"state": "on", "dimmable": True, "brightness": 50})
        self.assertEqual(s[self.p.dev["shade"]]["state"], "unavailable")
        self.assertEqual(s[self.p.dev["more"]], {"state": "missing"})
        self.assertNotIn(self.p.dev["hidden"], s)
        r = self.client.get(reverse("device_control_plan_states") + "?revision=1")
        self.assertEqual(r.status_code, 409)

    def test_one_denied_domain_does_not_fail_the_rest(self):
        """The broker refuses a whole read if any id isn't granted. Reading
        per domain means a declined cover read marks only the shade."""
        self.ha.denied.add("cover")
        r = self.client.get(reverse("device_control_plan_states") + f"?revision={self.pub.revision}")
        self.assertEqual(r.status_code, 200)
        s = r.json()["states"]
        self.assertEqual(s[self.p.dev["shade"]], {"state": "needs_permission"})
        self.assertEqual(s[self.p.dev["light"]]["state"], "on")
        self.assertEqual(s[self.p.dev["heater"]]["state"], "off")
        # No read call mixed domains.
        for ids in self.ha.calls:
            self.assertEqual(len({schema.entity_domain(e) for e in ids}), 1, ids)

    def test_ha_down_is_offline_not_missing(self):
        self.ha.down = True
        r = self.client.get(reverse("device_control_plan_states") + f"?revision={self.pub.revision}")
        self.assertEqual(r.status_code, 502)
        self.assertFalse(r.json()["ha_ok"])

    def fan_plan(self):
        """The published plan plus a native fan.* fan and a switch.* fan."""
        doc = self.p.build()
        self.native_fan, self.switch_fan = U(), U()
        for did, eid in ((self.native_fan, "fan.bath_ceiling"), (self.switch_fan, "switch.bath_exhaust")):
            doc["devices"].append({"id": did, "entity_id": eid, "label": eid, "icon": "fan", "kind": "fan",
                                   "floor": self.p.floor, "counts_as": "inside", "in_floor_off": False,
                                   "hidden": False, "in_more_controls": False})
            doc["pins"].append({"id": U(), "device": did, "floor": self.p.floor, "x": 90, "y": 90})
        self.pub = self.publish_doc(doc)
        self.ha.states["fan.bath_ceiling"] = on()
        self.ha.states["switch.bath_exhaust"] = {"state": "off", "attributes": {}}

    def test_native_fan_needs_permission_switch_fan_works(self):
        """The SDK's scoped service table has no fan.* services yet: native
        fans show "needs permission" and nothing is sent; switch.* fans
        (both Sun Peaks exhaust fans) work now."""
        from bdh_sdk.ha_scope import SERVICES
        if ("fan", "turn_on") in SERVICES:
            self.skipTest("The SDK grants fan.* now; this test should be updated")
        self.fan_plan()
        s = self.client.get(reverse("device_control_plan_states") + f"?revision={self.pub.revision}").json()["states"]
        self.assertEqual(s[self.native_fan], {"state": "needs_permission"})
        self.assertEqual(s[self.switch_fan], {"state": "off"})
        r = self.act(self.native_fan, "on")
        self.assertEqual(r.status_code, 403)
        self.assertEqual(r.json()["reason"], "unsupported")
        self.call.assert_not_called()
        self.assertEqual(self.act(self.switch_fan, "on").status_code, 200)
        self.assertEqual(self.call.call_args.args[:3], ("switch", "turn_on", "switch.bath_exhaust"))

    def test_declined_fan_read_marks_only_fans(self):
        self.fan_plan()
        self.ha.denied.add("fan")
        r = self.client.get(reverse("device_control_plan_states") + f"?revision={self.pub.revision}")
        self.assertEqual(r.status_code, 200)
        s = r.json()["states"]
        self.assertEqual(s[self.native_fan], {"state": "needs_permission"})
        self.assertEqual(s[self.p.dev["light"]]["state"], "on")
        self.assertEqual(s[self.switch_fan]["state"], "off")

    def test_floor_off(self):
        del self.ha.states["light.in_more"]
        r = self.floor_off()
        out = r.json()
        self.assertEqual(r.status_code, 200)
        self.assertTrue(out["ok"])
        # The More-controls light is missing from HA: skipped, not a failure.
        self.assertEqual(out["failed"], [])
        self.assertEqual(len(out["skipped"]), 1)
        self.assertEqual(self.called(), [CATALOG_LIGHT])

    def test_floor_off_skips_unavailable_and_already_off(self):
        self.ha.states["light.in_more"] = {"state": "unavailable", "attributes": {}}
        self.ha.states[CATALOG_LIGHT] = {"state": "off", "attributes": {}}
        out = self.floor_off().json()
        self.assertEqual(self.called(), [])
        self.assertEqual(len(out["skipped"]), 1)
        self.assertEqual(len(out["succeeded"]), 1)

    def test_floor_off_sends_nothing_when_the_read_fails(self):
        from .ha_client import HAError
        for name, setup in (
                ("HA down", lambda: setattr(self.ha, "down", True)),
                ("all refused", lambda: self.ha.denied.add("light")),
                ("empty", lambda: self.ha.states.clear()),
                ("error", None)):
            with self.subTest(name):
                self.ha.down, self.ha.denied = False, set()
                self.call.reset_mock()
                if setup:
                    setup()
                    r = self.floor_off()
                else:
                    with patch("device_control.plan_views.get_entity_states", side_effect=HAError("x")):
                        r = self.floor_off()
                self.assertEqual(r.status_code, 502, r.content)
                self.assertFalse(r.json()["ok"])
                self.call.assert_not_called()

    def test_floor_off_takes_no_list_from_the_client(self):
        self.ha.states["light.hidden_lamp"] = on()
        r = self.floor_off(entity_ids=["light.hidden_lamp"])
        self.assertEqual(r.status_code, 200)
        self.assertNotIn("light.hidden_lamp", self.called())

    def test_floor_off_stale_and_unknown_floor(self):
        r = self.floor_off(revision=1)
        self.assertEqual(r.status_code, 409)
        r = self.floor_off(floor=U())
        self.assertEqual(r.status_code, 400)
        self.call.assert_not_called()


class MainFloorOffTests(PlanTestBase):
    """Turn off main floor lights, exactly: the garage and storage lights
    (indoor lights on the main floor) go off; the deck light (on the
    Outside floor) and the entry flood (on the main floor, but a flood that
    counts as outside) are left alone, as are fans and heaters."""

    def test_exact_targets(self):
        main, outside = U(), U()
        doc = {"schema_version": 1,
               "floors": [{"id": main, "name": "Main floor", "order": 1, "kind": "indoor"},
                          {"id": outside, "name": "Outside", "order": 2, "kind": "outside"}],
               "vertices": [], "edges": [], "rooms": [], "openings": [], "furniture": [],
               "devices": [], "pins": []}

        def add(eid, floor, kind="light", icon=None, counts_as="inside", in_floor_off=None):
            did = U()
            if in_floor_off is None:
                # The editor's default (lead ruling): indoor lights on, outside
                # floors and floods off.
                in_floor_off = (kind == "light" and floor == main and icon != "flood")
            doc["devices"].append({"id": did, "entity_id": eid, "label": eid.split(".")[1], "icon": icon,
                                   "kind": kind, "floor": floor, "counts_as": counts_as,
                                   "in_floor_off": in_floor_off, "hidden": False, "in_more_controls": False})
            doc["pins"].append({"id": U(), "device": did, "floor": floor, "x": 10, "y": 10})

        add("light.garage", main, icon="ceiling")
        add("light.storage", main, icon="ceiling")
        add("light.entry_flood", main, icon="flood", counts_as="outside")
        add("light.deck", outside, icon="flood", counts_as="outside")
        add("switch.garage_fan", main, kind="fan", icon="fan")
        add("switch.garage_heater", main, kind="heater", icon="heater")
        schema.validate(doc)
        pub = self.publish_doc(doc)
        self.assertEqual(store.floor_off_targets(doc, main), ["light.garage", "light.storage"])
        ha = FakeHA({e: on() for e in ("light.garage", "light.storage", "light.entry_flood", "light.deck",
                                         "switch.garage_fan", "switch.garage_heater")})
        with patch("device_control.plan_views.get_entity_states", side_effect=ha), \
                patch("device_control.plan_views.call_service", return_value=(True, None)) as call:
            r = self.post("device_control_plan_floor_off", {"floor_id": main, "plan_revision": pub.revision})
        self.assertEqual(r.status_code, 200, r.content)
        self.assertEqual(sorted(c.args[2] for c in call.call_args_list), ["light.garage", "light.storage"])
        self.assertEqual(sorted(r.json()["succeeded"]), ["garage", "storage"])

    def test_a_light_on_a_relay_is_a_light(self):
        """#55: a light on a switch.* relay, made a light in the icon
        picker, saves, is drawn as a light for guests and goes off with the
        floor's lights, through switch.turn_off."""
        doc = copy.deepcopy(self.doc)
        sw = device_by(doc, self.p.dev["switch_hidden"])
        sw.update(kind="light", icon="chandelier_ring", in_floor_off=True, hidden=False)
        schema.validate(doc)
        pub = self.publish_doc(doc)
        self.assertIn(sw["entity_id"], store.floor_off_targets(doc, sw["floor"]))
        guest = self.client.get(reverse("device_control_plan")).json()
        row = next(d for d in guest["devices"] if d["id"] == sw["id"])
        self.assertEqual((row["kind"], row["icon"]), ("light", "chandelier_ring"))
        ha = FakeHA({e: on() for e in store.floor_off_targets(doc, sw["floor"])})
        with patch("device_control.plan_views.get_entity_states", side_effect=ha), \
                patch("device_control.plan_views.call_service", return_value=(True, None)) as call:
            r = self.post("device_control_plan_floor_off", {"floor_id": sw["floor"], "plan_revision": pub.revision})
        self.assertEqual(r.status_code, 200, r.content)
        self.assertIn(("switch", "turn_off", sw["entity_id"]), [tuple(c.args[:3]) for c in call.call_args_list])


def csrf_from(html, pattern):
    import re
    m = re.search(pattern, html)
    assert m, "no CSRF token rendered"
    return m.group(1)


class CsrfTests(PlanTestBase):
    """The SDK's CSRF cookie is app-prefixed and HttpOnly, so JS can't read
    it: every page renders the token and the JS sends that. These run with
    CSRF enforced, like the real runtime."""

    def setUp(self):
        super().setUp()
        from django.test import Client
        self.client = Client(enforce_csrf_checks=True)

    def test_editor_writes_need_the_rendered_token(self):
        admin_client(self)
        html = self.client.get(reverse("device_control_plan_editor")).content.decode()
        token = csrf_from(html, r'name="csrfmiddlewaretoken" value="([^"]+)"')
        d = self.client.get(reverse("device_control_plan_draft")).json()
        body = json.dumps({"doc": self.doc, "base_revision": d["revision"]})
        r = self.client.put(reverse("device_control_plan_draft"), body, content_type="application/json")
        self.assertEqual(r.status_code, 403)
        r = self.client.put(reverse("device_control_plan_draft"), body, content_type="application/json",
                            HTTP_X_CSRFTOKEN=token)
        self.assertEqual(r.status_code, 200, r.content)
        rev = r.json()["revision"]
        pub = json.dumps({"draft_revision": rev})
        r = self.client.post(reverse("device_control_plan_publish"), pub, content_type="application/json")
        self.assertEqual(r.status_code, 403)
        r = self.client.post(reverse("device_control_plan_publish"), pub, content_type="application/json",
                             HTTP_X_CSRFTOKEN=token)
        self.assertEqual(r.status_code, 200, r.content)

    def test_every_editor_write_refuses_without_the_token(self):
        admin_client(self)
        self.publish_doc()
        for name, method in (("device_control_plan_draft", "put"), ("device_control_plan_publish", "post"),
                             ("device_control_plan_restore", "post"), ("device_control_plan_discard", "post"),
                             ("device_control_plan_remove", "post"), ("device_control_plan_media_upload", "post"),
                             ("device_control_plan_import", "post")):
            r = getattr(self.client, method)(reverse(name), "{}", content_type="application/json")
            self.assertEqual(r.status_code, 403, name)
        self.assertIsNotNone(store.published())

    def test_settings_writes_need_the_rendered_token(self):
        admin_client(self)
        html = self.client.get(reverse("device_control_plan_settings")).content.decode()
        token = csrf_from(html, r'name="csrfmiddlewaretoken" value="([^"]+)"')
        self.publish_doc()
        r = self.client.post(reverse("device_control_plan_remove"), "{}", content_type="application/json")
        self.assertEqual(r.status_code, 403)
        r = self.client.post(reverse("device_control_plan_remove"), "{}", content_type="application/json",
                             HTTP_X_CSRFTOKEN=token)
        self.assertEqual(r.status_code, 200, r.content)

    def test_guest_action_uses_the_token_on_the_plan(self):
        pub = self.publish_doc()
        html = self.client.get(reverse("device_control")).content.decode()
        token = csrf_from(html, r'id="dc-plan"[^>]*?data-csrf="([^"]+)"')
        body = json.dumps({"device_id": self.p.dev["light"], "plan_revision": pub.revision, "action": "off"})
        ha = FakeHA({CATALOG_LIGHT: on()})
        with patch("device_control.plan_views.get_entity_states", side_effect=ha), \
                patch("device_control.plan_views.call_service", return_value=(True, None)) as call:
            r = self.client.post(reverse("device_control_plan_action"), body, content_type="application/json")
            self.assertEqual(r.status_code, 403)
            call.assert_not_called()
            r = self.client.post(reverse("device_control_plan_action"), body, content_type="application/json",
                                 HTTP_X_CSRFTOKEN=token)
            self.assertEqual(r.status_code, 200, r.content)
            call.assert_called_once()

    def test_preview_renders_before_the_first_publish(self):
        """An admin's preview shows the draft even when nothing is published;
        guests never get the preview flag."""
        r = self.client.get(reverse("device_control") + "?plan_preview=1")
        self.assertNotIn('id="dc-plan"', r.content.decode())
        admin_client(self)
        store.save_draft(self.doc, store.ensure_draft().revision)
        self.assertIsNone(store.published())
        html = self.client.get(reverse("device_control") + "?plan_preview=1").content.decode()
        self.assertIn('id="dc-plan"', html)
        self.assertRegex(html, r'id="dc-plan"[^>]*data-preview="1"')
        self.assertNotIn('id="dc-plan"', self.client.get(reverse("device_control")).content.decode())

    def test_no_shipped_js_reads_document_cookie(self):
        root = os.path.join(os.path.dirname(__file__))
        found = []
        for base in (os.path.join(root, "static"), os.path.join(root, "templates")):
            for dirpath, _dirs, files in os.walk(base):
                for name in files:
                    if name.endswith((".js", ".html")):
                        path = os.path.join(dirpath, name)
                        with open(path, encoding="utf-8", errors="replace") as f:
                            if "document.cookie" in f.read():
                                found.append(os.path.relpath(path, root))
        self.assertEqual(found, [], "the CSRF cookie is HttpOnly; use the rendered token")


class OldRouteScopingTests(PlanTestBase):
    def old_action(self, eid, kind, action="off"):
        return self.post("device_control_action", {"entity_id": eid, "action": action, "type": kind})

    @patch("device_control.views.call_service", return_value=(True, None))
    def test_before_publishing_nothing_changes(self, call):
        self.assertEqual(self.old_action(CATALOG_LIGHT, "light").status_code, 200)
        self.assertEqual(self.old_action(CATALOG_SWITCH, "switch").status_code, 200)

    @patch("device_control.views.call_service", return_value=(True, None))
    def test_after_publishing(self, call):
        """Every entity the published plan binds belongs to the plan route,
        guest-reachable or not; unbound catalog controls keep working."""
        self.publish_doc()
        bound = store.bound_entities(self.doc)
        # Bound and in the guest set: only the plan route controls it now.
        self.assertIn(CATALOG_LIGHT, bound)
        self.assertEqual(self.old_action(CATALOG_LIGHT, "light").status_code, 403)
        # Bound but hidden: refused.
        self.assertEqual(self.old_action(CATALOG_SWITCH, "switch").status_code, 403)
        call.assert_not_called()
        # Catalog lights, covers and switches the plan doesn't bind: as before.
        catalog = get_all_entity_ids()
        for prefix in ("light.", "cover.", "switch."):
            eid = sorted(e for e in catalog if e.startswith(prefix) and e not in bound)[0]
            with self.subTest(eid=eid):
                r = self.old_action(eid, prefix[:-1], "close" if prefix == "cover." else "off")
                self.assertEqual(r.status_code, 200, r.content)

    @patch("device_control.views.call_service", return_value=(True, None))
    def test_service_domain_comes_from_the_entity_not_the_request(self, call):
        """A light id sent with type "switch" (or anything else) is served
        as a light."""
        light = sorted(e for e in get_all_entity_ids() if e.startswith("light."))[0]
        for kind in ("switch", "cover", "media_player", "nonsense", None):
            call.reset_mock()
            r = self.old_action(light, kind)
            self.assertEqual(r.status_code, 200, (kind, r.content))
            self.assertEqual(call.call_args.args[:3], ("light", "turn_off", light))

    @patch("device_control.views.call_service", return_value=(True, None))
    def test_bad_brightness_is_400(self, call):
        light = sorted(e for e in get_all_entity_ids() if e.startswith("light."))[0]
        r = self.post("device_control_action", {"entity_id": light, "action": "on", "brightness": "lots"})
        self.assertEqual(r.status_code, 400)
        call.assert_not_called()

    @patch("device_control.views.call_service", return_value=(True, None))
    def test_draft_only_binding_does_not_change_old_routes(self, call):
        """Only the published plan decides; binding an entity in the draft
        alone changes nothing until it's published."""
        self.publish_doc()
        other = sorted(e for e in get_all_entity_ids() if e.startswith("light.")
                       and e not in store.bound_entities(self.doc))[0]
        doc = self.p.build()
        doc["devices"][2]["entity_id"] = other  # nopin -> bound in the draft only
        doc["devices"][2]["in_more_controls"] = True
        d = store.save_draft(doc, store.draft().revision)
        self.assertEqual(self.old_action(other, "light").status_code, 200)
        store.publish(d.revision)
        self.assertEqual(self.old_action(other, "light").status_code, 403)

    @patch("device_control.views.get_entity_states", return_value={})
    def test_states_scoped(self, states):
        self.publish_doc()
        self.client.get(reverse("device_control_states"))
        asked = set(states.call_args.args[0])
        bound = store.bound_entities(self.doc)
        self.assertFalse(asked & bound)
        self.assertNotIn(CATALOG_LIGHT, asked)
        self.assertNotIn(CATALOG_SWITCH, asked)
        # Unbound catalog entities stay.
        self.assertEqual(asked, set(get_all_entity_ids()) - bound)


class GuestPageTests(PlanTestBase):
    def test_guest_page_never_loads_the_editor(self):
        self.publish_doc()
        r = self.client.get(reverse("device_control"))
        self.assertEqual(r.status_code, 200)
        html = r.content.decode()
        self.assertIn("plan/plan-view.js", html)
        for editor in ("plan/editor.js", "plan/fps/", "floorplan-studio"):
            self.assertNotIn(editor, html)

    def test_lights_tab_has_one_count_with_a_plan(self):
        """The summary line is the only lights-on count with a plan. The tab
        badge used to count every floor and disagreed with "N lights on,
        <floor>" (seen live: badge 4, summary 3)."""
        path = os.path.join(os.path.dirname(__file__), "static", "device_control", "plan", "plan-view.js")
        with open(path, encoding="utf-8") as f:
            src = f.read()
        body = src[src.index("function updateBadge()"):]
        body = body[:body.index("\n    }\n")]
        self.assertIn("badge.hidden = true", body)
        self.assertNotIn("textContent", body)
        html = self.client.get(reverse("device_control")).content.decode()
        self.assertIn("panel.classList.contains('dc-has-plan')", html)

    def test_guest_page_without_plan_has_no_plan_script(self):
        r = self.client.get(reverse("device_control"))
        self.assertNotIn("plan/plan-view.js", r.content.decode())

    def test_opens_on_lights_with_a_plan_and_on_the_first_tab_without(self):
        html = self.client.get(reverse("device_control")).content.decode()
        self.assertIn("currentTab = 'scenes'", html)
        self.publish_doc()
        html = self.client.get(reverse("device_control")).content.decode()
        self.assertIn("currentTab = 'lights'", html)

    def test_preview_shows_the_draft_to_admins_only(self):
        admin = admin_client(self)
        d = store.ensure_draft(admin)
        store.save_draft(self.doc, d.revision, admin)
        html = self.client.get(reverse("device_control") + "?plan_preview=1").content.decode()
        self.assertIn("plan/plan-view.js", html)
        self.assertIn("currentTab = 'lights'", html)
        self.client.logout()
        html = self.client.get(reverse("device_control") + "?plan_preview=1").content.decode()
        self.assertNotIn("plan/plan-view.js", html)

    @staticmethod
    def shell(html):
        """What the page shell shows: tab keys, the Lights panel's plan flag
        and the cards in each other tab."""
        tabs = re.findall(r'data-tab="([^"]+)"', html)
        plan = re.search(r'id="panel-lights" class="[^"]*dc-has-plan', html) is not None
        return tabs, plan

    def test_preview_renders_what_guests_get(self):
        """Preview of a draft equals the guest page once it's published: the
        same tabs, the plan on Lights and no Lights badge (bdh-ux: preview
        showed "Lights 9", the guest view no badge)."""
        admin = admin_client(self)
        store.save_draft(self.doc, store.ensure_draft(admin).revision, admin)
        preview = self.client.get(reverse("device_control") + "?plan_preview=1").content.decode()
        self.client.logout()
        self.publish_doc()
        guest = self.client.get(reverse("device_control")).content.decode()
        self.assertEqual(self.shell(preview), self.shell(guest))
        self.assertTrue(self.shell(guest)[1])
        for html in (preview, guest):
            self.assertRegex(html, r'id="tabcount-lights" hidden')

    @patch("device_control.views.get_entity_states", return_value={})
    def test_tab_shell_fingerprint_follows_ownership(self, _states):
        """The states poll carries the tab shell's fingerprint; it matches a
        fresh page and changes on publish, re-bind and Remove plan, so a
        mounted guest page reloads instead of showing cards the server now
        refuses (reviewer finding 3)."""
        def page_sig():
            html = self.client.get(reverse("device_control")).content.decode()
            return re.search(r'const TABS_SIG = "([0-9a-f]*)"', html).group(1)

        def header():
            r = self.client.get(reverse("device_control_states"))
            return r["X-DC-Tabs"]

        seen = []
        none = header()
        self.assertEqual(page_sig(), none)
        seen.append(none)
        self.publish_doc()
        self.assertNotIn(header(), seen)
        self.assertEqual(page_sig(), header())
        seen.append(header())
        doc = self.p.build()
        tv = sorted(e for e in get_all_entity_ids() if e.startswith("switch.")
                    and e not in store.bound_entities(doc))[0]
        device_by(doc, self.p.dev["light"])["entity_id"] = tv
        device_by(doc, self.p.dev["light"])["kind"] = "switch"
        self.publish_doc(doc)
        self.assertNotIn(header(), seen)
        self.assertEqual(page_sig(), header())
        store.remove()
        self.assertEqual(header(), none)
        html = self.client.get(reverse("device_control")).content.decode()
        self.assertIn("shellChanged(r)", html)

    def test_fingerprint_is_sent_when_ha_is_down(self):
        from .ha_client import HAError
        with patch("device_control.views.get_entity_states", side_effect=HAError("down")):
            r = self.client.get(reverse("device_control_states"))
        self.assertEqual(r.status_code, 502)
        self.assertTrue(r["X-DC-Tabs"])

    def test_page_and_states_use_one_plan_snapshot(self):
        """A publish landing between reading the tabs and reading the
        fingerprint must not pair the old tabs with the new fingerprint (the
        page would never reload into the new shell). Both come from one
        snapshot, so the stale page carries the old fingerprint and the next
        poll's new one makes it reload."""
        from . import views
        self.publish_doc()
        old_doc = store.published().doc
        old_sig = plan_reach.tabs_signature(views.TABS, old_doc)
        new = self.p.build()
        tv = sorted(e for e in get_all_entity_ids() if e.startswith("switch.")
                    and e not in store.bound_entities(new))[0]
        device_by(new, self.p.dev["light"])["entity_id"] = tv
        device_by(new, self.p.dev["light"])["kind"] = "switch"
        new_sig = plan_reach.tabs_signature(views.TABS, new)
        self.assertNotEqual(old_sig, new_sig)
        real_tabs = views.plan_tabs
        fired = []

        def tabs_then_publish(tabs, doc):
            out = real_tabs(tabs, doc)
            if not fired:
                fired.append(1)
                self.publish_doc(new)   # lands after the tabs were built
            return out

        with patch("device_control.views.plan_tabs", side_effect=tabs_then_publish):
            html = self.client.get(reverse("device_control")).content.decode()
        self.assertTrue(fired)
        self.assertEqual(re.search(r'const TABS_SIG = "([0-9a-f]*)"', html).group(1), old_sig)
        # The old shell still shows the TV card the new plan binds.
        self.assertNotEqual(real_tabs(views.TABS, old_doc), real_tabs(views.TABS, new))

        # The states poll: the entity list and the header from one snapshot.
        newer = copy.deepcopy(new)
        device_by(newer, self.p.dev["light"])["entity_id"] = CATALOG_LIGHT
        device_by(newer, self.p.dev["light"])["kind"] = "light"
        asked = []

        def states_then_publish(ids):
            asked.append(set(ids))
            self.publish_doc(newer)
            return {}

        with patch("device_control.views.get_entity_states", side_effect=states_then_publish):
            r = self.client.get(reverse("device_control_states"))
        self.assertEqual(r.status_code, 200)
        self.assertNotIn(tv, asked[0])          # read under the plan that bound the TV switch
        self.assertEqual(r["X-DC-Tabs"], new_sig)
        with patch("device_control.views.get_entity_states", return_value={}):
            self.assertEqual(self.client.get(reverse("device_control_states"))["X-DC-Tabs"],
                             plan_reach.tabs_signature(views.TABS, newer))

class PlanTabsTests(PlanTestBase):
    """Once a plan is published, Shades, Fans, Garage and Deck lose the devices
    the plan binds and vanish when nothing is left; other tabs stay."""

    TABS = [
        {"key": "scenes", "label": "Scenes", "devices": {}},
        {"key": "lights", "label": "Lights", "devices": {"Main": [{"entity_id": CATALOG_LIGHT}]}},
        {"key": "shades", "label": "Shades", "devices": {"Living": [{"entity_id": "cover.living_shade"}]}},
        {"key": "deck", "label": "Deck", "devices": {
            "Deck": [{"entity_id": "switch.patio_deck_heaters"}, {"entity_id": "switch.deck_string"}],
            "Hot tub": [{"entity_id": "light.upstairs"}]}},
        {"key": "tv", "label": "TV", "devices": {"TV": [{"entity_id": "media_player.tv"}]}},
    ]

    def test_no_plan_keeps_every_tab(self):
        from .views import plan_tabs
        self.assertEqual([t["key"] for t in plan_tabs(self.TABS, None)], ["scenes", "lights", "shades", "deck", "tv"])

    def test_fully_bound_tab_goes_and_partly_bound_tab_keeps_the_rest(self):
        from .views import plan_tabs
        out = plan_tabs(self.TABS, self.doc)
        self.assertEqual([t["key"] for t in out], ["scenes", "lights", "deck", "tv"])
        deck = next(t for t in out if t["key"] == "deck")
        self.assertEqual(deck["devices"], {"Deck": [{"entity_id": "switch.deck_string"}]})
        # The source list isn't changed.
        self.assertEqual(len(self.TABS[3]["devices"]["Deck"]), 2)

    def test_real_tabs_render_with_the_plan(self):
        from .device_config import TABS
        from .views import plan_tabs
        keys = [t["key"] for t in plan_tabs(TABS, self.doc)]
        self.assertIn("lights", keys)
        self.assertIn("scenes", keys)


class UsaRowsWithAPlanTests(PlanTestBase):
    """CR3-7: a published plan that binds a TV room's last HA card drops that
    room from the TVs tab for guests, but the admin's "Internet via USA" row
    for it stays (the room comes back with no HA cards); guests get neither."""

    BASEMENT = "switch.basement_master_tv_socket_1"

    def setUp(self):
        super().setUp()
        from bdh_sdk import network_routes as nr
        nr.set_backend(nr.MemoryRoutesBackend({}))
        self.addCleanup(nr.set_backend, None)

    def binding(self, entity):
        doc = self.p.build()
        dev = device_by(doc, self.p.dev["light"])
        dev["entity_id"], dev["kind"] = entity, "switch"
        return doc

    @patch("device_control.views.get_entity_states", return_value={})
    def test_the_basement_usa_row_outlives_its_last_ha_card(self, _states):
        self.publish_doc(self.binding(self.BASEMENT))
        self.assertNotIn("Basement Master", next(t for t in plan_reach.tabs_for(TABS, store.published().doc)
                                                 if t["key"] == "tvs")["devices"])
        admin_client(self)
        html = self.client.get(reverse("device_control")).content.decode()
        self.assertEqual(html.count('class="dc-card dc-usa"'), len(TV_DEVICES))
        self.assertIn('data-usa-tv="basement-master"', html)
        self.assertNotIn(self.BASEMENT.replace(".", ""), html)  # the bound card stays hidden
        self.client.logout()
        self.client.force_login(get_user_model().objects.create_user("plan_guest", password="x"))
        html = self.client.get(reverse("device_control")).content.decode()
        self.assertNotIn('data-usa-tv', html)
        self.assertNotIn('>Basement Master<', html)
        self.assertNotIn(self.BASEMENT.replace(".", ""), html)

    def test_a_tvs_tab_the_plan_removes_comes_back_for_admins_only(self):
        from .views import plan_tabs, with_usa_rows
        no_tvs = [t for t in plan_tabs(TABS, self.doc) if t["key"] != "tvs"]
        out = with_usa_rows(no_tvs)
        self.assertEqual([t["key"] for t in out], [t["key"] for t in TABS if t["key"] in
                                                     {x["key"] for x in no_tvs} | {"tvs"}])
        tvs = next(t for t in out if t["key"] == "tvs")
        self.assertEqual(set(tvs["devices"]), set(TV_DEVICES))
        self.assertTrue(all(v == [] for v in tvs["devices"].values()))
        # A room that keeps cards keeps exactly those.
        full = with_usa_rows(plan_tabs(TABS, None))
        self.assertEqual(next(t for t in full if t["key"] == "tvs")["devices"], TV_DEVICES)


class WallScreenTests(PlanTestBase):
    def test_valid_marker_saves_and_reaches_the_guest_doc(self):
        self.doc["floors"][0]["wall_screen"] = {"x": 30, "y": 40}
        self.doc["floors"][1]["wall_screen"] = None
        schema.validate(self.doc, lambda m: False)
        self.publish_doc()
        r = self.client.get(reverse("device_control_plan"))
        self.assertEqual(r.status_code, 200)
        floors = r.json()["floors"]
        self.assertEqual(floors[0]["wall_screen"], {"x": 30, "y": 40})
        self.assertIsNone(floors[1]["wall_screen"])

    def test_bad_markers_are_refused(self):
        for bad in ({"x": "1", "y": 2}, {"x": 1}, [1, 2], {"x": 1, "y": 2, "z": 3}, {"x": 1.5, "y": 2}, "here"):
            with self.subTest(bad=bad):
                doc = copy.deepcopy(self.doc)
                doc["floors"][0]["wall_screen"] = bad
                with self.assertRaises(schema.PlanInvalid):
                    schema.validate(doc, lambda m: False)


def make_image(fmt, size, noise=False, color=(40, 80, 120)):
    from PIL import Image
    im = Image.new("RGB", size, color)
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
        # A tracing photo can show the inside of the house.
        self.assertEqual(got["Cache-Control"], "no-store, private")
        self.assertEqual(b"".join(got.streaming_content), stored)

    def test_all_metadata_is_stripped(self):
        """EXIF, ICC profiles, comments, XMP and PNG text chunks are all
        dropped when a photo is re-saved, for JPEG and PNG, and for a PNG
        that is stored as a JPEG."""
        from PIL import Image, PngImagePlugin
        icc = b"ICCSECRET" * 40
        exif = Image.Exif()
        exif[0x010F] = "SecretCam"
        exif[0x9286] = "SecretComment"
        inputs = {}
        out = io.BytesIO()
        Image.new("RGB", (300, 200), (10, 20, 30)).save(
            out, "JPEG", exif=exif, icc_profile=icc, comment=b"SecretJPEGComment",
            xmp=b"<x:xmpmeta>SecretXMP</x:xmpmeta>")
        inputs["jpeg"] = out.getvalue()
        info = PngImagePlugin.PngInfo()
        info.add_text("Author", "SecretAuthor")
        info.add_itxt("Description", "SecretItxt", zip=True)
        info.add_text("Comment", "SecretZtxt", zip=True)
        for name, im in (("png", Image.new("RGB", (300, 200), (10, 20, 30))),
                         ("png as jpeg", Image.effect_noise((1100, 1100), 80).convert("RGB"))):
            out = io.BytesIO()
            im.save(out, "PNG", pnginfo=info, icc_profile=icc, exif=exif, compress_level=1)
            inputs[name] = out.getvalue()
        for name, data in inputs.items():
            with self.subTest(name):
                self.assertIn(b"Secret", data)
                stored, ctype, _w, _h = imaging.reencode(io.BytesIO(data))
                self.assertEqual(ctype, "image/png" if name == "png" else "image/jpeg")
                self.assertNotIn(b"Secret", stored)
                self.assertNotIn(b"ICCSECRET", stored)
                im = Image.open(io.BytesIO(stored))
                for key in ("icc_profile", "exif", "comment", "xmp", "XML:com.adobe.xmp",
                            "Author", "Description", "Comment"):
                    self.assertNotIn(key, im.info, key)
                self.assertFalse(getattr(im, "text", {}) if im.format == "PNG" else {})
                for marker in (b"iCCP", b"tEXt", b"zTXt", b"iTXt", b"eXIf"):
                    if im.format == "PNG":
                        self.assertNotIn(marker, stored, marker)

    def test_palette_png_keeps_transparency(self):
        from PIL import Image
        im = Image.new("P", (40, 40), 0)
        im.putpalette([255, 0, 0, 0, 255, 0] + [0] * 762)
        im.info["transparency"] = 0
        out = io.BytesIO()
        im.save(out, "PNG", transparency=0)
        stored, ctype, _w, _h = imaging.reencode(io.BytesIO(out.getvalue()))
        self.assertEqual(ctype, "image/png")
        self.assertEqual(Image.open(io.BytesIO(stored)).info.get("transparency"), 0)

    def test_pixel_buffers_are_handed_back_after_every_photo(self):
        # Freed decode buffers stayed in the heap (25 MB per photo in 96 MB),
        # so an import after uploads ran out of memory.
        with patch.object(imaging, "release_memory") as rel:
            imaging.reencode(io.BytesIO(make_image("JPEG", (300, 200))))
            self.assertEqual(rel.call_count, 1)
            truncated = make_image("PNG", (300, 200))[:400]
            with self.assertRaises(imaging.MediaError):
                imaging.reencode(io.BytesIO(truncated))
            self.assertEqual(rel.call_count, 2)
        imaging.release_memory()   # the real one runs here (glibc) without error

    def test_malloc_is_tuned_only_in_the_app_container(self):
        from django.apps import apps as django_apps
        config = django_apps.get_app_config("device_control")
        runtime = "/usr/local/lib/python3.13/site-packages/bdh_sdk/runtime/__main__.py"
        with patch.object(imaging, "tune_malloc") as tune, \
                patch("device_control.worker.should_start", return_value=False):
            with patch("sys.argv", ["manage.py", "test"]):
                config.ready()
            tune.assert_not_called()   # never inside the hub
            with patch("sys.argv", [runtime]):
                config.ready()
            tune.assert_called_once()

    def test_unpublished_changes_compared_in_the_database(self):
        self.publish_doc()
        self.assertFalse(store.has_unpublished_changes())
        d = store.draft()
        doc = copy.deepcopy(d.doc)
        doc["floors"][0]["name"] = "Renamed"
        store.save_draft(doc, d.revision)
        self.assertTrue(store.has_unpublished_changes())
        doc["floors"][0]["name"] = d.doc["floors"][0]["name"]
        store.save_draft(doc, store.draft().revision)
        self.assertFalse(store.has_unpublished_changes())

    def test_too_large_body(self):
        r = self.upload(b"\xff" * (imaging.MAX_UPLOAD_BYTES + 1))
        self.assertEqual(r.status_code, 400)
        self.assertIn("Use a JPEG or PNG under 8 MB", r.json()["error"])

    def test_too_many_pixels_says_what_to_do(self):
        from PIL import Image
        buf = io.BytesIO()
        Image.new("L", (2100, 2100)).save(buf, "PNG")
        r = self.upload(buf.getvalue(), "image/png")
        self.assertEqual(r.status_code, 400)
        self.assertIn("Save it as a JPEG", r.json()["error"])
        self.assertNotIn("8 MB", r.json()["error"])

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

    def test_every_stored_photo_fits_the_export_cap(self):
        # Ten floors' photos must always fit a plan download that imports
        # again (20 MB): each stored photo is at most 1.5 MB, whatever came in.
        self.assertLessEqual(schema.MAX_FLOORS * imaging.MAX_STORED_BYTES + archive.MAX_PLAN_JSON_BYTES,
                             archive.MAX_EXPANDED_BYTES)
        cases = [
            ("noisy JPEG", make_image("JPEG", (2048, 2048), noise=True), "image/jpeg", "image/jpeg"),
            ("noisy PNG", make_image("PNG", (1400, 1400), noise=True), "image/png", "image/jpeg"),
            ("plain PNG", make_image("PNG", (1400, 1400)), "image/png", "image/png"),
        ]
        for label, data, ctype, stored_as in cases:
            with self.subTest(label):
                self.assertLessEqual(len(data), imaging.MAX_UPLOAD_BYTES)
                r = self.upload(data, ctype)
                self.assertEqual(r.status_code, 200, r.content)
                m = PlanMedia.objects.get(pk=r.json()["media_id"])
                self.assertLessEqual(os.path.getsize(plan_media.path_for(m)), imaging.MAX_STORED_BYTES)
                self.assertEqual(m.content_type, stored_as)
        if len(make_image("JPEG", (2048, 2048), noise=True)) <= imaging.MAX_STORED_BYTES:
            self.fail("the noisy JPEG case no longer exercises the cap")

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
if fmt == "PNGNOISE":
    # Pure noise: too big to store as a PNG, so it falls back to JPEG.
    Image.effect_noise((w, h), 80).convert("RGB").save(path, "PNG", compress_level=1)
    sys.exit(0)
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

    def test_noisy_png_falls_back_to_jpeg_within_budget(self):
        # The largest noise PNG under the 8 MB upload limit: the PNG attempt
        # is stopped at 1.5 MB rather than buffered whole.
        ok, grew = self.measure("PNGNOISE", 1600, 1600)
        self.assertEqual(ok, "ok")
        self.assertLess(grew, self.BUDGET_KB, f"grew {grew} KB")

def asgi_get(client, path):
    return asgi_request(client, "GET", path)


def asgi_request(client, method, path, body=b"", headers=()):
    """GET ``path`` through Django's real ASGIHandler (what uvicorn calls),
    with ``client``'s session cookie. Returns (status, headers, body parts
    in the order they were sent)."""
    from asgiref.sync import async_to_sync
    import asyncio
    from django.core import signals
    from django.core.handlers.asgi import ASGIHandler
    from django.db import close_old_connections

    cookie = "; ".join(f"{k}={m.value}" for k, m in client.cookies.items()).encode()
    path, _, query = path.partition("?")
    scope = {"type": "http", "asgi": {"version": "3.0"}, "http_version": "1.1", "method": method,
             "scheme": "http", "path": path, "raw_path": path.encode(), "query_string": query.encode(),
             "root_path": "", "headers": [(b"host", b"testserver"), (b"cookie", cookie),
                                                     (b"content-length", str(len(body)).encode()), *headers],
             "server": ("testserver", 80), "client": ("127.0.0.1", 5000)}
    sent = []
    asked = []

    async def receive():
        if not asked:
            asked.append(1)
            return {"type": "http.request", "body": body, "more_body": False}
        await asyncio.Event().wait()   # no disconnect; cancelled when the response is done

    async def send(message):
        sent.append(message)

    # As the test client does: keep the test's transaction open.
    signals.request_started.disconnect(close_old_connections)
    signals.request_finished.disconnect(close_old_connections)
    try:
        async_to_sync(ASGIHandler())(scope, receive, send)
    finally:
        signals.request_started.connect(close_old_connections)
        signals.request_finished.connect(close_old_connections)
    start = next(m for m in sent if m["type"] == "http.response.start")
    bodies = [m["body"] for m in sent if m["type"] == "http.response.body" and m.get("body")]
    return start["status"], {k.lower(): v for k, v in start["headers"]}, bodies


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
            "non-string photo id": [("plan.json", good_plan.replace(f'"{mid}"', f'["{mid}"]')),
                                    (f"media/{mid}.jpg", good_photo)],
            "numeric photo id": [("plan.json", good_plan.replace(f'"{mid}"', "12")),
                                 (f"media/{mid}.jpg", good_photo)],
            "photo the plan doesn't use": [("plan.json", good_plan), (f"media/{mid}.jpg", good_photo),
                                           (f"media/{U()}.jpg", good_photo)],
            "photo with the wrong extension": [("plan.json", good_plan), (f"media/{mid}.gif", good_photo)],
            "upper-case photo id": [("plan.json", good_plan), (f"media/{mid.upper()}.jpg", good_photo)],
            "extra file": [("plan.json", good_plan), (f"media/{mid}.jpg", good_photo), ("notes.txt", b"x")],
            "nested folder": [("plan.json", good_plan), (f"media/x/{mid}.jpg", good_photo)],
            "plan.json not an object": [("plan.json", "[1, 2]")],
        }
        before = self.snapshot()
        for label, entries in cases.items():
            data = b"PK not really" if entries is None else self.zip_of(entries)
            r = self.do_import(data)
            self.assertEqual(r.status_code, 400, label)
            self.assertIn("error", r.json(), label)
            self.assertEqual(self.snapshot(), before, label)

    def test_damaged_entries_are_a_clean_400(self):
        """A CRC mismatch, a truncated entry or a compression Python can't
        read must be a 400 with nothing changed, not a server error."""
        good_plan = json.dumps(self.doc)
        mid = str(self.photo.pk)
        good_photo = make_image("JPEG", (50, 50))
        stored = io.BytesIO()
        with zipfile.ZipFile(stored, "w", zipfile.ZIP_STORED) as zf:
            zf.writestr("plan.json", good_plan)
            zf.writestr(f"media/{mid}.jpg", good_photo)
        raw = stored.getvalue()
        i = raw.index(b'"Living"')
        bad_plan_crc = raw[:i] + b'"Livinh"' + raw[i + 8:]
        j = raw.index(good_photo) + len(good_photo) // 2
        bad_photo_crc = raw[:j] + bytes([raw[j] ^ 0xFF]) + raw[j + 1:]
        # Claims a compression method Python doesn't implement (99 = AES).
        k = raw.index(b"PK\x03\x04")
        unsupported = bytearray(raw)
        unsupported[k + 8:k + 10] = (99).to_bytes(2, "little")
        c = raw.index(b"PK\x01\x02")
        unsupported[c + 10:c + 12] = (99).to_bytes(2, "little")
        before = self.snapshot()
        for label, data in (("plan.json CRC", bad_plan_crc), ("photo CRC", bad_photo_crc),
                            ("unsupported compression", bytes(unsupported)),
                            ("truncated", raw[:len(raw) // 2])):
            r = self.do_import(data)
            self.assertEqual(r.status_code, 400, (label, r.content))
            self.assertIn("error", r.json(), label)
            self.assertEqual(self.snapshot(), before, label)

    def test_central_directory_is_checked_before_zipfile_parses_it(self):
        """zipfile reads and parses every central-directory record the end
        record points at, whatever entry count it declares: a 20 MB upload
        of tiny records is hundreds of thousands of ZipInfo objects. The
        end record is checked first and ZipFile never sees these."""
        import struct

        def crafted(n_records, declared, cd_size=None, zip64=False, disk=0):
            rec = struct.pack("<4s6H3L5H2L", b"PK\x01\x02", 20, 20, 0, 0, 0, 0, 0, 0, 0, 1, 0, 0, 0, 0, 0, 0) + b"a"
            cd = rec * n_records
            loc = struct.pack("<4sLQL", b"PK\x06\x07", 0, len(cd), 1) if zip64 else b""
            eocd = struct.pack("<4s4H2LH", b"PK\x05\x06", disk, 0, declared, declared,
                               len(cd) if cd_size is None else cd_size, 0, 0)
            return cd + loc + eocd

        cases = {
            "many entries declared": crafted(2000, 2000),
            "few declared, huge directory": crafted(2000, 30),
            "directory bigger than the file": crafted(1, 1, cd_size=10 * 1024 * 1024),
            "zip64": crafted(1, 1, zip64=True),
            "multi-disk": crafted(1, 1, disk=1),
            "too short": b"PK\x05\x06",
        }
        before = self.snapshot()
        with patch.object(archive.zipfile, "ZipFile", side_effect=AssertionError("ZipFile parsed it")):
            for label, data in cases.items():
                with self.subTest(label):
                    with self.assertRaises(archive.ArchiveError):
                        archive.import_zip(io.BytesIO(data), store.draft().revision)
        for label, data in cases.items():
            r = self.do_import(data)
            self.assertEqual(r.status_code, 400, (label, r.content))
            self.assertIn("error", r.json(), label)
        self.assertEqual(self.snapshot(), before)
        # A real export, with or without a zip comment, still passes the check.
        out = io.BytesIO()
        with zipfile.ZipFile(out, "w") as zf:
            zf.writestr("plan.json", "{}")
            zf.comment = b"a zip comment"
        archive._precheck_directory(io.BytesIO(out.getvalue()))
        exported = b"".join(self.client.get(reverse("device_control_plan_export")).streaming_content)
        archive._precheck_directory(io.BytesIO(exported))

    def test_zip64_locator_before_a_long_comment_is_found(self):
        """A maximum-length archive comment puts the end record at the very
        start of the tail we scan, so the ZIP64 locator in front of it lies
        outside that buffer. zipfile still reads the locator (and the ZIP64
        record's entry count), so the check reads it at its own offset."""
        import struct
        rec = struct.pack("<4s6H3L5H2L", b"PK\x01\x02", 20, 20, 0, 0, 0, 0, 0, 0, 0, 1, 0, 0, 0, 0, 0, 0) + b"a"
        cd = rec
        z64_at = len(cd)
        z64 = struct.pack("<4sQ2H2L4Q", b"PK\x06\x06", 44, 45, 45, 0, 0, 200000, 200000, len(cd), 0)
        loc = struct.pack("<4sLQL", b"PK\x06\x07", 0, z64_at, 1)
        comment = b"c" * 0xFFFF
        eocd = struct.pack("<4s4H2LH", b"PK\x05\x06", 0, 0, 1, 1, len(cd), 0, len(comment))
        data = cd + z64 + loc + eocd + comment
        # The locator is outside the last 22 + 65535 bytes ...
        self.assertGreater(len(data) - (len(cd) + len(z64)), 22 + 0xFFFF)
        # ... and zipfile uses it: it would see 200000 entries, not 1.
        self.assertEqual(zipfile._EndRecData(io.BytesIO(data))[zipfile._ECD_ENTRIES_TOTAL], 200000)
        with self.assertRaises(archive.ArchiveError) as cm:
            archive._precheck_directory(io.BytesIO(data))
        self.assertIn("unsupported", str(cm.exception))
        before = self.snapshot()
        with patch.object(archive.zipfile, "ZipFile", side_effect=AssertionError("ZipFile parsed it")):
            r = self.do_import(data)
        self.assertEqual(r.status_code, 400, r.content)
        self.assertEqual(self.snapshot(), before)
        # A normal archive with a maximum-length comment still passes.
        out = io.BytesIO()
        with zipfile.ZipFile(out, "w") as zf:
            zf.writestr("plan.json", "{}")
            zf.comment = comment
        archive._precheck_directory(io.BytesIO(out.getvalue()))
    def test_export_streams_under_asgi(self):
        """The app runs under uvicorn. Django reads a sync iterator into a
        list before sending it under ASGI; the download must go out a chunk
        at a time instead."""
        import warnings
        from asgiref.sync import async_to_sync
        from .plan_views import STREAM_CHUNK, FileStream

        f = tempfile.TemporaryFile()
        f.write(os.urandom(STREAM_CHUNK * 5 + 7))
        f.seek(0)
        resp = FileStream(f, "application/zip")
        self.assertEqual(resp["Content-Length"], str(STREAM_CHUNK * 5 + 7))

        async def collect():
            return [part async for part in resp]
        with warnings.catch_warnings():
            warnings.simplefilter("error")
            parts = async_to_sync(collect)()
        self.assertEqual(len(parts), 6)
        self.assertTrue(all(len(p) <= STREAM_CHUNK for p in parts))
        resp.close()

        # Through Django's own ASGI handler, as uvicorn serves it.
        with warnings.catch_warnings():
            warnings.filterwarnings("error", message="StreamingHttpResponse must consume synchronous")
            with patch("device_control.plan_views.STREAM_CHUNK", 1024):
                status, headers, bodies = asgi_get(self.client, reverse("device_control_plan_export"))
        self.assertEqual(status, 200)
        self.assertEqual(headers[b"cache-control"], b"no-store, private")
        self.assertGreater(len(bodies), 1)
        self.assertTrue(all(len(b) <= 1024 for b in bodies))
        data = b"".join(bodies)
        self.assertEqual(int(headers[b"content-length"]), len(data))
        self.assertIn("plan.json", zipfile.ZipFile(io.BytesIO(data)).namelist())

    def test_request_body_is_released_before_photos_are_decoded(self):
        # Under ASGI the body is spooled to /tmp (tmpfs, counted in the
        # app's 96 MB); holding it while photos decoded left 4 MB spare.
        from django.core.handlers.asgi import ASGIRequest
        page = self.client.get(reverse("device_control_plan_editor")).content.decode()
        token = re.search(r'name="csrfmiddlewaretoken" value="([^"]+)"', page).group(1).encode()
        data = b"".join(self.client.get(reverse("device_control_plan_export")).streaming_content)
        order = []
        real_close, real_reencode = ASGIRequest.close, plan_media.reencode

        def close(req):
            order.append("decode-after-close" if req._stream.closed else "close")
            real_close(req)

        def reencode(f):
            order.append("decode")
            return real_reencode(f)

        with patch.object(ASGIRequest, "close", close), patch.object(plan_media, "reencode", reencode):
            url = reverse("device_control_plan_import") + f"?base_revision={store.draft().revision}"
            status, _h, body = asgi_request(self.client, "POST", url, data,
                                            [(b"x-csrftoken", token), (b"content-type", b"application/zip")])
            self.assertEqual(status, 200, body)
            self.assertEqual(order[:2], ["close", "decode"])
            order.clear()
            status, _h, body = asgi_request(self.client, "POST", reverse("device_control_plan_media_upload"),
                                            make_image("JPEG", (300, 200)),
                                            [(b"x-csrftoken", token), (b"content-type", b"image/jpeg")])
            self.assertEqual(status, 200, body)
            self.assertEqual(order[:2], ["close", "decode"])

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

    def test_largest_possible_export_round_trips(self):
        # Ten floors, each with the biggest photo we store, and a plan at
        # the document size limit: the download must import again.
        doc = copy.deepcopy(self.doc)
        photo = make_image("JPEG", (2048, 2048), noise=True)
        bg = dict(doc["floors"][0]["background"])
        doc["floors"] = doc["floors"][:1]
        doc["devices"] = [d for d in doc["devices"] if d["floor"] != self.p.floor2]
        doc["pins"] = [p for p in doc["pins"] if p["floor"] != self.p.floor2]
        for i in range(schema.MAX_FLOORS):
            m = plan_media.store(io.BytesIO(photo))
            self.assertGreater(m.size, imaging.MAX_STORED_BYTES * 0.8, "photo isn't near the cap")
            if i == 0:
                doc["floors"][0]["background"] = dict(bg, media_id=str(m.pk))
            else:
                doc["floors"].append({"id": U(), "name": f"Floor {i}", "order": i + 1, "kind": "indoor",
                                      "background": dict(bg, media_id=str(m.pk))})
        size = lambda: len(json.dumps(doc, separators=(",", ":")).encode())
        pad = {"entity_id": None, "label": "x" * schema.MAX_STRING, "icon": None, "kind": "light",
               "floor": self.p.floor, "counts_as": "inside", "in_floor_off": True, "hidden": False,
               "in_more_controls": False}
        step = len(json.dumps(dict(pad, id=U()), separators=(",", ":")).encode()) + 1
        while size() + step <= schema.MAX_DOC_BYTES and sum(len(doc[s]) for s in schema.SECTIONS) < schema.MAX_ELEMENTS:
            doc["devices"].append(dict(pad, id=U()))
        self.assertGreater(size(), schema.MAX_DOC_BYTES * 0.9)
        self.publish_doc(doc)
        resp = self.client.get(reverse("device_control_plan_export"))
        data = b"".join(resp.streaming_content)
        expanded = sum(i.file_size for i in zipfile.ZipFile(io.BytesIO(data)).infolist())
        self.assertGreater(expanded, 15 * 1024 * 1024)
        r = self.do_import(data)
        self.assertEqual(r.status_code, 200, r.content)
        self.assertEqual(len(store.draft().doc["floors"]), schema.MAX_FLOORS)
        self.assertEqual(len(store.draft().doc["devices"]), len(doc["devices"]))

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


ADAPTER_JS = os.path.join(os.path.dirname(__file__), "static", "device_control", "plan", "fps", "js", "bdh-adapter.js")
ADAPTER_TEST_JS = os.path.join(os.path.dirname(__file__), "testdata", "adapter_test.js")


class AdapterRoundTripTests(TestCase):
    """The editor's adapter keeps ids (no-op save, two pins, moved corner,
    split wall, renamed room) and the floor-off defaults. The same checks
    run in the browser in EditorBrowserTests; this one needs node."""

    def test_round_trips_in_node(self):
        node = shutil.which("node")
        if not node:
            self.skipTest("node isn't installed; EditorBrowserTests runs the same checks")
        script = (
            "global.window = global;"
            "require(process.argv[1]);"
            "const t = require(process.argv[2]);"
            "const doc = JSON.parse(require('fs').readFileSync(0, 'utf8'));"
            "const f = t(window.BDHAdapter, doc);"
            "console.log(JSON.stringify(f));"
        )
        out = subprocess.run([node, "-e", script, ADAPTER_JS, ADAPTER_TEST_JS],
                             input=json.dumps(Doc().build()), capture_output=True, text=True, timeout=60)
        self.assertEqual(out.returncode, 0, out.stderr)
        self.assertEqual(json.loads(out.stdout.strip().splitlines()[-1]), [])

    def test_deleting_the_last_pin_on_another_floor_keeps_floor_off_on_the_home_floor(self):
        """A More-controls light lives on the main floor but its only pin is
        upstairs. Deleting that pin in the editor keeps it in More controls
        on the main floor: the main floor's Floor off still turns it off and
        the upper floor's doesn't pick it up."""
        node = shutil.which("node")
        if not node:
            self.skipTest("node isn't installed")
        p = Doc()
        doc = p.build()
        lid = p.dev["light"]
        for dev in doc["devices"]:
            if dev["id"] == lid:
                dev.update(entity_id="light.moved_lamp", in_more_controls=True, in_floor_off=True)
        for pin in doc["pins"]:
            if pin["device"] == lid:
                pin["floor"] = p.floor2
        schema.validate(doc, lambda _m: True)
        self.assertIn("light.moved_lamp", store.floor_off_targets(doc, p.floor))
        script = (
            "global.window = global;"
            "require(process.argv[1]);"
            "const A = window.BDHAdapter;"
            "const doc = JSON.parse(require('fs').readFileSync(0, 'utf8'));"
            "const id = process.argv[2];"
            "const before = A.toFps(JSON.parse(JSON.stringify(doc)));"
            "const after = JSON.parse(JSON.stringify(before));"
            "for (const f of after.floors) f.items = f.items.filter((it) => !(it.props && it.props.bdh && it.props.bdh.device === id));"
            "A.keepMoreControls(before, after);"
            "console.log(JSON.stringify(A.fromFps(after, doc)));"
        )
        out = subprocess.run([node, "-e", script, ADAPTER_JS, lid],
                             input=json.dumps(doc), capture_output=True, text=True, timeout=60)
        self.assertEqual(out.returncode, 0, out.stderr)
        saved = json.loads(out.stdout.strip().splitlines()[-1])
        schema.validate(saved, lambda _m: True)
        dev = next(d for d in saved["devices"] if d["id"] == lid)
        self.assertEqual(dev["floor"], p.floor)
        self.assertTrue(dev["in_more_controls"])
        self.assertFalse([x for x in saved["pins"] if x["device"] == lid])
        self.assertIn(lid, store.guest_devices(saved))
        self.assertIn("light.moved_lamp", store.floor_off_targets(saved, p.floor))
        self.assertNotIn("light.moved_lamp", store.floor_off_targets(saved, p.floor2))

    def test_the_outline_check_refuses_what_the_save_would(self):
        """The editor's outline check (loopProblem, on inches after the
        adapter's corner merge) names duplicate, zero-area and crossing
        outlines, and passes an ordinary room."""
        node = shutil.which("node")
        if not node:
            self.skipTest("node isn't installed")
        cases = {
            "square": ([[0, 0], [120, 0], [120, 120], [0, 120]], None),
            "collinear": ([[0, 0], [60, 0], [120, 0]], "area"),
            "duplicate": ([[0, 0], [120, 0], [120, 0], [0, 120]], "duplicate"),
            "bow-tie": ([[0, 0], [120, 120], [120, 0], [0, 120]], "cross"),
        }
        script = (
            "global.window = global;"
            "require(process.argv[1]);"
            "const cases = JSON.parse(require('fs').readFileSync(0, 'utf8'));"
            "const out = {};"
            "for (const k in cases) out[k] = window.BDHAdapter.loopProblem(cases[k][0]);"
            "console.log(JSON.stringify(out));"
        )
        out = subprocess.run([node, "-e", script, ADAPTER_JS],
                             input=json.dumps(cases), capture_output=True, text=True, timeout=60)
        self.assertEqual(out.returncode, 0, out.stderr)
        got = json.loads(out.stdout.strip().splitlines()[-1])
        self.assertEqual(got, {k: v[1] for k, v in cases.items()})

    def test_a_fenced_save_moves_the_revision_even_when_unchanged(self):
        """The editor fences a save while an earlier one of its own is in
        doubt: the revision moves even for the same document, so the
        in-doubt save (on the old base) can no longer land."""
        doc = Doc().build()
        d = store.ensure_draft()
        first = store.save_draft(doc, d.revision)
        fenced = store.save_draft(copy.deepcopy(doc), first.revision, fence=True)
        self.assertNotEqual(fenced.revision, first.revision)
        late = copy.deepcopy(doc)
        late["rooms"][0]["name"] = "Late"
        with self.assertRaises(store.Stale):
            store.save_draft(late, first.revision)

    def test_the_draft_api_passes_fence_through(self):
        admin_client(self)
        doc = Doc().build()
        d = store.ensure_draft()
        rev = store.save_draft(doc, d.revision).revision
        for fence, moved in ((False, False), ("yes", False), (True, True)):
            r = self.client.put(reverse("device_control_plan_draft"), json.dumps(
                {"base_revision": rev, "doc": doc, "fence": fence}), content_type="application/json")
            self.assertEqual(r.status_code, 200, r.content)
            self.assertEqual(r.json()["revision"] != rev, moved, fence)
            rev = r.json()["revision"]
    def test_unchanged_save_keeps_the_revision(self):
        """The server side of a no-op save: the same document doesn't move
        the draft revision or rewrite the row."""
        doc = Doc().build()
        d = store.ensure_draft()
        first = store.save_draft(doc, d.revision)
        again = store.save_draft(copy.deepcopy(doc), first.revision)
        self.assertEqual(again.revision, first.revision)
        self.assertEqual(Plan.objects.get(state=Plan.DRAFT).updated_at, first.updated_at)


class ForkInventoryTests(TestCase):
    """FORK.md says which Floorplan Studio files are unchanged and which we
    modified. Checked against the sha256 of each upstream file at the pinned
    commit (testdata/fps_upstream.json), so the list can't drift again (it
    called plan-scene.js unchanged after heavy edits)."""

    FPS = os.path.join(os.path.dirname(__file__), "static", "device_control", "plan", "fps")
    NOTICE = "Modified by BlackDiamondHub"

    def setUp(self):
        import hashlib
        self.sha = lambda b: hashlib.sha256(b).hexdigest()
        with open(os.path.join(os.path.dirname(__file__), "testdata", "fps_upstream.json"), encoding="utf-8") as f:
            self.manifest = json.load(f)
        with open(os.path.join(self.FPS, "FORK.md"), encoding="utf-8") as f:
            self.fork = f.read()

    def read(self, rel):
        with open(os.path.join(self.FPS, *rel.split("/")), "rb") as f:
            return f.read().replace(b"\r\n", b"\n")

    def test_every_file_is_accounted_for(self):
        shipped = set()
        for root, _dirs, files in os.walk(self.FPS):
            for name in files:
                shipped.add(os.path.relpath(os.path.join(root, name), self.FPS).replace(os.sep, "/"))
        known = set(self.manifest["files"]) | set(self.manifest["ours"])
        self.assertEqual(shipped - known, set(), "file in fps/ missing from testdata/fps_upstream.json")
        self.assertEqual(known - shipped, set(), "manifest lists a file that isn't shipped")
        self.assertIn(self.manifest["commit"][:7], self.fork)

    def test_unchanged_files_match_upstream_and_modified_ones_say_so(self):
        for rel, info in self.manifest["files"].items():
            with self.subTest(rel):
                same = self.sha(self.read(rel)) == info["sha256"]
                if info["status"] == "unchanged":
                    self.assertTrue(same, f"{rel} changed: mark it modified (header notice, FORK.md, manifest)")
                else:
                    self.assertFalse(same, f"{rel} is back to upstream: mark it unchanged")
                    head = self.read(rel)[:400].decode("utf-8")
                    self.assertIn(self.NOTICE, head, f"{rel} needs a modified-file notice in its header")

    def test_fork_md_lists_each_file_in_the_right_section(self):
        unchanged, modified = self.fork.split("## Upstream files, modified")
        unchanged = unchanged.split("## Upstream files, unchanged")[1]
        modified = modified.split("## Ours")[0]
        for rel, info in self.manifest["files"].items():
            if rel.startswith("defaults/") or rel in ("LICENSE", "NOTICE", "THIRD_PARTY_NOTICES.md"):
                continue
            name = rel.split("/")[-1]
            listed = lambda text: re.search(r"[`/]" + re.escape(name) + r"`", text) is not None  # noqa: E731
            with self.subTest(rel):
                if info["status"] == "unchanged":
                    self.assertTrue(listed(unchanged))
                    self.assertFalse(listed(modified))
                else:
                    self.assertTrue(listed(modified))
                    self.assertFalse(listed(unchanged))
        for rel in self.manifest["ours"]:
            if rel != "FORK.md":
                self.assertIn(rel.split("/")[-1], self.fork.split("## Ours")[1])


@tag("selenium")
@modify_settings(MIDDLEWARE={"append": "device_control.test_plan.HubProxyFrameAncestors"})
class EditorBrowserTests(StaticLiveServerTestCase):
    """Bug classes in the editor's own JS, checked in a real browser, served
    with the hub proxy's frame-ancestors header (see HubProxyFrameAncestors)."""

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
        # One browser serves every test: no palette width carried over.
        self.browser.execute_script("localStorage.removeItem('bdh.editor.palWidth')")
        plan_views._area_cache.update(at=0.0, map={})
        self.addCleanup(plan_views._area_cache.update, at=0.0, map={})
        reg = patch("device_control.plan_views.get_registry", return_value={})
        reg.start()
        self.addCleanup(reg.stop)

    def open_editor(self, width, height):
        from selenium.webdriver.support.ui import WebDriverWait
        self.browser.execute_cdp_cmd("Emulation.setDeviceMetricsOverride", {
            "width": width, "height": height, "deviceScaleFactor": 1, "mobile": False})
        self.browser.get(self.live_server_url + reverse("device_control_plan_editor"))
        WebDriverWait(self.browser, 15).until(
            lambda b: b.execute_script("return !!(window.BDHSnap && document.querySelector('.statusbar'))"))

    def test_adapter_round_trips(self):
        """Durable ids through the real adapter in the browser: a no-op save
        is identical, two pins keep one device, a moved corner keeps its
        walls' ids and kinds, a split wall keeps its kind, a renamed room
        keeps its id, and the floor-off defaults follow the lead's ruling."""
        self.open_editor(1440, 900)
        with open(ADAPTER_TEST_JS, encoding="utf-8") as f:
            src = f.read()
        fails = self.browser.execute_script(
            src + "\nreturn adapterTests(window.BDHAdapter, arguments[0]);", Doc().build())
        self.assertEqual(fails, [])

    # ---- #55: floor plan editor nits ----

    def _open_doc(self, doc, width=1440, height=900):
        self._write_draft(doc)
        self.open_editor(width, height)
        self._wait_project()

    # Longer than the editor's save deadline (api.js saveDeadlineMs, 15 s):
    # leaving the page doesn't stop a PUT already sent.
    LEAVE_WAIT_S = 20

    def _leave_editor(self):
        """Unload any open editor before the test writes the store itself.
        An open editor autosaves 600 ms after an edit, and a save landing
        between reading the draft's revision and writing it made the write
        Stale (CI on main after 2.7.0b7). Wait until the editor's last edit
        is acknowledged, or its save has ended in a conflict or a refusal
        (nothing more will be sent), then navigate away. A save still
        unresolved after the deadline fails the test."""
        from selenium.common.exceptions import TimeoutException
        from selenium.webdriver.support.ui import WebDriverWait
        b = self.browser
        if not b.execute_script("return !!window.FPSMain"):
            return
        state = "return {acked: !FPSMain.unsaved(), state: window.BDHEditor ? BDHEditor.saveStateNow : null}"
        try:
            WebDriverWait(b, self.LEAVE_WAIT_S, poll_frequency=0.05).until(
                lambda x: (lambda s: s["acked"] or s["state"] in ("stale", "error"))(x.execute_script(state)))
        except TimeoutException:
            self.fail("the open editor's save didn't resolve before the test wrote the draft: %r" % b.execute_script(state))
        b.execute_script("if (window.Store && Store.S) Store.S.leaving = true")
        b.get("about:blank")

    def _write_draft(self, doc):
        """The draft becomes `doc`, read and written with no editor open."""
        self._leave_editor()
        return store.save_draft(doc, store.ensure_draft().revision)

    # Select an item (a device's pin, or the furniture) and count the
    # handles drawn for it, two frames later.
    HANDLES_JS = """
        const id = arguments[0], items = Store.S.project.floors.flatMap((f) => f.items || []);
        const it = id ? items.find((x) => x.props && x.props.bdh && x.props.bdh.device === id)
                      : items.find((x) => x.kind === 'furniture');
        Store.select('item', it.id);
        return new Promise((done) => requestAnimationFrame(() => requestAnimationFrame(() => done({
          size: document.querySelectorAll('.size-handle').length,
          turn: document.querySelectorAll('.rot-handle').length}))));
    """

    def test_device_pins_have_no_size_or_turn_handles(self):
        """#55: a selected pin showed square size handles and a turn knob,
        but a pin is drawn at one size and always upright, so neither did
        anything. Pins have none; furniture keeps both."""
        b = Doc()
        self._open_doc(b.build())
        for key in ("light", "heater", "switch_hidden"):
            with self.subTest(pin=key):
                got = self.browser.execute_script("return (async () => {" + self.HANDLES_JS + "})()", b.dev[key])
                self.assertEqual((got["size"], got["turn"]), (0, 0), got)
        got = self.browser.execute_script("return (async () => {" + self.HANDLES_JS + "})()", None)
        self.assertGreater(got["size"], 0, got)
        self.assertEqual(got["turn"], 1, got)

    PICKER_JS = """
        BDHEditor.iconPicker(BDHEditor.deviceById(arguments[0]));
        const box = document.querySelector('.xmodal');
        return {groups: [...box.querySelectorAll('.icgroups .sech')].map((x) => x.textContent),
                icons: [...box.querySelectorAll('.ict')].map((x) => x.lastChild.textContent),
                preview: box.querySelector('.pvrow') ? box.querySelector('.pvrow').textContent : null};
    """

    def test_a_relay_takes_any_light_switch_fan_or_heater_icon(self):
        """#55: a light on a switch.* relay couldn't take a light icon (the
        picker offered only switch icons for kind switch). Its picker now
        offers the light icons and the switch, fan and heater icons, never
        the shade (a shade needs a cover), and a light icon makes it a light
        in one undo step. A light keeps the light icons only."""
        b = Doc()
        self._open_doc(b.build())
        got = self.browser.execute_script(self.PICKER_JS, b.dev["switch_hidden"])
        self.assertEqual(got["groups"], ["Lights", "Switch, fan or heater"])
        self.assertIn("Ring chandelier", got["icons"])
        self.assertEqual(got["icons"].index("Ring chandelier"), got["icons"].index("Chandelier") + 1)
        self.assertNotIn("Shade / screen", got["icons"])
        # The preview has no stray "null" when there is no note to show.
        self.assertIn("Guests see", got["preview"])
        self.assertNotIn("null", got["preview"])
        for name in ("Fan / exhaust", "Heater", "Switch", "Ceiling"):
            self.assertIn(name, got["icons"])
        r = self.browser.execute_script("""
            const box = document.querySelector('.xmodal');
            [...box.querySelectorAll('.ict')].find((x) => x.lastChild.textContent === 'Ring chandelier').click();
            const why = box.querySelector('.pvwhy.chg');
            const undo0 = Store.S.undoStack.length;
            box.querySelector('.pbtn.pri').click();
            const save = () => BDHAdapter.fromFps(JSON.parse(JSON.stringify(Store.S.project)), API.state.doc)
              .devices.find((x) => x.id === arguments[0]);
            const pin = () => Store.S.project.floors.flatMap((f) => f.items || [])
              .find((x) => x.props && x.props.bdh && x.props.bdh.device === arguments[0]);
            const after = save(), kind = pin().kind;
            const steps = Store.S.undoStack.length - undo0;
            Store.undo();
            return {why: why && why.textContent, after, kind, steps, undone: save(), undoneKind: pin().kind,
                    open: !!document.querySelector('.xmodal')};
        """, b.dev["switch_hidden"])
        self.assertIn("becomes a light", r["why"])
        self.assertFalse(r["open"])
        self.assertEqual(r["steps"], 1)
        self.assertEqual((r["after"]["kind"], r["after"]["icon"], r["after"]["in_floor_off"]), ("light", "chandelier_ring", True))
        self.assertEqual(r["kind"], "fixture")
        self.assertEqual(r["undone"]["kind"], "switch")
        self.assertNotEqual(r["undoneKind"], "fixture")
        # What the editor saves, the server accepts.
        doc = self.browser.execute_script(
            "BDHEditor.setDevice(arguments[0], {kind: 'light', icon: 'chandelier_ring', in_floor_off: true}, 'x');"
            "return BDHAdapter.fromFps(JSON.parse(JSON.stringify(Store.S.project)), API.state.doc);", b.dev["switch_hidden"])
        schema.validate(doc)
        # A heater icon on the same relay makes it a heater.
        self.browser.execute_script("Store.undo()")
        self.browser.execute_script(self.PICKER_JS, b.dev["switch_hidden"])
        kind = self.browser.execute_script("""
            const box = document.querySelector('.xmodal');
            [...box.querySelectorAll('.ict')].find((x) => x.lastChild.textContent === 'Heater').click();
            box.querySelector('.pbtn.pri').click();
            return BDHAdapter.fromFps(JSON.parse(JSON.stringify(Store.S.project)), API.state.doc)
              .devices.find((x) => x.id === arguments[0]).kind;""", b.dev["switch_hidden"])
        self.assertEqual(kind, "heater")
        # A light on a light.* entity: the light icons only, no groups.
        got = self.browser.execute_script(self.PICKER_JS, b.dev["light"])
        self.browser.execute_script("BDHUI.closeModal()")
        self.assertEqual(got["groups"], [])
        names = self.browser.execute_script("return BDHEditor.LIGHT_ICONS.map((g) => BDHEditor.ICON_NAME[g])")
        self.assertEqual(got["icons"], names)
        self.assertIn("Ring chandelier", names)

    def test_the_relay_picker_fits_short_screens_without_scrolling(self):
        """#55 UX: at 1280 x 800 and on the 1180 x 820 tablet the relay's
        picker (two groups, three rows) scrolled, hiding the last row
        behind the preview. Every tile, the preview and both buttons fit."""
        for w, h in ((1280, 800), (1180, 820)):
            with self.subTest(size=(w, h)):
                b = Doc()
                self._open_doc(b.build(), w, h)
                got = self.browser.execute_script("""
                    BDHEditor.iconPicker(BDHEditor.deviceById(arguments[0]));
                    const box = document.querySelector('.xmodal');
                    const vh = window.innerHeight, r = box.getBoundingClientRect();
                    const tiles = [...box.querySelectorAll('.ict')];
                    const lastTile = Math.max(...tiles.map((t) => t.getBoundingClientRect().bottom));
                    const foot = box.querySelector('.icfoot').getBoundingClientRect();
                    const use = box.querySelector('.pbtn.pri').getBoundingClientRect();
                    return {scrolls: box.scrollHeight > box.clientHeight + 1, tiles: tiles.length,
                            lastTile, footTop: foot.top, useBottom: use.bottom, boxBottom: r.bottom, vh};
                """, b.dev["switch_hidden"])
                self.browser.execute_script("BDHUI.closeModal()")
                self.assertFalse(got["scrolls"], got)
                self.assertEqual(got["tiles"], 14, got)   # 11 lights (with the stair tread) + switch, fan, heater
                self.assertLessEqual(got["lastTile"], got["footTop"] + 0.5, got)
                self.assertLessEqual(got["useBottom"], got["vh"], got)

    def test_the_picker_keeps_to_a_narrow_screen(self):
        """#55 review: at 390 px the 5-column grid needed 365 px of a 300 px
        box, and Use started off the screen. The grid reflows, nothing
        scrolls sideways, and the last tile and Use are on screen and take
        the tap, at 390 and on the 1180 tablet."""
        for w, h in ((390, 844), (1180, 820)):
            with self.subTest(size=(w, h)):
                b = Doc()
                self._open_doc(b.build(), w, h)
                got = self.browser.execute_script("""
                    BDHEditor.iconPicker(BDHEditor.deviceById(arguments[0]));
                    const box = document.querySelector('.xmodal'), vw = innerWidth, vh = innerHeight;
                    const grid = box.querySelector('.icgrid');
                    const tiles = [...box.querySelectorAll('.ict')], last = tiles[tiles.length - 1];
                    last.scrollIntoView({block: 'nearest'});
                    const hits = (el) => { const r = el.getBoundingClientRect();
                      const e = document.elementFromPoint(r.left + r.width / 2, r.top + r.height / 2);
                      return {r: [r.left, r.top, r.right, r.bottom], inView: r.left >= 0 && r.right <= vw && r.top >= 0 && r.bottom <= vh,
                              takes: !!(e && el.contains(e))}; };
                    const use = box.querySelector('.pbtn.pri');
                    return {sideways: [box.scrollWidth - box.clientWidth, grid.scrollWidth - grid.clientWidth,
                                       document.documentElement.scrollWidth - vw],
                            last: hits(last), use: hits(use), cols: getComputedStyle(grid).gridTemplateColumns.split(' ').length};
                """, b.dev["switch_hidden"])
                self.browser.execute_script("BDHUI.closeModal()")
                self.assertTrue(all(x <= 0 for x in got["sideways"]), got)
                for key in ("last", "use"):
                    self.assertTrue(got[key]["inView"] and got[key]["takes"], (key, got))
                self.assertEqual(got["cols"], 3 if w < 700 else 6, got)

    GRIP_HIT_JS = """
        const g = document.getElementById('xpalGrip');
        const r = g.getBoundingClientRect(), x = r.left + r.width / 2, y = r.top + r.height / 2;
        const e = document.elementFromPoint(x, y);
        return {shown: getComputedStyle(g).display !== 'none' && r.width > 0, x, y,
                hit: e ? e.tagName + (e.id ? '#' + e.id : '') : null, onCanvas: !!(e && e.closest('#canvas'))};
    """

    def test_an_armed_tool_gets_the_plan_under_the_width_tab(self):
        """#55 review: the palette's width tab lies over the plan's edge, and
        in door placement a tap there hit the tab, not the wall under it
        (CI's L-shaped room door test caught it). While any tool is armed
        the plan under the tab takes the tap; back on Select the tab
        returns."""
        b = Doc()
        self._open_doc(b.build(), 1440, 900)
        self._seg("On plan")
        idle = self.browser.execute_script(self.GRIP_HIT_JS)
        self.assertTrue(idle["shown"], idle)
        self.assertEqual(idle["hit"], "DIV#xpalGrip", idle)
        arm = {
            "door": "Store.S.openingType = 'door'; Store.setTool('aperture');",
            "room": "Store.setTool('rect');",
            "shape": "Store.setTool('poly');",
            "pin": "BDHShell.addPin(BDHEditor.deviceById(arguments[0]));",
        }
        for name, js in arm.items():
            with self.subTest(tool=name):
                self.browser.execute_script("Store.select(null);" + js, b.dev["light"])
                self._until("return Store.S.tool !== 'select'")
                # The point the tab covered, now on the plan.
                e = self.browser.execute_script(
                    "const e = document.elementFromPoint(arguments[0], arguments[1]); return !!(e && e.closest('#canvas'));",
                    idle["x"], idle["y"])
                self.assertTrue(e, name)
                self.browser.execute_script("BDHShell.stopPlacing && BDHShell.stopPlacing(); Store.setTool('select');")
                self._until("return Store.S.tool === 'select'")
                back = self.browser.execute_script(self.GRIP_HIT_JS)
                self.assertTrue(back["shown"] and back["hit"] == "DIV#xpalGrip", back)

    def _seg(self, label):
        self.browser.execute_script(
            "[...document.querySelectorAll('#xrail button')].find((b) => /Devices/.test(b.textContent)).click();"
            "[...document.querySelectorAll('#xpal .seg button')].find((b) => b.textContent.startsWith(arguments[0])).click();", label)

    ROWS_JS = "return [...document.querySelectorAll('#xpal .list .li')].map((x) => x.title)"

    def _pick(self, label, value):
        self.browser.execute_script("""
            const s = document.querySelector('#xpal select[aria-label="' + arguments[0] + '"]');
            s.value = arguments[1]; s.dispatchEvent(new Event('change'));""", label, value)

    def test_device_rows_show_the_full_name_and_entity_on_hover(self):
        """#55: the device list cut long names and entity ids short with no
        way to read them. Each row's title has both in full."""
        b = Doc()
        doc = b.build()
        long = "Great room ceiling lights over the long dining table by the windows"
        device_by(doc, b.dev["light"])["label"] = long
        self._open_doc(doc)
        self._seg("On plan")
        titles = self.browser.execute_script(self.ROWS_JS)
        self.assertIn(long + "\n" + CATALOG_LIGHT, titles)
        r = self.browser.execute_script("""
            const row = [...document.querySelectorAll('#xpal .list .li')].find((x) => x.title.startsWith(arguments[0]));
            const nm = row.querySelector('.tx .nm'), sm = row.querySelector('.tx small');
            const lh = parseFloat(getComputedStyle(nm).lineHeight);
            return {lines: Math.round(nm.clientHeight / lh), cut: nm.scrollHeight > nm.clientHeight + 1,
                    smallCut: sm.scrollWidth > sm.clientWidth + 1 || sm.scrollHeight > sm.clientHeight + 1,
                    breaks: [...document.querySelectorAll('#xpal .list .li .tx small')].some((s) => s.querySelector('wbr')),
                    same: BDHUI.devRow({name: 'light.a', entity: 'light.a', kind: 'light', status: 'ok'}).title};""", long)
        # The name wraps to two lines, then is cut; the small line never is.
        self.assertEqual(r["lines"], 2, r)
        self.assertTrue(r["cut"], "the test name should be too long for two lines")
        self.assertFalse(r["smallCut"], r)
        self.assertTrue(r["breaks"], "entity ids should offer breaks after '.' and '_'")
        self.assertEqual(r["same"], "light.a")
        # A long entity id wraps at its own breaks, whole, at the narrowest list.
        parts = self.browser.execute_script("""
            const row = BDHUI.devRow({name: 'X', entity: 'switch.great_room_ceiling_lights_over_the_table', kind: 'switch', status: 'ok'},
                                     'switch.great_room_ceiling_lights_over_the_table \u00b7 Great room');
            return [...row.querySelector('small').childNodes].map((n) => n.nodeType === 3 ? n.textContent : '|');""")
        self.assertEqual("".join(parts), "switch.|great_|room_|ceiling_|lights_|over_|the_|table| \u00b7 Great room")

    def test_on_plan_filters_by_floor_and_room(self):
        """#55: On plan can be narrowed to a floor and a room. A pin counts
        in the room it stands in; a choice that no longer exists goes back
        to All."""
        b = Doc()
        doc = b.build()
        pin = next(p for p in doc["pins"] if p["device"] == b.dev["heater"])
        pin.update(x=180, y=30)  # in the Office
        self._open_doc(doc)
        self._seg("On plan")
        every = self.browser.execute_script(self.ROWS_JS)
        self._pick("Floor", b.floor2)
        self.assertEqual(self.browser.execute_script(self.ROWS_JS), ["Other_Floor\nlight.upstairs"])
        self._pick("Floor", b.floor)
        self._pick("Room", b.room_b)
        self.assertEqual(self.browser.execute_script(self.ROWS_JS), ["Heater\nswitch.patio_deck_heaters"])
        self._pick("Room", b.room_a)
        living = self.browser.execute_script(self.ROWS_JS)
        self.assertNotIn("Heater\nswitch.patio_deck_heaters", living)
        self.assertIn("Shade\ncover.living_shade", living)
        self._pick("Floor", "all")
        self.assertEqual(self.browser.execute_script(self.ROWS_JS), every)
        # Under All floors the rooms are grouped by floor, by their own
        # names; picking one narrows the floor to its own.
        groups = self.browser.execute_script("""
            return [...document.querySelectorAll('#xpal select[aria-label=Room] optgroup')]
              .map((g) => [g.label, [...g.querySelectorAll('option')].map((o) => o.textContent)]);""")
        self.assertEqual(groups, [["Main floor", ["Living", "Office"]]])
        self._pick("Room", b.room_b)
        self.assertEqual(self.browser.execute_script(
            "return document.querySelector('#xpal select[aria-label=Floor]').value"), b.floor)
        self.assertEqual(self.browser.execute_script(self.ROWS_JS), ["Heater\nswitch.patio_deck_heaters"])

    def test_not_placed_filters_by_home_assistant_area(self):
        """#55: Not placed can be narrowed to a Home Assistant area (names
        from the registry); entities with no area are under No area."""
        states = [
            {"entity_id": "light.k1", "state": "off", "attributes": {"friendly_name": "Kitchen island"}},
            {"entity_id": "light.k2", "state": "off", "attributes": {"friendly_name": "Kitchen sink"}},
            {"entity_id": "light.attic", "state": "off", "attributes": {"friendly_name": "Attic"}},
        ]
        reg = {"entities": [{"entity_id": "light.k1", "area_id": "kitchen", "device_id": None},
                            {"entity_id": "light.k2", "area_id": None, "device_id": "dv"}],
               "devices": [{"id": "dv", "area_id": "kitchen"}],
               "areas": [{"area_id": "kitchen", "name": "Kitchen"}]}
        p = patch("device_control.plan_views.get_registry", return_value=reg)
        p.start()
        self.addCleanup(p.stop)
        self._open_with_ha(Doc().build(), states, 1440, 900)
        self._seg("Not placed")
        self._until("return document.querySelector('#xpal select[aria-label=\"Home Assistant area\"]')")
        opts = self.browser.execute_script(
            "return [...document.querySelectorAll('#xpal select[aria-label=\"Home Assistant area\"] option')].map((o) => o.textContent)")
        self.assertEqual(opts, ["All areas", "Kitchen", "No area"])
        self._pick("Home Assistant area", "Kitchen")
        rows = self.browser.execute_script(self.ROWS_JS)
        self.assertEqual(sorted(r.split("\n")[1] for r in rows), ["light.k1", "light.k2"])
        self._pick("Home Assistant area", "")
        rows = self.browser.execute_script(self.ROWS_JS)
        self.assertIn("Attic\nlight.attic", rows)
        self.assertFalse([r for r in rows if "light.k" in r])

    PAL_JS = """
        const g = document.getElementById('xpalGrip'), r = g.getBoundingClientRect();
        return {pal: document.getElementById('xpal').getBoundingClientRect().width,
                shown: getComputedStyle(g).display !== 'none', x: r.left + r.width / 2, y: r.top + r.height / 2,
                saved: localStorage.getItem('bdh.editor.palWidth')};
    """
    BAR_JS = """
        const f = document.getElementById('zoomFit').getBoundingClientRect();
        const c = document.getElementById('canvasWrap').getBoundingClientRect();
        const l = document.getElementById('bdhLegend');
        return {legend: getComputedStyle(l).display !== 'none' && l.childElementCount > 0, fits: f.right <= c.right + 0.5};
    """

    def test_palette_can_be_widened_and_remembers_it(self):
        """#55: the palette couldn't be widened to read long names. Beside
        the plan it has a grip: drag it (or use the arrow keys) to widen the
        list, within limits that leave the plan room; this browser keeps the
        width. The tablet drawer keeps its own width and has no grip."""
        self._open_doc(Doc().build(), 1920, 1080)
        g = self.browser.execute_script(self.PAL_JS)
        self.assertTrue(g["shown"])
        self.assertEqual(round(g["pal"]), 330)
        self._mouse("mouseMoved", g["x"], g["y"], 0)
        self._mouse("mousePressed", g["x"], g["y"])
        for dx in range(10, 130, 10):
            self._mouse("mouseMoved", g["x"] + dx, g["y"])
        self._mouse("mouseReleased", g["x"] + 120, g["y"], 0)
        g = self.browser.execute_script(self.PAL_JS)
        self.assertEqual(round(g["pal"]), 450)
        self.assertEqual(g["saved"], "450")
        self.open_editor(1920, 1080)
        self._wait_project()
        self.assertEqual(round(self.browser.execute_script(self.PAL_JS)["pal"]), 450)
        self.browser.execute_script(
            "document.getElementById('xpalGrip').dispatchEvent(new KeyboardEvent('keydown', {key: 'End', bubbles: true}))")
        self.assertEqual(round(self.browser.execute_script(self.PAL_JS)["pal"]), 600)
        # At its widest the status bar still fits the plan: the legend gives
        # way so the zoom buttons stay on screen.
        self.browser.execute_script(
            "[...document.querySelectorAll('#xrail button')].find((b) => /Devices/.test(b.textContent)).click();")
        self.assertEqual(self.browser.execute_script(self.BAR_JS), {"legend": False, "fits": True})
        self.browser.execute_script(
            "document.getElementById('xpalGrip').dispatchEvent(new KeyboardEvent('keydown', {key: 'ArrowLeft', shiftKey: true, bubbles: true}))")
        self.assertEqual(round(self.browser.execute_script(self.PAL_JS)["pal"]), 536)
        self.browser.execute_script("document.getElementById('xpalGrip').dispatchEvent(new MouseEvent('dblclick', {bubbles: true}))")
        g = self.browser.execute_script(self.PAL_JS)
        self.assertEqual((round(g["pal"]), g["saved"]), (330, None))
        self.assertEqual(self.browser.execute_script(self.BAR_JS), {"legend": True, "fits": True})
        # Narrower screens cap it; the saved width comes back when there's room.
        self.browser.execute_script("localStorage.setItem('bdh.editor.palWidth', '600')")
        self.open_editor(1440, 900)
        self._wait_project()
        self.assertEqual(round(self.browser.execute_script(self.PAL_JS)["pal"]), 1440 - 84 - 390 - 520)
        # The first key press starts from the width on screen, not the
        # saved 600 the window caps (#55 review).
        self.browser.execute_script(
            "document.getElementById('xpalGrip').dispatchEvent(new KeyboardEvent('keydown', {key: 'ArrowLeft', bubbles: true}))")
        g = self.browser.execute_script(self.PAL_JS)
        self.assertEqual((round(g["pal"]), g["saved"]), (1440 - 84 - 390 - 520 - 16, str(1440 - 84 - 390 - 520 - 16)))
        self.open_editor(1180, 820)
        self._wait_project()
        g = self.browser.execute_script(self.PAL_JS + "")
        self.assertFalse(g["shown"])
        self.assertEqual(self.browser.execute_script(
            "return getComputedStyle(document.documentElement).getPropertyValue('--pal').trim()"), "320px")

    GRIP_JS = """
        const g = document.getElementById('xpalGrip').getBoundingClientRect();
        const pal = document.getElementById('xpal').getBoundingClientRect();
        const cw = document.getElementById('canvasWrap').getBoundingClientRect();
        const bar = document.querySelector('.statusbar').getBoundingClientRect();
        const gap = (r) => Math.max(r.left - g.right, g.left - r.right, r.top - g.bottom, g.top - r.bottom);
        const near = [document.getElementById('bdhSnapChip'), ...document.querySelectorAll('#xpal .li .ib')]
          .filter((e) => e && e.offsetParent).map((e) => gap(e.getBoundingClientRect()));
        const label = document.getElementById('xpalGrip').getAttribute('aria-label');
        return {w: g.width, h: g.height, left: g.left, palRight: pal.right, mid: (g.top + g.bottom) / 2,
                planMid: (cw.top + bar.top) / 2, nearest: Math.min(...near), label};
    """

    def test_palette_grip_is_a_touch_sized_tab_clear_of_the_list(self):
        """#55 UX: the grip is a 48 x 96 tab, halfway down the plan, on the
        plan's side of the palette edge, so it never covers the list's
        scrollbar or a row's ⋯ button and keeps 8 px from Snap."""
        self._open_doc(Doc().build(), 1920, 1080)
        self._seg("Not placed")
        for width in (330, 600):
            with self.subTest(width=width):
                self.browser.execute_script(
                    "document.getElementById('xpalGrip').dispatchEvent(new KeyboardEvent('keydown', {key: arguments[0], bubbles: true}))",
                    "Home" if width == 330 else "End")
                g = self.browser.execute_script(self.GRIP_JS)
                self.assertGreaterEqual(g["w"], 48, g)
                self.assertGreaterEqual(g["h"], 96, g)
                self.assertGreaterEqual(g["left"], g["palRight"] - 1.5, g)
                self.assertLess(abs(g["mid"] - g["planMid"]), 2, g)
                self.assertGreaterEqual(g["nearest"], 8, g)
                self.assertEqual(g["label"], "Side panel width")

    def test_relay_with_a_saved_shade_icon_never_becomes_a_shade(self):
        """#55 review: a b5 plan could give a relay the Shade icon. Its
        picker now starts on an icon it offers, and Use never makes the
        relay a shade (which the server refuses)."""
        b = Doc()
        doc = b.build()
        device_by(doc, b.dev["switch_hidden"])["icon"] = "shade"
        schema.validate(copy.deepcopy(doc))  # a valid b5 plan
        self._open_doc(doc)
        got = self.browser.execute_script("""
            BDHEditor.iconPicker(BDHEditor.deviceById(arguments[0]));
            const box = document.querySelector('.xmodal');
            const on = [...box.querySelectorAll('.ict[aria-pressed=true]')].map((x) => x.lastChild.textContent);
            const use = box.querySelector('.pbtn.pri').textContent;
            box.querySelector('.pbtn.pri').click();
            return {on, use, saved: BDHAdapter.fromFps(JSON.parse(JSON.stringify(Store.S.project)), API.state.doc)};
        """, b.dev["switch_hidden"])
        self.assertEqual(len(got["on"]), 1, got["on"])
        self.assertNotIn("Shade", got["use"])
        dev = device_by(got["saved"], b.dev["switch_hidden"])
        self.assertNotEqual(dev["kind"], "shade")
        self.assertNotEqual(dev["icon"], "shade")
        schema.validate(got["saved"])

    def test_undo_while_a_pin_is_armed_keeps_one_device(self):
        """#55 review: make a relay a light, Add pin, undo the change, then
        place the pin. The new pin follows the device as it is now, so the
        relay is still one switch device with two pins."""
        b = Doc()
        self._open_doc(b.build())
        r = self.browser.execute_script("""
            const id = arguments[0], S = Store.S;
            BDHEditor.setDevice(id, {kind: 'light', icon: 'chandelier_ring', in_floor_off: true}, 'make it a light');
            BDHShell.addPin(BDHEditor.deviceById(id));
            const armedLight = S.armed && S.armed.typeKey;
            Store.undo();
            const armedAfter = S.armed && S.armed.typeKey;
            Canvas.placeType(S.armed.typeKey, {x: 6, y: 6});
            BDHShell.stopPlacing();
            const doc = BDHAdapter.fromFps(JSON.parse(JSON.stringify(S.project)), API.state.doc);
            const devs = doc.devices.filter((x) => x.entity_id === arguments[1]);
            return {armedLight, armedAfter, devs, pins: doc.pins.filter((p) => devs.some((x) => x.id === p.device)).length, doc};
        """, b.dev["switch_hidden"], CATALOG_SWITCH)
        self.assertNotEqual(r["armedLight"], r["armedAfter"], "undo should re-arm the relay's own pin type")
        self.assertEqual([(x["id"], x["kind"]) for x in r["devs"]], [(b.dev["switch_hidden"], "switch")])
        self.assertEqual(r["pins"], 2)
        schema.validate(r["doc"])
        # A device that undo removes outright stops an Add pin.
        gone = self.browser.execute_script("""
            const S = Store.S;
            BDHShell._test.startPlacing({entity_id: 'light.fresh_lamp', name: 'Fresh lamp'}, 'light');
            Canvas.placeType(S.armed.typeKey, {x: 9, y: 9});
            BDHShell.stopPlacing();
            const dev = BDHEditor.allDevices().find((x) => x.entity === 'light.fresh_lamp');
            BDHShell.addPin(dev);
            Store.undo();
            return {pending: !!BDHShell.pending(), tool: S.tool,
                    left: BDHEditor.allDevices().filter((x) => x.entity === 'light.fresh_lamp').length};""")
        self.assertEqual(gone, {"pending": False, "tool": "select", "left": 0})

    def test_on_plan_row_opens_the_pin_in_the_chosen_place(self):
        """#55 review: with a floor or room chosen, a device's row opens its
        pin there (switching floors if needed), not its first pin."""
        b = Doc()
        doc = b.build()
        office = {"id": U(), "device": b.dev["heater"], "floor": b.floor, "x": 180, "y": 30}
        upstairs = {"id": U(), "device": b.dev["light"], "floor": b.floor2, "x": 40, "y": 40}
        doc["pins"] += [office, upstairs]
        self._open_doc(doc)
        self._seg("On plan")
        where = """
            const sel = Store.S.selection && Store.S.selection.id;
            const f = Store.S.project.floors.find((x) => (x.items || []).some((i) => i.id === sel));
            const it = f && f.items.find((i) => i.id === sel);
            return {floor: f && f.id, active: Store.S.activeFloorId, device: it && it.props.bdh.device,
                    room: it ? (PlanScene.roomAt(f, ...(it.at || [it.x, it.y])) || {}).id || null : null};"""
        click = "[...document.querySelectorAll('#xpal .list .li')].find((x) => x.title.startsWith(arguments[0])).click()"
        self._pick("Floor", b.floor)
        self._pick("Room", b.room_b)
        self.browser.execute_script(click, "Heater")
        got = self.browser.execute_script(where)
        self.assertEqual((got["device"], got["room"]), (b.dev["heater"], b.room_b), got)
        self._seg("On plan")
        self._pick("Floor", b.floor2)
        self.browser.execute_script("Store.S.activeFloorId = arguments[0]; Store.emit('floor');", b.floor)
        self.browser.execute_script(click, "Light")
        got = self.browser.execute_script(where)
        self.assertEqual((got["device"], got["floor"], got["active"]), (b.dev["light"], b.floor2, b.floor2), got)

    def test_on_plan_filters_survive_deletes_and_moves(self):
        """#55 review: deleting the chosen room or floor sends that filter
        back to All, and a pin moved outside every room leaves the room's
        list but stays on its floor's."""
        b = Doc()
        self._open_doc(b.build())
        self._seg("On plan")
        self._pick("Floor", b.floor)
        self._pick("Room", b.room_a)
        self.assertIn("Light\n" + CATALOG_LIGHT, self.browser.execute_script(self.ROWS_JS))
        self.browser.execute_script("""
            Store.mutate((p) => { for (const f of p.floors) for (const it of f.items || [])
              if (it.props && it.props.bdh && it.props.bdh.device === arguments[0]) {
                if (it.at) it.at = [9999, 9999]; else { it.x = 9999; it.y = 9999; } } }, 'move');""", b.dev["light"])
        self.assertNotIn("Light\n" + CATALOG_LIGHT, self.browser.execute_script(self.ROWS_JS))
        self._pick("Room", "all")
        self.assertIn("Light\n" + CATALOG_LIGHT, self.browser.execute_script(self.ROWS_JS))
        self._pick("Room", b.room_b)
        self.browser.execute_script("""
            Store.mutate((p) => { for (const f of p.floors) f.rooms = (f.rooms || []).filter((r) => r.id !== arguments[0]); }, 'del room');""",
                                    b.room_b)
        sel = self.browser.execute_script(
            "return [document.querySelector('#xpal select[aria-label=Floor]').value, document.querySelector('#xpal select[aria-label=Room]').value]")
        self.assertEqual(sel, [b.floor, "all"])
        self._pick("Floor", b.floor2)
        self.browser.execute_script(
            "Store.mutate((p) => { p.floors = p.floors.filter((f) => f.id !== arguments[0]); }, 'del floor');", b.floor2)
        sel = self.browser.execute_script(
            "return document.querySelector('#xpal select[aria-label=Floor]').value")
        self.assertEqual(sel, "all")
        self.assertTrue(self.browser.execute_script(self.ROWS_JS))

    def test_a_chosen_area_stays_chosen_while_searching(self):
        """#55 review: with Kitchen chosen, a search that finds only Garage
        devices kept Kitchen out of the options and fell back to All areas.
        Kitchen stays chosen, the list is empty and says why."""
        states = [
            {"entity_id": "light.k1", "state": "off", "attributes": {"friendly_name": "Kitchen island"}},
            {"entity_id": "light.g1", "state": "off", "attributes": {"friendly_name": "Garage bench"}},
            {"entity_id": "light.u1", "state": "off", "attributes": {"friendly_name": "Utility hook"}},
        ]
        reg = {"entities": [{"entity_id": "light.k1", "area_id": "kitchen", "device_id": None},
                            {"entity_id": "light.g1", "area_id": "garage", "device_id": None}],
               "devices": [], "areas": [{"area_id": "kitchen", "name": "Kitchen"}, {"area_id": "garage", "name": "Garage"}]}
        p = patch("device_control.plan_views.get_registry", return_value=reg)
        p.start()
        self.addCleanup(p.stop)
        self._open_with_ha(Doc().build(), states, 1440, 900)
        self._seg("Not placed")
        self._until("return document.querySelector('#xpal select[aria-label=\"Home Assistant area\"]')")
        self._pick("Home Assistant area", "Kitchen")
        self.browser.execute_script("""
            const i = document.querySelector('#xpal input[aria-label="Search devices"]');
            i.value = 'bench'; i.dispatchEvent(new Event('input'));""")
        self._until("return [...document.querySelectorAll('#xpal .note')].some((n) => /bench/.test(n.textContent))")
        got = self.browser.execute_script("""
            return {area: document.querySelector('#xpal select[aria-label="Home Assistant area"]').value,
                    rows: [...document.querySelectorAll('#xpal .list .li')].length,
                    note: [...document.querySelectorAll('#xpal .note')].map((n) => n.textContent).join(' ')};""")
        self.assertEqual((got["area"], got["rows"]), ("Kitchen", 0), got)
        self.assertIn("Nothing in Kitchen matches \u201cbench\u201d", got["note"])
        # The same with "No area": a search that finds only devices without
        # an area kept the filter but hid its dropdown, so it couldn't be
        # cleared.
        search = """
            const i = document.querySelector('#xpal input[aria-label="Search devices"]');
            i.value = arguments[0]; i.dispatchEvent(new Event('input'));"""
        self.browser.execute_script(search, "")
        self._until("return [...document.querySelectorAll('#xpal .list .li')].some((r) => /Kitchen island/.test(r.textContent))")
        self._pick("Home Assistant area", "No area")
        self.browser.execute_script(search, "hook")
        # The server's search is back when Kitchen and Garage leave the
        # options (or, without the fix, the dropdown goes).
        self._until("""const s = document.querySelector('#xpal select[aria-label="Home Assistant area"]');
            return !s || ![...s.options].some((o) => o.value === 'Kitchen')""", msg="the search never came back")
        self._until("return [...document.querySelectorAll('#xpal .list .li')].some((r) => /Utility hook/.test(r.textContent))")
        got = self.browser.execute_script("""
            const s = document.querySelector('#xpal select[aria-label="Home Assistant area"]');
            return {area: s && s.value, shown: !!(s && s.offsetWidth),
                    rows: [...document.querySelectorAll('#xpal .list .li')].map((r) => r.textContent)};""")
        self.assertEqual((got["area"], got["shown"], len(got["rows"])), ("", True, 1), got)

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

    def test_deleting_the_last_placement_keeps_more_controls(self):
        """A device marked More controls stays in More controls when its last
        pin or its window is deleted with the keyboard (the generic delete
        used to drop it). A device not in More controls still goes."""
        from selenium.webdriver.support.ui import WebDriverWait
        b = Doc()
        doc = b.build()
        for key in ("light", "shade"):
            device_by(doc, b.dev[key])["in_more_controls"] = True
        self._write_draft(doc)
        self.open_editor(1440, 900)
        WebDriverWait(self.browser, 15).until(
            lambda br: br.execute_script("return !!(window.Store && Store.S.project && Store.S.project.floors.length)"))
        r = self.browser.execute_script("""
            const [light, shade, heater] = arguments;
            const fl = () => Store.S.project.floors.find((f) => (f.items || []).length || (f.openings || []).length);
            const del = () => window.dispatchEvent(new KeyboardEvent('keydown', {key: 'Delete', bubbles: true}));
            const pinOf = (dev) => fl().items.find((it) => it.props && it.props.bdh && it.props.bdh.device === dev);
            for (const dev of [light, shade, heater]) {
              Store.select('item', pinOf(dev).id); del();
            }
            const win = fl().openings.find((o) => o.bdh && o.bdh.shade && o.bdh.shade.device === shade);
            Store.select('opening', win.id); del();
            const loose = (Store.S.project.bdhLoose || []).map((l) => l.id);
            const saved = BDHAdapter.fromFps(Store.S.project, API.state.doc);
            const dev = (id) => saved.devices.find((x) => x.id === id) || null;
            return {loose, light: dev(light), shade: dev(shade), heater: dev(heater),
                    pins: saved.pins.filter((p) => [light, shade, heater].includes(p.device)).length,
                    windows: saved.openings.filter((o) => o.device === shade).length};
        """, b.dev["light"], b.dev["shade"], b.dev["heater"])
        self.assertIn(b.dev["light"], r["loose"])
        self.assertIn(b.dev["shade"], r["loose"])
        self.assertEqual((r["pins"], r["windows"]), (0, 0))
        self.assertTrue(r["light"]["in_more_controls"])
        self.assertEqual(r["shade"]["kind"], "shade")
        self.assertTrue(r["shade"]["in_more_controls"])
        self.assertIsNone(r["heater"])

    def test_home_floor_holds_when_pins_go_in_any_order_without_a_reload(self):
        """Reviewer repro, in the real editor: place a light on the main
        floor, pin it again upstairs, wait for autosave, delete the
        home-floor pin, then the remote pin. It stays in More controls on
        the main floor (it used to move to the upper floor's Floor off).
        The other order too. Each delete autosaves; nothing reloads."""
        from selenium.webdriver.support.ui import WebDriverWait
        b = Doc()
        doc = b.build()
        main, upper = doc["floors"][0]["id"], doc["floors"][1]["id"]
        for order in (("main", "upper"), ("upper", "main")):
            with self.subTest(order=order):
                self._write_draft(copy.deepcopy(doc))
                self.open_editor(1440, 900)
                WebDriverWait(self.browser, 15).until(
                    lambda br: br.execute_script("return !!(window.Store && Store.S.project && Store.S.project.floors.length)"))
                self.browser.set_script_timeout(30)
                r = self.browser.execute_async_script("""
                    const [main, upper, order, done] = arguments;
                    const S = Store.S, sleep = (ms) => new Promise((ok) => setTimeout(ok, ms));
                    const go = (fid) => { S.activeFloorId = fid; Store.emit('floor'); };
                    const settled = async () => {
                      for (let i = 0; i < 100; i++) {
                        await sleep(100);
                        const sent = BDHAdapter.fromFps(JSON.parse(JSON.stringify(S.project)), API.state.doc);
                        if (JSON.stringify(sent) === JSON.stringify(API.state.doc)) return true;
                      }
                      return false;
                    };
                    const dev = () => BDHEditor.allDevices().find((x) => x.entity === 'light.fresh_lamp');
                    const pinOn = (fid) => S.project.floors.find((f) => f.id === fid).items
                      .find((it) => it.entity === 'light.fresh_lamp');
                    const del = (fid) => { go(fid); Store.select('item', pinOn(fid).id);
                      window.dispatchEvent(new KeyboardEvent('keydown', {key: 'Delete', bubbles: true})); };
                    (async () => {
                      try {
                        go(main);
                        BDHShell._test.startPlacing({entity_id: 'light.fresh_lamp', name: 'Fresh lamp'}, 'light');
                        Canvas.placeType(S.armed.typeKey, {x: 6, y: 6});
                        BDHShell.stopPlacing();
                        go(upper);
                        BDHShell.addPin(dev());
                        Canvas.placeType(S.armed.typeKey, {x: 6, y: 6});
                        BDHShell.stopPlacing();
                        BDHEditor.setDevice(dev().id, {in_more_controls: true, in_floor_off: true}, 'test');
                        const s1 = await settled();
                        del(order[0] === 'main' ? main : upper);
                        const s2 = await settled();
                        del(order[1] === 'main' ? main : upper);
                        const s3 = await settled();
                        done({saved: [s1, s2, s3], revision: API.state.revision,
                              loose: (S.project.bdhLoose || []).filter((l) => l.entity_id === 'light.fresh_lamp'),
                              pins: S.project.floors.reduce((n, f) => n + f.items.filter((it) => it.entity === 'light.fresh_lamp').length, 0)});
                      } catch (e) { done({error: String(e && e.stack || e)}); }
                    })();
                """, main, upper, list(order))
                self.assertNotIn("error", r, r.get("error"))
                self.assertEqual(r["saved"], [True, True, True], r)
                self.assertEqual(r["pins"], 0)
                self.assertEqual([x["floor"] for x in r["loose"]], [main], r["loose"])
                saved = store.draft().doc
                lamp = [x for x in saved["devices"] if x["entity_id"] == "light.fresh_lamp"]
                self.assertEqual(len(lamp), 1, lamp)
                self.assertEqual(lamp[0]["floor"], main)
                self.assertTrue(lamp[0]["in_more_controls"])
                self.assertIn("light.fresh_lamp", store.floor_off_targets(saved, main))
                self.assertNotIn("light.fresh_lamp", store.floor_off_targets(saved, upper))
    def test_attention_lists_what_guests_lose_and_every_api_call_succeeds(self):
        """The Attention list asks the server what guests lose (the check
        needs the saved revision; a call without it was silently refused and
        the list stayed empty). Any editor API call the browser makes in
        this flow must succeed: a 4xx/5xx from /plan/api/ fails the test."""
        from selenium.webdriver.support.ui import WebDriverWait
        p = Doc()
        pub = p.build()
        drop = {p.dev["unlinked"], p.dev["nopin"]}
        pub["devices"] = [d for d in pub["devices"] if d["id"] not in drop]
        pub["pins"] = [x for x in pub["pins"] if x["device"] not in drop]
        store.publish(self._write_draft(pub).revision)
        draft = copy.deepcopy(pub)
        gone = p.dev["more"]
        draft["devices"] = [x for x in draft["devices"] if x["id"] != gone]
        draft["pins"] = [x for x in draft["pins"] if x["device"] != gone]
        store.save_draft(draft, store.draft().revision)   # still no editor open (just written above)
        ha = FakeHA({e: on() for e in PublishCheckApiTests.LIVE})
        with patch("device_control.plan_views.get_entity_states", side_effect=ha):
            self.browser.get_log("browser")  # drop earlier tests' entries
            self.open_editor(1440, 900)
            WebDriverWait(self.browser, 15).until(
                lambda br: br.execute_script("return API.state.revision != null && !!(Store.S.project && Store.S.project.floors.length)"))
            self.browser.execute_script("BDHShell.openAttention()")
            try:
                WebDriverWait(self.browser, 10).until(
                    lambda br: "guests can\u2019t reach (1)" in br.find_element("tag name", "body").text.lower())
            except Exception:
                self.fail("Attention list: revision=%r log=%r text=%r" % (
                    self.browser.execute_script("return API.state.revision"),
                    [e["message"][:200] for e in self.browser.get_log("browser")],
                    self.browser.find_element("tag name", "body").text[-800:]))
            failed = [e["message"] for e in self.browser.get_log("browser")
                      if "/plan/api/" in e["message"] and "status of" in e["message"]]
            self.assertEqual(failed, [])


    # ---- Where the editor opens, and how things move (issue #24) ----

    VIEW_SIZES = ((1920, 1080), (1440, 900), (1180, 820))

    VIEW_JS = """
        const box = arguments[0];
        const wr = document.getElementById('canvasScroll').getBoundingClientRect();
        // The uncovered part of the pane: on a tablet the palette and the
        // inspector float over the canvas.
        let left = wr.left, right = wr.right;
        for (const el of document.querySelectorAll('.xpal, .xinsp')) {
          const cs = getComputedStyle(el), r = el.getBoundingClientRect();
          if (cs.display === 'none' || cs.position !== 'absolute' || !r.width) continue;
          if (r.left <= left + 1) left = Math.max(left, r.right); else if (r.right >= right - 1) right = Math.min(right, r.left);
        }
        const wrap = {left, right, top: wr.top, bottom: wr.bottom};
        let b = box;
        if (!b) {
          const f = Store.floor(), xs = [], ys = [];
          for (const r of f.rooms || []) for (const p of PlanScene.roomPoints(r)) { xs.push(p[0]); ys.push(p[1]); }
          for (const it of f.items || []) if (it.at) { xs.push(it.at[0]); ys.push(it.at[1]); }
          b = [Math.min(...xs), Math.min(...ys), Math.max(...xs), Math.max(...ys)];
        }
        const a = Canvas.screenOf(b[0], b[1]), c = Canvas.screenOf(b[2], b[3]);
        return {wrap: [wrap.left, wrap.top, wrap.right, wrap.bottom], a: [a.x, a.y], c: [c.x, c.y],
                zoom: Store.S.view.zoom, box: b, floor: Store.floor().name};
    """

    def _empty_plan(self):
        self._write_draft(schema.empty_doc())

    def _wait_project(self):
        from selenium.webdriver.support.ui import WebDriverWait
        WebDriverWait(self.browser, 15).until(
            lambda br: br.execute_script("return !!(window.Store && Store.S.project && Store.S.project.floors.length && Canvas.screenOf(0, 0))"))
        time.sleep(0.4)  # the rAF fit and any ResizeObserver refit

    def _until(self, js, *args, timeout=10, msg=None):
        """Wait until the script returns something truthy, and return it.
        Tests wait on the state they assert, not on a fixed sleep."""
        from selenium.common.exceptions import TimeoutException
        from selenium.webdriver.support.ui import WebDriverWait
        try:
            return WebDriverWait(self.browser, timeout, poll_frequency=0.05).until(
                lambda br: br.execute_script(js, *args))
        except TimeoutException:
            self.fail(msg or "timed out waiting for: %s" % js.strip()[:200])

    def _stable(self, js, *args, timeout=5):
        """The script's result once two reads 100 ms apart agree (a layout
        that has finished moving)."""
        end, last = time.monotonic() + timeout, None
        while True:
            got = self.browser.execute_script(js, *args)
            if got == last or time.monotonic() > end:
                return got
            last = got
            time.sleep(0.1)

    def _assert_in_view(self, v, centred=False, label=""):
        l, t, r, btm = v["wrap"]
        msg = "%s %r" % (label, v)
        for x, y in (v["a"], v["c"]):
            self.assertTrue(l - 1 <= x <= r + 1 and t - 1 <= y <= btm + 1, "off screen: " + msg)
        self.assertLessEqual(v["zoom"], 2.0001, msg)
        if centred:
            cx, cy = (v["a"][0] + v["c"][0]) / 2, (v["a"][1] + v["c"][1]) / 2
            self.assertLess(abs(cx - (l + r) / 2), (r - l) * 0.1, "not centred: " + msg)
            self.assertLess(abs(cy - (t + btm) / 2), (btm - t) * 0.1, "not centred: " + msg)
            # A sensible zoom: the 40 x 30 ft patch fills at least half the pane one way.
            self.assertGreater(max((v["c"][0] - v["a"][0]) / (r - l), (v["c"][1] - v["a"][1]) / (btm - t)), 0.5, msg)

    def _shot(self, name):
        out = os.environ.get("DC_SHOTS")
        if out:
            self.browser.save_screenshot(os.path.join(out, name))

    def test_a_new_plan_opens_on_its_grid_at_every_width(self):
        """Stefan: a new plan opened scrolled to the bottom right, with the
        grid off screen. A new floor opens with its origin and a 40 x 30 ft
        patch centred in the pane, at 1920, 1440 and 1180."""
        for w, h in self.VIEW_SIZES:
            with self.subTest(width=w):
                self._empty_plan()
                self.open_editor(w, h)
                self._wait_project()
                self.browser.execute_script(
                    "[...document.querySelectorAll('#bdhStart button')].find((b) => /Create floor/.test(b.textContent)).click()")
                time.sleep(0.6)
                v = self.browser.execute_script(self.VIEW_JS, [0, 0, 40, 30])
                self._assert_in_view(v, centred=True, label="new plan at %d" % w)
                if w in (1920, 1180):
                    self._shot("editor-new-plan-%d%s.png" % (w, "t" if w == 1180 else ""))

    def test_a_plan_with_content_opens_fitted_and_floor_switches_follow(self):
        """A plan with rooms opens with all of them in view. Switching floors
        applies the same rule, even after a zoom by hand: a floor with
        content fits it, and an empty floor opens centred on its grid."""
        p = Doc()
        self._write_draft(p.build())
        for w, h in self.VIEW_SIZES:
            with self.subTest(width=w):
                self.open_editor(w, h)
                self._wait_project()
                self._assert_in_view(self.browser.execute_script(self.VIEW_JS, None), label="content at %d" % w)
                self.browser.execute_script("Canvas.zoomTo(5)")
                go = "Store.S.activeFloorId = arguments[0]; Store.emit('floor');"
                self.browser.execute_script(go, p.floor2)
                time.sleep(0.3)
                self._assert_in_view(self.browser.execute_script(self.VIEW_JS, None), label="upper at %d" % w)
                self.browser.execute_script("Canvas.zoomTo(0.25)")
                self.browser.execute_script("BDHShell._test.addFloor(null, 'indoor', 'below')")
                time.sleep(0.3)
                self._assert_in_view(self.browser.execute_script(self.VIEW_JS, [0, 0, 40, 30]), centred=True,
                                     label="added floor at %d" % w)
                self.browser.execute_script(go, p.floor)
                time.sleep(0.3)
                self._assert_in_view(self.browser.execute_script(self.VIEW_JS, None), label="back to main at %d" % w)

    @staticmethod
    def drag_doc():
        """One floor: a 20 x 15 ft room with a window and a door, a 10 x 10 ft
        room beside it, a light pin and a sofa inside the big room, a second
        pin and a stool outside both rooms, and the wall-screen marker."""
        fl = U()
        pts = {"a": (0, 0), "b": (240, 0), "c": (240, 180), "d": (0, 180),
               "e": (360, 0), "f": (480, 0), "g": (480, 120), "h": (360, 120)}
        v = {k: U() for k in pts}
        e = {k: U() for k in ("ab", "bc", "cd", "da", "ef", "fg", "gh", "he")}
        ra, rb, lamp, porch = U(), U(), U(), U()
        return {
            "schema_version": 1,
            "floors": [{"id": fl, "name": "Main floor", "order": 1, "kind": "indoor", "wall_screen": {"x": 420, "y": 60}}],
            "vertices": [{"id": v[k], "floor": fl, "x": x, "y": y} for k, (x, y) in pts.items()],
            "edges": [{"id": e[k], "floor": fl, "v1": v[k[0]], "v2": v[k[1]], "kind": "wall"} for k in e],
            "rooms": [
                {"id": ra, "floor": fl, "name": "Great room", "outdoor": False,
                 "loop": [{"edge": e[k], "reversed": False} for k in ("ab", "bc", "cd", "da")]},
                {"id": rb, "floor": fl, "name": "Den", "outdoor": False,
                 "loop": [{"edge": e[k], "reversed": False} for k in ("ef", "fg", "gh", "he")]},
            ],
            "openings": [
                {"id": U(), "edge": e["ab"], "offset": 60, "width": 36, "kind": "window",
                 "hinge": "start", "swing": "left", "opens_into": None, "device": None},
                {"id": U(), "edge": e["cd"], "offset": 100, "width": 32, "kind": "door",
                 "hinge": "end", "swing": "right", "opens_into": ra, "device": None},
            ],
            "furniture": [{"id": U(), "floor": fl, "kind": "sofa", "x": 100, "y": 100, "w": 60, "h": 30,
                           "rotation": 0, "mirror": False},
                          # Outside every room: a room move leaves it alone.
                          {"id": U(), "floor": fl, "kind": "sofa", "x": 300, "y": 160, "w": 24, "h": 24,
                           "rotation": 0, "mirror": False}],
            "devices": [{"id": lamp, "entity_id": "light.drag_lamp", "label": "Lamp", "icon": "ceiling",
                         "kind": "light", "floor": fl, "counts_as": "inside", "in_floor_off": True,
                         "hidden": False, "in_more_controls": False},
                        {"id": porch, "entity_id": "light.drag_porch", "label": "Porch", "icon": "ceiling",
                         "kind": "light", "floor": fl, "counts_as": "inside", "in_floor_off": True,
                         "hidden": False, "in_more_controls": False}],
            "pins": [{"id": U(), "device": lamp, "floor": fl, "x": 60, "y": 60},
                     {"id": U(), "device": porch, "floor": fl, "x": 300, "y": 240}],
        }

    GRAB_JS = """
        const kind = arguments[0], f = Store.floor();
        const o = Canvas.screenOf(0, 0), px = Canvas.screenOf(1, 0).x - o.x;
        const hits = (s, test) => { const el = document.elementFromPoint(s.x, s.y); return !!(el && test(el)); };
        let pos = null, at = null;
        if (kind === 'room') {
          const r = f.rooms.find((x) => x.name === 'Great room');
          pos = PlanScene.roomPoints(r);
          const xs = pos.map((p) => p[0]), ys = pos.map((p) => p[1]);
          const x0 = Math.min(...xs), x1 = Math.max(...xs), y0 = Math.min(...ys), y1 = Math.max(...ys);
          search: for (const fx of [.15, .3, .7, .85, .2, .8]) for (const fy of [.2, .4, .6, .8, .3, .7]) {
            const s = Canvas.screenOf(x0 + (x1 - x0) * fx, y0 + (y1 - y0) * fy);
            if (hits(s, (el) => el.dataset && el.dataset.room === String(r.id))) { at = s; break search; }
          }
        } else if (kind === 'pin' || kind === 'furniture') {
          const it = kind === 'pin' ? f.items.find((x) => x.entity === 'light.drag_lamp')
            : f.items.filter((x) => x.kind === 'furniture').sort((p, q) => q.props.w - p.props.w)[0];
          pos = [it.at.slice()];
          const c = kind === 'pin' ? it.at : [it.at[0] + it.props.w / 2, it.at[1] + it.props.h / 2];
          const s = Canvas.screenOf(c[0], c[1]);
          if (hits(s, (el) => el.closest && el.closest('[data-item="' + it.id + '"]'))) at = s;
        } else if (kind === 'wall screen') {
          pos = [f.bdh.wall_screen.slice()];
          const el = document.querySelector('.xh.ws');
          if (el) { const r = el.getBoundingClientRect(); at = {x: r.left + r.width / 2, y: r.top + r.height / 2}; }
        }
        let doc = null, clipped = null;
        if (kind === 'room') {
          const d = BDHAdapter.fromFps(JSON.parse(JSON.stringify(Store.S.project)), API.state.doc);
          doc = {openings: d.openings.map((x) => [x.id, x.edge, x.offset, x.width, x.kind]).sort()};
          // A room moved above or left of the board's origin is still drawn
          // whole: every corner lies inside the SVG, which clips at its edge.
          const b = document.querySelector('#canvas').getBoundingClientRect();
          clipped = pos.filter((p) => { const s = Canvas.screenOf(p[0], p[1]);
            return s.x < b.left - .5 || s.x > b.right + .5 || s.y < b.top - .5 || s.y > b.bottom + .5; });
        }
        let wsbox = null;
        if (kind === 'wall screen') {
          const el = document.querySelector('.xh.ws');
          if (el) { const r = el.getBoundingClientRect(); wsbox = [r.left, r.top, r.width, r.height]; }
        }
        return {pos, at, px, doc, clipped, wsbox, scr: pos ? Canvas.screenOf(pos[0][0], pos[0][1]) : null};
    """

    def _mouse(self, kind, x, y, buttons=1, modifiers=0):
        self.browser.execute_cdp_cmd("Input.dispatchMouseEvent", {
            "type": kind, "x": x, "y": y, "button": "left", "buttons": buttons, "clickCount": 1,
            "modifiers": modifiers})

    def _drag(self, at, legs, modifiers=0):
        """Press at `at`, then move along each (dx, dy) leg in 4 px steps, then
        let go. `modifiers` is CDP's bit set (1 = Alt)."""
        x, y = at["x"], at["y"]
        self._mouse("mouseMoved", x, y, 0, modifiers)
        self._mouse("mousePressed", x, y, 1, modifiers)
        for dx, dy in legs:
            n = max(1, int(max(abs(dx), abs(dy)) / 4))
            for i in range(n):
                x += dx / n
                y += dy / n
                self._mouse("mouseMoved", x, y, 1, modifiers)
        self._mouse("mouseReleased", x, y, 0, modifiers)
        time.sleep(0.3)

    def test_moves_follow_the_pointer_on_each_axis_for_every_kind(self):
        """Stefan: a rectangle room only moved diagonally. A drag that started
        on a slant latched onto the 45-degree line for good. For a room, a
        light pin, a sofa and the wall-screen marker: a sideways drag moves
        only x, an up-down drag only y, and a drag that starts on a slant and
        then runs straight ends where the pointer went. Doors and windows
        ride on their walls: a room move keeps them on the same walls at the
        same offsets."""
        paths = (
            ("sideways", [(96, 0)], True, False),
            ("up-down", [(0, 72)], False, True),
            ("slant, then sideways", [(-30, -30), (-110, 0)], True, True),
            ("slant, then up-down", [(30, -30), (0, -60)], True, True),
        )
        tol = {"room": 0.51, "pin": 1.0, "furniture": 1.0, "wall screen": 0.6}
        for kind in ("room", "pin", "furniture", "wall screen"):
            self._write_draft(self.drag_doc())
            self.open_editor(1440, 900)
            self._wait_project()
            for name, legs, moves_x, moves_y in paths:
                with self.subTest(kind=kind, path=name):
                    self.browser.execute_script("Store.select(null)")
                    time.sleep(0.2)
                    g0 = self.browser.execute_script(self.GRAB_JS, kind)
                    self.assertIsNotNone(g0["at"], "can't find the %s on screen: %r" % (kind, g0))
                    if kind == "room" and name.startswith("slant, then sideways"):
                        self._shot("editor-drag-before-1440.png")
                    self._drag(g0["at"], legs)
                    g1 = self.browser.execute_script(self.GRAB_JS, kind)
                    if kind == "room" and name.startswith("slant, then sideways"):
                        self._shot("editor-drag-after-1440.png")
                    want = (sum(x for x, _ in legs) / g0["px"], sum(y for _, y in legs) / g0["px"])
                    deltas = [(b[0] - a[0], b[1] - a[1]) for a, b in zip(g0["pos"], g1["pos"])]
                    self.assertEqual(len(g0["pos"]), len(g1["pos"]))
                    msg = "%s %s: wanted %r, moved %r" % (kind, name, want, deltas)
                    for ddx, ddy in deltas:
                        # Every point of the thing moves by the same amount.
                        self.assertAlmostEqual(ddx, deltas[0][0], 3, msg)
                        self.assertAlmostEqual(ddy, deltas[0][1], 3, msg)
                    ddx, ddy = deltas[0]
                    if moves_x:
                        self.assertLessEqual(abs(ddx - want[0]), tol[kind], msg)
                    else:
                        self.assertAlmostEqual(ddx, 0, 3, msg)
                    if moves_y:
                        self.assertLessEqual(abs(ddy - want[1]), tol[kind], msg)
                    else:
                        self.assertAlmostEqual(ddy, 0, 3, msg)
                    if kind == "room":
                        self.assertEqual(g0["doc"], g1["doc"], "a door or window left its wall")
                        self.assertEqual(g1["clipped"], [], "%s: the room is cut off at the board's edge" % msg)
                        # On screen the room went where the pointer went, even
                        # when the board grew to take it in.
                        sx = g1["scr"]["x"] - g0["scr"]["x"]
                        sy = g1["scr"]["y"] - g0["scr"]["y"]
                        lx, ly = sum(x for x, _ in legs), sum(y for _, y in legs)
                        self.assertLessEqual(abs(sx - lx), tol[kind] * g0["px"] + 1, "%s; on screen %r" % (msg, (sx, sy)))
                        self.assertLessEqual(abs(sy - ly), tol[kind] * g0["px"] + 1, "%s; on screen %r" % (msg, (sx, sy)))
            if kind == "room":
                with self.subTest(kind=kind, path="arrow keys and undo"):
                    # The keyboard nudge and undo carry the openings too.
                    g0 = self.browser.execute_script(self.GRAB_JS, kind)
                    self.browser.execute_script(
                        "Store.select('room', Store.floor().rooms.find((r) => r.name === 'Great room').id);"
                        "Canvas.nudgePosition(2, 0); Canvas.nudgePosition(0, -1.5);")
                    g1 = self.browser.execute_script(self.GRAB_JS, kind)
                    self.assertAlmostEqual(g1["pos"][0][0] - g0["pos"][0][0], 2, 3)
                    self.assertAlmostEqual(g1["pos"][0][1] - g0["pos"][0][1], -1.5, 3)
                    self.assertEqual(g0["doc"], g1["doc"], "a door or window left its wall")
                    self.browser.execute_script("Store.undo(); Store.undo();")
                    g2 = self.browser.execute_script(self.GRAB_JS, kind)
                    self.assertEqual(g0["pos"], g2["pos"])
                    self.assertEqual(g0["doc"], g2["doc"])

    # ---- Review round on 8accdc5: contents, corners, paints, saves, narrow Fit ----

    CONTENTS_JS = """
        const f = Store.floor();
        const great = f.rooms.find((r) => r.name === 'Great room'), den = f.rooms.find((r) => r.name === 'Den');
        const pin = (e) => f.items.find((x) => x.entity === e);
        const furn = f.items.filter((x) => x.kind === 'furniture').sort((p, q) => q.props.w - p.props.w);
        return {room: PlanScene.roomPoints(great)[0], den: PlanScene.roomPoints(den)[0],
                lamp: pin('light.drag_lamp').at.slice(), porch: pin('light.drag_porch').at.slice(),
                sofa: furn[0].at.slice(), stool: furn[1].at.slice(),
                ids: {great: great.id, den: den.id, porch: pin('light.drag_porch').id}};
    """

    def _contents(self):
        return self.browser.execute_script(self.CONTENTS_JS)

    def _assert_carried(self, c0, c1, riders, still, label):
        """Everything in `riders` moved by the Great room's own delta; everything in `still` stayed put."""
        dx, dy = c1["room"][0] - c0["room"][0], c1["room"][1] - c0["room"][1]
        msg = "%s: %r -> %r" % (label, c0, c1)
        self.assertGreater(abs(dx) + abs(dy), 0.4, "the room didn't move: " + msg)
        for k in riders:
            self.assertAlmostEqual(c1[k][0] - c0[k][0], dx, 3, "%s didn't ride with the room: %s" % (k, msg))
            self.assertAlmostEqual(c1[k][1] - c0[k][1], dy, 3, "%s didn't ride with the room: %s" % (k, msg))
        for k in still:
            self.assertAlmostEqual(c1[k][0], c0[k][0], 3, "%s moved: %s" % (k, msg))
            self.assertAlmostEqual(c1[k][1], c0[k][1], 3, "%s moved: %s" % (k, msg))
        return dx, dy

    def test_a_room_carries_the_pins_and_furniture_inside_it(self):
        """bdh-ux: a moved room left its ceiling light and sofa behind. A pin
        or a piece of furniture whose centre is inside the room keeps its
        offset from the room through a mouse drag, the arrow keys and a
        group drag, and undo puts all of it back; ones outside stay put
        (unless they are part of the group)."""
        self._write_draft(self.drag_doc())
        self.open_editor(1440, 900)
        self._wait_project()
        inside, outside = ("lamp", "sofa"), ("porch", "stool", "den")
        with self.subTest(path="mouse drag and undo"):
            self.browser.execute_script("Store.select(null)")
            time.sleep(0.2)
            c0 = self._contents()
            g0 = self.browser.execute_script(self.GRAB_JS, "room")
            self._shot("b2-e-1440-room-drag-with-contents-before.png")
            self._drag(g0["at"], [(5 * g0["px"], 0), (0, 3 * g0["px"])])
            self.browser.execute_script("Store.select(null)")
            time.sleep(0.3)
            self._shot("b2-e-1440-room-drag-with-contents-after.png")
            c1 = self._contents()
            dx, dy = self._assert_carried(c0, c1, inside, outside, "mouse drag")
            self.assertLessEqual(abs(dx - 5), 0.51)
            self.assertLessEqual(abs(dy - 3), 0.51)
            self.browser.execute_script("Store.undo()")
            self.assertEqual(self._contents(), c0, "undo didn't put the room and its contents back")
        with self.subTest(path="arrow keys and undo"):
            c0 = self._contents()
            self.browser.execute_script(
                "Store.select('room', arguments[0]); Canvas.nudgePosition(2, 0); Canvas.nudgePosition(0, -1.5);",
                c0["ids"]["great"])
            c1 = self._contents()
            dx, dy = self._assert_carried(c0, c1, inside, outside, "arrow keys")
            self.assertAlmostEqual((dx, dy)[0], 2, 3)
            self.assertAlmostEqual((dx, dy)[1], -1.5, 3)
            self.browser.execute_script("Store.undo(); Store.undo(); Store.select(null)")
            self.assertEqual(self._contents(), c0)
        with self.subTest(path="group drag and one undo"):
            c0 = self._contents()
            ids = c0["ids"]
            self.browser.execute_script(
                "Store.setMulti([{kind: 'room', id: arguments[0]}, {kind: 'room', id: arguments[1]}, {kind: 'item', id: arguments[2]}])",
                ids["great"], ids["den"], ids["porch"])
            time.sleep(0.3)
            g0 = self.browser.execute_script(self.GRAB_JS, "room")
            self._drag(g0["at"], [(4 * g0["px"], 0)])
            c1 = self._contents()
            # The lamp and sofa ride with the Great room; the Den and the
            # porch pin are members and move once, by the same delta; the
            # stool is neither and stays.
            self._assert_carried(c0, c1, inside + ("porch", "den"), ("stool",), "group drag")
            self.browser.execute_script("Store.undo()")
            self.assertEqual(self._contents(), c0, "one undo didn't put the whole group drag back")
            self.browser.execute_script("Store.setMulti([])")

    def _settled(self, timeout=10):
        """Wait until nothing is waiting to be saved and no save is in flight."""
        from selenium.webdriver.support.ui import WebDriverWait
        time.sleep(0.2)
        WebDriverWait(self.browser, timeout).until(lambda br: br.execute_script(
            "return BDHEditor.saveStateNow === 'clean' && !Store.S.dirty"))

    WALL_JS = """
        const f = Store.floor(), r = f.rooms.find((x) => x.name === 'Great room');
        const pts = PlanScene.roomPoints(r), edges = PlanScene.roomEdges(r);
        const ops = (f.openings || []).filter((o) => o.room === r.id).map((o) => {
          const e = (o.edge !== undefined && o.edge !== null) ? edges.find((x) => x.index === o.edge) : edges.find((x) => x.wall === o.wall);
          return {type: o.type, at: o.at, w: o.w, lo: e ? e.lo : null, hi: e ? e.hi : null,
                  shade: o.bdh && o.bdh.shade ? o.bdh.shade.entity_id : null};
        }).sort((a, b) => a.type < b.type ? -1 : 1);
        let saved = null, err = null;
        try {
          const d = BDHAdapter.fromFps(JSON.parse(JSON.stringify(Store.S.project)), API.state.doc);
          saved = {openings: d.openings.length, shaded: d.openings.filter((o) => o.device).map((o) => {
            const dev = d.devices.find((x) => x.id === o.device); return dev ? dev.entity_id : null; })};
        } catch (e) { err = String(e.message || e); }
        const nw = pts.reduce((best, p, i) => (Math.hypot(p[0] - arguments[0][0], p[1] - arguments[0][1])
          < Math.hypot(pts[best][0] - arguments[0][0], pts[best][1] - arguments[0][1]) ? i : best), 0);
        return {pts, ops, saved, err, nw, corner: pts[nw]};
    """

    HANDLE_JS = """
        const [i] = arguments;
        const el = document.querySelector('[data-vertex="' + i + '"]');
        if (!el) return null;
        const r = el.getBoundingClientRect(), c = {x: r.left + r.width / 2, y: r.top + r.height / 2};
        const hit = document.elementFromPoint(c.x, c.y);
        const o = Canvas.screenOf(0, 0), px = Canvas.screenOf(1, 0).x - o.x;
        return {at: c, px, ok: !!(hit && hit.dataset && hit.dataset.vertex === String(i))};
    """

    def _corner_drag(self, corner, legs):
        w = self.browser.execute_script(self.WALL_JS, corner)
        self.browser.execute_script(
            "Store.select('room', Store.floor().rooms.find((r) => r.name === 'Great room').id)")
        time.sleep(0.3)
        h = self.browser.execute_script(self.HANDLE_JS, w["nw"])
        self.assertTrue(h and h["ok"], "can't grab the corner handle: %r" % h)
        self._drag(h["at"], [(dx * h["px"], dy * h["px"]) for dx, dy in legs])
        return self.browser.execute_script(self.WALL_JS, corner)

    def test_a_corner_resize_keeps_doors_windows_and_a_bound_shade(self):
        """Reviewer: dragging a corner left the room's doors and windows at
        their old numbers and the adapter then dropped one, with its shade,
        silently. A door or window stays where it is in the house; one that
        no longer fits on its wall slides onto it; a wall can't get shorter
        than a door or window on it. A corner dragged sideways changes only
        x. Save, reload and undo keep all of it."""
        doc = self.drag_doc()
        shade = U()
        doc["devices"].append({"id": shade, "entity_id": "cover.drag_shade", "label": "Blind", "icon": None,
                               "kind": "shade", "floor": doc["floors"][0]["id"], "counts_as": "inside",
                               "in_floor_off": False, "hidden": False, "in_more_controls": False})
        doc["openings"][0]["device"] = shade
        self._write_draft(doc)
        self.open_editor(1440, 900)
        self._wait_project()
        w0 = self.browser.execute_script(self.WALL_JS, [0, 0])
        self.assertEqual(w0["saved"], {"openings": 2, "shaded": ["cover.drag_shade"]}, w0)
        door0, win0 = w0["ops"]  # sorted by type: door, window
        with self.subTest(step="small resize keeps every opening where it is in the house"):
            w1 = self._corner_drag([0, 0], [(2, 0)])
            self.assertLessEqual(abs(w1["corner"][0] - 2), 0.51, w1)
            self.assertAlmostEqual(w1["corner"][1], 0, 3, "a sideways corner drag moved y: %r" % w1)
            self.assertIsNone(w1["err"], w1)
            self.assertEqual(w1["saved"], w0["saved"], w1)
            for a, b in zip(w0["ops"], w1["ops"]):
                self.assertAlmostEqual(a["at"], b["at"], 3, "%s moved on its wall: %r" % (a["type"], w1))
            self.browser.execute_script("Store.undo()")
        with self.subTest(step="past the window: it slides onto the wall, shade and all"):
            w2 = self._corner_drag([0, 0], [(10, 0)])
            self.assertLessEqual(abs(w2["corner"][0] - 10), 0.51, w2)
            self.assertAlmostEqual(w2["corner"][1], 0, 3, w2)
            self.assertIsNone(w2["err"], w2)
            self.assertEqual(w2["saved"], w0["saved"], "an opening or its shade was dropped: %r" % w2)
            for o in w2["ops"]:
                self.assertGreaterEqual(o["at"], o["lo"] - 1e-3, w2)
                self.assertLessEqual(o["at"] + o["w"], o["hi"] + 1e-3, w2)
            self.assertAlmostEqual(w2["ops"][1]["at"], w2["corner"][0], 3, "the window wasn't clamped to the wall start: %r" % w2)
            self.assertEqual(w2["ops"][1]["shade"], "cover.drag_shade")
        with self.subTest(step="undo, redo, save and reload"):
            self.browser.execute_script("Store.undo()")
            wu = self.browser.execute_script(self.WALL_JS, [0, 0])
            self.assertEqual(wu["pts"], w0["pts"])
            self.assertEqual([o["at"] for o in wu["ops"]], [o["at"] for o in w0["ops"]])
            self.browser.execute_script("Store.redo()")
            wr = self.browser.execute_script(self.WALL_JS, [0, 0])
            self.assertEqual(wr["ops"], w2["ops"])
            self._settled()
            saved = store.draft().doc
            self.assertEqual(len(saved["openings"]), 2, saved["openings"])
            win = [o for o in saved["openings"] if o["kind"] == "window"][0]
            self.assertEqual(win["device"], shade)
            self.assertIn(shade, [x["id"] for x in saved["devices"] if x["entity_id"] == "cover.drag_shade"])
            self.open_editor(1440, 900)
            self._wait_project()
            wl = self.browser.execute_script(self.WALL_JS, [0, 0])
            self.assertEqual(wl["saved"], w0["saved"])
            for a, b in zip(w2["ops"], wl["ops"]):
                self.assertAlmostEqual(a["at"], b["at"], 3, "reload moved %s: %r vs %r" % (a["type"], w2, wl))
        with self.subTest(step="a wall can't get shorter than its window"):
            w3 = self._corner_drag([10, 0], [(9, 0)])
            self.assertIsNone(w3["err"], w3)
            self.assertEqual(w3["saved"], w0["saved"], w3)
            win = w3["ops"][1]
            self.assertGreaterEqual(win["hi"] - win["lo"], win["w"] - 1e-3, "the wall got shorter than the window: %r" % w3)
            self.assertLessEqual(w3["corner"][0], 17.001, w3)
            self.assertGreaterEqual(w3["corner"][0], 16.4, "the corner stopped too early: %r" % w3)
        with self.subTest(step="the adapter refuses, never drops, an opening off its wall"):
            r = self.browser.execute_script("""
                const out = [];
                for (const spoil of [(o) => { o.at = 400; }, (o) => { o.edge = 17; }]) {
                  const p = JSON.parse(JSON.stringify(Store.S.project));
                  const fl = p.floors.find((f) => (f.openings || []).length);
                  spoil(fl.openings.find((o) => o.type === 'window'));
                  try { const d = BDHAdapter.fromFps(p, API.state.doc); out.push('saved ' + d.openings.length); }
                  catch (e) { out.push(String(e.message || e)); }
                }
                return out;
            """)
            self.assertIn("no longer on its wall", r[0], r)
            self.assertIn("a wall the room no longer has", r[1], r)

    def test_a_drag_across_the_origin_reads_one_frame_per_move(self):
        """Reviewer: with a paint pending, the pointer was read against the
        next frame's projection but the current SVG bounds, so a room
        dragged across x = 0 jumped (-4 ft read as -8). Several pointer
        moves before any paint, then more after one: after each, the room
        is exactly where the pointer put it."""
        self._write_draft(self.drag_doc())
        self.open_editor(1440, 900)
        self._wait_project()
        self.browser.execute_script("Store.select(null)")
        time.sleep(0.2)
        g = self.browser.execute_script(self.GRAB_JS, "room")
        self.browser.set_script_timeout(20)
        r = self.browser.execute_async_script("""
            const [at, px, done] = arguments;
            const room = () => PlanScene.roomPoints(Store.floor().rooms.find((x) => x.name === 'Great room'))[0];
            const fire = (type, x, y) => {
              const el = type === 'pointerdown' ? document.elementFromPoint(x, y) : document.getElementById('canvas');
              el.dispatchEvent(new PointerEvent(type, {pointerId: 1, isPrimary: true, pointerType: 'mouse', bubbles: true,
                clientX: x, clientY: y, button: 0, buttons: type === 'pointerup' ? 0 : 1}));
            };
            const x0 = room()[0], out = [];
            fire('pointerdown', at.x, at.y);
            const step = (k) => { fire('pointermove', at.x - k * px, at.y); out.push([k, room()[0] - x0]); };
            for (let k = 1; k <= 8; k++) step(k);          // no paint in between
            requestAnimationFrame(() => requestAnimationFrame(() => {
              for (let k = 9; k <= 14; k++) step(k);       // after the board grew
              fire('pointerup', at.x - 14 * px, at.y);
              done(out);
            }));
        """, g["at"], g["px"])
        for k, dx in r:
            self.assertLessEqual(abs(dx + k), 0.51, "after %d ft left the room moved %r: %r" % (k, dx, r))

    def test_autosave_waits_for_a_drag_to_finish(self):
        """Reviewer: an autosave queued by an earlier edit fired mid-drag and
        saved positions nobody had let go of. With a save queued, a room
        drag held past the save delay sends nothing until it commits (or
        is cancelled); then the save goes out with the committed
        positions."""
        for finish in ("pointerup", "pointercancel"):
            with self.subTest(finish=finish):
                self._write_draft(self.drag_doc())
                self.open_editor(1440, 900)
                self._wait_project()
                self._settled()
                self.browser.execute_script("Store.select(null)")
                time.sleep(0.2)
                g = self.browser.execute_script(self.GRAB_JS, "room")
                self.browser.set_script_timeout(30)
                r = self.browser.execute_async_script("""
                    const [at, px, finish, done] = arguments;
                    const sleep = (ms) => new Promise((ok) => setTimeout(ok, ms));
                    const f = Store.floor(), great = () => f.rooms.find((x) => x.name === 'Great room');
                    const sent = [], real = API.saveProject;
                    API.saveProject = (p, ...rest) => {
                      const fl = p.floors.find((x) => x.id === f.id), gr = fl.rooms.find((x) => x.name === 'Great room');
                      const den = fl.rooms.find((x) => x.name === 'Den');
                      sent.push({at: performance.now(), great: PlanScene.roomPoints(gr)[0], den: PlanScene.roomPoints(den)[0]});
                      return real.call(API, p, ...rest);
                    };
                    const fire = (type, x, y) => {
                      const el = type === 'pointerdown' ? document.elementFromPoint(x, y) : document.getElementById('canvas');
                      el.dispatchEvent(new PointerEvent(type, {pointerId: 1, isPrimary: true, pointerType: 'mouse', bubbles: true,
                        clientX: x, clientY: y, button: 0, buttons: finish === 'pointerup' && type === 'pointerup' ? 0 : 1}));
                    };
                    (async () => {
                      try {
                        const start = PlanScene.roomPoints(great())[0];
                        // An edit queues a save (600 ms), then a drag starts at once.
                        Store.select('room', f.rooms.find((x) => x.name === 'Den').id);
                        Canvas.nudgePosition(1, 0);
                        Store.select(null);
                        const denAfter = PlanScene.roomPoints(f.rooms.find((x) => x.name === 'Den'))[0];
                        fire('pointerdown', at.x, at.y);
                        for (let k = 1; k <= 6; k++) { fire('pointermove', at.x + k * px / 2, at.y); await sleep(250); }
                        const during = sent.length;
                        fire(finish, at.x + 3 * px, at.y);
                        const end = PlanScene.roomPoints(great())[0];
                        for (let i = 0; i < 50 && sent.length === during; i++) await sleep(100);
                        API.saveProject = real;
                        done({during, sent, start, end, denAfter});
                      } catch (e) { API.saveProject = real; done({error: String(e && e.stack || e)}); }
                    })();
                """, g["at"], g["px"], finish)
                self.assertNotIn("error", r, r.get("error"))
                self.assertEqual(r["during"], 0, "a save went out mid-drag: %r" % r)
                self.assertTrue(r["sent"], "no save after the drag ended: %r" % r)
                last = r["sent"][-1]
                self.assertGreater(r["end"][0] - r["start"][0], 2, r)
                self.assertEqual(last["great"], r["end"], "the save didn't carry the committed room: %r" % r)
                self.assertEqual(last["den"], r["denAfter"], "the earlier edit was lost: %r" % r)
                self._settled()

    def test_the_wall_screen_marker_moves_with_an_off_centre_grab(self):
        """Grabbed near its corner rather than its centre, the wall-screen
        marker moves by exactly the pointer's travel, on one axis at a time."""
        self._write_draft(self.drag_doc())
        self.open_editor(1440, 900)
        self._wait_project()
        for name, legs in (("sideways", [(96, 0)]), ("up-down", [(0, 72)])):
            with self.subTest(path=name):
                self.browser.execute_script("Store.select(null)")
                time.sleep(0.2)
                g0 = self.browser.execute_script(self.GRAB_JS, "wall screen")
                l, t, w, h = g0["wsbox"]
                # Well off the centre, still inside the round 48 px handle.
                at = {"x": l + w / 2 + 14, "y": t + h / 2 + 10}
                self.assertTrue(self.browser.execute_script(
                    "const el = document.elementFromPoint(arguments[0], arguments[1]); return !!(el && el.closest('.xh.ws'))",
                    at["x"], at["y"]), "the off-centre point isn't on the marker: %r" % g0)
                self._drag(at, legs)
                g1 = self.browser.execute_script(self.GRAB_JS, "wall screen")
                ddx = g1["pos"][0][0] - g0["pos"][0][0]
                ddy = g1["pos"][0][1] - g0["pos"][0][1]
                want = (sum(x for x, _ in legs) / g0["px"], sum(y for _, y in legs) / g0["px"])
                msg = "%s: wanted %r, moved %r" % (name, want, (ddx, ddy))
                self.assertLessEqual(abs(ddx - want[0]), 0.6, msg)
                self.assertLessEqual(abs(ddy - want[1]), 0.6, msg)

    def test_fit_at_820_uses_only_the_strip_the_panels_leave(self):
        """Reviewer: at 820 px with the palette and the inspector both open
        the strip between them is about 80 px, and Fit fell back to the
        whole pane, behind both panels. Fit always uses the uncovered
        area, however narrow; with nothing selected the inspector is
        collapsed and the drawing gets the room back."""
        self._write_draft(self.drag_doc())
        self.open_editor(820, 1180)
        self._wait_project()
        shown = "return [...arguments[0]].map((s) => { const el = document.querySelector(s); return !!el && getComputedStyle(el).display !== 'none' && el.getBoundingClientRect().width > 0; })"
        self.browser.execute_script("Store.select(null)")
        time.sleep(0.4)
        self.assertEqual(self.browser.execute_script(shown, [".xinsp"]), [False], "inspector open with nothing selected")
        self._assert_in_view(self.browser.execute_script(self.VIEW_JS, None), label="820, nothing selected")
        self.browser.execute_script(
            "[...document.querySelectorAll('#xrail button')].find((b) => /Furniture/.test(b.textContent)).click();"
            "Store.select('room', Store.floor().rooms.find((r) => r.name === 'Great room').id);")
        time.sleep(0.6)
        self.assertEqual(self.browser.execute_script(shown, [".xpal", ".xinsp"]), [True, True])
        v = self.browser.execute_script(self.VIEW_JS, None)
        self._assert_in_view(v, label="820, both panels, refit on open")
        self.browser.execute_script("Canvas.fit()")
        time.sleep(0.3)
        v = self.browser.execute_script(self.VIEW_JS, None)
        self._assert_in_view(v, label="820, both panels, Fit")
        self.assertLess(v["wrap"][2] - v["wrap"][0], 200, "expected the narrow strip: %r" % v)
        self._shot("b2-f-820-fit-both-panels.png")

    # ---- Review round on b02f15f: openings together, lost pointers, align, big plans ----

    @staticmethod
    def rooms_doc(rooms, pins=(), furniture=(), openings=(), wall_screen=None):
        """A one-floor plan from feet. rooms: (name, x, y, w, h), or (name,
        [corners]) for a polygon; pins:
        (entity, x, y); furniture: (x, y, w, h); openings: (room index,
        'top' | 'bottom' | edge index, where the opening starts along the wall, width, kind, shade
        entity or None)."""
        fl, ft = U(), 12
        doc = {"schema_version": 1,
               "floors": [{"id": fl, "name": "Main floor", "order": 1, "kind": "indoor",
                           "wall_screen": ({"x": wall_screen[0] * ft, "y": wall_screen[1] * ft} if wall_screen else None)}],
               "vertices": [], "edges": [], "rooms": [], "openings": [], "furniture": [], "devices": [], "pins": []}
        tops = []
        for room in rooms:
            if len(room) == 2:
                name, corners = room
            else:
                name, x, y, w, h = room
                corners = ((x, y), (x + w, y), (x + w, y + h), (x, y + h))
            n = len(corners)
            v = [U() for _ in range(n)]
            for vid, (px, py) in zip(v, corners):
                doc["vertices"].append({"id": vid, "floor": fl, "x": round(px * ft), "y": round(py * ft)})
            e = [U() for _ in range(n)]
            for k in range(n):
                doc["edges"].append({"id": e[k], "floor": fl, "v1": v[k], "v2": v[(k + 1) % n], "kind": "wall"})
            rid = U()
            doc["rooms"].append({"id": rid, "floor": fl, "name": name, "outdoor": False,
                                 "loop": [{"edge": x_, "reversed": False} for x_ in e]})
            tops.append((rid, e))
        dev = lambda ent, kind: {"id": U(), "entity_id": ent, "label": ent.split(".")[1], "icon": "ceiling" if kind == "light" else None,
                                 "kind": kind, "floor": fl, "counts_as": "inside", "in_floor_off": kind == "light",
                                 "hidden": False, "in_more_controls": False}
        for ent, x, y in pins:
            d = dev(ent, "light")
            doc["devices"].append(d)
            doc["pins"].append({"id": U(), "device": d["id"], "floor": fl, "x": round(x * ft), "y": round(y * ft)})
        for x, y, w, h in furniture:
            doc["furniture"].append({"id": U(), "floor": fl, "kind": "sofa", "x": round(x * ft), "y": round(y * ft), "w": round(w * ft), "h": round(h * ft),
                                     "rotation": 0, "mirror": False})
        for ri, wall, off, w, kind, shade in openings:
            rid, e = tops[ri]
            device = None
            if shade:
                d = dev(shade, "shade")
                doc["devices"].append(d)
                device = d["id"]
            doc["openings"].append({"id": U(), "edge": e[wall if isinstance(wall, int) else (0 if wall == "top" else 2)], "offset": round((off + w / 2) * ft), "width": round(w * ft),
                                    "kind": kind, "hinge": "start", "swing": "left",
                                    "opens_into": rid if kind == "door" else None, "device": device})
        return doc

    OPS_JS = """
        const f = Store.floor(), r = f.rooms.find((x) => x.name === arguments[0]);
        const pts = PlanScene.roomPoints(r), edges = PlanScene.roomEdges(r);
        const ops = (f.openings || []).filter((o) => o.room === r.id).map((o) => {
          const e = (o.edge !== undefined && o.edge !== null) ? edges.find((x) => x.index === o.edge) : edges.find((x) => x.wall === o.wall);
          return {id: o.id, type: o.type, at: o.at, w: o.w, edge: e ? e.index : null, lo: e ? e.lo : null, hi: e ? e.hi : null,
                  shade: o.bdh && o.bdh.shade ? o.bdh.shade.entity_id : null};
        });
        let saved = null, err = null;
        try {
          const d = BDHAdapter.fromFps(JSON.parse(JSON.stringify(Store.S.project)), API.state.doc);
          saved = {openings: d.openings.length, shaded: d.openings.filter((o) => o.device).map((o) => {
            const dev = d.devices.find((x) => x.id === o.device); return dev ? dev.entity_id : null; }).sort()};
        } catch (e) { err = String(e.message || e); }
        return {pts, bbox: PlanScene.roomBBox(r), ops, saved, err, undo: Store.S.undoStack.length};
    """

    def _ops_ok(self, w, w0, label):
        """Every opening is on its wall, openings on one wall keep their
        order and gaps or at least never overlap, nothing was dropped."""
        msg = "%s: %r" % (label, w)
        self.assertIsNone(w["err"], msg)
        self.assertEqual(w["saved"], w0["saved"], "an opening or its shade was dropped: " + msg)
        for o in w["ops"]:
            self.assertGreaterEqual(o["at"], o["lo"] - 1e-3, "off its wall: " + msg)
            self.assertLessEqual(o["at"] + o["w"], o["hi"] + 1e-3, "off its wall: " + msg)
        by_edge = {}
        for o in w["ops"]:
            by_edge.setdefault(o["edge"], []).append(o)
        for edge, ops in by_edge.items():
            ops.sort(key=lambda o: o["at"])
            for a, b in zip(ops, ops[1:]):
                self.assertLessEqual(a["at"] + a["w"], b["at"] + 1e-3, "openings overlap: " + msg)
        order0 = [o["id"] for o in sorted(w0["ops"], key=lambda o: (o["edge"], o["at"]))]
        order1 = [o["id"] for o in sorted(w["ops"], key=lambda o: (o["edge"], o["at"]))]
        self.assertEqual(order0, order1, "openings changed order: " + msg)

    def _corner_handle(self, room, index):
        self.browser.execute_script(
            "Store.select('room', Store.floor().rooms.find((r) => r.name === arguments[0]).id)", room)
        time.sleep(0.3)
        h = self.browser.execute_script(self.HANDLE_JS, index)
        self.assertTrue(h and h["ok"], "can't grab the corner handle: %r" % h)
        return h

    def _jump(self, at, to):
        """Press at `at`, one single fast move to `to`, let go."""
        self._mouse("mouseMoved", at["x"], at["y"], 0)
        self._mouse("mousePressed", at["x"], at["y"])
        self._mouse("mouseMoved", to[0], to[1])
        self._mouse("mouseReleased", to[0], to[1], 0)
        time.sleep(0.3)

    def test_a_corner_resize_moves_a_wall_s_openings_together(self):
        """Reviewer: two 3 ft openings at 2 and 7 ft both landed on 10 ft
        when the wall's left end moved to 10 ft, and a fast move past the
        opposite corner got past the stop. The openings on a wall move as a
        block, in order with their gaps; the resize stops where the block
        no longer fits; the corner never crosses the anchor corner; the
        shade stays bound; undo puts it all back."""
        doc = self.rooms_doc([("Great room", 0, 0, 20, 15)],
                             openings=[(0, "top", 2, 3, "window", "cover.drag_shade"),
                                       (0, "top", 7, 3, "window", None),
                                       (0, "bottom", 8, 3, "door", None)])
        self._write_draft(doc)
        self.open_editor(1440, 900)
        self._wait_project()
        w0 = self.browser.execute_script(self.OPS_JS, "Great room")
        self.assertEqual(w0["saved"], {"openings": 3, "shaded": ["cover.drag_shade"]}, w0)
        nw = min(range(4), key=lambda i: sum(w0["pts"][i]))
        top0 = sorted([o for o in w0["ops"] if o["type"] == "window"], key=lambda o: o["at"])
        self.assertEqual([o["at"] for o in top0], [2, 7], w0)
        undo0 = w0["undo"]
        with self.subTest(step="left end to 10 ft: the block slides, gaps kept"):
            h = self._corner_handle("Great room", nw)
            self._drag(h["at"], [(10 * h["px"], 0)])
            w1 = self.browser.execute_script(self.OPS_JS, "Great room")
            self._ops_ok(w1, w0, "to 10 ft")
            self.assertLessEqual(abs(w1["bbox"][0] - 10), 0.51, w1)
            top = sorted([o for o in w1["ops"] if o["type"] == "window"], key=lambda o: o["at"])
            self.assertAlmostEqual(top[0]["at"], w1["bbox"][0], 3, "the block isn't at the wall's new start: %r" % w1)
            self.assertAlmostEqual(top[1]["at"] - top[0]["at"], 5, 3, "the gap changed: %r" % w1)
            self.assertEqual(top[0]["shade"], "cover.drag_shade", w1)
            self.assertEqual(w1["undo"], undo0 + 1, "one corner drag, one undo step: %r" % w1)
            self.browser.execute_script("Store.undo()")
            wu = self.browser.execute_script(self.OPS_JS, "Great room")
            self.assertEqual((wu["pts"], wu["ops"]), (w0["pts"], w0["ops"]), "undo didn't put it back")
        with self.subTest(step="the resize stops where the block no longer fits"):
            h = self._corner_handle("Great room", nw)
            self._drag(h["at"], [(15 * h["px"], 0)])
            w2 = self.browser.execute_script(self.OPS_JS, "Great room")
            self._ops_ok(w2, w0, "to 15 ft")
            self.assertLessEqual(w2["bbox"][0], 12.001, "the wall got shorter than its 8 ft of openings: %r" % w2)
            self.assertGreaterEqual(w2["bbox"][0], 11.4, "the corner stopped too early: %r" % w2)
            self.browser.execute_script("Store.undo()")
        # Zoomed out, so one move can land well past the anchor corner and
        # still be inside the window.
        self.browser.execute_script("Canvas.zoomTo(0.4)")
        time.sleep(0.4)
        for name, to in (("past the anchor sideways", (25, 0)), ("past the anchor on both axes", (26, 21)),
                         ("far past the anchor", (40, 30))):
            with self.subTest(step="one fast move " + name):
                h = self._corner_handle("Great room", nw)
                tx, ty = h["at"]["x"] + to[0] * h["px"], h["at"]["y"] + to[1] * h["px"]
                self.assertLess(tx, 1430, "zoom out further: %r" % h)
                self.assertLess(ty, 890, "zoom out further: %r" % h)
                self._jump(h["at"], (h["at"]["x"] + to[0] * h["px"], h["at"]["y"] + to[1] * h["px"]))
                w3 = self.browser.execute_script(self.OPS_JS, "Great room")
                self._ops_ok(w3, w0, name)
                x, y, bw, bh = w3["bbox"]
                self.assertAlmostEqual(x + bw, 20, 3, "the anchor corner moved: %r" % w3)
                self.assertAlmostEqual(y + bh, 15, 3, "the anchor corner moved: %r" % w3)
                self.assertGreaterEqual(bw, 8 - 1e-3, "past the stop: %r" % w3)
                self.assertLessEqual(x, 12.001, "past the stop: %r" % w3)
                self.assertGreater(bh, 0.4, w3)
                self.browser.execute_script("Store.undo()")
                wu = self.browser.execute_script(self.OPS_JS, "Great room")
                self.assertEqual((wu["pts"], wu["ops"]), (w0["pts"], w0["ops"]), "undo didn't put it back: " + name)

    SAVES_JS = """
        window.__saves = [];
        if (!window.__realSave) window.__realSave = API.saveProject;
        API.saveProject = (p, ...rest) => { window.__saves.push(JSON.parse(JSON.stringify(p))); return window.__realSave.call(API, p, ...rest); };
    """

    def _state(self, room="Great room"):
        return self.browser.execute_script("""
            const f = Store.floor(), r = f.rooms.find((x) => x.name === arguments[0]);
            const last = (window.__saves || []).slice(-1)[0];
            const sv = last ? last.floors.find((x) => x.id === f.id) : null;
            return {room: PlanScene.roomPoints(r)[0], ws: (f.bdh && f.bdh.wall_screen || []).slice(),
                    busy: Canvas.busy(), undo: Store.S.undoStack.length,
                    label: (Store.S.undoStack.slice(-1)[0] || {}).label || null,
                    saves: (window.__saves || []).length,
                    savedRoom: sv ? PlanScene.roomPoints(sv.rooms.find((x) => x.name === arguments[0]))[0] : null,
                    savedWs: sv && sv.bdh && sv.bdh.wall_screen ? sv.bdh.wall_screen.slice() : null};
        """, room)

    def _wait_saved(self, s0):
        from selenium.webdriver.support.ui import WebDriverWait
        WebDriverWait(self.browser, 10).until(lambda br: self._state()["saves"] > s0["saves"] and not self._state()["busy"])
        return self._state()

    def test_a_drag_that_loses_its_pointer_commits_before_autosave(self):
        """Reviewer: a handle rebuilt by a scroll mid-drag never heard its
        pointerup, so autosave stayed held; and the canvas's stale-pointer
        recovery dropped a room drag without an undo step, so the next save
        carried a move nobody could undo. However a drag loses its pointer,
        it ends as one undo step, then autosave runs with that state."""
        self._write_draft(self.drag_doc())
        self.open_editor(1440, 900)
        self._wait_project()
        self._settled()
        with self.subTest(case="wall-screen marker rebuilt by a scroll mid-drag"):
            self.browser.execute_script("Store.select(null)")
            time.sleep(0.2)
            self.browser.execute_script(self.SAVES_JS)
            s0 = self._state()
            g = self.browser.execute_script(self.GRAB_JS, "wall screen")
            x, y = g["at"]["x"], g["at"]["y"]
            self._mouse("mouseMoved", x, y, 0)
            self._mouse("mousePressed", x, y)
            for k in range(1, 6):
                self._mouse("mouseMoved", x + 8 * k, y)
            old = self.browser.execute_script(
                "window.__oldWs = document.querySelector('.xh.ws'); document.getElementById('canvasScroll').scrollTop += 24;"
                "return !!window.__oldWs")
            self.assertTrue(old)
            time.sleep(0.5)
            self.assertTrue(self.browser.execute_script(
                "return !window.__oldWs.isConnected && !!document.querySelector('.xh.ws')"), "the handle wasn't rebuilt")
            for k in range(6, 12):
                self._mouse("mouseMoved", x + 8 * k, y)
            mid = self._state()
            self._mouse("mouseReleased", x + 88, y, 0)
            s1 = self._wait_saved(s0)
            self.assertFalse(s1["busy"], s1)
            self.assertEqual(s1["undo"], s0["undo"] + 1, "%r -> %r" % (s0, s1))
            self.assertEqual(s1["label"], "move wall screen", s1)
            self.assertGreater(mid["ws"][0], s0["ws"][0] + 1, "the marker stopped following after the rebuild: %r" % mid)
            self.assertEqual(s1["savedWs"], s1["ws"], s1)
            self.browser.execute_script("Store.undo()")
            self.assertEqual(self._state()["ws"], s0["ws"], "undo didn't put the marker back")
            self._settled()
        with self.subTest(case="canvas drag whose capture is lost, let go off the canvas"):
            self.browser.execute_script("Store.select(null)")
            time.sleep(0.2)
            self.browser.execute_script(self.SAVES_JS)
            s0 = self._state()
            g = self.browser.execute_script(self.GRAB_JS, "room")
            x, y = g["at"]["x"], g["at"]["y"]
            self._mouse("mouseMoved", x, y, 0)
            self._mouse("mousePressed", x, y)
            for k in range(1, 9):
                self._mouse("mouseMoved", x + 12 * k, y)
            self.browser.execute_script("document.getElementById('canvas').releasePointerCapture(1)")
            self._mouse("mouseMoved", x + 100, y)
            # Let go over the top bar, which the canvas never hears.
            self._mouse("mouseMoved", x + 100, 20)
            self._mouse("mouseReleased", x + 100, 20, 0)
            s1 = self._wait_saved(s0)
            self.assertEqual(s1["undo"], s0["undo"] + 1, "%r -> %r" % (s0, s1))
            self.assertEqual(s1["label"], "move room", s1)
            self.assertGreater(s1["room"][0] - s0["room"][0], 1, s1)
            self.assertEqual(s1["savedRoom"], s1["room"], s1)
            self.browser.execute_script("Store.undo()")
            self.assertEqual(self._state()["room"], s0["room"], "undo didn't put the room back")
            self._settled()
        with self.subTest(case="canvas drag whose pointerup went elsewhere (stale pointer)"):
            self.browser.execute_script("Store.select(null)")
            time.sleep(0.2)
            self.browser.execute_script(self.SAVES_JS)
            s0 = self._state()
            g = self.browser.execute_script(self.GRAB_JS, "room")
            self.browser.execute_script("""
                const [at, px] = arguments;
                const fire = (type, id, x, y, el) => (el || document.getElementById('canvas')).dispatchEvent(new PointerEvent(type,
                  {pointerId: id, isPrimary: true, pointerType: 'mouse', bubbles: true, clientX: x, clientY: y, button: 0, buttons: type === 'pointerup' ? 0 : 1}));
                fire('pointerdown', 7, at.x, at.y, document.elementFromPoint(at.x, at.y));
                for (let k = 1; k <= 8; k++) fire('pointermove', 7, at.x + k * px / 2, at.y);
                // Pointer 7 never comes up here. A new press starts.
                const o = Canvas.screenOf(-20, -20);
                fire('pointerdown', 8, o.x, o.y);
                fire('pointerup', 8, o.x, o.y);
            """, g["at"], g["px"])
            s1 = self._wait_saved(s0)
            self.assertEqual(s1["undo"], s0["undo"] + 1, "the move has no undo step: %r -> %r" % (s0, s1))
            self.assertEqual(s1["label"], "move room", s1)
            self.assertGreater(s1["room"][0] - s0["room"][0], 1, s1)
            self.assertEqual(s1["savedRoom"], s1["room"], s1)
            self.browser.execute_script("Store.undo()")
            self.assertEqual(self._state()["room"], s0["room"], "undo didn't put the room back")
        self.browser.execute_script("if (window.__realSave) API.saveProject = window.__realSave")

    ALIGN_JS = """
        const f = Store.floor(), out = {};
        for (const r of f.rooms) {
          const b = PlanScene.roomBBox(r);
          out[r.name] = {c: [b[0] + b[2] / 2, b[1] + b[3] / 2], x0: b[0], id: r.id};
        }
        out.items = Object.fromEntries(f.items.map((i) => [i.entity || ('f' + i.at[0].toFixed(2)), i.at.slice()]));
        out.ids = f.items.map((i) => i.id);
        return out;
    """

    def test_align_moves_each_room_s_contents_once(self):
        """Reviewer: centring three separate rooms moved one room's centre to
        19.67 ft but its centred pin to 24.33 ft: the pin was carried into
        a room that had not moved yet, and carried again by it. Each pin and
        piece of furniture moves once, with the room it was in before
        anything moved. (This fork has no distribute; align is the only
        many-room move that goes room by room.)"""
        doc = self.rooms_doc([("A", 0, 0, 4, 6), ("B", 6, 0, 8, 6), ("C", 20, 0, 10, 6)],
                             pins=[("light.a", 2, 3), ("light.b", 10, 3), ("light.c", 25, 3)],
                             furniture=[(1, 0.5, 2, 2)])
        self._write_draft(doc)
        self.open_editor(1440, 900)
        self._wait_project()
        for mode in ("centerX", "left", "right"):
            with self.subTest(mode=mode):
                a0 = self.browser.execute_script(self.ALIGN_JS)
                self.browser.execute_script(
                    "Store.setMulti(['A', 'B', 'C'].map((n) => ({kind: 'room', id: Store.floor().rooms.find((r) => r.name === n).id})));"
                    "Canvas.alignMulti(arguments[0]);", mode)
                a1 = self.browser.execute_script(self.ALIGN_JS)
                for room, pin in (("A", "light.a"), ("B", "light.b"), ("C", "light.c")):
                    dx = a1[room]["c"][0] - a0[room]["c"][0]
                    self.assertAlmostEqual(a1["items"][pin][0] - a0["items"][pin][0], dx, 3,
                                           "%s: %s moved %r, its room %r: %r -> %r" % (mode, pin, a1["items"][pin][0] - a0["items"][pin][0], dx, a0, a1))
                    self.assertAlmostEqual(a1["items"][pin][1], a0["items"][pin][1], 3)
                fk0 = [k for k in a0["items"] if k.startswith("f")][0]
                fk1 = [k for k in a1["items"] if k.startswith("f")][0]
                self.assertAlmostEqual(a1["items"][fk1][0] - a0["items"][fk0][0], a1["A"]["c"][0] - a0["A"]["c"][0], 3,
                                       "%s: the furniture in A: %r -> %r" % (mode, a0, a1))
                self.browser.execute_script("Store.undo(); Store.setMulti([])")
                self.assertEqual(self.browser.execute_script(self.ALIGN_JS), a0, "undo didn't put it back")

    def test_fit_at_768_frames_a_100_ft_floor_in_the_strip(self):
        """Reviewer: at 768 px with both panels open about 28 px is left, and
        a 100 ft floor still drew 44 px wide at Fit's 2 % floor, behind the
        panels. Fit reaches whatever zoom the strip needs."""
        doc = self.rooms_doc([("Hall", 0, 0, 100, 40), ("Den", 60, 40, 40, 20)], pins=[("light.hall", 50, 20)])
        self._write_draft(doc)
        self.open_editor(768, 1024)
        self._wait_project()
        self._assert_in_view(self.browser.execute_script(self.VIEW_JS, None), label="768, nothing selected")
        shown = "return [...arguments[0]].map((s) => { const el = document.querySelector(s); return !!el && getComputedStyle(el).display !== 'none' && el.getBoundingClientRect().width > 0; })"
        self.browser.execute_script(
            "[...document.querySelectorAll('#xrail button')].find((b) => /Furniture/.test(b.textContent)).click();"
            "Store.select('room', Store.floor().rooms.find((r) => r.name === 'Hall').id);")
        time.sleep(0.6)
        self.assertEqual(self.browser.execute_script(shown, [".xpal", ".xinsp"]), [True, True])
        for how in ("refit on open", "Fit"):
            if how == "Fit":
                self.browser.execute_script("Canvas.fit()")
                time.sleep(0.3)
            v = self.browser.execute_script(self.VIEW_JS, None)
            self.assertLess(v["wrap"][2] - v["wrap"][0], 60, "expected the very narrow strip: %r" % v)
            self._assert_in_view(v, label="768, both panels, " + how)
        self._shot("b2-g-768-fit-100ft-both-panels.png")

    # ---- Review round on f8ddde5 ----

    def test_a_polygon_wall_that_turns_keeps_its_openings_apart(self):
        """Reviewer: reshaping a polygon projected each opening on its own
        onto the turned wall, which shrank the gaps (5 ft apart became 0.82
        ft) and the openings could overlap. One reference point is
        projected; the others keep their distance from it along the wall."""
        corners = [(0, 0), (20, 0), (20, 15), (5, 15), (0, 10)]
        doc = self.rooms_doc([("Studio", corners)],
                             openings=[(0, 0, 2, 3, "window", "cover.drag_shade"),
                                       (0, 0, 7, 3, "window", None)])
        self._write_draft(doc)
        self.open_editor(1440, 900)
        self._wait_project()
        w0 = self.browser.execute_script(self.OPS_JS, "Studio")
        self.assertEqual(w0["saved"], {"openings": 2, "shaded": ["cover.drag_shade"]}, w0)
        gap0 = abs(w0["ops"][1]["at"] - w0["ops"][0]["at"])
        self.assertAlmostEqual(gap0, 5, 3, w0)
        ix = [i for i, p in enumerate(w0["pts"]) if abs(p[0] - 20) < 1e-6 and abs(p[1]) < 1e-6]
        self.assertEqual(len(ix), 1, w0)
        for down in (10, 20):
            with self.subTest(turn="(20, 0) down %d ft" % down):
                h = self._corner_handle("Studio", ix[0])
                self._drag(h["at"], [(0, down * h["px"])])
                w1 = self.browser.execute_script(self.OPS_JS, "Studio")
                self.assertTrue(any(abs(p[0] - 20) < 0.3 and abs(p[1] - down) < 0.3 for p in w1["pts"]),
                                "the corner didn't move: %r" % w1)
                self._ops_ok(w1, w0, "turned %d ft" % down)
                ops = sorted(w1["ops"], key=lambda o: o["at"])
                self.assertAlmostEqual(ops[1]["at"] - ops[0]["at"], gap0, 3,
                                       "the gap along the turned wall changed: %r" % w1)
                self.assertEqual(w1["undo"], w0["undo"] + 1, w1)
                self.browser.execute_script("Store.undo()")
                wu = self.browser.execute_script(self.OPS_JS, "Studio")
                self.assertEqual((wu["pts"], wu["ops"]), (w0["pts"], w0["ops"]), "undo didn't put it back")

    def two_floor_doc(self):
        a = self.rooms_doc([("Great room", 0, 0, 20, 15)], wall_screen=(5, 5))
        b = self.rooms_doc([("Loft", 40, 0, 30, 20)], wall_screen=(60, 10))
        b["floors"][0].update({"name": "Upper floor", "order": 2})
        for k in ("floors", "vertices", "edges", "rooms"):
            a[k] = a[k] + b[k]
        return a

    FLOORS_JS = """
        const P = Store.S.project, last = (window.__saves || []).slice(-1)[0];
        const per = (proj) => Object.fromEntries(proj.floors.map((f) => [f.name, {
            ws: f.bdh && f.bdh.wall_screen ? f.bdh.wall_screen.slice() : null,
            room: f.rooms.length ? PlanScene.roomPoints(f.rooms[0])[0] : null}]));
        return {floors: per(P), active: Store.floor().name, busy: Canvas.busy(), undo: Store.S.undoStack.length,
                label: (Store.S.undoStack.slice(-1)[0] || {}).label || null,
                saves: (window.__saves || []).length, saved: last ? per(last) : null};
    """
    TAB_JS = """
        const b = [...document.querySelectorAll('#xfloors button')].find((x) => x.textContent.trim() === arguments[0]);
        if (!b) return null;
        if (arguments[1]) { b.click(); return true; }
        const r = b.getBoundingClientRect(); return {x: r.left + r.width / 2, y: r.top + r.height / 2};
    """

    def _touch(self, kind, points):
        self.browser.execute_cdp_cmd("Input.dispatchTouchEvent", {
            "type": kind, "touchPoints": [{"x": x, "y": y, "id": i} for i, (x, y) in points]})

    def _floors_saved(self, s0):
        from selenium.webdriver.support.ui import WebDriverWait
        WebDriverWait(self.browser, 10).until(
            lambda br: (lambda s: s["saves"] > s0["saves"] and not s["busy"])(br.execute_script(self.FLOORS_JS)))
        return self.browser.execute_script(self.FLOORS_JS)

    def test_a_drag_spanning_a_floor_switch_stays_on_its_floor(self):
        """Reviewer: a wall-screen drag that went on through a floor switch
        kept writing to the old floor through the new floor's projection;
        the last position seen on floor A, [7, 5], was committed as [38, 5].
        A drag is committed where it was last drawn, on its own floor,
        before the floor changes; nothing after that moves anything. The
        same holds for a room drag on the canvas."""
        self._write_draft(self.two_floor_doc())
        self.open_editor(1440, 900)
        self._wait_project()
        self._settled()
        with self.subTest(case="touch drag on the wall-screen marker, second finger on a floor tab"):
            self.browser.execute_script("Store.select(null)")
            time.sleep(0.3)
            self.browser.execute_script(self.SAVES_JS)
            s0 = self.browser.execute_script(self.FLOORS_JS)
            self.assertEqual(s0["active"], "Main floor", s0)
            g = self.browser.execute_script(self.GRAB_JS, "wall screen")
            x, y = g["at"]["x"], g["at"]["y"]
            self._touch("touchStart", [(1, (x, y))])
            for k in range(1, 7):
                self._touch("touchMove", [(1, (x + 8 * k, y))])
            time.sleep(0.2)
            seen = self.browser.execute_script(self.FLOORS_JS)["floors"]["Main floor"]["ws"]
            self.assertNotEqual(seen, s0["floors"]["Main floor"]["ws"], "the marker didn't follow the finger")
            fx = x + 48
            tab = self.browser.execute_script(self.TAB_JS, "Upper floor", False)
            self.assertTrue(tab, "no floor tab")
            self._touch("touchStart", [(1, (fx, y)), (2, (tab["x"], tab["y"]))])
            self._touch("touchMove", [(1, (fx, y))])
            time.sleep(0.3)
            if self.browser.execute_script(self.FLOORS_JS)["active"] != "Upper floor":
                # Chrome doesn't make a click of a second finger's tap; the
                # tab's own click is what that tap would have done.
                self.browser.execute_script(self.TAB_JS, "Upper floor", True)
            time.sleep(0.3)
            self.assertEqual(self.browser.execute_script(self.FLOORS_JS)["active"], "Upper floor")
            for k in range(1, 6):
                self._touch("touchMove", [(1, (fx + 10 * k, y + 6 * k))])
            self._touch("touchEnd", [])
            s1 = self._floors_saved(s0)
            self.assertEqual(s1["floors"]["Main floor"]["ws"], seen, "committed somewhere other than where it was last drawn: %r" % s1)
            self.assertEqual(s1["floors"]["Upper floor"], s0["floors"]["Upper floor"], "the other floor changed: %r" % s1)
            self.assertEqual(s1["undo"], s0["undo"] + 1, "%r -> %r" % (s0, s1))
            self.assertEqual(s1["label"], "move wall screen", s1)
            self.assertEqual(s1["saved"]["Main floor"]["ws"], seen, s1)
            self.browser.execute_script("Store.undo()")
            self.assertEqual(self.browser.execute_script(self.FLOORS_JS)["floors"], s0["floors"], "undo didn't put it back")
            self.browser.execute_script(self.TAB_JS, "Main floor", True)
            time.sleep(0.4)
            self._settled()
        with self.subTest(case="mouse drag of a room, floor switched mid-drag"):
            if self.browser.execute_script(self.FLOORS_JS)["active"] != "Main floor":
                self.browser.execute_script(self.TAB_JS, "Main floor", True)
                time.sleep(0.4)
            self.browser.execute_script("Store.select(null)")
            time.sleep(0.3)
            self.browser.execute_script(self.SAVES_JS)
            s0 = self.browser.execute_script(self.FLOORS_JS)
            self.assertEqual(s0["active"], "Main floor", s0)
            g = self.browser.execute_script(self.GRAB_JS, "room")
            x, y = g["at"]["x"], g["at"]["y"]
            self._mouse("mouseMoved", x, y, 0)
            self._mouse("mousePressed", x, y)
            for k in range(1, 9):
                self._mouse("mouseMoved", x + 12 * k, y)
            time.sleep(0.2)
            seen = self.browser.execute_script(self.FLOORS_JS)["floors"]["Main floor"]["room"]
            self.assertNotEqual(seen, s0["floors"]["Main floor"]["room"], "the room didn't follow")
            self.browser.execute_script(self.TAB_JS, "Upper floor", True)
            time.sleep(0.3)
            for k in range(1, 6):
                self._mouse("mouseMoved", x + 96 + 10 * k, y + 8 * k)
            self._mouse("mouseReleased", x + 146, y + 40, 0)
            s1 = self._floors_saved(s0)
            self.assertEqual(s1["active"], "Upper floor", s1)
            self.assertEqual(s1["floors"]["Main floor"]["room"], seen, "committed somewhere other than where it was last drawn: %r" % s1)
            self.assertEqual(s1["floors"]["Upper floor"], s0["floors"]["Upper floor"], "the other floor changed: %r" % s1)
            self.assertEqual(s1["undo"], s0["undo"] + 1, "%r -> %r" % (s0, s1))
            self.assertEqual(s1["label"], "move room", s1)
            self.assertEqual(s1["saved"]["Main floor"]["room"], seen, s1)
            self.browser.execute_script("Store.undo()")
            self.assertEqual(self.browser.execute_script(self.FLOORS_JS)["floors"], s0["floors"], "undo didn't put it back")

    # ---- 2.7.0b3 (issue #24, items 31-35) ----

    BOARD_JS = """
        // What is drawn on the floor, in feet, the way the editor counts it
        // (rooms, pins, furniture, the wall screen, the trace photo), or the
        // 40 x 30 ft patch at the origin on an empty floor.
        const f = Store.floor(), xs = [], ys = [];
        for (const r of f.rooms || []) for (const p of PlanScene.roomPoints(r)) { xs.push(p[0]); ys.push(p[1]); }
        for (const it of f.items || []) if (it.at) {
          xs.push(it.at[0]); ys.push(it.at[1]);
          if (it.kind === 'furniture' && it.props && it.props.w && it.props.h) { xs.push(it.at[0] + it.props.w); ys.push(it.at[1] + it.props.h); }
        }
        const fb = f.bdh || {};
        if (Array.isArray(fb.wall_screen)) { xs.push(fb.wall_screen[0]); ys.push(fb.wall_screen[1]); }
        if (fb.background && fb.background.w) { const g = fb.background; xs.push(g.x, g.x + g.w); ys.push(g.y, g.y + g.h); }
        const box = xs.length ? [Math.min(...xs), Math.min(...ys), Math.max(...xs), Math.max(...ys)] : [0, 0, 40, 30];
        const wrap = document.getElementById('canvasScroll'), wr = wrap.getBoundingClientRect();
        const a = Canvas.screenOf(box[0], box[1]), c = Canvas.screenOf(box[2], box[3]);
        // The content's place in the scroller's whole scrollable area.
        const left = a.x - wr.left - wrap.clientLeft + wrap.scrollLeft, top = a.y - wr.top - wrap.clientTop + wrap.scrollTop;
        const w = c.x - a.x, h = c.y - a.y;
        const svg = document.getElementById('canvas').getBoundingClientRect();
        let grid = null;
        for (const g of document.querySelectorAll('[id^="fps-grid"]')) {
          if (!g.querySelector('line')) continue;
          const r = g.getBoundingClientRect();
          grid = grid ? [Math.min(grid[0], r.left), Math.min(grid[1], r.top), Math.max(grid[2], r.right), Math.max(grid[3], r.bottom)]
                      : [r.left, r.top, r.right, r.bottom];
        }
        const sx = wrap.scrollWidth - wrap.clientWidth, sy = wrap.scrollHeight - wrap.clientHeight;
        return {box, margins: {left, right: wrap.scrollWidth - left - w, top, bottom: wrap.scrollHeight - top - h},
                ratio: [sx > 0 ? wrap.scrollLeft / sx : null, sy > 0 ? wrap.scrollTop / sy : null],
                scroll: [wrap.scrollWidth, wrap.scrollHeight, wrap.clientWidth, wrap.clientHeight],
                board: [svg.left, svg.top, svg.right, svg.bottom], grid, zoom: Store.S.view.zoom};
    """

    def _assert_board(self, b, fitted, label):
        msg = "%s: %r" % (label, b)
        m = b["margins"]
        for one, other in (("left", "right"), ("top", "bottom")):
            self.assertGreater(m[one], 50, "no margin to scroll into: " + msg)
            self.assertLessEqual(abs(m[one] - m[other]), 0.05 * max(m[one], m[other]) + 4,
                                 "%s and %s margins differ: %s" % (one, other, msg))
        # The grid runs to every edge of the board.
        self.assertIsNotNone(b["grid"], "no grid: " + msg)
        gl, gt, gr, gb = b["grid"]
        bl, bt, br, bb = b["board"]
        self.assertLessEqual(gl, bl + 1, "the grid stops short of the board's left edge: " + msg)
        self.assertLessEqual(gt, bt + 1, "the grid stops short of the board's top edge: " + msg)
        self.assertGreaterEqual(gr, br - 1, "the grid stops short of the board's right edge: " + msg)
        self.assertGreaterEqual(gb, bb - 1, "the grid stops short of the board's bottom edge: " + msg)
        if fitted:
            for r in b["ratio"]:
                self.assertIsNotNone(r, "nothing to scroll: " + msg)
                self.assertTrue(0.3 <= r <= 0.7, "the scrollbars aren't near the middle at Fit: " + msg)

    def test_the_board_has_even_margins_and_grid_all_round(self):
        """Stefan: the scrollbars were weird and the grid was still off to
        the bottom right. The board is what is drawn (or an empty floor's
        patch) with the same margin on every side and the grid across all
        of it; at Fit the scrollbars sit near the middle. Also after a room
        is dragged past the origin."""
        for w, h in self.VIEW_SIZES:
            with self.subTest(width=w, case="new plan"):
                self._empty_plan()
                self.open_editor(w, h)
                self._wait_project()
                self.browser.execute_script(
                    "[...document.querySelectorAll('#bdhStart button')].find((b) => /Create floor/.test(b.textContent)).click()")
                time.sleep(0.6)
                b = self.browser.execute_script(self.BOARD_JS)
                self._assert_board(b, True, "new plan at %d" % w)
                if w == 1440:
                    self._shot("b3-1440-new-plan-scrollbars.png")
            with self.subTest(width=w, case="rooms, then one dragged past the origin"):
                self._write_draft(self.drag_doc())
                self.open_editor(w, h)
                self._wait_project()
                self._assert_board(self.browser.execute_script(self.BOARD_JS), True, "rooms at %d" % w)
                self.browser.execute_script("Store.select(null)")
                time.sleep(0.2)
                g = self.browser.execute_script(self.GRAB_JS, "room")
                self.assertIsNotNone(g["at"], g)
                self._drag(g["at"], [(-9 * g["px"], -7 * g["px"])])
                time.sleep(0.4)
                b = self.browser.execute_script(self.BOARD_JS)
                self.assertLess(b["box"][0], -5, "the room didn't go past the origin: %r" % b)
                self.assertLess(b["box"][1], -3, "the room didn't go past the origin: %r" % b)
                self._assert_board(b, False, "after the drag at %d" % w)
                if w == 1440:
                    self._shot("b3-1440-board-after-drag-past-origin.png")

    def _corner_targets(self, room, index, targets, label):
        """Drag corner `index` of `room` by each (dx, dy) ft, in 4 px steps
        along a straight line; the corner lands at its start plus the
        target, on both axes. Undo after each."""
        w0 = self.browser.execute_script(self.OPS_JS, room)
        start = w0["pts"][index]
        for dx, dy in targets:
            with self.subTest(shape=label, target=(dx, dy)):
                h = self._corner_handle(room, index)
                self._drag(h["at"], [(dx * h["px"], dy * h["px"])])
                w1 = self.browser.execute_script(self.OPS_JS, room)
                want = [start[0] + dx, start[1] + dy]
                msg = "%s: corner %r by %r: %r" % (label, start, (dx, dy), w1["pts"])
                try:
                    self.assertEqual(w1["undo"], w0["undo"] + 1, msg)
                    got = min(w1["pts"], key=lambda p: (p[0] - want[0]) ** 2 + (p[1] - want[1]) ** 2)
                    self.assertLessEqual(abs(got[0] - want[0]), 0.26, msg)
                    self.assertLessEqual(abs(got[1] - want[1]), 0.26, msg)
                    yield w1
                finally:
                    if w1["undo"] > w0["undo"]:
                        self.browser.execute_script("Store.undo()")
                self.assertEqual(self.browser.execute_script(self.OPS_JS, room)["pts"], w0["pts"], "undo: " + msg)

    def test_a_corner_resize_follows_the_pointer_on_both_axes(self):
        """Stefan: resizing a room diagonally fought him; it went down or
        left but not both. A corner drag latched onto one axis, or onto the
        45-degree line, from its first few pixels. A corner now goes where
        the pointer goes, snapped on each axis on its own: diagonal,
        sideways and up-down, on a rectangle and on a polygon."""
        doc = self.rooms_doc([("Great room", 0, 0, 20, 15), ("Studio", [(40, 0), (60, 0), (60, 15), (45, 15), (40, 10)])])
        self._write_draft(doc)
        self.open_editor(1440, 900)
        self._wait_project()
        w0 = self.browser.execute_script(self.OPS_JS, "Great room")
        nw = min(range(4), key=lambda i: sum(w0["pts"][i]))
        rect = ((-5, -4), (-6, -5.5), (-6, -1.5), (-1.5, -6), (-4, 0), (0, -3), (3, 2))
        for w1 in self._corner_targets("Great room", nw, rect, "rectangle"):
            x, y, bw, bh = w1["bbox"]
            self.assertAlmostEqual(x + bw, 20, 3, "the anchor corner moved: %r" % w1)
            self.assertAlmostEqual(y + bh, 15, 3, "the anchor corner moved: %r" % w1)
            if w1["undo"] and abs(x + 5) < 0.01 and abs(y + 4) < 0.01:
                self._shot("b3-1440-diagonal-corner-resize.png")
        p0 = self.browser.execute_script(self.OPS_JS, "Studio")
        ix = [i for i, p in enumerate(p0["pts"]) if abs(p[0] - 60) < 1e-6 and abs(p[1] - 15) < 1e-6]
        self.assertEqual(len(ix), 1, p0)
        poly = ((5, 4), (6, 5.5), (6, 1.5), (1.5, 6), (-3, 0), (0, 3))
        for _ in self._corner_targets("Studio", ix[0], poly, "polygon"):
            pass

    def test_a_photo_corner_resize_keeps_the_photo_s_shape(self):
        """Stefan: resizing the trace photo didn't keep its aspect ratio. A
        corner drag in any direction, from each corner, changes the size but
        not the shape, and the opposite corner stays put."""
        from selenium.webdriver.support.ui import WebDriverWait
        m = plan_media.store(io.BytesIO(make_image("JPEG", (200, 100))))
        doc = self.rooms_doc([("Great room", 0, 0, 20, 15)])
        doc["floors"][0]["background"] = {"media_id": str(m.pk), "x": 24, "y": 24, "w": 240, "h": 120,
                                          "rotation": 0, "opacity": 0.4, "locked": False, "visible": True}
        self._write_draft(doc)
        self.open_editor(1440, 900)
        self._wait_project()
        self.browser.execute_script("BDHShell.openTrace()")
        WebDriverWait(self.browser, 10).until(lambda br: br.execute_script(
            "return document.querySelectorAll('.xh[aria-label=\"Photo corner\"]').length === 4"))
        time.sleep(0.3)
        bg_js = "const g = Store.floor().bdh.background; return [g.x, g.y, g.w, g.h];"
        corners_js = """return [...document.querySelectorAll('.xh[aria-label="Photo corner"]')].map((el) => {
            const r = el.getBoundingClientRect(); return {x: r.left + r.width / 2, y: r.top + r.height / 2}; });"""
        b0 = self.browser.execute_script(bg_js)
        ratio = b0[2] / b0[3]
        self.assertAlmostEqual(ratio, 2, 3, b0)
        # A pull that is not along the diagonal: the photo follows the
        # pointer's reach and keeps its shape. Outward and inward.
        pulls = {0: [(-60, -10), (30, 40)], 1: [(70, -10), (-20, 30)], 2: [(20, 80), (-40, -10)], 3: [(-80, 10), (30, -30)]}
        opposite = lambda b, i: [(b[0] + b[2], b[1] + b[3]), (b[0], b[1] + b[3]), (b[0], b[1]), (b[0] + b[2], b[1])][i]
        for i in range(4):
            for pull in pulls[i]:
                with self.subTest(corner=i, pull=pull):
                    at = self.browser.execute_script(corners_js)[i]
                    if i == 2 and pull == pulls[2][0]:
                        self._shot("b3-photo-resize-before.png")
                    self._drag(at, [pull])
                    b1 = self.browser.execute_script(bg_js)
                    if i == 2 and pull == pulls[2][0]:
                        self._shot("b3-photo-resize-after.png")
                    msg = "corner %d by %r: %r -> %r" % (i, pull, b0, b1)
                    self.assertNotAlmostEqual(b1[2], b0[2], 2, "the photo didn't resize: " + msg)
                    self.assertLess(abs(b1[2] / b1[3] - ratio), ratio * 0.01, "the photo changed shape: " + msg)
                    o0, o1 = opposite(b0, i), opposite(b1, i)
                    self.assertAlmostEqual(o0[0], o1[0], 3, "the opposite corner moved: " + msg)
                    self.assertAlmostEqual(o0[1], o1[1], 3, "the opposite corner moved: " + msg)
                    self.assertEqual(self.browser.execute_script(
                        "return (Store.S.undoStack.slice(-1)[0] || {}).label"), "resize photo", msg)
                    self.browser.execute_script("Store.undo()")
                    time.sleep(0.2)
                    self.assertEqual(self.browser.execute_script(bg_js), b0, "undo: " + msg)

    UNDO_STATE_JS = """
        const f = Store.floor(), r = f.rooms.find((x) => x.id === arguments[0]);
        const top = Store.S.undoStack.slice(-1)[0], redo = Store.S.redoStack.slice(-1)[0];
        let snapRoom = null;
        if (top && top.snapshot) {
          const sf = top.snapshot.floors.find((x) => x.id === f.id);
          const sr = sf && sf.rooms.find((x) => x.id === arguments[0]);
          snapRoom = sr ? PlanScene.roomPoints(sr)[0] : null;
        }
        return {room: PlanScene.roomPoints(r)[0], name: r.name, ws: (f.bdh && f.bdh.wall_screen || []).slice(),
                busy: Canvas.busy(), undo: Store.S.undoStack.length,
                labels: Store.S.undoStack.slice(-2).map((e) => e.label || null),
                redo: redo ? redo.label || null : null, snapRoom};
    """

    def test_an_undo_or_edit_mid_drag_settles_the_drag_first(self):
        """Reviewer: an undo or another edit during a drag snapshotted (or
        replaced) the project with the drag's live positions, and the drag
        then went on editing. The drag is committed first, as its own undo
        step, and nothing moves after that: an undo mid-drag takes the move
        back and redo restores it; a second edit mid-drag lands after the
        move, and undoing twice takes both back."""
        self._write_draft(self.drag_doc())
        self.open_editor(1440, 900)
        self._wait_project()
        self._settled()
        rid = self.browser.execute_script("return Store.floor().rooms.find((r) => r.name === 'Great room').id")
        st = lambda: self.browser.execute_script(self.UNDO_STATE_JS, rid)

        def press_and_move(kind):
            self.browser.execute_script("Store.select(null)")
            time.sleep(0.2)
            g = self.browser.execute_script(self.GRAB_JS, kind)
            self.assertIsNotNone(g["at"], g)
            x, y = g["at"]["x"], g["at"]["y"]
            self._mouse("mouseMoved", x, y, 0)
            self._mouse("mousePressed", x, y)
            for k in range(1, 9):
                self._mouse("mouseMoved", x + 11 * k, y + 4 * k)
            time.sleep(0.2)
            return x + 88, y + 32

        def keep_moving_and_release(x, y):
            for k in range(1, 7):
                self._mouse("mouseMoved", x + 10 * k, y + 6 * k)
            self._mouse("mouseReleased", x + 60, y + 36, 0)
            time.sleep(0.3)

        for kind, key in (("room", "room"), ("wall screen", "ws")):
            with self.subTest(kind=kind, case="undo, then redo, during the drag"):
                s0 = st()
                x, y = press_and_move(kind)
                seen = st()
                self.assertNotEqual(seen[key], s0[key], "the %s didn't follow: %r" % (kind, seen))
                self.browser.execute_script("Store.undo()")
                s1 = st()
                self.assertFalse(s1["busy"], "the drag is still going after the undo: %r" % s1)
                self.assertEqual(s1[key], s0[key], "the undo didn't take the move back: %r" % s1)
                self.assertEqual(s1["undo"], s0["undo"], s1)
                keep_moving_and_release(x, y)
                s2 = st()
                self.assertEqual(s2[key], s0[key], "the drag went on after the undo: %r" % s2)
                self.assertEqual(s2["redo"], "move " + kind, s2)
                self.browser.execute_script("Store.redo()")
                s3 = st()
                self.assertEqual(s3[key], seen[key], "redo didn't restore the move: %r" % s3)
                self.browser.execute_script("Store.undo()")
                self.assertEqual(st()[key], s0[key])
                self._settled()
            with self.subTest(kind=kind, case="a second edit during the drag"):
                s0 = st()
                x, y = press_and_move(kind)
                seen = st()
                self.assertNotEqual(seen[key], s0[key], "the %s didn't follow: %r" % (kind, seen))
                self.browser.execute_script(
                    "Store.mutate(() => { Store.floor().rooms.find((r) => r.id === arguments[0]).name = 'Lounge'; }, 'rename room')", rid)
                s1 = st()
                self.assertFalse(s1["busy"], "the drag is still going after the edit: %r" % s1)
                self.assertEqual(s1["undo"], s0["undo"] + 2, s1)
                self.assertEqual(s1["labels"], ["move " + kind, "rename room"], s1)
                self.assertEqual(s1[key], seen[key], s1)
                if kind == "room":
                    self.assertEqual(s1["snapRoom"], seen["room"], "the edit's snapshot doesn't hold the move: %r" % s1)
                keep_moving_and_release(x, y)
                s2 = st()
                self.assertEqual(s2[key], seen[key], "the drag went on after the edit: %r" % s2)
                self.assertEqual(s2["undo"], s0["undo"] + 2, s2)
                self.browser.execute_script("Store.undo()")
                s3 = st()
                self.assertEqual((s3["name"], s3[key]), ("Great room", seen[key]), "one undo should take back the rename only: %r" % s3)
                self.browser.execute_script("Store.undo()")
                s4 = st()
                self.assertEqual((s4["name"], s4[key]), ("Great room", s0[key]), s4)
                self._settled()

    WALL_ORDER_JS = """
        const f = Store.floor(), r = f.rooms.find((x) => x.name === 'Wedge');
        const edges = PlanScene.roomEdges(r), e = edges.find((x) => x.index === 0);
        const len = Math.hypot(e.b[0] - e.a[0], e.b[1] - e.a[1]);
        const u = [(e.b[0] - e.a[0]) / len, (e.b[1] - e.a[1]) / len];
        const ops = (f.openings || []).filter((o) => o.room === r.id).map((o) => {
          let s;
          if (e.diagonal) s = o.at + o.w / 2;
          else { const k = e.horizontal ? 0 : 1; s = ((o.at + o.w / 2) - e.a[k]) / u[k]; }
          return {fromA: s, w: o.w, shade: o.bdh && o.bdh.shade ? o.bdh.shade.entity_id : null};
        });
        return {a: e.a, b: e.b, len, diagonal: !!e.diagonal, ops};
    """

    def test_a_polygon_wall_turned_through_vertical_keeps_its_openings_in_order(self):
        """Reviewer: a polygon wall dragged through vertical swapped its two
        windows; their order followed an angle threshold, not the wall's
        ends. The window nearer the wall's start corner stays nearer it,
        the gap between them is kept, the shade stays bound, and undo puts
        it back."""
        doc = self.rooms_doc([("Wedge", [(10, 0), (20, 10), (20, 20), (40, 20)])],
                             openings=[(0, 0, 2, 2, "window", "cover.drag_shade"),
                                       (0, 0, 6, 2, "window", None)])
        self._write_draft(doc)
        self.open_editor(1440, 900)
        self._wait_project()
        self.browser.execute_script("Canvas.zoomStep(0.6)")
        time.sleep(0.4)
        w0 = self.browser.execute_script(self.OPS_JS, "Wedge")
        self.assertEqual(w0["saved"], {"openings": 2, "shaded": ["cover.drag_shade"]}, w0)
        o0 = self.browser.execute_script(self.WALL_ORDER_JS)
        byshade = lambda o: sorted(o["ops"], key=lambda x: x["shade"] is None)
        sh0, pl0 = byshade(o0)
        self.assertAlmostEqual(sh0["fromA"], 3, 2, o0)
        self.assertAlmostEqual(pl0["fromA"] - sh0["fromA"], 4, 2, o0)
        ia = [i for i, p in enumerate(w0["pts"]) if abs(p[0] - 10) < 1e-6 and abs(p[1]) < 1e-6]
        self.assertEqual(len(ia), 1, w0)
        for name, legs, want in (("to vertical", [(10, -5)], (20, -5)),
                                 ("through vertical and past", [(10, -5), (14, 11)], (34, 6))):
            with self.subTest(case=name):
                h = self._corner_handle("Wedge", ia[0])
                # With Alt, which turns off every latch and neighbour snap, so
                # the corner goes where the pointer goes on any build and
                # only the openings' order is being tested.
                self._drag(h["at"], [(dx * h["px"], dy * h["px"]) for dx, dy in legs], modifiers=1)
                w1 = self.browser.execute_script(self.OPS_JS, "Wedge")
                o1 = self.browser.execute_script(self.WALL_ORDER_JS)
                msg = "%s: %r %r" % (name, o1, w1)
                self.assertLessEqual(abs(o1["a"][0] - want[0]) + abs(o1["a"][1] - want[1]), 0.6, "the corner didn't go there: " + msg)
                self.assertIsNone(w1["err"], msg)
                self.assertEqual(w1["saved"], w0["saved"], "an opening or its shade was dropped: " + msg)
                sh, pl = byshade(o1)
                self.assertEqual(sh["shade"], "cover.drag_shade", msg)
                self.assertLess(sh["fromA"], pl["fromA"], "the windows swapped: " + msg)
                self.assertAlmostEqual(pl["fromA"] - sh["fromA"], 4, 2, "the gap changed: " + msg)
                for o in o1["ops"]:
                    self.assertGreaterEqual(o["fromA"] - o["w"] / 2, -1e-3, "off its wall: " + msg)
                    self.assertLessEqual(o["fromA"] + o["w"] / 2, o1["len"] + 1e-3, "off its wall: " + msg)
                self.assertEqual(w1["undo"], w0["undo"] + 1, msg)
                self.browser.execute_script("Store.undo()")
                wu = self.browser.execute_script(self.OPS_JS, "Wedge")
                self.assertEqual((wu["pts"], wu["ops"]), (w0["pts"], w0["ops"]), "undo didn't put it back: " + name)

    @staticmethod
    def _room_origin(doc, name):
        """The top-left corner of a room in a saved document, in inches."""
        vx = {v["id"]: (v["x"], v["y"]) for v in doc["vertices"]}
        ed = {e["id"]: e for e in doc["edges"]}
        r = next(r for r in doc["rooms"] if r["name"] == name)
        pts = [vx[ed[s["edge"]][k]] for s in r["loop"] for k in ("v1", "v2")]
        return [min(p[0] for p in pts), min(p[1] for p in pts)]

    def test_an_undo_mid_drag_sends_one_save_at_a_time(self):
        """Reviewer: an undo during a drag committed the drag and let the
        held save go before the undo had finished, so the move (x=4) went
        out and then its reversal (x=0) while the first was still pending,
        both on the same revision. With a save held by the drag and a slow
        server, there is never more than one save in flight, and the draft
        ends with the room where it started and the earlier edit kept."""
        doc0 = self.drag_doc()
        self._write_draft(doc0)
        self.open_editor(1440, 900)
        self._wait_project()
        self._settled()
        self.browser.execute_script("Store.select(null)")
        time.sleep(0.2)
        g = self.browser.execute_script(self.GRAB_JS, "room")
        self.assertIsNotNone(g["at"], g)
        self.browser.set_script_timeout(40)
        r = self.browser.execute_async_script("""
            const [at, px, done] = arguments;
            const sleep = (ms) => new Promise((ok) => setTimeout(ok, ms));
            // Undo swaps in a snapshot, so look the floor up afresh each time.
            const f = Store.floor(), room = (n) => Store.floor().rooms.find((x) => x.name === n);
            const sent = [], real = API.saveProject;
            let inflight = 0, max = 0;
            API.saveProject = async (p, ...rest) => {
              inflight++; max = Math.max(max, inflight);
              const fl = p.floors.find((x) => x.id === f.id);
              sent.push({great: PlanScene.roomPoints(fl.rooms.find((x) => x.name === 'Great room'))[0],
                         den: PlanScene.roomPoints(fl.rooms.find((x) => x.name === 'Den'))[0], inflight});
              try {
                const res = await real.call(API, p, ...rest);
                await sleep(1500);   // a slow server: the answer comes late
                return res;
              } finally { inflight--; }
            };
            const fire = (type, x, y) => {
              const el = type === 'pointerdown' ? document.elementFromPoint(x, y) : document.getElementById('canvas');
              el.dispatchEvent(new PointerEvent(type, {pointerId: 1, isPrimary: true, pointerType: 'mouse', bubbles: true,
                clientX: x, clientY: y, button: 0, buttons: type === 'pointerup' ? 0 : 1}));
            };
            (async () => {
              try {
                const start = PlanScene.roomPoints(room('Great room'))[0];
                // An edit queues a save (600 ms), then a drag starts at once
                // and holds it.
                Store.select('room', room('Den').id);
                Canvas.nudgePosition(1, 0);
                Store.select(null);
                const denAfter = PlanScene.roomPoints(room('Den'))[0];
                fire('pointerdown', at.x, at.y);
                for (let k = 1; k <= 4; k++) { fire('pointermove', at.x + k * px, at.y + k * px / 2); await sleep(250); }
                const mid = PlanScene.roomPoints(room('Great room'))[0];
                const during = sent.length;
                Store.undo();
                for (let k = 5; k <= 7; k++) { fire('pointermove', at.x + k * px, at.y + k * px / 2); await sleep(50); }
                fire('pointerup', at.x + 7 * px, at.y + 3.5 * px);
                // Until nothing is in flight or unsaved for 2.5 s.
                let quiet = 0;
                for (let i = 0; i < 200 && quiet < 25; i++) {
                  await sleep(100);
                  quiet = inflight === 0 && !Store.S.dirty ? quiet + 1 : 0;
                }
                API.saveProject = real;
                done({during, sent, start, mid, denAfter, max, dirty: Store.S.dirty, quiet,
                      end: PlanScene.roomPoints(room('Great room'))[0]});
              } catch (e) { API.saveProject = real; done({error: String(e && e.stack || e)}); }
            })();
        """, g["at"], g["px"])
        self.assertNotIn("error", r, r.get("error"))
        self.assertGreater(r["mid"][0] - r["start"][0], 1, "the room didn't follow the drag: %r" % r)
        self.assertEqual(r["during"], 0, "a save went out mid-drag: %r" % r)
        self.assertTrue(r["sent"], "nothing was saved: %r" % r)
        self.assertEqual(r["max"], 1, "two saves were in flight at once: %r" % r)
        self.assertGreaterEqual(r["quiet"], 25, "the saves never settled: %r" % r)
        self.assertFalse(r["dirty"], "the editor ended unsaved (a 409?): %r" % r)
        self.assertEqual(r["end"], r["start"], r)
        self.assertEqual(r["sent"][-1]["great"], r["start"], "the last save didn't carry the undone room: %r" % r)
        self.assertEqual(r["sent"][-1]["den"], r["denAfter"], "the earlier edit was lost: %r" % r)
        saved = store.draft().doc
        self.assertEqual(self._room_origin(saved, "Great room"), self._room_origin(doc0, "Great room"),
                         "the draft doesn't have the room back where it was: %r" % r)
        self.assertAlmostEqual(self._room_origin(saved, "Den")[0], r["denAfter"][0] * 12, 3, r)

    PHOTO_JS = """
        const g = Store.floor().bdh.background;
        const cx = g.x + g.w / 2, cy = g.y + g.h / 2, a = (Number(g.rotation) || 0) * Math.PI / 180;
        const pts = [[g.x, g.y], [g.x + g.w, g.y], [g.x + g.w, g.y + g.h], [g.x, g.y + g.h]].map(([x, y]) =>
          [cx + (x - cx) * Math.cos(a) - (y - cy) * Math.sin(a), cy + (x - cx) * Math.sin(a) + (y - cy) * Math.cos(a)]);
        const b = document.getElementById('canvas').getBoundingClientRect();
        const w = document.getElementById('canvasScroll'), wr = w.getBoundingClientRect();
        return {pts, scr: pts.map((p) => Canvas.screenOf(p[0], p[1])), zoom: Store.S.view.zoom,
                board: [b.left, b.top, b.right, b.bottom],
                pane: [wr.left + w.clientLeft, wr.top + w.clientTop, wr.left + w.clientLeft + w.clientWidth, wr.top + w.clientTop + w.clientHeight],
                bg: [g.x, g.y, g.w, g.h, g.rotation]};
    """

    def _inside(self, s, box, what, msg):
        self.assertTrue(box[0] - 1 <= s["x"] <= box[2] + 1 and box[1] - 1 <= s["y"] <= box[3] + 1,
                        "a photo corner is outside the %s: %s" % (what, msg))

    def test_a_turned_photo_is_inside_the_board_and_the_fit(self):
        """Reviewer: the board used the trace photo's unturned rectangle, so a
        long photo turned 90 degrees ran off the board and its ends couldn't
        be scrolled to. A 100 x 10 ft photo turned 90 degrees: at Fit all
        four corners are in view, and at 100 % and 200 % all four are on the
        board (reachable by scrolling)."""
        m = plan_media.store(io.BytesIO(make_image("JPEG", (200, 20))))
        doc = self.rooms_doc([("Great room", 0, 0, 20, 15)])
        doc["floors"][0]["background"] = {"media_id": str(m.pk), "x": 0, "y": 0, "w": 1200, "h": 120,
                                          "rotation": 90, "opacity": 0.4, "locked": False, "visible": True}
        self._write_draft(doc)
        self.open_editor(1440, 900)
        self._wait_project()
        self._settled()
        time.sleep(0.4)
        p = self.browser.execute_script(self.PHOTO_JS)
        self.assertEqual(p["bg"][4], 90, p)
        self.assertGreater(max(q[1] for q in p["pts"]) - min(q[1] for q in p["pts"]), 99, "not turned: %r" % p)
        for s in p["scr"]:
            self._inside(s, p["pane"], "pane at Fit", "%r" % p)
            self._inside(s, p["board"], "board at Fit", "%r" % p)
        for z in (1, 2):
            with self.subTest(zoom=z):
                self.browser.execute_script("Canvas.zoomTo(arguments[0])", z)
                time.sleep(0.4)
                p = self.browser.execute_script(self.PHOTO_JS)
                for s in p["scr"]:
                    self._inside(s, p["board"], "board at %d%%" % (z * 100), "%r" % p)

    def test_pressing_a_photo_corner_without_moving_changes_nothing(self):
        """Reviewer: pressing a photo corner 0.5 ft off its centre resized
        the photo (20 x 10 ft to 19.6 x 9.8) with no drag and no undo step,
        and a queued save then wrote it. A press and release, off centre,
        with a save queued: the photo is as it was, no save carries a
        change to it, and there is no undo step."""
        from selenium.webdriver.support.ui import WebDriverWait
        m = plan_media.store(io.BytesIO(make_image("JPEG", (200, 100))))
        doc = self.rooms_doc([("Great room", 0, 0, 20, 15)])
        doc["floors"][0]["background"] = {"media_id": str(m.pk), "x": 24, "y": 24, "w": 240, "h": 120,
                                          "rotation": 0, "opacity": 0.4, "locked": False, "visible": True}
        self._write_draft(doc)
        self.open_editor(1440, 900)
        self._wait_project()
        self._settled()
        self.browser.execute_script("BDHShell.openTrace()")
        WebDriverWait(self.browser, 10).until(lambda br: br.execute_script(
            "return document.querySelectorAll('.xh[aria-label=\"Photo corner\"]').length === 4"))
        time.sleep(0.3)
        bg_js = "const g = Store.floor().bdh.background; return [g.x, g.y, g.w, g.h];"
        b0 = self.browser.execute_script(bg_js)
        for i, (ox, oy) in enumerate(((0.5, 0.5), (-0.5, 0.5), (-0.5, -0.5), (0.5, -0.5))):
            with self.subTest(corner=i):
                self.browser.execute_script(self.SAVES_JS)
                # An edit queues a save, then the press comes at once.
                self.browser.execute_script(
                    "Store.mutate(() => { Store.floor().rooms[0].name = arguments[0]; }, 'rename room')", "Room %d" % i)
                undo0 = self.browser.execute_script("return Store.S.undoStack.length")
                h = self.browser.execute_script("""
                    const el = document.querySelectorAll('.xh[aria-label="Photo corner"]')[arguments[0]];
                    const r = el.getBoundingClientRect(), o = Canvas.screenOf(0, 0);
                    return {x: r.left + r.width / 2, y: r.top + r.height / 2, px: Canvas.screenOf(1, 0).x - o.x};
                """, i)
                x, y = h["x"] + ox * h["px"], h["y"] + oy * h["px"]
                self._mouse("mouseMoved", x, y, 0)
                self._mouse("mousePressed", x, y)
                time.sleep(0.2)
                self._mouse("mouseReleased", x, y, 0)
                WebDriverWait(self.browser, 10).until(lambda br: br.execute_script(
                    "return (window.__saves || []).length > 0 && !Store.S.dirty && !Canvas.busy()"))
                time.sleep(0.8)
                r = self.browser.execute_script("""
                    const g = Store.floor().bdh.background, id = Store.floor().id;
                    return {bg: [g.x, g.y, g.w, g.h], undo: Store.S.undoStack.length,
                            label: (Store.S.undoStack.slice(-1)[0] || {}).label,
                            saved: window.__saves.map((p) => { const b = p.floors.find((f) => f.id === id).bdh.background;
                                                               return [b.x, b.y, b.w, b.h]; })};
                """)
                msg = "corner %d, press %r ft off: %r -> %r" % (i, (ox, oy), b0, r)
                self.assertEqual(r["bg"], b0, "a press resized the photo: " + msg)
                self.assertEqual(r["undo"], undo0, "a press left an undo step: " + msg)
                self.assertEqual(r["label"], "rename room", msg)
                for s in r["saved"]:
                    self.assertEqual(s, b0, "a save carried a changed photo: " + msg)

    VERTEX_JS = """
        const out = [];
        for (const h of document.querySelectorAll('[data-vertex]')) {
          const r = h.getBoundingClientRect(), i = h.dataset.vertex;
          const m = document.querySelector('[data-vertex-mark="' + i + '"]');
          const mr = m ? m.getBoundingClientRect() : null;
          const c = {x: r.left + r.width / 2, y: r.top + r.height / 2}, top = document.elementFromPoint(c.x, c.y);
          out.push({i, hit: [r.width, r.height], mark: mr ? [mr.width, mr.height] : null,
                    grabs: !!(top && top.dataset && top.dataset.vertex === i)});
        }
        return out;
    """
    CORNER_AT_JS = """
        const r = Store.floor().rooms.find((x) => x.name === arguments[0]);
        const p = PlanScene.roomPoints(r)[arguments[1]];
        return Canvas.screenOf(p[0], p[1]);
    """

    def _assert_vertex_handles(self, label):
        hs = self.browser.execute_script(self.VERTEX_JS)
        self.assertEqual(len(hs), 4, "%s: %r" % (label, hs))
        for h in hs:
            msg = "%s: %r" % (label, h)
            self.assertGreaterEqual(min(h["hit"]), 47.5, "a corner's hit area is under 48 px: " + msg)
            self.assertIsNotNone(h["mark"], "no visible corner square: " + msg)
            self.assertTrue(13.5 <= min(h["mark"]) and max(h["mark"]) <= 16.5, "the corner square isn't 14-16 px: " + msg)
            self.assertTrue(h["grabs"], "the corner's hit area is covered: " + msg)

    def test_room_corner_handles_are_big_and_stay_under_the_pointer(self):
        """UX: room corners were 11 px dots. They are 14-16 px squares, like
        the trace photo's corners, grabbed by a 48 px target, at 1440 with
        a mouse and at 1180 by touch; and a corner grabbed off centre stays
        under the pointer, at the same offset, all through a diagonal drag
        (it used to jump to the pointer on the first move)."""
        doc = self.rooms_doc([("Great room", 0, 0, 20, 15)])
        self._write_draft(doc)
        with self.subTest(width=1440):
            self.open_editor(1440, 900)
            self._wait_project()
            w0 = self.browser.execute_script(self.OPS_JS, "Great room")
            nw = min(range(4), key=lambda i: sum(w0["pts"][i]))
            h = self._corner_handle("Great room", nw)
            self._assert_vertex_handles("1440")
            self._shot("b3-1440-room-handles.png")
            off = (6, 5)
            x, y = h["at"]["x"] + off[0], h["at"]["y"] + off[1]
            self._mouse("mouseMoved", x, y, 0)
            self._mouse("mousePressed", x, y)
            try:
                for frame in range(3):
                    dx, dy = -3 * h["px"], -2 * h["px"]
                    n = int(max(abs(dx), abs(dy)) / 4) + 1
                    for k in range(n):
                        x += dx / n
                        y += dy / n
                        self._mouse("mouseMoved", x, y)
                    time.sleep(0.15)
                    c = self.browser.execute_script(self.CORNER_AT_JS, "Great room", nw)
                    msg = "frame %d: pointer %r, corner %r" % (frame + 1, (x, y), c)
                    self.assertLessEqual(abs(x - c["x"] - off[0]), 1.5, "the corner left the pointer: " + msg)
                    self.assertLessEqual(abs(y - c["y"] - off[1]), 1.5, "the corner left the pointer: " + msg)
            finally:
                self._mouse("mouseReleased", x, y, 0)
                time.sleep(0.3)
            w1 = self.browser.execute_script(self.OPS_JS, "Great room")
            self.assertAlmostEqual(w1["bbox"][0], -9, 3, w1)
            self.assertAlmostEqual(w1["bbox"][1], -6, 3, w1)
            self.assertEqual(w1["undo"], w0["undo"] + 1, w1)
            self.browser.execute_script("Store.undo()")
            self._settled()
        with self.subTest(width="1180 touch"):
            self.browser.execute_cdp_cmd("Emulation.setTouchEmulationEnabled", {"enabled": True, "maxTouchPoints": 5})
            try:
                self.open_editor(1180, 820)
                self._wait_project()
                self.browser.execute_script("Store.select(null)")
                time.sleep(0.3)
                c = self.browser.execute_script("""
                    const r = Store.floor().rooms.find((x) => x.name === 'Great room'), b = PlanScene.roomBBox(r);
                    return Canvas.screenOf(b[0] + b[2] * 0.6, b[1] + b[3] * 0.6);
                """)
                self._touch("touchStart", [(0, (c["x"], c["y"]))])
                self._touch("touchEnd", [])
                time.sleep(0.5)
                self.assertEqual(self.browser.execute_script(
                    "return Store.S.selection && Store.selected() && Store.selected().name"), "Great room")
                self._assert_vertex_handles("1180 touch")
                self._shot("b3-1180t-room-handles.png")
            finally:
                self.browser.execute_cdp_cmd("Emulation.setTouchEmulationEnabled", {"enabled": False})

    # ----- item 40: finishing an "Any shape" outline -----

    POLY_JS = """
        const fin = document.querySelector('.coach.auto [data-poly-finish]');
        const can = document.querySelector('.coach.auto [data-poly-cancel]');
        const first = document.querySelector('[data-poly-ghost] .poly-first');
        const top = Store.S.undoStack.slice(-1)[0];
        const co = document.querySelector('.coach.auto'), why = co && co.querySelector('.poly-why:not(.bad)');
        const bad = co && co.querySelector('[data-poly-problem]');
        const ringEl = document.querySelector('[data-poly-ghost] .poly-close-ring');
        const box = (e) => e ? e.getBoundingClientRect().toJSON() : null;
        return {tool: Store.S.tool, n: Canvas.polyCount ? Canvas.polyCount() : null,
                rooms: Store.floor().rooms.map((r) => ({name: r.name, shape: r.shape, pts: r.points})),
                undo: Store.S.undoStack.length, label: top ? top.label : null,
                coach: co ? co.textContent : null,
                hint: co && co.querySelector('[data-poly-hint]') ? co.querySelector('[data-poly-hint]').textContent : null,
                coachBox: box(co), paneBox: box(co && co.offsetParent),
                why: why && why.offsetWidth ? why.textContent : null,
                problem: bad ? bad.textContent : null,
                sel: Store.S.selection,
                finish: fin ? {disabled: fin.disabled, title: fin.title, r: box(fin)} : null,
                cancel: can ? {r: box(can)} : null,
                first: first ? first.getAttribute('class') : null,
                ring: !!ringEl, ringBox: box(ringEl)};
    """
    POLY_AT_JS = """
        const p = Canvas.screenOf(arguments[0], arguments[1]);
        const e = document.elementFromPoint(p.x, p.y);
        return {x: p.x, y: p.y, onCanvas: !!(e && e.closest && e.closest('#canvas')),
                hit: e ? e.tagName + (e.id ? '#' + e.id : '') + (e.getAttribute('class') ? '.' + e.getAttribute('class') : '') : null};
    """
    SHAPE = [(5, 5), (15, 5), (15, 12), (5, 12)]

    def _poly_state(self):
        return self.browser.execute_script(self.POLY_JS)

    def _poly_pt(self, x, y):
        p = self.browser.execute_script(self.POLY_AT_JS, x, y)
        self.assertTrue(p["onCanvas"], "(%s, %s) ft isn't on the visible plan: %r" % (x, y, p))
        return p

    def _click(self, x, y, count=1):
        for kind, b in (("mousePressed", 1), ("mouseReleased", 0)):
            self.browser.execute_cdp_cmd("Input.dispatchMouseEvent", {
                "type": kind, "x": x, "y": y, "button": "left", "buttons": b, "clickCount": count})

    def _key(self, key, code, vk):
        for kind in ("rawKeyDown", "keyUp"):
            self.browser.execute_cdp_cmd("Input.dispatchKeyEvent", {
                "type": kind, "key": key, "code": code, "windowsVirtualKeyCode": vk, "nativeVirtualKeyCode": vk})

    def _start_poly(self):
        self.browser.execute_script("Canvas.cancelPoly(); Store.setTool('select'); Store.select(null); Store.setTool('poly')")
        time.sleep(0.3)
        s = self._poly_state()
        self.assertEqual(s["tool"], "poly", s)
        self.assertIn(s["n"], (0, None), s)
        return s

    def _click_corners(self, corners):
        for x, y in corners:
            p = self._poly_pt(x, y)
            self._mouse("mouseMoved", p["x"], p["y"], 0)
            self._click(p["x"], p["y"])
            time.sleep(0.6)   # past the double-click window

    def _assert_finished(self, s0, corners, how):
        from selenium.webdriver.support.ui import WebDriverWait
        WebDriverWait(self.browser, 5).until(lambda br: br.execute_script("return Store.S.tool") == "select")
        s = self._poly_state()
        msg = "%s: %r" % (how, s)
        self.assertEqual(len(s["rooms"]), len(s0["rooms"]) + 1, "no room was added: " + msg)
        room = s["rooms"][-1]
        self.assertEqual(room["shape"], "poly", msg)
        self.assertEqual([tuple(p) for p in room["pts"]], [tuple(map(float, c)) for c in corners],
                         "the outline isn't the corners pressed (a corner doubled or lost): " + msg)
        self.assertEqual(s["undo"], s0["undo"] + 1, "finishing took more or less than one undo step: " + msg)
        self.assertEqual(s["label"], "draw shape", msg)
        self.assertEqual(s["n"], 0, msg)
        # Undo takes the room away in one step, leaving the floor as it was.
        self.browser.execute_script("Store.undo()")
        self._settled()
        s2 = self._poly_state()
        self.assertEqual(len(s2["rooms"]), len(s0["rooms"]), "one undo didn't remove the room: %s: %r" % (how, s2))

    HINT_TOUCH = "Tap the first corner again to close the room."
    HINT_MOUSE = "Click the first corner again to close the room \u00b7 Enter to finish \u00b7 Esc to cancel."

    @staticmethod
    def _centre(r):
        return r["x"] + r["width"] / 2, r["y"] + r["height"] / 2

    def _check_coach(self, s, touch, n):
        """The coach while drawing: wording for the input in use, Finish and
        Cancel at every size (48 px), Finish disabled with its reason below
        three corners, and the whole bar inside the plan pane."""
        msg = "touch=%s n=%s: %r" % (touch, n, s)
        self.assertEqual(s["hint"], self.HINT_TOUCH if touch else self.HINT_MOUSE, msg)
        self.assertIsNotNone(s["finish"], "no Finish button: " + msg)
        self.assertIsNotNone(s["cancel"], "no Cancel button: " + msg)
        self.assertEqual(s["finish"]["disabled"], n < 3, msg)
        if n < 3:
            self.assertEqual(s["why"], "Add at least 3 corners", "Finish doesn't say why it's off: " + msg)
            self.assertEqual(s["finish"]["title"], "Add at least 3 corners", msg)
        else:
            self.assertIsNone(s["why"], msg)
        for b in (s["finish"]["r"], s["cancel"]["r"]):
            self.assertGreaterEqual(b["height"], 47.5, msg)
        c, p = s["coachBox"], s["paneBox"]
        self.assertTrue(c["left"] >= p["left"] - 1 and c["right"] <= p["right"] + 1, "the coach runs out of the plan pane: " + msg)

    def test_an_any_shape_outline_can_be_finished_every_way(self):
        """Stefan: "for 'any shape' I don't know how to end the shape, it just
        keeps wanting me to add another point". Pressing the first corner
        again added another corner there. An outline finishes by pressing
        the first corner (a 48 px target that lights up and pulls the cursor
        onto it), a double-click on the last corner, Enter, or Finish on
        touch; each is one undo step. Fewer than three corners don't finish.
        Esc drops the outline with no room and no undo step, and Backspace
        takes back the last corner."""
        doc = self.rooms_doc([])
        self._write_draft(doc)
        self.open_editor(1440, 900)
        self._wait_project()
        self._settled()
        tri = self.SHAPE[:3]

        with self.subTest(way="first corner"):
            s0 = self._start_poly()
            coach = s0["coach"] or ""
            self._click_corners(tri)
            p0 = self._poly_pt(*tri[0])
            self._mouse("mouseMoved", p0["x"] + 8, p0["y"] + 6, 0)
            time.sleep(0.3)
            s = self._poly_state()
            self._shot("b3-1440-anyshape-drawing.png")
            # 10 px off the first corner, inside its 24 px radius: closes, on
            # the corner itself.
            self._click(p0["x"] + 8, p0["y"] + 6)
            self._assert_finished(s0, tri, "first corner")
            self.assertEqual(s["n"], 3, s)
            self.assertIn("hot", s["first"] or "", "the first corner doesn't light up under the pointer: %r" % s)
            self.assertTrue(s["ring"], "no 48 px close target is shown: %r" % s)
            self.assertGreaterEqual(s["ringBox"]["width"], 47, s)
            self._check_coach(s0, touch=False, n=0)
            self._check_coach(s, touch=False, n=3)

        with self.subTest(way="Finish and Cancel, mouse"):
            s0 = self._start_poly()
            self._click_corners(tri[:2])
            s = self._poly_state()
            self._check_coach(s, touch=False, n=2)
            self._click(*self._centre(s["finish"]["r"]))
            time.sleep(0.3)
            self.assertEqual(self._poly_state()["n"], 2, "a disabled Finish did something")
            self._click_corners(tri[2:])
            s = self._poly_state()
            self._check_coach(s, touch=False, n=3)
            self._click(*self._centre(s["finish"]["r"]))
            self._assert_finished(s0, tri, "Finish, mouse")
            s0 = self._start_poly()
            self._click_corners(tri)
            self._click(*self._centre(self._poly_state()["cancel"]["r"]))
            time.sleep(0.4)
            s = self._poly_state()
            self.assertEqual((s["n"], len(s["rooms"]), s["undo"]), (0, len(s0["rooms"]), s0["undo"]),
                             "Cancel left an outline, a room or an undo step: %r" % s)
            self.assertNotEqual(s["tool"], "poly", s)

        with self.subTest(way="first corner, outside its target"):
            s0 = self._start_poly()
            self._click_corners(tri)
            p0 = self._poly_pt(*tri[0])
            self._mouse("mouseMoved", p0["x"] + 30, p0["y"], 0)
            time.sleep(0.3)
            self.assertNotIn("hot", self._poly_state()["first"] or "")
            self._key("Escape", "Escape", 27)
            time.sleep(0.3)

        with self.subTest(way="double-click"):
            s0 = self._start_poly()
            self._click_corners(tri[:2])
            p2 = self._poly_pt(*tri[2])
            self._mouse("mouseMoved", p2["x"], p2["y"], 0)
            self._click(p2["x"], p2["y"], 1)
            self._click(p2["x"] + 2, p2["y"] + 1, 2)
            self._assert_finished(s0, tri, "double-click")

        with self.subTest(way="Enter"):
            s0 = self._start_poly()
            self._click_corners(tri[:2])
            self._key("Enter", "Enter", 13)
            time.sleep(0.3)
            s = self._poly_state()
            self.assertEqual((s["tool"], s["n"], len(s["rooms"]), s["undo"]),
                             ("poly", 2, len(s0["rooms"]), s0["undo"]),
                             "Enter with two corners should do nothing: %r" % s)
            self._click_corners(self.SHAPE[2:])
            self._key("Enter", "Enter", 13)
            self._assert_finished(s0, self.SHAPE, "Enter")

        with self.subTest(way="Backspace"):
            s0 = self._start_poly()
            self._click_corners(self.SHAPE)
            self._key("Backspace", "Backspace", 8)
            time.sleep(0.3)
            s = self._poly_state()
            self.assertEqual((s["tool"], s["n"]), ("poly", 3), "Backspace didn't take back one corner: %r" % s)
            self._key("Backspace", "Backspace", 8)
            time.sleep(0.3)
            self.assertEqual(self._poly_state()["n"], 2)
            self._click_corners([(10, 14)])
            self._key("Enter", "Enter", 13)
            self._assert_finished(s0, [self.SHAPE[0], self.SHAPE[1], (10, 14)], "Backspace then Enter")

        with self.subTest(way="Esc"):
            s0 = self._start_poly()
            self._click_corners(self.SHAPE)
            self._key("Escape", "Escape", 27)
            time.sleep(0.4)
            s = self._poly_state()
            self.assertEqual(s["n"], 0, s)
            self.assertNotEqual(s["tool"], "poly", s)
            self.assertEqual(len(s["rooms"]), len(s0["rooms"]), "Esc added a room: %r" % s)
            self.assertEqual(s["undo"], s0["undo"], "Esc added an undo step: %r" % s)
            self.assertFalse(self.browser.execute_script("return !!document.querySelector('[data-poly-ghost]')"), s)

    def test_an_any_shape_outline_finishes_by_touch(self):
        """On touch the coach bar has Finish and Cancel. Finish is disabled
        until there are three corners; it finishes as one undo step. A
        double-tap on the last corner finishes too, and Cancel drops the
        outline with no room and no undo step."""
        doc = self.rooms_doc([])
        self._write_draft(doc)
        self.browser.execute_cdp_cmd("Emulation.setTouchEmulationEnabled", {"enabled": True, "maxTouchPoints": 5})
        try:
            self.open_editor(1180, 820)
            self._wait_project()
            self._settled()
            tri = self.SHAPE[:3]

            def tap(x, y):
                self._touch("touchStart", [(0, (x, y))])
                self._touch("touchEnd", [])

            def tap_corners(corners):
                for c in corners:
                    p = self._poly_pt(*c)
                    tap(p["x"], p["y"])
                    time.sleep(0.6)

            def centre(r):
                return r["x"] + r["width"] / 2, r["y"] + r["height"] / 2

            with self.subTest(way="Finish"):
                s0 = self._start_poly()
                tap_corners(tri[:2])
                s = self._poly_state()
                self.assertIsNotNone(s["finish"], "no Finish button on touch: %r" % s)
                self.assertIsNotNone(s["cancel"], "no Cancel button on touch: %r" % s)
                self._check_coach(s, touch=True, n=2)
                self.assertFalse(s["ring"], "a close target with two corners: %r" % s)
                tap(*centre(s["finish"]["r"]))
                time.sleep(0.3)
                self.assertEqual(self._poly_state()["n"], 2, "a disabled Finish did something")
                tap_corners(tri[2:])
                s = self._poly_state()
                self._check_coach(s, touch=True, n=3)
                # Item 41: touch has no hover, so the first corner's 48 px
                # target shows as soon as the outline can close.
                self.assertTrue(s["ring"], "no close ring on the first corner on touch: %r" % s)
                self.assertGreaterEqual(s["ringBox"]["width"], 47, s)
                self._shot("b3-1180t-anyshape-drawing.png")
                tap(*centre(s["finish"]["r"]))
                self._assert_finished(s0, tri, "Finish")

            with self.subTest(way="first corner by touch, 20 px off"):
                s0 = self._start_poly()
                tap_corners(tri)
                p0 = self._poly_pt(*tri[0])
                tap(p0["x"] + 16, p0["y"] + 12)
                self._assert_finished(s0, tri, "first corner by touch")

            with self.subTest(way="double-tap"):
                s0 = self._start_poly()
                tap_corners(tri[:2])
                p2 = self._poly_pt(*tri[2])
                tap(p2["x"], p2["y"])
                time.sleep(0.15)
                tap(p2["x"] + 3, p2["y"] + 2)
                self._assert_finished(s0, tri, "double-tap")

            with self.subTest(way="Cancel"):
                s0 = self._start_poly()
                tap_corners(tri)
                s = self._poly_state()
                tap(*centre(s["cancel"]["r"]))
                time.sleep(0.4)
                s = self._poly_state()
                self.assertEqual((s["n"], len(s["rooms"]), s["undo"]), (0, len(s0["rooms"]), s0["undo"]),
                                 "Cancel left an outline, a room or an undo step: %r" % s)
                self.assertNotEqual(s["tool"], "poly", s)
        finally:
            self.browser.execute_cdp_cmd("Emulation.setTouchEmulationEnabled", {"enabled": False})

    def _open_empty_1440(self):
        doc = self.rooms_doc([])
        self._write_draft(doc)
        self.open_editor(1440, 900)
        self._wait_project()
        self._settled()

    def test_an_invalid_outline_stays_open_with_the_reason(self):
        """Reviewer: three corners in a line made a room and an undo step,
        which the server then refused. An outline the server would refuse
        (a corner twice, no area, edges crossing) is checked before the
        store changes: it stays open, nothing is added, and the coach says
        why."""
        self._open_empty_1440()
        cases = [
            ("in a line", [(5, 5), (10, 5), (15, 5)], "in a line"),
            ("a corner twice", [(5, 5), (15, 5), (15, 12), (15, 5)], "same place"),
            ("bow-tie", [(5, 5), (15, 12), (15, 5), (5, 12)], "crosses itself"),
        ]
        for name, corners, words in cases:
            with self.subTest(outline=name):
                s0 = self._start_poly()
                self._click_corners(corners)
                self._key("Enter", "Enter", 13)
                time.sleep(0.4)
                s = self._poly_state()
                msg = "%s: %r" % (name, s)
                self.assertEqual(s["tool"], "poly", "the outline was closed: " + msg)
                self.assertEqual(s["n"], len(corners), "the outline lost its corners: " + msg)
                self.assertEqual(len(s["rooms"]), len(s0["rooms"]), "a room was added: " + msg)
                self.assertEqual(s["undo"], s0["undo"], "an undo step was added: " + msg)
                self.assertIn(words, s["problem"] or "", "the coach doesn't say why: " + msg)
                if name == "in a line":
                    # Still editable: one more corner off the line, and it closes.
                    self._click_corners([(10, 12)])
                    self.assertIsNone(self._poly_state()["problem"])
                    self._key("Enter", "Enter", 13)
                    self._assert_finished(s0, corners + [(10, 12)], "fixed after the line")
                else:
                    self._key("Escape", "Escape", 27)
                    time.sleep(0.3)
        self._settled()
        self.assertEqual(store.draft().doc["rooms"], [], "a refused outline reached the draft")

    def test_an_outline_the_adapter_would_merge_is_refused(self):
        """Reviewer: the editor's check worked on the corners as drawn, but
        the save merges corners within 2 in first, so the triangle (0,0),
        (1 in,0), (0,4 ft) made a room and an undo step that then couldn't
        save. The check runs the adapter's own conversion: it's refused in
        the editor and stays editable."""
        from selenium.webdriver.support.ui import WebDriverWait
        self._open_empty_1440()
        b = self.browser
        b.execute_script("Store.S.view.snap = false")
        try:
            s0 = self._start_poly()
            a, c = self._poly_pt(5, 5), self._poly_pt(5, 9)
            for x, y in ((a["x"], a["y"]), (c["x"], c["y"])):
                self._click(x, y)
                time.sleep(0.6)
            # One screen pixel right of the first corner: about an inch at 59%.
            self._click(a["x"] + 1, a["y"])
            time.sleep(0.6)
            pts = b.execute_script("return Canvas.polyPoints ? Canvas.polyPoints() : null")
            if pts is not None:
                inches = [(round(x * 12), round(y * 12)) for x, y in pts]
                self.assertEqual(len(inches), 3, inches)
                self.assertTrue(0 < inches[2][0] - inches[0][0] <= 2 and inches[2][1] == inches[0][1],
                                "the third corner isn't 1-2 in from the first: %r" % inches)
            self._key("Enter", "Enter", 13)
            time.sleep(0.5)
            s = self._poly_state()
            self.assertEqual((s["tool"], s["n"], len(s["rooms"]), s["undo"]), ("poly", 3, len(s0["rooms"]), s0["undo"]),
                             "an outline the save would refuse was closed: %r" % s)
            self.assertIn("too close together", s["problem"] or "", s)
            self._settled()
            self.assertEqual(store.draft().doc["rooms"], [])
            # Still editable: take the corner back, put it somewhere sensible.
            self._key("Backspace", "Backspace", 8)
            time.sleep(0.3)
            self.assertEqual(self._poly_state()["n"], 2)
            p = self._poly_pt(9, 5)
            self._click(p["x"], p["y"])
            time.sleep(0.6)
            self._key("Enter", "Enter", 13)
            WebDriverWait(b, 5).until(lambda br: br.execute_script("return Store.S.tool") == "select")
            s = self._poly_state()
            self.assertEqual((len(s["rooms"]), s["undo"]), (len(s0["rooms"]) + 1, s0["undo"] + 1), s)
            self._settled()
            self.assertEqual(len(store.draft().doc["rooms"]), 1, "the fixed outline didn't save")
        finally:
            b.execute_script("Store.S.view.snap = true")

    def test_a_new_corner_near_the_last_one_is_not_a_double_press(self):
        """Reviewer: a new corner 20 px from the last one, within 500 ms,
        finished the room. A double press counts only on the same last
        corner (6 px); a corner nearby is a new corner."""
        self._open_empty_1440()
        s0 = self._start_poly()
        self._click_corners(self.SHAPE[:3])
        last, near = self._poly_pt(15, 12), self._poly_pt(16, 13)
        gap = ((near["x"] - last["x"]) ** 2 + (near["y"] - last["y"]) ** 2) ** 0.5
        self.assertTrue(6 < gap < 24, "the test's corner isn't 6-24 px from the last: %.1f" % gap)
        self._click(last["x"], last["y"])   # a lone press on the last corner: nothing
        time.sleep(0.15)
        self._click(near["x"], near["y"])   # 150 ms later, a new corner nearby
        time.sleep(0.3)
        s = self._poly_state()
        self.assertEqual((s["tool"], s["n"], len(s["rooms"]), s["undo"]), ("poly", 4, len(s0["rooms"]), s0["undo"]),
                         "a nearby new corner was taken as a double press: %r" % s)
        self._key("Escape", "Escape", 27)

    def test_backspace_never_deletes_a_room_while_drawing(self):
        """Reviewer: Backspace on an empty outline deleted the selected room.
        Starting "Any shape" clears the selection, and Backspace is used up
        by the outline even with no corners left."""
        self._open_empty_1440()
        s0 = self._start_poly()
        self._click_corners(self.SHAPE[:3])
        self._key("Enter", "Enter", 13)
        from selenium.webdriver.support.ui import WebDriverWait
        WebDriverWait(self.browser, 5).until(lambda br: br.execute_script("return Store.S.tool") == "select")
        s1 = self._poly_state()
        self.assertEqual(len(s1["rooms"]), len(s0["rooms"]) + 1, s1)
        self.assertEqual((s1["sel"] or {}).get("kind"), "room", "the new room isn't selected: %r" % s1)
        self.browser.execute_script("Store.setTool('poly')")
        time.sleep(0.3)
        self.assertIsNone(self._poly_state()["sel"], "starting Any shape kept the selection")
        # Select the room anyway (e.g. from the list) while drawing.
        self.browser.execute_script("const r = Store.floor().rooms.slice(-1)[0]; Store.select('room', r.id)")
        self._click_corners([(20, 5), (25, 5)])
        for _ in range(4):
            self._key("Backspace", "Backspace", 8)
            time.sleep(0.25)
        s = self._poly_state()
        self.assertEqual(s["n"], 0, s)
        self.assertEqual(len(s["rooms"]), len(s1["rooms"]), "Backspace deleted a room while drawing: %r" % s)
        self.assertEqual(s["undo"], s1["undo"], s)
        self._key("Escape", "Escape", 27)

    # ----- floor plan editor issues found drawing a real floor (#27-#38) -----

    L_ENTRY = ("Entry", [(26, 35.5), (30.5, 35.5), (30.5, 31), (40, 31), (40, 42.5), (26, 42.5)])
    L_WALLS = {((26, 35.5), (30.5, 35.5)): "n", ((30.5, 31), (30.5, 35.5)): "w", ((30.5, 31), (40, 31)): "n",
               ((40, 31), (40, 42.5)): "e", ((26, 42.5), (40, 42.5)): "s", ((26, 35.5), (26, 42.5)): "w"}

    def _settled_or_why(self, timeout=10):
        try:
            self._settled(timeout)
        except Exception:
            self.fail("the draft didn't save: %r" % self._save_state())

    def _place_opening(self, x, y, kind="door"):
        """Arm a door or window from the palette's state and tap the wall at
        (x, y) ft."""
        n0 = self.browser.execute_script(
            "Store.select(null); Store.S.openingType = arguments[0]; Store.setTool('aperture');"
            "return (Store.floor().openings || []).length", kind)
        self._until("return Store.S.tool === 'aperture'")
        p = self._poly_pt(x, y)
        self._mouse("mouseMoved", p["x"], p["y"], 0)
        self._click(p["x"], p["y"])
        self._until("return (Store.floor().openings || []).length > arguments[0]", n0,
                    msg="no %s was added at (%s, %s)" % (kind, x, y))
        self.browser.execute_script("Store.setTool('select')")

    def test_a_deselected_items_toolbar_does_not_take_the_next_tap(self):
        """#55 CI: the last door's floating toolbar stayed up for a frame after
        the selection was cleared, and the next door tapped on the wall under
        its Delete button hit the button, not the plan. Clearing the selection
        takes the toolbar away at once, for a door and for a room."""
        self._write_draft(self.rooms_doc([self.L_ENTRY]))
        self.open_editor(1920, 1080)
        self._wait_project()
        self._settled()
        b = self.browser
        self._place_opening(28.25, 35.5, "door")
        for kind in ("opening", "room"):
            b.execute_script("""
                const f = Store.floor(), k = arguments[0];
                Store.select(k, k === 'room' ? f.rooms[0].id : f.openings[f.openings.length - 1].id);""", kind)
            self._until("return !!document.querySelector('.xtb')", msg="no toolbar for the %s" % kind)
            got = b.execute_script("""
                const r = document.querySelector('.xtb button').getBoundingClientRect();
                const x = r.left + r.width / 2, y = r.top + r.height / 2;
                Store.select(null); Store.S.openingType = 'door'; Store.setTool('aperture');
                const e = document.elementFromPoint(x, y);
                const svg = document.getElementById('canvas');
                Store.setTool('select');
                return {bar: !!document.querySelector('.xtb'), plan: !!(e && (e === svg || svg.contains(e))),
                        hit: e && (e.tagName + '#' + e.id + '.' + e.getAttribute('class'))};""")
            self.assertFalse(got["bar"], "the %s's toolbar outlived its selection: %r" % (kind, got))
            self.assertTrue(got["plan"], "a tap under the %s's old toolbar missed the plan: %r" % (kind, got))

    def test_wall_letters_and_doors_on_an_l_shaped_room(self):
        """#27: the notched side of an L-shaped room was lettered from the
        bounding box, so its top read "South wall" and its step "East wall".
        #30: a door tapped onto the long south wall was stored by letter only
        and landed on the short south-facing step, off any wall, and every
        save after it was refused. Each side is lettered from the room's
        inside, and a door goes on the edge that was tapped and saves."""
        self._write_draft(self.rooms_doc([self.L_ENTRY]))
        self.open_editor(1920, 1080)
        self._wait_project()
        self._settled()
        b = self.browser
        walls = b.execute_script("""
            const r = Store.floor().rooms[0];
            return PlanScene.roomEdges(r).map((e) => [e.a, e.b, e.wall]);""")
        got = {tuple(sorted((tuple(a), tuple(bb)))): w for a, bb, w in walls}
        self.assertEqual(got, self.L_WALLS)
        b.execute_script("Store.select('room', Store.floor().rooms[0].id)")
        time.sleep(0.3)
        labels = b.execute_script(
            "return [...document.querySelectorAll('.lbl')].map((l) => l.textContent).filter((t) => /^(North|South|East|West|Side \\d+) wall/.test(t))")
        names = sorted(t.split(" wall")[0] for t in labels)
        self.assertEqual(names, ["East", "North", "North", "South", "West", "West"], labels)
        self._shot("b4-1920-l-room-walls.png")
        # The long south wall at x = 36.9 ft, then a window on the step's top.
        self._place_opening(36.9, 42.5, "door")
        self._place_opening(28, 35.5, "window")
        ops = b.execute_script("""
            const f = Store.floor(), r = f.rooms[0];
            return (f.openings || []).map((o) => { const e = PlanScene.openingEdgeOf(r, o);
              return {type: o.type, edge: o.edge, a: e && e.a, b: e && e.b, at: o.at, w: o.w}; });""")
        self.assertEqual(len(ops), 2, ops)
        door = next(o for o in ops if o["type"] == "door")
        self.assertEqual((door["a"][1], door["b"][1]), (42.5, 42.5), "the door isn't on the long south wall: %r" % ops)
        self.assertLessEqual(door["at"], 36.9, ops)
        self.assertGreaterEqual(door["at"] + door["w"], 36.9, ops)
        win = next(o for o in ops if o["type"] == "window")
        self.assertEqual((win["a"][1], win["b"][1]), (35.5, 35.5), "the window isn't on the step's top: %r" % ops)
        self._settled_or_why()
        saved = store.draft().doc
        schema.validate(saved, lambda _m: True)
        vy = {v["id"]: v["y"] for v in saved["vertices"]}
        ey = {e["id"]: {vy[e["v1"]], vy[e["v2"]]} for e in saved["edges"]}
        by_kind = {o["kind"]: ey[o["edge"]] for o in saved["openings"]}
        self.assertEqual(by_kind, {"door": {510}, "window": {426}}, saved["openings"])
        self._shot("b4-1920-l-room-door.png")

    def test_a_door_width_can_be_typed_or_picked(self):
        """#32: a door started at 2 ft 9 in and Narrower/Wider stepped by
        half a foot from there, so a 2 ft 8 in or 3 ft door couldn't be
        drawn and the width box couldn't be typed in. A new door is 32 in;
        the width takes 2' 10", 81 cm and the like, common widths are one
        tap, Narrower/Wider step between real sizes, and nothing wider than
        the wall is kept."""
        self._write_draft(self.rooms_doc([self.L_ENTRY]))
        self.open_editor(1920, 1080)
        self._wait_project()
        self._settled()
        b = self.browser
        self._place_opening(33, 42.5, "door")
        inches = lambda: b.execute_script(
            "const o = Store.floor().openings[0]; return o && Math.round(o.w * 12 * 1000) / 1000")
        self.assertEqual(inches(), 32, "a new door isn't 32 in")
        b.execute_script("Store.select('opening', Store.floor().openings[0].id)")
        self._until("return document.querySelector('input[aria-label=\"Width\"]')")
        typed, press = self._width_tools(inches)

        self.assertEqual(typed("2' 10\""), 34)
        self.assertEqual(typed("30 in"), 30)
        self.assertEqual(typed("3"), 36)
        self.assertEqual(typed("81 cm"), 32)
        self.assertFalse(self._width_hint()["shown"], "a width that was understood shows a hint")
        # UX: a width that isn't understood keeps the last good one and says
        # so under the field, with examples, and doesn't raise a red toast.
        self.assertEqual(typed("nonsense"), 32, "a bad width changed the door")
        hint = self._width_hint()
        self.assertTrue(hint["shown"], hint)
        self.assertEqual(hint["text"], "Kept 2 ft 8 in. Try 2\u2032 8\u2033, 32 in or 81 cm.", hint)
        self.assertEqual(hint["value"], "2 ft 8 in", hint)
        self.assertFalse(hint["errToast"], "a width that wasn't understood raised a red toast: %r" % hint)
        self._shot("b4-1920-width-hint.png")
        self.assertEqual(press("Wider"), 34)
        self.assertFalse(self._width_hint()["shown"], "the hint stayed after the width changed")
        self.assertEqual(press("Wider"), 36)
        self.assertEqual(press("Narrower"), 34)
        self.assertEqual(press("2\u20328\u2033"), 32, "the 2'8\" preset")
        self._shot("b4-1920-door-width.png")
        self.assertEqual(typed("40 ft"), 14 * 12, "a door wider than its 14 ft wall")
        op = b.execute_script("const o = Store.floor().openings[0]; return [o.at, o.w]")
        self.assertGreaterEqual(op[0], 26 - 1e-6, op)
        self.assertLessEqual(op[0] + op[1], 40 + 1e-6, op)
        self.assertEqual(typed("2'8\""), 32)
        self._settled_or_why()
        saved = store.draft().doc
        self.assertEqual([o["width"] for o in saved["openings"]], [32], saved["openings"])

    def _width_tools(self, inches):
        """typed(text) and press(label) for the selected opening's width,
        each waiting for the door and the inspector to settle."""
        from selenium.webdriver.common.keys import Keys
        b = self.browser

        def settle():
            return self._stable("const o = Store.floor().openings.find((x) => x.id === (Store.S.selection || {}).id);"
                                " const f = document.querySelector('input[aria-label=\"Width\"]');"
                                " return [o && o.w, o && o.at, f && f.value]")

        def typed(text):
            f = b.find_element("css selector", 'input[aria-label="Width"]')
            f.click()
            f.send_keys(Keys.CONTROL, "a")
            f.send_keys(text, Keys.ENTER)
            settle()
            return inches()

        def press(label):
            b.execute_script("""
                const bs = [...document.querySelectorAll('button')].filter((x) => x.offsetParent
                  && (x.getAttribute('aria-label') === arguments[0] || x.textContent.trim() === arguments[0]));
                bs[bs.length - 1].click();""", label)
            settle()
            return inches()
        return typed, press

    def _width_hint(self):
        return self.browser.execute_script("""
            const n = document.querySelector('.wnote'), f = document.querySelector('input[aria-label="Width"]');
            const t = document.getElementById('toast');
            return {shown: !!(n && !n.hidden && n.offsetParent), text: n && n.textContent, value: f && f.value,
                    errToast: !!(t && !t.hidden && t.classList.contains('err') && /width/i.test(t.textContent)), toast: t && t.textContent};""")

    def test_a_door_is_no_wider_than_its_stretch_of_a_shared_side(self):
        """Reviewer on #32: the width was held to the room's whole side, but
        a side shared with two rooms is saved as one wall per stretch and a
        door must fit on one. A door on the hall's 9 ft 6 in stretch with
        the entry could be typed out to 12 ft; the save was refused and
        every later edit was stuck. Typed widths, Wider and the presets are
        all held to the stretch, and it saves."""
        self._write_draft(self.rooms_doc(self.HALL_ROOMS))
        self.open_editor(1920, 1080)
        self._wait_project()
        self._settled()
        b = self.browser
        self._place_opening(38, 35.5, "door")
        oid = b.execute_script("const o = Store.floor().openings[0]; Store.select('opening', o.id); return o.id")
        self._until("return document.querySelector('input[aria-label=\"Width\"]')")
        inches = lambda: b.execute_script(
            "const o = Store.floor().openings.find((x) => x.id === arguments[0]); return Math.round(o.w * 12 * 1000) / 1000", oid)
        span = lambda: b.execute_script(
            "const o = Store.floor().openings.find((x) => x.id === arguments[0]); return [o.at, o.at + o.w]", oid)
        typed, press = self._width_tools(inches)
        self.assertEqual(typed("12 ft"), 114, "a door wider than its 9 ft 6 in stretch")
        a, z = span()
        self.assertGreaterEqual(a, 30.5 - 1e-6, (a, z))
        self.assertLessEqual(z, 40 + 1e-6, "the door runs past the entry onto the stairs' stretch: %r" % ((a, z),))
        self._settled_or_why()
        typed("2'8\"")
        for _ in range(12):
            press("Wider")
        self.assertLessEqual(inches(), 114)
        a, z = span()
        self.assertLessEqual(z, 40 + 1e-6, (a, z))
        presets = b.execute_script("""return [...document.querySelectorAll('button')].filter((x) => x.offsetParent
            && /^\\d+\\u2032/.test(x.textContent.trim())).map((x) => x.textContent.trim())""")
        self.assertTrue(presets, "no width presets")
        self._shot("b4-1920-door-on-stretch.png")
        self._settled_or_why()
        ops, _ = self._saved_opening_walls()
        self.assertEqual([o["wall"] for o in ops], [((30.5, 35.5), (40, 35.5))], ops)

    def test_a_door_type_change_at_a_join_keeps_it_on_its_stretch(self):
        """Reviewer on #32: a 28 in door ending just short of where the
        entry meets the stairs, changed to Double, was widened first and
        its stretch worked out after, from the wider door's centre, which by
        then was past the join: the door jumped onto the hall's stretch with
        the stairs. A type change keeps the door's centre on the stretch it
        is on and fits it there."""
        self._write_draft(self.rooms_doc(self.HALL_ROOMS))
        self.open_editor(1920, 1080)
        self._wait_project()
        self._settled()
        b = self.browser
        self._place_opening(38, 35.5, "door")
        oid = b.execute_script("const o = Store.floor().openings[0]; Store.select('opening', o.id); return o.id")
        self._until("return document.querySelector('input[aria-label=\"Width\"]')")
        inches = lambda: b.execute_script(
            "const o = Store.floor().openings.find((x) => x.id === arguments[0]); return Math.round(o.w * 12 * 1000) / 1000", oid)
        typed, press = self._width_tools(inches)
        self.assertEqual(typed("28 in"), 28)
        # Slide it up to the join: it ends at 39.9 ft.
        b.execute_script("""const o = Store.floor().openings.find((x) => x.id === arguments[0]);
            Store.mutate(() => { o.at = 39.9 - o.w; }, 'move');""", oid)
        self._settled_or_why()
        self.assertEqual(press("Double"), 60, "a double door isn't 5 ft")
        a, z = b.execute_script(
            "const o = Store.floor().openings.find((x) => x.id === arguments[0]); return [o.at, o.at + o.w]", oid)
        self.assertGreaterEqual(a, 30.5 - 1e-6, (a, z))
        self.assertLessEqual(z, 40 + 1e-6, "the double door moved past the join onto the stairs' stretch: %r" % ((a, z),))
        self.assertAlmostEqual(a, 35, places=3, msg="the double door isn't pushed back from the join: %r" % ((a, z),))
        self._settled_or_why()
        ops, _ = self._saved_opening_walls()
        self.assertEqual([(o["kind"], o["wall"]) for o in ops], [("double", ((30.5, 35.5), (40, 35.5)))], ops)
        self._shot("b4-1920-double-at-join.png")

    def test_rooms_and_doors_added_after_reopening_save(self):
        """#33: new rooms, doors and windows got ids that were unique only
        within one editing session, so after reopening the editor the next
        ones repeated an earlier session's ids and the draft stopped saving
        ("... is used twice"). Two sessions, each adding a room and a door
        the way the admin does; both save, with no id used twice."""
        doc = self.rooms_doc([("Den", 0, 0, 10, 10), ("Far", 30, 0, 10, 10)])
        self._write_draft(doc)
        b = self.browser
        for session, (x0, delete_den) in enumerate(((14, False), (1, True)), 1):
            with self.subTest(session=session):
                self.open_editor(1440, 900)
                self._wait_project()
                self._settled()
                if delete_den:
                    # Back to two rooms, so the next one is auto-named (and
                    # given the raw id) the first session's room had.
                    b.execute_script("Store.select('room', Store.floor().rooms.find((r) => r.name === 'Den').id);"
                                     "Canvas.deleteSelected()")
                    time.sleep(0.3)
                b.execute_script("Store.select(null); Store.setTool('rect')")
                time.sleep(0.2)
                p = self._poly_pt(x0, 2)
                px = b.execute_script("return Canvas.screenOf(1, 0).x - Canvas.screenOf(0, 0).x")
                self._drag(p, [(8 * px, 6 * px)])
                b.execute_script("Store.setTool('select')")
                names = b.execute_script("return Store.floor().rooms.map((r) => r.name)")
                self.assertEqual(len(names), 3, names)
                self.assertEqual(names[-1], "Room 3", names)
                self._place_opening(x0 + 4, 8, "door")
                self._place_opening(x0 + 4, 2, "window")
                self._settled_or_why()
                saved = store.draft().doc
                schema.validate(saved, lambda _m: True)
                self.assertEqual(len(saved["rooms"]), 3, saved["rooms"])
                self.assertEqual(len(saved["openings"]), 2 * session, saved["openings"])

    def _saved_opening_walls(self):
        """The saved draft's openings as {kind, wall: ((x1, y1), (x2, y2))}
        in feet, the wall sorted, plus the document."""
        saved = store.draft().doc
        schema.validate(saved, lambda _m: True)
        vx = {v["id"]: (v["x"] / 12, v["y"] / 12) for v in saved["vertices"]}
        ed = {e["id"]: tuple(sorted((vx[e["v1"]], vx[e["v2"]]))) for e in saved["edges"]}
        return [{"kind": o["kind"], "wall": ed[o["edge"]], "id": o["id"]} for o in saved["openings"]], saved

    def test_an_l_shaped_room_takes_a_door_on_every_wall_after_reopening(self):
        """#30/#27/#33 together, as the Sun Peaks plan is drawn: an
        L-shaped entry with a door on each of its six walls (the long wall
        and both notch walls among them) saves, opens again with every
        door where it was, and saves again after another door is added."""
        self._write_draft(self.rooms_doc([self.L_ENTRY]))
        doors = [((28.25, 35.5), ((26, 35.5), (30.5, 35.5))), ((30.5, 33.25), ((30.5, 31), (30.5, 35.5))),
                 ((35, 31), ((30.5, 31), (40, 31))), ((40, 37), ((40, 31), (40, 42.5))),
                 ((33, 42.5), ((26, 42.5), (40, 42.5))), ((26, 39), ((26, 35.5), (26, 42.5)))]
        self.open_editor(1920, 1080)
        self._wait_project()
        self._settled()
        for (x, y), _wall in doors:
            self._place_opening(x, y, "door")
        self.assertEqual(self.browser.execute_script("return Store.floor().openings.length"), 6)
        self._settled_or_why()
        self._shot("b4-1920-l-room-six-doors.png")
        ops, _ = self._saved_opening_walls()
        self.assertEqual(sorted(o["wall"] for o in ops), sorted(w for _p, w in doors), ops)
        first_ids = {o["id"] for o in ops}
        # Close and open the editor again: the same six doors, then one more.
        self.open_editor(1920, 1080)
        self._wait_project()
        self._settled()
        b = self.browser
        back = b.execute_script("""
            const r = Store.floor().rooms[0];
            return Store.floor().openings.map((o) => { const e = PlanScene.openingEdgeOf(r, o); return e && [e.a, e.b].sort(); });""")
        self.assertEqual(len(back), 6, back)
        self.assertTrue(all(back), "a door came back off its wall: %r" % back)
        self._place_opening(29, 42.5, "window")
        self._settled_or_why()
        ops, saved = self._saved_opening_walls()
        self.assertEqual(len(ops), 7, ops)
        self.assertTrue(first_ids <= {o["id"] for o in ops}, "a door changed id after reopening")
        ids = [x["id"] for k in ("vertices", "edges", "rooms", "openings") for x in saved[k]]
        self.assertEqual(len(ids), len(set(ids)), "an id is used twice")
        self.assertIn({"kind": "window", "wall": ((26, 42.5), (40, 42.5))}, [{"kind": o["kind"], "wall": o["wall"]} for o in ops])

    HALL_ROOMS = [("Hall", 30.5, 31, 25, 4.5), ("Entry", 26, 35.5, 14, 7), ("Stairs", 40, 35.5, 15.5, 7)]

    def _side_kinds(self, room):
        """The wall-kind controls in `room`'s inspector: {aria-label: pressed}."""
        b = self.browser
        b.execute_script("Store.select('room', Store.floor().rooms.find((r) => r.name === arguments[0]).id)", room)
        self._until("""const r = Store.floor().rooms.find((x) => x.name === arguments[0]);
            return Store.S.selection && Store.S.selection.id === r.id
              && [...document.querySelectorAll('.seg[aria-label]')].some((g) => / wall/.test(g.getAttribute('aria-label')))""", room)
        return self._stable("""
            const out = {};
            for (const g of document.querySelectorAll('.seg[aria-label]')) {
              if (!/ wall/.test(g.getAttribute('aria-label'))) continue;
              const on = g.querySelector('button[aria-pressed="true"]');
              out[g.getAttribute('aria-label')] = on ? on.textContent : null;
            }
            return out;""")

    def _pick_side(self, room, label, kind):
        self._side_kinds(room)
        self.browser.execute_script("""
            const g = [...document.querySelectorAll('.seg[aria-label]')].find((x) => x.getAttribute('aria-label') === arguments[0]);
            [...g.querySelectorAll('button')].find((x) => x.textContent === arguments[1]).click();""", label, kind)
        self._until("""
            const g = [...document.querySelectorAll('.seg[aria-label]')].find((x) => x.getAttribute('aria-label') === arguments[0]);
            const on = g && g.querySelector('button[aria-pressed="true"]');
            return on && on.textContent === arguments[1];""", label, kind, msg="%s's %s didn't turn %s" % (room, label, kind))

    def test_one_side_shared_with_two_rooms_takes_two_wall_kinds(self):
        """#34: the hall's south side is shared with the entry (open
        archway) and the stairs (a railing), but the inspector had one
        control for the whole side, so both stretches saved as one kind. A
        side shared with several rooms, or with one along part of it, gets
        a control per stretch, and each keeps its own kind after saving and
        reopening."""
        self._write_draft(self.rooms_doc(self.HALL_ROOMS))
        self.open_editor(1920, 1080)
        self._wait_project()
        self._settled()
        hall = self._side_kinds("Hall")
        self.assertIn("South wall, 9 ft 6 in with Entry", hall, hall)
        self.assertIn("South wall, 15 ft 6 in with Stairs", hall, hall)
        # The report's order: the hall's side open, the stairs' railing,
        # then the entry's stretch open.
        self._pick_side("Hall", "South wall, 9 ft 6 in with Entry", "Open")
        self._pick_side("Hall", "South wall, 15 ft 6 in with Stairs", "Open")
        self._pick_side("Stairs", "North wall", "Half wall")
        entry = self._side_kinds("Entry")
        self.assertEqual(entry.get("North wall, 4 ft 6 in outside"), "Wall", entry)
        self._pick_side("Entry", "North wall, 9 ft 6 in with Hall", "Open")
        hall = self._side_kinds("Hall")
        self.assertEqual((hall["South wall, 9 ft 6 in with Entry"], hall["South wall, 15 ft 6 in with Stairs"]), ("Open", "Half wall"), hall)
        self._shot("b4-1920-split-side.png")
        self._settled_or_why()
        saved = store.draft().doc
        schema.validate(saved, lambda _m: True)
        vx = {v["id"]: (v["x"] / 12, v["y"] / 12) for v in saved["vertices"]}
        kinds = {tuple(sorted((vx[e["v1"]], vx[e["v2"]]))): e["kind"] for e in saved["edges"]}
        self.assertEqual(kinds[((30.5, 35.5), (40, 35.5))], "open", kinds)
        self.assertEqual(kinds[((40, 35.5), (55.5, 35.5))], "half", kinds)
        self.assertEqual(kinds[((26, 35.5), (30.5, 35.5))], "wall", kinds)
        # Reopen: each stretch keeps its kind.
        self.open_editor(1920, 1080)
        self._wait_project()
        self._settled()
        hall = self._side_kinds("Hall")
        self.assertEqual((hall["South wall, 9 ft 6 in with Entry"], hall["South wall, 15 ft 6 in with Stairs"]), ("Open", "Half wall"), hall)

    def _saved_kinds_at(self, y):
        saved = store.draft().doc
        schema.validate(saved, lambda _m: True)
        vx = {v["id"]: (v["x"] / 12, v["y"] / 12) for v in saved["vertices"]}
        out = {}
        for e in saved["edges"]:
            a, c = vx[e["v1"]], vx[e["v2"]]
            if a[1] == y and c[1] == y:
                out.setdefault((min(a[0], c[0]), max(a[0], c[0])), set()).add(e["kind"])
        return out

    def test_split_wall_kinds_stay_on_their_stretches_when_the_rooms_move(self):
        """Reviewer on #34: the split side's kinds were kept at plan
        positions, so moving the hall, entry and stairs together 10 ft put
        the railing on the hall-entry stretch and the opening on the
        entry's outside wall. The kinds belong to the stretch between the
        same two rooms and move with them, and a save puts them on the
        walls where the rooms are now."""
        self._write_draft(self.rooms_doc(self.HALL_ROOMS))
        self.open_editor(1920, 1080)
        self._wait_project()
        self._settled()
        b = self.browser
        self._pick_side("Hall", "South wall, 9 ft 6 in with Entry", "Open")
        self._pick_side("Hall", "South wall, 15 ft 6 in with Stairs", "Half wall")
        self._settled_or_why()
        # One move of all three rooms, as the end of a drag applies it.
        b.execute_script("Store.select(null); Store.mutate(() => { for (const r of Store.floor().rooms) r.rect[0] += 10; }, 'move')")
        self._until("return Store.floor().rooms[0].rect[0] === 40.5")
        hall = self._side_kinds("Hall")
        self.assertEqual((hall.get("South wall, 9 ft 6 in with Entry"), hall.get("South wall, 15 ft 6 in with Stairs")), ("Open", "Half wall"), hall)
        entry = self._side_kinds("Entry")
        self.assertEqual((entry.get("North wall, 4 ft 6 in outside"), entry.get("North wall, 9 ft 6 in with Hall")), ("Wall", "Open"), entry)
        self._shot("b4-1920-split-side-moved.png")
        self._settled_or_why()
        kinds = self._saved_kinds_at(35.5)
        self.assertEqual(kinds, {(36, 40.5): {"wall"}, (40.5, 50): {"open"}, (50, 65.5): {"half"}}, kinds)
        # Reopened, the same.
        self.open_editor(1920, 1080)
        self._wait_project()
        self._settled()
        hall = self._side_kinds("Hall")
        self.assertEqual((hall.get("South wall, 9 ft 6 in with Entry"), hall.get("South wall, 15 ft 6 in with Stairs")), ("Open", "Half wall"), hall)

    def test_a_new_floor_never_takes_a_deleted_floor_s_place(self):
        """Reviewer on #33: a new floor's id was made from its name, so a
        floor deleted and added again (in the same page, or after reopening
        the editor) came back with the deleted floor's id, and a More
        controls entry left on the deleted floor moved onto the unrelated
        new one. Every new floor has its own id; the entry goes to the
        first floor."""
        self._write_draft(self.rooms_doc([("Den", 0, 0, 10, 10)]))
        self.open_editor(1440, 900)
        self._wait_project()
        self._settled()
        b = self.browser
        add = "BDHShell._test.addFloor(null, 'indoor', 'below'); return Store.S.project.floors.length"
        delete = """Store.mutate((P) => { P.floors = P.floors.filter((x) => x.name !== 'Floor 2'); }, 'delete floor');
            Store.S.activeFloorId = Store.S.project.floors[0].id; Store.select(null); Store.emit('floor');"""
        self.assertEqual(b.execute_script(add), 2)
        self._settled_or_why()
        saved = store.draft().doc
        main, first = [f["id"] for f in saved["floors"]]
        # A More controls entry (no pin) on the new floor.
        self._leave_editor()
        d = store.draft()
        doc = d.doc
        doc["devices"].append({"id": U(), "entity_id": "light.loose", "label": "Loose", "icon": "ceiling", "kind": "light", "floor": first,
                               "counts_as": "inside", "in_floor_off": True, "hidden": False, "in_more_controls": True})
        store.save_draft(doc, d.revision)
        seen = {main, first}
        for session in (1, 2):
            with self.subTest(session=session):
                self.open_editor(1440, 900)
                self._wait_project()
                self._settled()
                ids = b.execute_script("return Store.S.project.floors.map((f) => f.id)")
                self.assertEqual(len(ids), 2, ids)
                # Delete Floor 2 and add one again, twice in this page.
                for _ in range(2):
                    b.execute_script(delete)
                    self.assertEqual(b.execute_script(add), 2)
                    self._settled_or_why()
                    saved = store.draft().doc
                    now = [f["id"] for f in saved["floors"]]
                    self.assertEqual(now[0], main, now)
                    self.assertNotIn(now[1], seen, "the new floor took a deleted floor's id")
                    seen.add(now[1])
                    loose = next(x for x in saved["devices"] if x["entity_id"] == "light.loose")
                    self.assertEqual(loose["floor"], main, "the deleted floor's More controls entry moved to the new floor")

    def test_door_and_window_marks_have_an_outline_over_a_trace_photo(self):
        """UX on #28: over a light trace photo the doors' leaves and swings
        and the windows' glass, thin light lines, all but vanished. Each has
        a dark outline under it while a photo is traced; the live room size
        has one too."""
        m = plan_media.store(io.BytesIO(make_image("JPEG", (200, 100), color=(236, 233, 226))))
        doc = self.rooms_doc([("Great room", 0, 0, 20, 15)], openings=[(0, "bottom", 4, 3, "door", None), (0, "top", 8, 4, "window", None)])
        # The photo runs well below the room, so Fit takes that space in and a
        # room dragged out there lies on the photo, clear of the bubble.
        doc["floors"][0]["background"] = {"media_id": str(m.pk), "x": -24, "y": -24, "w": 288, "h": 420,
                                          "rotation": 0, "opacity": 0.9, "locked": True, "visible": True}
        self._write_draft(doc)
        self.open_editor(1440, 900)
        self._wait_project()
        b = self.browser
        got = self._until("""
            const marks = [...document.querySelectorAll('#fps-openings line, #fps-openings path')];
            const halos = marks.filter((x) => x.classList.contains('bdh-mark-halo'));
            if (!marks.length) return null;
            return {marks: marks.length, halos: halos.length,
                    dark: halos.every((x) => x.getAttribute('stroke') === '#0b1018'),
                    under: halos.every((x) => { const nx = x.nextElementSibling; return nx && !nx.classList.contains('bdh-mark-halo'); }),
                    wider: halos.every((x) => Number(x.getAttribute('stroke-width')) > Number(x.nextElementSibling.getAttribute('stroke-width'))),
                    pe: halos.every((x) => getComputedStyle(x).pointerEvents === 'none')};""")
        self._shot("b4-1440-marks-over-trace.png")
        self.assertGreaterEqual(got["halos"], 2, "no outline under the door and window marks: %r" % got)
        self.assertTrue(got["dark"] and got["under"] and got["wider"] and got["pe"], got)
        # The live size label while a room is dragged out.
        b.execute_script("Store.select(null); Store.setTool('rect')")
        self._until("return Store.S.tool === 'rect'")
        p = self._poly_pt(2, 19)  # on the photo below the room
        px = b.execute_script("return Canvas.screenOf(1, 0).x - Canvas.screenOf(0, 0).x")
        self._mouse("mouseMoved", p["x"], p["y"], 0)
        self._mouse("mousePressed", p["x"], p["y"], 1)
        for i in range(1, 11):
            self._mouse("mouseMoved", p["x"] + 10 * px * i / 10, p["y"] + 6 * px * i / 10, 1)
        lab = self._until("""const t = document.querySelector('[data-rect-size]');
            return t && {stroke: t.getAttribute('stroke'), sw: Number(t.getAttribute('stroke-width')), order: t.getAttribute('paint-order'), fill: t.getAttribute('fill')}""")
        self._shot("b4-1440-size-over-trace.png")
        self._mouse("mouseReleased", p["x"] + 10 * px, p["y"] + 6 * px, 0)
        self.assertEqual((lab["stroke"], lab["order"]), ("#0b1018", "stroke"), lab)
        self.assertGreater(lab["sw"], 0, lab)

    HA_DECK = [
        {"entity_id": "cover.deck_screen", "state": "open", "attributes": {"friendly_name": "Deck screen"}},
        {"entity_id": "light.porch", "state": "off", "attributes": {"friendly_name": "Porch"}},
        {"entity_id": "light.living", "state": "off", "attributes": {"friendly_name": "Living"}},
        {"entity_id": "switch.deck_heaters", "state": "off", "attributes": {"friendly_name": "Deck heaters"}},
    ]

    def _open_with_ha(self, doc, states, width=1920, height=1080):
        self._write_draft(doc)
        p = patch("device_control.plan_views.get_all_states", return_value=states)
        p.start()
        self.addCleanup(p.stop)
        self.open_editor(width, height)
        self._wait_project()
        self._settled()

    def test_outdoor_shades_and_pins_count_as_outside(self):
        """#36: a shade put on an outdoor room's window, and a light pinned
        outside every room, counted as Inside (so the floor's "turn
        everything off" took the deck screen and the porch light), and a
        shade had no Counts as control to fix it. Both now count as Outside,
        a pin in an indoor room still counts as Inside, and the window's
        Shade block has a working Counts as control."""
        doc = self.rooms_doc([("Deck", 0, 0, 12, 8), ("Living", 0, 8, 12, 10)],
                             openings=[(0, "top", 3, 3, "window", None)])
        doc["rooms"][0]["outdoor"] = True
        self._open_with_ha(doc, self.HA_DECK)
        b = self.browser
        b.execute_script("""
            const f = Store.floor(), op = f.openings[0];
            BDHShell._test.startPlacing({entity_id: 'cover.deck_screen', name: 'Deck screen'}, 'shade');
            Store.select('opening', op.id);
            for (const [eid, x, y] of [['light.porch', 6, -3], ['light.living', 6, 12]]) {
              BDHShell._test.startPlacing({entity_id: eid, name: eid}, 'light');
              Canvas.placeType(Store.S.armed.typeKey, {x, y});
              BDHShell.stopPlacing();
            }
            Store.select('opening', op.id);""")
        self._until("return document.querySelector('[aria-label=\"Shade counts as\"]')")
        got = b.execute_script("""
            const f = Store.floor(), op = f.openings[0];
            const ca = (eid) => { const it = f.items.find((i) => i.entity === eid); return it && it.props.bdh.counts_as; };
            const g = document.querySelector('[aria-label="Shade counts as"]');
            return {shade: op.bdh.shade.counts_as, porch: ca('light.porch'), living: ca('light.living'),
                    control: g ? [...g.querySelectorAll('button')].map((x) => [x.textContent, x.getAttribute('aria-pressed')]) : null};""")
        self.assertEqual((got["shade"], got["porch"], got["living"]), ("outside", "outside", "inside"), got)
        self.assertEqual(got["control"], [["Inside", "false"], ["Outside", "true"]], got)
        self._shot("b4-1920-shade-counts-as.png")
        b.execute_script("[...document.querySelectorAll('[aria-label=\"Shade counts as\"] button')][0].click()")
        self._until("return Store.floor().openings[0].bdh.shade.counts_as === 'inside'")
        self._settled_or_why()
        saved = store.draft().doc
        by_ent = {x["entity_id"]: x["counts_as"] for x in saved["devices"]}
        self.assertEqual(by_ent, {"cover.deck_screen": "inside", "light.porch": "outside", "light.living": "inside"}, saved["devices"])
        # Reviewer: the outdoor light was labelled Outside but still saved
        # with Floor off on (from the floor's kind), so Floor off took it.
        off = {x["entity_id"]: x["in_floor_off"] for x in saved["devices"] if x["kind"] == "light"}
        self.assertEqual(off, {"light.porch": False, "light.living": True}, saved["devices"])
        self.assertEqual(store.floor_off_targets(saved, saved["floors"][0]["id"]), ["light.living"])

    def test_a_shared_shade_counts_as_the_same_on_every_window(self):
        """Reviewer on #36: a shade on two windows kept a copy of its
        settings on each, and Counts as changed only the selected window's
        copy, so a later save of anything else (a room renamed) put the
        other copy's value back. One shade has one setting, wherever it is
        changed, and it survives the next save."""
        doc = self.rooms_doc([("Deck", 0, 0, 12, 8)], openings=[(0, "top", 2, 3, "window", "cover.deck_screen"),
                                                                (0, "bottom", 7, 3, "window", None)])
        doc["openings"][1]["device"] = doc["openings"][0]["device"]
        self._open_with_ha(doc, self.HA_DECK)
        b = self.browser
        self.assertEqual(b.execute_script("return Store.floor().openings.map((o) => o.bdh.shade && o.bdh.shade.entity_id)"),
                         ["cover.deck_screen", "cover.deck_screen"])
        b.execute_script("Store.select('opening', Store.floor().openings[1].id)")
        self._until("return document.querySelector('[aria-label=\"Shade counts as\"]')")
        b.execute_script("[...document.querySelectorAll('[aria-label=\"Shade counts as\"] button')].find((x) => x.textContent === 'Outside').click()")
        got = self._until("const c = Store.floor().openings.map((o) => o.bdh.shade.counts_as);"
                          " return c.every((x) => x === 'outside') && c", msg="only one window's copy of the shade changed")
        self.assertEqual(got, ["outside", "outside"])
        self._settled_or_why()
        dev = lambda: [x["counts_as"] for x in store.draft().doc["devices"] if x["entity_id"] == "cover.deck_screen"]
        self.assertEqual(dev(), ["outside"])
        rev = store.draft().revision
        b.execute_script("Store.mutate(() => { Store.floor().rooms[0].name = 'Back deck'; }, 'rename')")
        self._settled_or_why()
        self.assertGreater(store.draft().revision, rev, "the rename didn't save")
        self.assertEqual([r["name"] for r in store.draft().doc["rooms"]], ["Back deck"])
        self.assertEqual(dev(), ["outside"], "the next save put the shade back inside")
        # The other window shows the same setting.
        b.execute_script("Store.select('opening', Store.floor().openings[0].id)")
        self._until("return document.querySelector('[aria-label=\"Shade counts as\"]')")
        self.assertEqual(b.execute_script(
            "return [...document.querySelectorAll('[aria-label=\"Shade counts as\"] button')].map((x) => x.getAttribute('aria-pressed'))"),
            ["false", "true"])

    def test_a_searched_switch_is_linked_as_soon_as_it_is_placed(self):
        """#37: switches come only from a search, not the preloaded list the
        editor checks links against, so a just-placed switch was drawn as
        missing (red "!") and counted under Attention until a reload. Every
        way an entity is picked (place, put on a window, change a link) adds
        it to that list."""
        self._open_with_ha(self.rooms_doc([("Deck", 0, 0, 12, 8)], openings=[(0, "top", 3, 3, "window", None)]),
                           self.HA_DECK + [{"entity_id": "switch.pump", "state": "off",
                                            "attributes": {"friendly_name": "Pump"}}])
        b = self.browser
        self.assertFalse(b.execute_script("return Store.S.entities.some((e) => e.entity_id === 'switch.deck_heaters')"),
                         "the switch was preloaded, so this test proves nothing")
        b.set_script_timeout(20)
        got = b.execute_async_script("""
            const done = arguments[0];
            (async () => {
              const [e] = await BDHEditor.searchEntities('deck heaters');
              BDHShell._test.startPlacing(e, 'switch');
              Canvas.placeType(Store.S.armed.typeKey, {x: 6, y: 4});
              BDHShell.stopPlacing();
              const d = BDHEditor.allDevices().find((x) => x.entity === 'switch.deck_heaters');
              done({found: e && e.entity_id, status: d && BDHEditor.deviceStatus(d.entity), ha: API.state.haOk,
                    missing: BDHEditor.allDevices().filter((x) => BDHEditor.deviceStatus(x.entity) === 'missing').map((x) => x.entity)});
            })().catch((err) => done({error: String(err && err.stack || err)}));""")
        self.assertNotIn("error", got, got.get("error"))
        self.assertEqual(got["found"], "switch.deck_heaters", got)
        self.assertTrue(got["ha"], got)
        self.assertEqual(got["status"], "ok", got)
        self.assertEqual(got["missing"], [], got)
        # The entity picker (a pin's Change entity, a window's shade) goes
        # through the same door: pick a searched-only switch there.
        got = b.execute_async_script("""
            const done = arguments[0];
            (async () => {
              let picked = null;
              BDHEditor.entityPicker('Entity', ['switch'], (e) => { picked = e.entity_id; });
              const inp = document.querySelector('.xmodal input');
              inp.value = 'pump'; inp.dispatchEvent(new Event('input'));
              for (let i = 0; i < 40 && !picked; i++) {
                await new Promise((ok) => setTimeout(ok, 100));
                const row = [...document.querySelectorAll('.xmodal .list > *')].find((r) => /switch\\.pump/.test(r.textContent));
                if (row) row.click();
              }
              done({picked, known: Store.S.entities.some((x) => x.entity_id === 'switch.pump')});
            })().catch((err) => done({error: String(err && err.stack || err)}));""")
        self.assertNotIn("error", got, got.get("error"))
        self.assertEqual(got, {"picked": "switch.pump", "known": True})

    def test_a_fireplace_is_drawn_at_its_own_size(self):
        """#35: the Furniture palette's Fireplace was FPS's round fire pit, so
        it drew a 4 ft circle whatever its width and depth. It is its own
        piece now: 5 x 1.5 ft by default, drawn as a box at whatever size it
        is given, and saved as a BDH fireplace."""
        from selenium.webdriver.support.ui import WebDriverWait
        doc = self.rooms_doc([("Great room", 0, 0, 20, 15)])
        self._write_draft(doc)
        self.open_editor(1440, 900)
        self._wait_project()
        b = self.browser
        b.execute_script("""[...document.querySelectorAll('button')].find((x) => x.textContent.trim() === 'Furniture').click();""")
        WebDriverWait(b, 10).until(lambda br: br.execute_script(
            "return [...document.querySelectorAll('#xpalBd .tile')].some((x) => x.textContent.trim() === 'Fireplace')"))
        b.execute_script("[...document.querySelectorAll('#xpalBd .tile')].find((x) => x.textContent.trim() === 'Fireplace').click()")
        armed = b.execute_script("return Store.S.armed && Store.S.armed.typeKey")
        self.assertEqual(armed, "furniture.fireplace")
        box_js = """
            const f = Store.floor(), it = f.items.filter((x) => x.kind === 'furniture').pop();
            const g = document.querySelector('#fps-furniture');
            const kids = g ? [...g.querySelectorAll('rect, path, circle, ellipse, polygon')] : [];
            const bb = kids.reduce((a, el) => { const r = el.getBoundingClientRect();
              if (!r.width) return a;
              return a ? {l: Math.min(a.l, r.left), t: Math.min(a.t, r.top), r: Math.max(a.r, r.right), b: Math.max(a.b, r.bottom)}
                : {l: r.left, t: r.top, r: r.right, b: r.bottom}; }, null);
            const a = Canvas.screenOf(0, 0), z = Canvas.screenOf(10, 0), ppf = (z.x - a.x) / 10;
            return {type: it && it.type, w: it && it.props.w, h: it && it.props.h,
                    circles: g ? g.querySelectorAll('circle, ellipse').length : -1,
                    bw: bb && (bb.r - bb.l) / ppf, bh: bb && (bb.b - bb.t) / ppf};"""
        b.execute_script("Canvas.placeType(Store.S.armed.typeKey, {x: 10, y: 3}); Store.arm(null);")
        time.sleep(0.4)
        got = b.execute_script(box_js)
        self.assertEqual((got["type"], got["w"], got["h"]), ("fireplace", 5, 1.5), got)
        self.assertEqual(got["circles"], 0, "drawn as a round fire pit: %r" % got)
        self.assertAlmostEqual(got["bw"], 5, delta=0.3, msg=got)
        self.assertAlmostEqual(got["bh"], 1.5, delta=0.3, msg=got)
        # Resized, it is drawn at the new size, not at a fixed one.
        b.execute_script("""const it = Store.floor().items.filter((x) => x.kind === 'furniture').pop();
            Store.mutate(() => { const x = Store.floor().items.find((y) => y.id === it.id); x.props.w = 8; x.props.h = 2; }, 'resize');""")
        time.sleep(0.4)
        got = b.execute_script(box_js)
        self.assertAlmostEqual(got["bw"], 8, delta=0.3, msg=got)
        self.assertAlmostEqual(got["bh"], 2, delta=0.3, msg=got)
        self._settled_or_why()
        fur = store.draft().doc["furniture"]
        self.assertEqual([(x["kind"], x["w"], x["h"]) for x in fur], [("fireplace", 96, 24)], fur)

    def test_the_trace_photo_shows_through_the_rooms(self):
        """#28: the trace photo was drawn under the room fills, so each room
        drawn on it hid that part of the photo and the next walls could no
        longer be traced. It is drawn over the fills (faintly) and under the
        walls, and never takes a click."""
        m = plan_media.store(io.BytesIO(make_image("JPEG", (200, 100))))
        doc = self.rooms_doc([("Great room", 0, 0, 20, 15)])
        doc["floors"][0]["background"] = {"media_id": str(m.pk), "x": 0, "y": 0, "w": 480, "h": 240,
                                          "rotation": 0, "opacity": 0.4, "locked": True, "visible": True}
        self._write_draft(doc)
        self.open_editor(1440, 900)
        self._wait_project()
        got = self.browser.execute_script("""
            const img = document.querySelector('image[data-bdh-trace]') || [...document.querySelectorAll('image')].find((x) => /media/.test(x.getAttribute('href') || ''));
            const fill = document.querySelector('#fps-flooring > *');
            const walls = document.querySelector('#fps-boundaries > *');
            const after = (a, b) => !!(a && b && (b.compareDocumentPosition(a) & Node.DOCUMENT_POSITION_FOLLOWING));
            return {img: !!img, fill: !!fill, walls: !!walls, layer: img && img.closest('g[id^=fps-]') && img.closest('g[id^=fps-]').id,
                    overFill: after(img, fill), underWalls: after(walls, img),
                    pe: img && getComputedStyle(img).pointerEvents};""")
        self.assertTrue(got["img"] and got["fill"] and got["walls"], got)
        self.assertTrue(got["overFill"], "the trace photo is under the room fills: %r" % got)
        self.assertTrue(got["underWalls"], "the trace photo covers the walls: %r" % got)
        self.assertEqual(got["pe"], "none", got)
        self._shot("b4-trace-over-rooms-1440.png")

    def test_a_room_s_size_shows_while_drawing_and_in_the_inspector(self):
        """#29: there was no way to see a room's size, so a plan couldn't be
        drawn to an architect's numbers. A rectangle shows its W x D live
        while it is dragged out, and the room inspector gives the size (or,
        for any other shape, the box it fits in) and the floor area."""
        self._open_empty_1440()
        b = self.browser
        b.execute_script("Store.select(null); Store.setTool('rect')")
        time.sleep(0.2)
        p = self._poly_pt(3, 3)
        px = b.execute_script("return Canvas.screenOf(1, 0).x - Canvas.screenOf(0, 0).x")
        x, y = p["x"], p["y"]
        self._mouse("mouseMoved", x, y, 0)
        self._mouse("mousePressed", x, y, 1)
        for i in range(1, 31):
            self._mouse("mouseMoved", x + 12 * px * i / 30, y + 10 * px * i / 30, 1)
        live = b.execute_script("const t = document.querySelector('[data-rect-size]'); return t && t.textContent")
        self._shot("b4-size-while-drawing-1440.png")
        self._mouse("mouseReleased", x + 12 * px, y + 10 * px, 0)
        time.sleep(0.3)
        self.assertEqual(live, "12 ft \u00d7 10 ft", "no live size while drawing")
        b.execute_script("Store.setTool('select'); Store.select('room', Store.floor().rooms[0].id)")
        time.sleep(0.3)
        size = b.execute_script("const t = document.querySelector('[data-room-size]'); return t && t.textContent")
        self.assertEqual(size, "Size 12 ft \u00d7 10 ft \u00b7 120 sq ft")
        # Any other shape: the box it fits in, and its real area.
        got = b.execute_script("return BDHEditor.roomSize(arguments[0])", [[0, 0], [20, 0], [20, 6], [8, 6], [8, 14], [0, 14]])
        self.assertEqual((got["rect"], got["area"]), (False, 184), got)
        self.assertEqual(got["text"], "20 ft \u00d7 14 ft \u00b7 184 sq ft")

    def test_the_guidance_bubble_never_blocks_the_plan(self):
        """#31: the "Tap a wall to add it" bubble sat at the top of the plan
        and took taps, so the top wall under it (and an item's toolbar)
        couldn't be reached. It sits at the bottom of the plan now, and only
        its buttons take a tap."""
        doc = self.rooms_doc([("Deck", 0, 0, 28, 10)])
        self._write_draft(doc)
        self.open_editor(1920, 1080)
        self._wait_project()
        b = self.browser
        b.execute_script("Store.select(null); Store.S.openingType = 'window'; Store.setTool('aperture')")
        time.sleep(0.3)
        got = b.execute_script("""
            const c = document.querySelector('.coach.auto'), r = c.getBoundingClientRect();
            const plan = document.querySelector('#canvasScroll').getBoundingClientRect();
            const sb = document.querySelector('.statusbar').getBoundingClientRect();
            const sp = c.querySelector('span').getBoundingClientRect();
            const btn = c.querySelector('button'), br = btn.getBoundingClientRect();
            const at = (x, y) => document.elementFromPoint(x, y);
            return {top: r.top, bottom: r.bottom, planTop: plan.top, planMid: (plan.top + plan.bottom) / 2, sbTop: sb.top,
                    textBlocks: !!at(sp.left + sp.width / 2, sp.top + sp.height / 2).closest('.coach'),
                    edgeBlocks: !!at(r.left + 4, r.top + r.height / 2).closest('.coach'),
                    buttonWorks: btn.contains(at(br.left + br.width / 2, br.top + br.height / 2)),
                    atButton: (() => { const e = at(br.left + br.width / 2, br.top + br.height / 2); return e && (e.tagName + '.' + e.className + ' ' + getComputedStyle(e).pointerEvents); })(),
                    btnPE: getComputedStyle(btn).pointerEvents, br: [br.left, br.top, br.width, br.height],
                    toasts: [...document.querySelectorAll('.toast')].map((t) => t.textContent + ' @' + JSON.stringify(t.getBoundingClientRect()))};""")
        self._shot("b4-coach-bottom-1920.png")
        self.assertFalse(got["textBlocks"], "the bubble's text takes taps: %r" % got)
        self.assertFalse(got["edgeBlocks"], "the bubble takes taps: %r" % got)
        self.assertTrue(got["buttonWorks"], "the bubble's Done button can't be tapped: %r" % got)
        self.assertGreater(got["top"], got["planMid"], "the bubble is over the top of the plan: %r" % got)
        self.assertLessEqual(got["bottom"], got["sbTop"], "the bubble covers the status bar: %r" % got)
        # A tap on the bubble's edge reaches the plan under it.

        hit = b.execute_script("""
            const c = document.querySelector('.coach.auto').getBoundingClientRect();
            const el = document.elementFromPoint(c.left + c.width / 2, c.top + 6);
            return el && (el.closest('.coach') ? 'coach' : el.closest('#canvasScroll, .xtap') ? 'plan' : el.className);""")
        self.assertEqual(hit, "plan")

    def test_the_guidance_bubble_and_a_long_toast_do_not_overlap(self):
        """#31 follow-up: on a phone a three-line error toast ("Entity list
        unavailable ...") covered the bubble and its Done button. The bubble
        rises above any toast, at every width."""
        doc = self.rooms_doc([("Deck", 0, 0, 28, 10)])
        self._write_draft(doc)
        b = self.browser
        for w, h in ((390, 844), (760, 900), (1280, 800), (1920, 1080)):
            with self.subTest(width=w):
                self.open_editor(w, h)
                self._wait_project()
                b.execute_script("Store.select(null); Store.setTool('rect');"
                                 "Panels.toast('Entity list unavailable (Home Assistant didn\\'t answer) — you can still type entity ids.', true)")
                self._until("const t = document.getElementById('toast'); return document.querySelector('.coach.auto button') && t && !t.hidden"
                            " && document.body.classList.contains('toast-on')")
                got = b.execute_script("""
                    const c = document.querySelector('.coach.auto'), t = document.getElementById('toast');
                    const r = c.getBoundingClientRect(), q = t.getBoundingClientRect();
                    const btn = c.querySelector('button').getBoundingClientRect();
                    const e = document.elementFromPoint(btn.left + btn.width / 2, btn.top + btn.height / 2);
                    return {coach: [r.left, r.top, r.right, r.bottom], toast: [q.left, q.top, q.right, q.bottom], hidden: t.hidden,
                            done: !!(e && e.closest('.coach'))};""")
                self._shot("b4-coach-toast-%d.png" % w)
                self.assertFalse(got["hidden"], got)
                c, t = got["coach"], got["toast"]
                overlap = c[0] < t[2] and t[0] < c[2] and c[1] < t[3] and t[1] < c[3]
                self.assertFalse(overlap, "the bubble and the toast overlap at %d px: %r" % (w, got))
                self.assertTrue(got["done"], "the bubble's Done button is covered at %d px: %r" % (w, got))
                b.execute_script("Store.setTool('select')")

    LONG_TOAST = "Panels.toast('Entity list unavailable (Home Assistant didn\\'t answer) — you can still type entity ids.', true)"
    BOXES_JS = """
        const box = (el) => { if (!el || el.hidden || !el.offsetParent) return null;
          const r = el.getBoundingClientRect(); return [r.left, r.top, r.right, r.bottom]; };
        const insp = document.body.classList.contains('insp-on') ? box(document.querySelector('.xinsp')) : null;
        return {W: window.innerWidth, toast: box(document.getElementById('toast')), coach: box(document.querySelector('.coach.auto')),
                tb: box(document.querySelector('.xtb')), plan: box(document.querySelector('.canvas-wrap')), insp,
                inspOn: document.body.classList.contains('insp-on')};"""

    @staticmethod
    def _overlap(a, c):
        return bool(a and c and a[0] < c[2] - 0.5 and c[0] < a[2] - 0.5 and a[1] < c[3] - 0.5 and c[1] < a[3] - 0.5)

    def test_a_long_toast_stays_on_the_plan_beside_the_inspector(self):
        """UX on #31: between ~900 and 1400 px the inspector floats over the
        right of the plan, and a long toast was centred on the window, so it
        slid under the inspector. It is centred on the plan the inspector
        leaves showing. With a door selected on the bottom wall after Fit and
        the door tool's bubble up, the bubble, the toast and the door's
        toolbar never overlap."""
        doc = self.rooms_doc([("Deck", 0, 0, 28, 10)], openings=[(0, "bottom", 12, 3, "door", None)])
        self._write_draft(doc)
        b = self.browser
        for w, h in ((900, 900), (1280, 800), (1400, 900), (1920, 1080)):
            with self.subTest(width=w):
                self.open_editor(w, h)
                self._wait_project()
                self._settled()
                b.execute_script("Store.select('opening', Store.floor().openings[0].id);")
                self._until("return document.body.classList.contains('insp-on') && document.querySelector('.xtb')",
                            msg="the inspector didn't open for the door at %d px" % w)
                b.execute_script(self.LONG_TOAST)
                got = self._until("const t = document.getElementById('toast'); return t && !t.hidden"
                                  " && document.body.classList.contains('toast-on') && (() => {%s})()" % self.BOXES_JS)
                self._shot("b4-toast-beside-inspector-%d.png" % w)
                t, ins, plan = got["toast"], got["insp"], got["plan"]
                self.assertIsNotNone(t, got)
                self.assertGreaterEqual(t[0], plan[0] - 0.5, "the toast runs off the plan at %d px: %r" % (w, got))
                if ins and ins[0] < plan[2] - 1:
                    self.assertLessEqual(t[2], ins[0] + 0.5, "the toast is under the inspector at %d px: %r" % (w, got))
                    mid, want = (t[0] + t[2]) / 2, (plan[0] + ins[0]) / 2
                    self.assertLess(abs(mid - want), 2, "the toast isn't centred on the plan at %d px: %r" % (w, got))
                # The door tool's bubble, the toast and the door's toolbar,
                # with the door on the bottom wall and the plan fitted.
                b.execute_script("Store.S.openingType = 'door'; Store.setTool('aperture');"
                                 "Store.select('opening', Store.floor().openings[0].id); Canvas.fit();" + self.LONG_TOAST)
                got = self._until("const t = document.getElementById('toast'); return t && !t.hidden"
                                  " && document.querySelector('.coach.auto') && document.querySelector('.xtb') && (() => {%s})()" % self.BOXES_JS,
                                  msg="the door tool's bubble or the door's toolbar didn't show at %d px" % w)
                got = self._stable(self.BOXES_JS)  # the bubble rises over the toast
                self._shot("b4-bubble-toast-toolbar-%d.png" % w)
                for x, y in (("coach", "toast"), ("coach", "tb"), ("toast", "tb")):
                    self.assertFalse(self._overlap(got[x], got[y]), "the %s and the %s overlap at %d px: %r" % (x, y, w, got))
                if got["insp"]:
                    for x in ("coach", "toast", "tb"):
                        self.assertFalse(self._overlap(got[x], got["insp"]), "the %s is under the inspector at %d px: %r" % (x, w, got))
                b.execute_script("Store.setTool('select'); Store.select(null)")

    def test_the_top_bar_and_preview_banner_fit_a_phone(self):
        """#38: at phone width the top bar ran off the screen (Close, Publish
        and the save state out of reach) and the Preview banner cut off its
        Back to editing button. Every control is on screen, at least 48 px,
        and nothing overlaps. UX follow-up: between 761 and ~900 px the
        one-row bar cut the floor tab to "M" and pushed + out of sight. The
        bar measures itself and takes two rows when one doesn't fit, with
        one floor or three."""
        doc = self.rooms_doc([("Great room", 0, 0, 20, 15)])
        three = json.loads(json.dumps(doc))
        three["floors"] += [{"id": U(), "name": "Upper floor", "order": 2, "kind": "indoor", "wall_screen": None},
                            {"id": U(), "name": "Lower level", "order": 3, "kind": "indoor", "wall_screen": None}]
        b = self.browser
        cases = [(1, w, h) for w, h in ((390, 844), (600, 900), (760, 900), (761, 900), (768, 900), (900, 900), (1024, 768), (1280, 800))]
        cases += [(3, w, h) for w, h in ((761, 900), (768, 900), (900, 900), (1024, 768), (1280, 800))]
        for floors, w, h in cases:
            with self.subTest(width=w, floors=floors):
                self._write_draft(three if floors == 3 else doc)
                self.open_editor(w, h)
                self._wait_project()
                self._settled()
                tabs = b.execute_script("""
                    const nav = document.getElementById('xfloors'), r = nav.getBoundingClientRect();
                    return {n: nav.querySelectorAll('button:not(.add)').length, nav: [r.left, r.right], W: window.innerWidth,
                            buttons: [...nav.querySelectorAll('button')].map((x) => { const q = x.getBoundingClientRect();
                              return {text: x.textContent, add: x.classList.contains('add'), l: q.left, r: q.right, w: q.width,
                                      clipped: x.scrollWidth > x.clientWidth + 1}; })};""")
                self.assertEqual(tabs["n"], floors, tabs)
                if w > 760:
                    for t in tabs["buttons"]:
                        what = "+" if t["add"] else t["text"]
                        self.assertGreaterEqual(t["l"], tabs["nav"][0] - 0.5, "%s is cut off at %d px: %r" % (what, w, tabs))
                        self.assertLessEqual(t["r"], tabs["nav"][1] + 0.5, "%s is cut off at %d px: %r" % (what, w, tabs))
                        self.assertLessEqual(t["r"], tabs["W"] + 0.5, "%s is off the screen at %d px: %r" % (what, w, tabs))
                        self.assertFalse(t["clipped"], "%s is clipped at %d px: %r" % (what, w, tabs))
                    self.assertTrue(any(t["add"] for t in tabs["buttons"]), tabs)
                got = b.execute_script("""
                    const W = window.innerWidth, nav = document.querySelector('.xnav');
                    const ids = ['bdhUndo', 'bdhRedo', 'bdhModeEdit', 'bdhModePreview', 'bdhPublish', 'bdhStatus'];
                    const close = [document.getElementById('bdhClose'), document.getElementById('bdhCloseI')].find((x) => x.offsetParent);
                    const els = ids.map((i) => document.getElementById(i)).concat([close]);
                    const rs = els.map((e) => { const r = e.getBoundingClientRect(); return {id: e.id, l: r.left, r: r.right, t: r.top, b: r.bottom, w: r.width, h: r.height}; });
                    const ws = document.querySelector('.workspace').getBoundingClientRect();
                    const over = [];
                    for (let i = 0; i < rs.length; i++) for (let j = i + 1; j < rs.length; j++) {
                      const a = rs[i], c = rs[j];
                      if (a.w && c.w && a.l < c.r - 1 && c.l < a.r - 1 && a.t < c.b - 1 && c.t < a.b - 1) over.push(a.id + '/' + c.id);
                    }
                    return {W, rs, over, navOverflow: nav.scrollWidth - nav.clientWidth, navBottom: nav.getBoundingClientRect().bottom, wsTop: ws.top};""")
                for r in got["rs"]:
                    if r["id"] == "bdhStatus":
                        continue
                    self.assertGreaterEqual(r["l"], 0, r)
                    self.assertLessEqual(r["r"], got["W"] + 0.5, "%s is off the screen at %d px: %r" % (r["id"], w, r))
                    self.assertGreaterEqual(min(r["w"], r["h"]), 47.5, r)
                self.assertEqual(got["over"], [], got)
                self.assertLessEqual(got["navOverflow"], 0, got)
                self.assertLessEqual(got["navBottom"], got["wsTop"] + 0.5, "the top bar covers the plan: %r" % got)
                # UX: on the two-row bar Edit and Preview are icons only;
                # their names must still reach a screen reader.
                if b.execute_script("return document.body.classList.contains('xnav-two')"):
                    for bid, name in (("bdhModeEdit", "Edit"), ("bdhModePreview", "Preview")):
                        self.assertEqual(b.find_element("id", bid).accessible_name.strip(), name,
                                         "%s has no accessible name at %d px" % (bid, w))
                self._shot("b4-topbar-%d-%dfl.png" % (w, floors))
                b.execute_script("document.getElementById('bdhModePreview').click()")
                pv = self._until("""
                    const bar = document.querySelector('.pvbar'); if (!bar || !bar.offsetParent) return null;
                    const r = bar.getBoundingClientRect(), btn = bar.querySelector('button').getBoundingClientRect();
                    return {W: window.innerWidth, l: r.left, r: r.right, bl: btn.left, br: btn.right, bw: btn.width, bh: btn.height,
                            text: bar.textContent};""")
                self.assertIsNotNone(pv, "Preview didn't open")
                self._shot("b4-preview-banner-%d-%dfl.png" % (w, floors))
                self.assertGreaterEqual(pv["l"], 0, pv)
                self.assertLessEqual(pv["r"], pv["W"] + 0.5, pv)
                self.assertGreaterEqual(pv["bl"], 0, pv)
                self.assertLessEqual(pv["br"], pv["W"] + 0.5, "Back to editing is cut off: %r" % pv)
                self.assertGreaterEqual(pv["bh"], 47.5, pv)
                b.execute_script("[...document.querySelectorAll('.pvbar button')][0].click()")
                self._until("return !document.querySelector('.pvbar') || !document.querySelector('.pvbar').offsetParent")

    # ---- b5: the preview on a real hub (#48, #49) ----

    PREVIEW_READY_JS = """
        const r = document.querySelector('.pvwrap .dcp');
        return !!r && r.dataset.states === 'ready' && r.querySelectorAll('.dcp-layer .dcp-btn').length >= arguments[0];"""

    def _preview_doc(self):
        return self.rooms_doc([("Great room", 0, 0, 24, 16), ("Den", 24, 0, 14, 16)],
                              pins=[("light.great_room", 8, 8), ("light.den", 31, 8)])

    def _open_preview(self, doc, ha, width, height):
        """The editor on the draft, then Preview, waiting until the guest view
        of the draft has drawn its pins and applied the first states."""
        p = patch("device_control.plan_views.get_entity_states", side_effect=ha)
        p.start()
        self.addCleanup(p.stop)
        self._open_with_ha(doc, [], width, height)
        self.browser.execute_script("document.getElementById('bdhModePreview').click()")
        self._until(self.PREVIEW_READY_JS, 2, timeout=15,
                    msg="the preview never drew the draft at %d px" % width)

    def test_the_preview_draws_the_draft_under_the_hub_proxys_csp(self):
        """#48: on a hub the preview was blank. It framed the guest page from
        the app's own origin, and the hub proxy's "frame-ancestors <hub>" on
        every app response refuses that frame, since the editor (on the app
        origin) is one of its ancestors. These tests are served with that
        header and the hub on another origin. The preview draws the draft's
        rooms and pins in the editor page itself, with no frame; a tap works
        the real device through the preview path; Back to editing stops it
        (no more state reads)."""
        ha = FakeHA({"light.great_room": on(), "light.den": {"state": "off", "attributes": {}}})
        call = patch("device_control.plan_views.call_service", return_value=(True, None))
        called = call.start()
        self.addCleanup(call.stop)
        self._open_preview(self._preview_doc(), ha, 1920, 1080)
        b = self.browser
        csp = b.execute_script(
            "return fetch(location.href, {credentials: 'same-origin'}).then((r) => r.headers.get('content-security-policy'))")
        self.assertIn("frame-ancestors " + HUB_PROXY_ORIGIN, csp or "")
        got = b.execute_script("""
            const r = document.querySelector('.pvwrap .dcp');
            return {frames: document.querySelectorAll('iframe, frame, object, embed').length,
                    names: [...r.querySelectorAll('.dcp-room-name')].map((n) => n.textContent),
                    pins: [...r.querySelectorAll('.dcp-layer .dcp-btn')].map((x) => x.getAttribute('aria-label') || ''),
                    summary: (r.querySelector('.dcp-summary') || {}).textContent || '',
                    preview: r.dataset.preview};""")
        self.assertEqual(got["frames"], 0, got)
        self.assertEqual(sorted(got["names"]), ["Den", "Great room"], got)
        self.assertEqual(len(got["pins"]), 2, got)
        self.assertEqual(got["preview"], "1", got)
        self.assertIn("1 light", got["summary"], got)
        self.assertIsNone(store.published(), "the preview needs no published plan: it is the draft")
        self._shot("b5-preview-1920.png")
        # A tap on the off light turns it on, through the preview (draft) path.
        b.execute_script("""
            const x = [...document.querySelectorAll('.pvwrap .dcp-layer .dcp-btn')]
              .find((e) => (e.getAttribute('aria-label') || '').toLowerCase().startsWith('den'));
            x.click();""")
        from selenium.webdriver.support.ui import WebDriverWait
        WebDriverWait(b, 10).until(lambda x: called.call_count == 1)
        self.assertEqual(called.call_args.args[:3], ("light", "turn_on", "light.den"))
        # Back to editing: the view is gone and polls no more.
        b.execute_script("document.querySelector('.pvbar button').click()")
        self._until("return !document.querySelector('.pvwrap') && !document.querySelector('.dcp')")
        self.assertEqual(b.execute_script("return document.getElementById('bdhModeEdit').getAttribute('aria-pressed')"), "true")
        n = len(ha.calls)
        time.sleep(6)   # longer than the guest view's 5 s poll
        self.assertEqual(len(ha.calls), n, "the preview kept polling after Back to editing")

    # ---- #59: a shade on its window shows in the editor as in Controls ----

    def _deck_doc(self):
        """Sun Peaks' deck: four roller shades on the deck's windows, one of
        them over two windows, a door in, and lights in the great room."""
        doc = self.rooms_doc(
            [("Great room", 0, 0, 30, 16), ("Deck", 0, 16, 30, 10)],
            pins=[("light.great_room", 8, 8), ("light.den", 22, 8)],
            openings=[(1, 3, 2, 6, "window", "cover.deck_left"), (1, 1, 2, 6, "window", "cover.deck_right"),
                      (1, 2, 3, 6, "window", "cover.deck_bbq"), (1, 2, 12, 5, "window", "cover.deck_side"),
                      (0, 2, 4, 3, "door", None)])
        doc["rooms"][1]["outdoor"] = True
        side = next(o for o in doc["openings"] if o["device"] and
                    next(d for d in doc["devices"] if d["id"] == o["device"])["entity_id"] == "cover.deck_side")
        doc["openings"].append(dict(side, id=U(), offset=side["offset"] + 7 * 12))   # one shade, two windows
        return doc

    DECK_HA = {"light.great_room": on(), "light.den": {"state": "off", "attributes": {}},
               "cover.deck_left": {"state": "open", "attributes": {}}, "cover.deck_right": {"state": "closed", "attributes": {}},
               "cover.deck_bbq": {"state": "open", "attributes": {}}, "cover.deck_side": {"state": "open", "attributes": {}}}

    # Every device button each view draws: device, spot (plan inches) and the
    # glyph's markup. The editor's from its canvas, the guest view's (the
    # Controls code, in Preview) from its buttons.
    EDITOR_BUTTONS_JS = """
        const glyph = (name) => { const t = document.createElement('div'); t.innerHTML = BDHPlanIcons.svg(name, '');
                                  return t.firstChild.innerHTML; };
        return [...document.querySelectorAll('g[data-bdh-device]')]
          .map((g) => ({device: g.dataset.bdhDevice, at: g.dataset.bdhAt.split(',').map(Number),
                        glyph: glyph(g.dataset.bdhIcon), opening: g.dataset.bdhOpening || null}));"""
    GUEST_BUTTONS_JS = """
        return [...document.querySelectorAll('.pvwrap .dcp-layer .dcp-btn[data-device]')].map((b) => ({
          device: b.dataset.device, at: [b._pos.x, b._pos.y], glyph: b.querySelector('svg.dcp-ico').innerHTML}));"""

    def _assert_same_buttons(self, editor, guest):
        """Each view's buttons match the other's one for one: same device,
        same glyph, within an inch."""
        left = list(editor)
        for g in guest:
            hit = next((e for e in left if e["device"] == g["device"] and e["glyph"] == g["glyph"] and
                        abs(e["at"][0] - g["at"][0]) <= 1 and abs(e["at"][1] - g["at"][1]) <= 1), None)
            self.assertIsNotNone(hit, "Controls draws %r; the editor doesn't (editor: %r)" % (g, editor))
            left.remove(hit)
        self.assertEqual(left, [], "the editor draws these; Controls doesn't")

    def test_a_shade_on_its_window_is_drawn_in_the_editor_as_in_controls(self):
        """#59: the deck's roller shades are bound to their windows (no pin).
        Controls drew a shade button on each window; the editor drew only the
        window, so Stefan couldn't find them. Both views now draw the same
        buttons: every device, glyph and spot one view draws, the other draws
        too (pins and shades on windows; a shade over two windows on each).
        Tapping the shade's button in the editor selects its window, whose
        panel shows the shade."""
        b = self.browser
        doc = self._deck_doc()
        states = [{"entity_id": e, "state": s["state"], "attributes": dict(s["attributes"], friendly_name=e.split(".")[1])}
                  for e, s in self.DECK_HA.items()]
        p = patch("device_control.plan_views.get_entity_states", side_effect=FakeHA(self.DECK_HA))
        p.start()
        self.addCleanup(p.stop)
        self._open_with_ha(doc, states, 1920, 1080)
        editor = self._until("const x = (" + "() => {" + self.EDITOR_BUTTONS_JS + "})(); return x.length >= 7 && x;",
                             msg="the editor never drew the plan's buttons")
        shades = [e for e in editor if e["opening"]]
        self.assertEqual(len(shades), 5, editor)   # four shades, one over two windows
        self._shot("i59-editor-1920.png")
        # Tap the deck's left shade: its window is selected and its panel shows the shade.
        left = next(d["id"] for d in doc["devices"] if d["entity_id"] == "cover.deck_left")
        r = b.execute_script("""
            const g = [...document.querySelectorAll('g[data-bdh-device="' + arguments[0] + '"][data-bdh-opening]')][0];
            const q = g.getBoundingClientRect();
            return {x: q.left + q.width / 2, y: q.top + q.height / 2, opening: g.dataset.bdhOpening};""", left)
        self._mouse("mouseMoved", r["x"], r["y"], 0)
        self._click(r["x"], r["y"])
        sel = self._until("const s = Store.S.selection; return s && s.kind === 'opening' && s;",
                          msg="tapping the shade's button selected nothing")
        self.assertEqual(sel["id"], r["opening"])
        self.assertIn("cover.deck_left", self._until(
            "const t = document.getElementById('inspector').innerText; return /deck_left/.test(t) && t;"))
        b.execute_script("Store.select(null)")
        self._settled()
        b.execute_script("document.getElementById('bdhModePreview').click()")
        self._until(self.PREVIEW_READY_JS, 7, timeout=15, msg="the preview never drew the deck")
        guest = b.execute_script(self.GUEST_BUTTONS_JS)
        self._shot("i59-controls-1920.png")
        self._assert_same_buttons(editor, guest)

    # ---- #67: drag a window's shade button ----

    SHADE_BTN_JS = """
        const g = document.querySelector('g[data-bdh-device][data-bdh-opening="' + arguments[0] + '"]');
        if (!g) return null;
        const q = g.getBoundingClientRect(), sh = (Store.floor().openings.find((o) => String(o.id) === arguments[0]).bdh || {}).shade;
        return {x: q.left + q.width / 2, y: q.top + q.height / 2, at: g.dataset.bdhAt.split(',').map(Number),
                leader: !!document.querySelector('line[data-bdh-leader="' + arguments[0] + '"]'),
                shadeAt: sh && sh.at ? sh.at : null,
                back: !!document.querySelector('#inspector [data-shade-back]')};"""

    def _draft_opening(self, oid):
        return next(o for o in store.ensure_draft().doc["openings"] if o["id"] == oid)

    def test_a_shade_button_drags_off_its_window_and_back(self):
        """#67: a window's shade button drags like a pin. It stays where it
        was dropped through save and reload, with a thin line back to the
        window, and Controls (the Preview) draws it at the same spot with the
        same line. It travels with the window when the room moves. A tap
        still only selects the window; "Put back on window" returns it."""
        b = self.browser
        doc = self._deck_doc()
        states = [{"entity_id": e, "state": s["state"], "attributes": dict(s["attributes"], friendly_name=e.split(".")[1])}
                  for e, s in self.DECK_HA.items()]
        p = patch("device_control.plan_views.get_entity_states", side_effect=FakeHA(self.DECK_HA))
        p.start()
        self.addCleanup(p.stop)
        self._open_with_ha(doc, states, 1920, 1080)
        left = next(d["id"] for d in doc["devices"] if d["entity_id"] == "cover.deck_left")
        oid = next(o["id"] for o in doc["openings"] if o["device"] == left)
        r0 = self._until("return (" + "() => {" + self.SHADE_BTN_JS + "})();", oid, msg="no shade button")
        self.assertFalse(r0["leader"])
        self.assertIsNone(r0["shadeAt"])
        # Drag it up and to the right.
        self._drag(r0, [(60, 0), (0, -80)])
        r1 = b.execute_script(self.SHADE_BTN_JS, oid)
        self.assertEqual(b.execute_script("return Store.S.selection"), {"kind": "opening", "id": oid})
        self.assertAlmostEqual(r1["x"] - r0["x"], 60, delta=8)
        self.assertAlmostEqual(r1["y"] - r0["y"], -80, delta=8)
        self.assertTrue(r1["leader"], "no line back to the window")
        self.assertTrue(r1["back"], "no Put back on window in the window's panel")
        self._settled()
        off = self._draft_opening(oid).get("shade_offset")
        self.assertTrue(off and off["x"] > 0 and off["y"] < 0, off)
        # Reload: the same spot, the same line.
        self.open_editor(1920, 1080)
        self._wait_project()
        self._settled()
        r2 = self._until("return (" + "() => {" + self.SHADE_BTN_JS + "})();", oid, msg="no shade button after reload")
        self.assertEqual(r2["at"], r1["at"])
        self.assertTrue(r2["leader"])
        b.execute_script("Store.select('opening', arguments[0])", oid)
        self._settled()
        self._shot("i67-editor-moved-1920.png")
        b.execute_script("Store.select(null)")
        self._settled()
        editor = b.execute_script(self.EDITOR_BUTTONS_JS)
        b.execute_script("document.getElementById('bdhModePreview').click()")
        self._until(self.PREVIEW_READY_JS, 7, timeout=15, msg="the preview never drew the deck")
        guest = b.execute_script(self.GUEST_BUTTONS_JS)
        self._assert_same_buttons(editor, guest)
        self.assertTrue(b.execute_script(
            "return !!document.querySelector('.pvwrap .dcp-leader[data-opening=\"' + arguments[0] + '\"]')", oid),
            "Controls draws no line back to the window")
        self._shot("i67-controls-moved-1920.png")
        b.execute_script("document.getElementById('bdhModeEdit').click()")
        self._until("return !document.querySelector('.pvwrap .dcp');")
        # The room (the whole floor) moves 2 ft right: the button goes with it.
        moved = store.ensure_draft().doc
        for v in moved["vertices"]:
            v["x"] += 24
        self._write_draft(moved)
        self.open_editor(1920, 1080)
        self._wait_project()
        self._settled()
        r3 = self._until("return (" + "() => {" + self.SHADE_BTN_JS + "})();", oid)
        self.assertEqual(r3["at"], [r2["at"][0] + 24, r2["at"][1]])
        self.assertEqual(self._draft_opening(oid)["shade_offset"], off)
        # A tap selects the window and moves nothing.
        b.execute_script("Store.select(null)")
        self._settled()
        self._mouse("mouseMoved", r3["x"], r3["y"], 0)
        self._click(r3["x"], r3["y"])
        self._until("const s = Store.S.selection; return s && s.kind === 'opening' && s.id === arguments[0];", oid,
                    msg="a tap on the moved button didn't select its window")
        r4 = b.execute_script(self.SHADE_BTN_JS, oid)
        self.assertEqual(r4["at"], r3["at"])
        self.assertTrue(r4["back"])
        # Put back on window: no offset, no line, the button on the window.
        b.execute_script("document.querySelector('#inspector [data-shade-back]').click()")
        r5 = self._until("const r = (" + "() => {" + self.SHADE_BTN_JS + "})(); return r && !r.leader && r;", oid,
                         msg="Put back on window left the line")
        self.assertIsNone(r5["shadeAt"])
        self.assertFalse(r5["back"], "Put back on window is still offered")
        self.assertEqual(r5["at"], [r0["at"][0] + 24, r0["at"][1]])
        self._settled()
        self.assertNotIn("shade_offset", self._draft_opening(oid))

    def test_a_shade_button_drags_by_touch_once_its_window_is_selected(self):
        """Reviewer on #67: on a touch screen (the wall display) a drag on a
        selected window's shade button panned the plan instead, so the
        button could only be moved with a mouse. Tap to select the window,
        then drag the button: it moves, like a pin's."""
        b = self.browser
        doc = self._deck_doc()
        states = [{"entity_id": e, "state": s["state"], "attributes": dict(s["attributes"], friendly_name=e.split(".")[1])}
                  for e, s in self.DECK_HA.items()]
        p = patch("device_control.plan_views.get_entity_states", side_effect=FakeHA(self.DECK_HA))
        p.start()
        self.addCleanup(p.stop)
        b.execute_cdp_cmd("Emulation.setTouchEmulationEnabled", {"enabled": True, "maxTouchPoints": 5})
        self.addCleanup(lambda: b.execute_cdp_cmd("Emulation.setTouchEmulationEnabled", {"enabled": False}))
        self._open_with_ha(doc, states, 1920, 1080)
        left = next(d["id"] for d in doc["devices"] if d["entity_id"] == "cover.deck_left")
        oid = next(o["id"] for o in doc["openings"] if o["device"] == left)
        r0 = self._until("return (" + "() => {" + self.SHADE_BTN_JS + "})();", oid, msg="no shade button")
        b.execute_script("Store.select(null)")
        self._settled()
        # A tap selects the window and moves nothing.
        self._touch("touchStart", [(0, (r0["x"], r0["y"]))])
        self._touch("touchEnd", [])
        self._until("const s = Store.S.selection; return s && s.kind === 'opening' && s.id === arguments[0];", oid,
                    msg="a tap on the shade button didn't select its window")
        time.sleep(0.5)   # not a double tap
        self.assertEqual(b.execute_script(self.SHADE_BTN_JS, oid)["at"], r0["at"])
        # Now a finger drag moves the button, not the plan.
        x, y = r0["x"], r0["y"]
        self._touch("touchStart", [(0, (x, y))])
        for k in range(1, 11):
            self._touch("touchMove", [(0, (x + 6 * k, y - 8 * k))])
            time.sleep(0.02)
        self._touch("touchEnd", [])
        self._settled()
        r1 = b.execute_script(self.SHADE_BTN_JS, oid)
        self.assertNotEqual(r1["at"], r0["at"], "the finger panned the plan instead of moving the button")
        self.assertTrue(r1["at"][0] > r0["at"][0] and r1["at"][1] < r0["at"][1], (r0, r1))
        self.assertTrue(r1["leader"], r1)
        off = self._draft_opening(oid).get("shade_offset")
        self.assertTrue(off and off["x"] > 0 and off["y"] < 0, off)
        self.assertEqual(b.execute_script("return Store.S.selection"), {"kind": "opening", "id": oid})

    # ---- #69: the stair tread light ----

    def test_the_stair_tread_light_draws_in_the_editor_and_controls(self):
        """#69: "Stair tread" is a light icon. The editor and Controls both
        draw its glyph (round light button, the same on/off treatment as the
        strip beside it)."""
        b = self.browser
        ents = [("light.stair_on", 4, 6, "stair"), ("light.stair_off", 9, 6, "stair"),
                ("light.strip_on", 15, 6, "strip"), ("light.strip_off", 20, 6, "strip")]
        doc = self.rooms_doc([("Stairs", 0, 0, 24, 12)], pins=[(e, x, y) for e, x, y, _i in ents])
        for d in doc["devices"]:
            d["icon"] = next(i for e, _x, _y, i in ents if e == d["entity_id"])
        ha = {e: (on() if e.endswith("_on") else {"state": "off", "attributes": {}}) for e, *_r in ents}
        states = [{"entity_id": e, "state": s["state"], "attributes": dict(s["attributes"], friendly_name=e.split(".")[1])}
                  for e, s in ha.items()]
        p = patch("device_control.plan_views.get_entity_states", side_effect=FakeHA(ha))
        p.start()
        self.addCleanup(p.stop)
        self._open_with_ha(doc, states, 1920, 1080)
        editor = self._until("const x = (" + "() => {" + self.EDITOR_BUTTONS_JS + "})(); return x.length >= 4 && x;",
                             msg="the editor never drew the lights")
        stair = b.execute_script(
            "const t = document.createElement('div'); t.innerHTML = BDHPlanIcons.svg('stair', ''); return t.firstChild.innerHTML;")
        self.assertIn("M12 12v7.5h10", stair)   # the stair glyph, not the 'switch' fallback
        ids = {d["entity_id"]: d["id"] for d in doc["devices"]}
        for e, *_r, icon in ents:
            got = next(x for x in editor if x["device"] == ids[e])
            self.assertEqual(got["glyph"] == stair, icon == "stair", (e, got))
        self._shot("i69-editor-1920.png")
        b.execute_script("document.getElementById('bdhModePreview').click()")
        self._until(self.PREVIEW_READY_JS, 4, timeout=15, msg="the preview never drew the lights")
        guest = b.execute_script(self.GUEST_BUTTONS_JS)
        self._assert_same_buttons(editor, guest)
        look = b.execute_script("""
            return [...document.querySelectorAll('.pvwrap .dcp-layer .dcp-btn[data-device]')].map((x) => ({
              device: x.dataset.device, round: x.classList.contains('round'), on: x.classList.contains('on')}));""")
        for e, *_r, icon in ents:
            got = next(x for x in look if x["device"] == ids[e])
            self.assertTrue(got["round"], (e, got))
            self.assertEqual(got["on"], e.endswith("_on"), (e, got))
        self._shot("i69-controls-1920.png")

    # ---- #71: every icon draws as itself ----

    def test_every_icon_draws_as_itself_in_the_editor_and_controls(self):
        """#71: lights left on their suggested icon (sconce, shelf, stair
        tread, ...) showed that icon in the editor and a plain ceiling light
        in Controls: guests got ``icon: null``. Every glyph in glyphs.json,
        saved or suggested, now draws its own glyph in the editor and in the
        guest view (Preview), and the two views agree button for button."""
        b = self.browser
        doc, expect = every_icon_doc()
        ha = {d["entity_id"]: {"state": "closed" if d["kind"] == "shade" else "off", "attributes": {}}
              for d in doc["devices"]}
        states = [{"entity_id": e, "state": s["state"], "attributes": {"friendly_name": "HA name"}}
                  for e, s in ha.items()]   # HA's names suggest nothing: the plan's labels decide
        p = patch("device_control.plan_views.get_entity_states", side_effect=FakeHA(ha))
        p.start()
        self.addCleanup(p.stop)
        self._open_with_ha(doc, states, 1920, 1080)
        n = len(expect)
        editor = self._until("const x = (" + "() => {" + self.EDITOR_BUTTONS_JS + "})(); return x.length >= %d && x;" % n,
                             msg="the editor never drew every device")
        glyph = lambda name: b.execute_script(  # noqa: E731
            "const t = document.createElement('div'); t.innerHTML = BDHPlanIcons.svg(arguments[0], '');"
            " return t.firstChild.innerHTML;", name)
        want = {g: glyph(g) for g in set(expect.values())}
        self.assertEqual(len(set(want.values())), len(want), "two icons share a glyph")
        self.assertEqual(sorted(x["device"] for x in editor), sorted(expect))
        for x in editor:
            self.assertEqual(x["glyph"], want[expect[x["device"]]], ("editor", expect[x["device"]], x["device"]))
        b.execute_script("document.getElementById('bdhModePreview').click()")
        self._until(self.PREVIEW_READY_JS, n, timeout=15, msg="the preview never drew every device")
        guest = b.execute_script(self.GUEST_BUTTONS_JS)
        self.assertEqual(sorted(x["device"] for x in guest), sorted(expect))
        for x in guest:
            self.assertEqual(x["glyph"], want[expect[x["device"]]], ("controls", expect[x["device"]], x["device"]))
        self._assert_same_buttons(editor, guest)

    def test_placing_a_light_suggests_its_icon_from_its_name(self):
        """Reviewer on #71: placing a device suggested its icon without its
        name, so "Porch lights" was placed as a ceiling light, and on an
        indoor floor saved in_floor_off: true, so the floor's "Turn off
        lights" would take the floodlight. It previews, draws and saves as a
        flood: not in Floor off, and guests get the flood glyph. (HA's name
        for it suggests nothing, so a call that drops the placed name fails.)"""
        doc = self.rooms_doc([("Hall", 0, 0, 20, 14)])
        self._open_with_ha(doc, [{"entity_id": "light.porch_lights", "state": "off",
                                  "attributes": {"friendly_name": "HA name"}}], 1920, 1080)
        fl = doc["floors"][0]["id"]
        self.browser.set_script_timeout(30)
        r = self.browser.execute_async_script("""
            const done = arguments[0];
            const S = Store.S, sleep = (ms) => new Promise((ok) => setTimeout(ok, ms));
            const settled = async () => {
              for (let i = 0; i < 100; i++) {
                await sleep(100);
                const sent = BDHAdapter.fromFps(JSON.parse(JSON.stringify(S.project)), API.state.doc);
                if (JSON.stringify(sent) === JSON.stringify(API.state.doc)) return true;
              }
              return false;
            };
            (async () => {
              try {
                BDHShell._test.startPlacing({entity_id: 'light.porch_lights', name: 'Porch lights'}, 'light');
                const armed = S.armed.typeKey;
                Canvas.placeType(armed, {x: 6, y: 6});
                BDHShell.stopPlacing();
                const saved = await settled();
                await sleep(300);
                const dev = BDHEditor.allDevices().find((x) => x.entity === 'light.porch_lights');
                const g = [...document.querySelectorAll('g[data-bdh-device]')].find((x) => x.dataset.bdhDevice === dev.b.device);
                done({armed, flood: 'fixture.' + BDHAdapter.ICON_FIXTURE.flood, saved, icon: dev.icon,
                      drawn: g ? g.dataset.bdhIcon : null});
              } catch (e) { done({error: String(e && e.stack || e)}); }
            })();""")
        self.assertNotIn("error", r, r.get("error"))
        self.assertEqual(r["armed"], r["flood"], r)
        self.assertEqual((r["icon"], r["drawn"]), ("flood", "flood"), r)
        self.assertTrue(r["saved"], r)
        saved = store.draft().doc
        porch = next(x for x in saved["devices"] if x["entity_id"] == "light.porch_lights")
        self.assertFalse(porch["in_floor_off"], porch)
        self.assertNotIn("light.porch_lights", store.floor_off_targets(saved, fl))
        guest = next(x for x in plan_views._guest_doc(saved, 1)["devices"] if x["id"] == porch["id"])
        self.assertEqual(guest["icon"], "flood")
    # ---- #68: the on-screen keyboard and the link dialog ----

    LINK_PICKER_JS = """
        const m = document.querySelector('.xmodal'), kb = document.querySelector('.hub-kb');
        if (!m) return null;
        const r = (e) => { if (!e) return null; const q = e.getBoundingClientRect(); return [q.top, q.bottom]; };
        const inp = m.querySelector('.xsearch input'), row = m.querySelector('.list > :not(.note)');
        return {input: r(inp), row: r(row), modal: r(m), focused: document.activeElement === inp,
                kb: kb && window.hubKeyboard && hubKeyboard.isOpen() && kb.getClientRects().length ? r(kb) : null,
                kbh: getComputedStyle(document.documentElement).getPropertyValue('--hub-kb-h').trim(),
                nav: document.querySelector('nav, .topbar, #bdhTop') ? r(document.querySelector('nav, .topbar, #bdhTop'))[1] : 62};"""

    def test_the_keyboard_never_covers_the_link_dialog(self):
        """#68: on the wall display the kiosk never resizes the page for a
        keyboard (it's full screen, so Android ignores adjustResize); the
        keyboard is the hub's own, drawn over the bottom of the page. The
        shade picker sat under it, the search field and its results hidden.
        With the keyboard up, the field and at least the first result sit
        between the top bar and the keyboard."""
        b = self.browser
        doc = self._deck_doc()
        states = [{"entity_id": e, "state": s["state"], "attributes": dict(s["attributes"], friendly_name=e.split(".")[1])}
                  for e, s in self.DECK_HA.items()]
        p = patch("device_control.plan_views.get_entity_states", side_effect=FakeHA(self.DECK_HA))
        p.start()
        self.addCleanup(p.stop)
        self._open_with_ha(doc, states, 1920, 1080)
        # The kiosk turns the hub keyboard on; a desktop test does it the
        # same way the SDK lets a browser try it.
        b.execute_script("localStorage.setItem('hub-kb', 'on')")
        self.addCleanup(lambda: b.execute_script("try { localStorage.removeItem('hub-kb') } catch (e) {}"))
        self.open_editor(1920, 1080)
        self._wait_project()
        self._settled()
        # The app runtime serves the SDK's keyboard on a hub; this test hub
        # doesn't, so the page gets the installed SDK's own files.
        if not b.execute_script("return !!window.hubKeyboard"):
            import bdh_sdk
            kb = os.path.join(os.path.dirname(bdh_sdk.__file__), "runtime", "static", "bdh")
            with open(os.path.join(kb, "keyboard.css"), encoding="utf-8") as f:
                b.execute_script("const s = document.createElement('style'); s.textContent = arguments[0];"
                                 " document.head.appendChild(s);", f.read())
            with open(os.path.join(kb, "keyboard.js"), encoding="utf-8") as f:
                b.execute_script(f.read())
        self.assertTrue(b.execute_script("return !!window.hubKeyboard"), "the SDK keyboard didn't load")
        left = next(d["id"] for d in doc["devices"] if d["entity_id"] == "cover.deck_left")
        oid = next(o["id"] for o in doc["openings"] if o["device"] == left)
        b.execute_script("Store.select('opening', arguments[0])", oid)
        self._until("return [...document.querySelectorAll('#inspector button')].some((x) => x.textContent.trim() === 'Change');")
        b.execute_script("[...document.querySelectorAll('#inspector button')].find((x) => x.textContent.trim() === 'Change').click()")
        got = self._until("const r = (" + "() => {" + self.LINK_PICKER_JS + "})(); return r && r.row && r;",
                          msg="the picker never listed a shade")
        # A tap on the field, as on the wall, brings the hub keyboard up (the
        # picker's own focus() doesn't: the SDK opens it only after a tap).
        x = b.execute_script("const q = document.querySelector('.xmodal .xsearch input').getBoundingClientRect();"
                             " return q.left + q.width / 2;")
        self._click(x, (got["input"][0] + got["input"][1]) / 2)
        got = self._until("const r = (" + "() => {" + self.LINK_PICKER_JS + "})(); return r && r.kb && r.row && r;",
                          msg="the hub keyboard never came up for the picker's search field")
        time.sleep(0.4)   # the dialog's move up has finished
        got = b.execute_script(self.LINK_PICKER_JS)
        self.assertTrue(got["kbh"] and got["kbh"] != "0px", got)
        kb_top = got["kb"][0]
        self.assertGreater(kb_top, 300, got)          # a real keyboard, not the whole screen
        for what in ("input", "row"):
            top, bottom = got[what]
            self.assertGreaterEqual(top, got["nav"] - 1, "%s is under the top bar: %r" % (what, got))
            self.assertLessEqual(bottom, kb_top + 1, "%s is under the keyboard: %r" % (what, got))
        self.assertLessEqual(got["modal"][1], kb_top + 1, got)
        self._shot("i68-picker-keyboard-1920.png")

    def test_the_editor_and_controls_drift_check_catches_a_missing_shade(self):
        """The check above fails when either view leaves a shade out."""
        a = {"device": "d1", "at": [10, 10], "glyph": "<path/>"}
        s = {"device": "d2", "at": [60, 0], "glyph": "<path/>"}
        self._assert_same_buttons([a, s], [a, s])
        with self.assertRaises(AssertionError):
            self._assert_same_buttons([a], [a, s])
        with self.assertRaises(AssertionError):
            self._assert_same_buttons([a, s], [a])

    def test_the_preview_has_no_mirror_and_leaves_the_controls_setting_alone(self):
        """#61: Mirror is for Controls only. The editor's Preview shows the
        draft as drawn, with no Mirror toggle, even on a display that has
        Controls mirrored. It never reads or changes that setting (it is
        per origin, so Preview shares it with Controls in this browser)."""
        ha = FakeHA({"light.great_room": on(), "light.den": {"state": "off", "attributes": {}}})
        p = patch("device_control.plan_views.get_entity_states", side_effect=ha)
        p.start()
        self.addCleanup(p.stop)
        self._open_with_ha(self._preview_doc(), [], 1920, 1080)
        b = self.browser
        self.addCleanup(lambda: b.execute_script("localStorage.removeItem('dc.plan.mirror')"))
        for stored in ("1", '{"h":true,"v":true}', None):
            if stored:
                b.execute_script("localStorage.setItem('dc.plan.mirror', arguments[0])", stored)
            else:
                b.execute_script("localStorage.removeItem('dc.plan.mirror')")
            b.execute_script("document.getElementById('bdhModePreview').click()")
            self._until(self.PREVIEW_READY_JS, 2, timeout=15, msg="the preview never drew the draft")
            got = b.execute_script("""
                const r = document.querySelector('.pvwrap .dcp');
                const at = (label) => { const x = [...r.querySelectorAll('.dcp-layer .dcp-btn')]
                    .find((e) => (e.getAttribute('aria-label') || '').toLowerCase().includes(label));
                    return x ? x.getBoundingClientRect().left : null; };
                return {toggles: document.querySelectorAll('.dcp-mirror, .dcp-viewopts').length,
                        mirrored: r.classList.contains('dcp-mirrored'),
                        flip: r.querySelectorAll('.dcp-flip[transform]').length,
                        great: at('great'), den: at('den'),
                        stored: localStorage.getItem('dc.plan.mirror')};""")
            self.assertEqual(got["toggles"], 0, "the preview shows a Mirror toggle (stored=%r)" % stored)
            self.assertFalse(got["mirrored"], "the preview is mirrored (stored=%r)" % stored)
            self.assertEqual(got["flip"], 0, "the preview drew a flipped plan (stored=%r)" % stored)
            self.assertLess(got["great"], got["den"], "the preview drew the plan flipped (stored=%r)" % stored)
            self.assertEqual(got["stored"], stored, "the preview changed the Controls Mirror setting")
            if stored:
                self._shot("i61-preview-with-controls-mirrored-1920.png")
            b.execute_script("document.getElementById('bdhModeEdit').click()")
            self._until("return !document.querySelector('.pvwrap .dcp');", msg="Back to editing left the preview up")

    def test_the_preview_banner_covers_no_control(self):
        """#49: at 390 x 844 the floating "Preview of your draft" banner sat
        over the floor's "Turn off main floor lights" button. The banner is a
        row of its own above the preview: at every size, scrolled to the top
        and to the bottom, every control in the preview is the thing under
        its own centre, and the floor-off button can be scrolled to and hit."""
        ha = FakeHA({"light.great_room": on(), "light.den": {"state": "off", "attributes": {}}})
        b = self.browser
        for w, h in ((390, 844), (1280, 800), (1920, 1080)):
            with self.subTest(width=w):
                self._open_preview(self._preview_doc(), ha, w, h)
                got = b.execute_script("""
                    const wrap = document.querySelector('.pvwrap'), bar = wrap.querySelector('.pvbar');
                    const body = wrap.querySelector('.pvbody'), vr = body.getBoundingClientRect();
                    const br = bar.getBoundingClientRect(), bb = bar.querySelector('button').getBoundingClientRect();
                    const res = {W: innerWidth, bar: [br.left, br.top, br.right, br.bottom], bodyTop: vr.top,
                                 back: [bb.left, bb.right, bb.height], covered: [], checked: 0};
                    const check = () => {
                      wrap.querySelectorAll('.pvbody button').forEach((x) => {
                        const cs = getComputedStyle(x);
                        if (!x.getClientRects().length || cs.pointerEvents === 'none' || cs.visibility === 'hidden') return;
                        const r = x.getBoundingClientRect(), cx = r.left + r.width / 2, cy = r.top + r.height / 2;
                        if (cy < vr.top || cy > Math.min(vr.bottom, innerHeight) || cx < vr.left || cx > vr.right) return;
                        res.checked++;
                        const e = document.elementFromPoint(cx, cy);
                        if (!e || !(e === x || x.contains(e)))
                          res.covered.push((x.textContent || x.getAttribute('aria-label') || '').trim() + ' under ' +
                                           (e ? e.tagName + '.' + (e.getAttribute('class') || '') : 'nothing'));
                      });
                    };
                    body.scrollTop = 0; check();
                    body.scrollTop = body.scrollHeight; check();
                    const off = wrap.querySelector('.dcp-floor-off');
                    off.scrollIntoView({block: 'nearest'});
                    const r = off.getBoundingClientRect(), e = document.elementFromPoint(r.left + r.width / 2, r.top + r.height / 2);
                    res.off = {text: off.textContent, hit: !!e && (e === off || off.contains(e)), top: r.top, bottom: r.bottom};
                    return res;""")
                self._shot("b5-preview-banner-%d.png" % w)
                self.assertLessEqual(got["bar"][3], got["bodyTop"] + 0.5, "the banner overlaps the preview: %r" % got)
                self.assertGreaterEqual(got["bar"][0], -0.5, got)
                self.assertLessEqual(got["bar"][2], got["W"] + 0.5, got)
                self.assertGreaterEqual(got["back"][0], 0, got)
                self.assertLessEqual(got["back"][1], got["W"] + 0.5, "Back to editing is cut off: %r" % got)
                self.assertGreaterEqual(got["back"][2], 47.5, got)
                # At least the floor-off button, at both scroll positions
                # (the phone overview draws rooms, not pins, as its controls).
                self.assertGreaterEqual(got["checked"], 2, got)
                self.assertEqual(got["covered"], [], "controls covered at %d px: %r" % (w, got))
                self.assertIn("Turn off main floor lights", got["off"]["text"], got)
                self.assertTrue(got["off"]["hit"], "the floor-off button is covered at %d px: %r" % (w, got))
                self.assertGreaterEqual(got["off"]["top"], got["bodyTop"] - 0.5, got)
                b.execute_script("document.querySelector('.pvbar button').click()")
                self._until("return !document.querySelector('.pvwrap')")

    def test_keys_in_the_preview_never_edit_the_draft(self):
        """Reviewer (b5): the editor's window shortcuts still listened behind
        the preview, so Arrow Up on a preview brightness slider dimmed the
        light AND nudged the room selected in the editor (and autosaved it).
        In Preview, arrows, Delete and Space belong to the guest view: the
        light changes, the draft's revision and geometry don't."""
        from selenium.webdriver.common.action_chains import ActionChains
        from selenium.webdriver.common.keys import Keys
        ha = FakeHA({"light.great_room": on(brightness=128, **DIMMABLE), "light.den": {"state": "off", "attributes": {}}})
        call = patch("device_control.plan_views.call_service", return_value=(True, None))
        called = call.start()
        self.addCleanup(call.stop)
        p = patch("device_control.plan_views.get_entity_states", side_effect=ha)
        p.start()
        self.addCleanup(p.stop)
        self._open_with_ha(self._preview_doc(), [], 1920, 1080)
        b = self.browser
        b.execute_script("Store.select('room', Store.floor().rooms.find((r) => r.name === 'Great room').id)")
        self._until("return !Store.S.dirty && BDHEditor.saveStateNow === 'clean'")
        before = (store.draft().revision, copy.deepcopy(store.draft().doc))
        geo = "return JSON.stringify([Store.S.selection, Store.floor().rooms.map((r) => PlanScene.roomPoints(r))])"
        geo0 = b.execute_script(geo)
        b.execute_script("document.getElementById('bdhModePreview').click()")
        self._until(self.PREVIEW_READY_JS, 2, timeout=15)
        # The on light opens its panel with the brightness slider.
        b.execute_script("""
            [...document.querySelectorAll('.pvwrap .dcp-layer .dcp-btn')]
              .find((e) => (e.getAttribute('aria-label') || '').toLowerCase().startsWith('great')).click();""")
        self._until("return document.querySelector('.pvwrap .dcp-slider')")
        b.execute_script("document.querySelector('.pvwrap .dcp-slider').focus()")
        self.assertTrue(b.execute_script("return document.activeElement.classList.contains('dcp-slider')"))
        ActionChains(b).send_keys(Keys.ARROW_UP, Keys.ARROW_RIGHT, Keys.ARROW_DOWN, Keys.ARROW_LEFT).perform()
        # Focus on the page itself (nothing in the preview): still no edit.
        b.execute_script("document.activeElement.blur()")
        ActionChains(b).send_keys(Keys.ARROW_UP, Keys.DELETE, Keys.SPACE).perform()
        from selenium.webdriver.support.ui import WebDriverWait
        WebDriverWait(b, 10).until(lambda x: called.call_count >= 1)
        self.assertEqual(called.call_args_list[0].args[:3], ("light", "turn_on", "light.great_room"))
        time.sleep(2.5)   # longer than the autosave debounce
        self.assertEqual(b.execute_script(geo), geo0, "a key in the preview edited the draft behind it")
        self.assertFalse(b.execute_script("return Store.S.dirty"))
        self.assertEqual(store.draft().revision, before[0], "a key in the preview saved the draft")
        self.assertEqual(store.draft().doc, before[1])

    # Elements that can take focus, minus the editor's hidden FPS wiring.
    FOCUSABLE_JS = """
        return [...document.querySelectorAll('button, a[href], input, select, textarea, [tabindex], [contenteditable=true]')]
          .filter((e) => !e.closest('[hidden], [aria-hidden=true]') && !e.disabled && e.getClientRects().length);"""
    FOCUS_AT_JS = """
        const a = document.activeElement;
        if (!a || a === document.body) return {where: 'body'};
        const where = a.closest('.pvwrap') ? 'preview' : a.closest('.xmode') ? 'switch' : 'editor';
        return {where, what: a.tagName + '#' + a.id + '.' + a.className + ' ' + (a.textContent || '').trim().slice(0, 30)};"""

    def test_tab_never_reaches_the_editor_under_the_preview(self):
        """Reviewer (b5): in Preview the editor under it stayed in the tab
        order, so Tab then Enter on the hidden "Delete room" deleted the
        selected room and autosaved. In Preview the editor is inert; focus
        starts on Back to editing, cycles only through the preview (and the
        Edit/Preview switch), and goes back where it was afterwards."""
        from selenium.webdriver.common.action_chains import ActionChains
        from selenium.webdriver.common.keys import Keys
        ha = FakeHA({"light.great_room": on(brightness=128, **DIMMABLE), "light.den": {"state": "off", "attributes": {}}})
        called = patch("device_control.plan_views.call_service", return_value=(True, None)).start()
        self.addCleanup(patch.stopall)
        patch("device_control.plan_views.get_entity_states", side_effect=ha).start()
        self._open_with_ha(self._preview_doc(), [], 1920, 1080)
        b = self.browser
        b.execute_script("Store.select('room', Store.floor().rooms.find((r) => r.name === 'Great room').id)")
        self._until("return !Store.S.dirty && BDHEditor.saveStateNow === 'clean'")
        before = (store.draft().revision, copy.deepcopy(store.draft().doc))
        geo = "return JSON.stringify([Store.S.selection, Store.floor().rooms.map((r) => PlanScene.roomPoints(r))])"
        geo0 = b.execute_script(geo)
        delete = b.execute_script(
            "return [...document.querySelectorAll('#inspector button')].find((e) => e.textContent.includes('Delete room'))")
        self.assertIsNotNone(delete, "the selected room's inspector has no Delete room button")
        b.execute_script("arguments[0].focus()", delete)
        outside = b.execute_script(self.FOCUSABLE_JS)
        self.assertIn(delete, outside)
        b.execute_script("document.getElementById('bdhModePreview').click()")
        self._until(self.PREVIEW_READY_JS, 2, timeout=15)
        self.assertEqual(b.execute_script("return document.activeElement.textContent.trim()"), "Back to editing",
                         "focus didn't move to the preview")
        # Native Tab and Shift+Tab, twice round: focus stays in the preview and the switch.
        seen = []
        for keys in ([Keys.TAB], [Keys.SHIFT, Keys.TAB]):
            for _ in range(40):
                if len(keys) == 1:
                    ActionChains(b).send_keys(Keys.TAB).perform()
                else:
                    ActionChains(b).key_down(Keys.SHIFT).send_keys(Keys.TAB).key_up(Keys.SHIFT).perform()
                at = b.execute_script(self.FOCUS_AT_JS)
                seen.append(at)
                self.assertNotEqual(at["where"], "editor", "Tab reached the editor under the preview: %r" % at)
        self.assertTrue(any(a["where"] == "preview" and "dcp" in a["what"] for a in seen),
                        "Tab never reached the preview's own controls: %r" % seen[:10])
        # Everything that was focusable in the editor: it can't take focus
        # now, and Enter or Space where focus lands does nothing to the draft.
        for el in outside:
            if b.execute_script("return !!arguments[0].closest('.xmode, .pvwrap')", el):
                continue
            b.execute_script("document.activeElement && document.activeElement.blur(); arguments[0].focus()", el)
            at = b.execute_script(self.FOCUS_AT_JS)
            self.assertNotEqual(at["where"], "editor", "an editor control took focus in Preview: %r" % at)
            if at["where"] == "body":
                ActionChains(b).send_keys(Keys.ENTER, Keys.SPACE, Keys.DELETE).perform()
        # A real click on the covered Delete room lands on the preview, not on it.
        hit = b.execute_script("""
            const r = arguments[0].getBoundingClientRect();
            const e = document.elementFromPoint(r.left + r.width / 2, r.top + r.height / 2);
            return !e || !!e.closest('.pvwrap');""", delete)
        self.assertTrue(hit, "the Delete room button is still under the pointer in Preview")
        time.sleep(2.5)   # longer than the autosave debounce
        self.assertTrue(b.execute_script("return !!document.querySelector('.pvwrap')"), "the preview closed")
        self.assertEqual(b.execute_script(geo), geo0, "a key in Preview edited the draft behind it")
        self.assertFalse(b.execute_script("return Store.S.dirty"))
        self.assertEqual(store.draft().revision, before[0], "a key in Preview saved the draft")
        self.assertEqual(store.draft().doc, before[1])
        called.assert_not_called()
        # Back to editing with the keyboard: the editor is live again and focus is back.
        b.execute_script("document.querySelector('.pvbar button').focus()")
        ActionChains(b).send_keys(Keys.ENTER).perform()
        self._until("return !document.querySelector('.pvwrap')")
        self.assertEqual(b.execute_script("return document.querySelectorAll('[inert]').length"), 0)
        self.assertTrue(b.execute_script("return document.activeElement === arguments[0]", delete),
                        "focus didn't go back after Back to editing: %r" % b.execute_script(self.FOCUS_AT_JS))
        ActionChains(b).key_down(Keys.SHIFT).send_keys(Keys.TAB).key_up(Keys.SHIFT).perform()
        self.assertEqual(b.execute_script(self.FOCUS_AT_JS)["where"], "editor", "the editor stayed out of the tab order")
        self.assertEqual(store.draft().revision, before[0])

    def test_a_late_reply_after_back_to_editing_does_nothing(self):
        """Reviewer (b5): an action still out when the preview closed toasted
        its failure in the editor and could reload a plan nobody shows."""
        import threading
        ha = FakeHA({"light.great_room": on(), "light.den": {"state": "off", "attributes": {}}})
        gate = threading.Event()

        def slow(*a, **k):
            gate.wait(10)
            return (False, "boom")
        call = patch("device_control.plan_views.call_service", side_effect=slow)
        called = call.start()
        self.addCleanup(call.stop)
        self.addCleanup(gate.set)
        self._open_preview(self._preview_doc(), ha, 1920, 1080)
        b = self.browser
        b.execute_script("""
            window.__toasts = [];
            window.bdh = window.bdh || {};
            const was = window.bdh.toast;
            window.bdh.toast = function (m) { window.__toasts.push(String(m)); if (was) return was.apply(this, arguments); };
            [...document.querySelectorAll('.pvwrap .dcp-layer .dcp-btn')]
              .find((e) => (e.getAttribute('aria-label') || '').toLowerCase().startsWith('den')).click();""")
        from selenium.webdriver.support.ui import WebDriverWait
        WebDriverWait(b, 10).until(lambda x: called.call_count == 1)
        b.execute_script("document.querySelector('.pvbar button').click()")
        self._until("return !document.querySelector('.pvwrap')")
        n = len(ha.calls)
        gate.set()
        time.sleep(3.5)   # the reply, then the 2.5 s re-read it would have set off
        self.assertEqual(b.execute_script("return window.__toasts"), [], "the closed preview toasted in the editor")
        self.assertEqual(len(ha.calls), n, "the closed preview read states after Back to editing")
        self.assertFalse(b.execute_script("return document.querySelector('.dcp, .dcp-toast.show')"))

    def test_the_placement_coach_buttons_still_work(self):
        """Reviewer: the outline's button branch broke the coach's Done
        (placing a device) and Cancel (putting a shade on a window)."""
        self._open_empty_1440()
        b = self.browser
        for kind, entity, label in (("light", "light.fresh_lamp", "Done"), ("shade", "cover.fresh_shade", "Cancel")):
            with self.subTest(kind=kind):
                b.execute_script("BDHShell._test.startPlacing({entity_id: arguments[0], name: 'Fresh'}, arguments[1])", entity, kind)
                time.sleep(0.3)
                btns = b.execute_script(
                    "return [...document.querySelectorAll('.coach.auto button')].map((x) => x.textContent.trim())")
                self.assertEqual(btns, [label], "the coach's buttons for %s: %r" % (kind, btns))
                text = b.execute_script("return document.querySelector('.coach.auto').textContent")
                self.assertNotIn("=>", text, "a function was written into the coach: %r" % text)
                b.execute_script("[...document.querySelectorAll('.coach.auto button')][0].click()")
                time.sleep(0.3)
                left = b.execute_script("return {pend: BDHShell.pending(), tool: Store.S.tool,"
                                        " coach: !!document.querySelector('.coach.auto')}")
                self.assertIsNone(left["pend"], "%s didn't stop placing: %r" % (label, left))
                self.assertNotEqual(left["tool"], "place", left)
                self.assertFalse(left["coach"], left)

    # ----- save failures -----

    NET_JS = """
        const n = window.__net = {mode: arguments[0] || 'pass', puts: [], gets: 0, slowMs: 0};
        if (!window.__realFetch) window.__realFetch = window.fetch.bind(window);
        const real = window.__realFetch;
        const hang = (o) => new Promise((res, rej) => {
          if (o.signal) o.signal.addEventListener('abort', () => rej(new DOMException('aborted', 'AbortError')));
        });
        window.fetch = async (url, o) => {
          o = o || {};
          const draft = String(url) === API.url('draftUrl');
          if (draft && (o.method || 'GET') === 'GET') {
            n.gets++;
            const res = await real(url, o);
            // 'late': the held save commits only now, after this read-back.
            if (n.late) { const l = n.late; n.late = null; n.lateDone = real(url, l).then((r) => { n.lateStatus = r.status; }); }
            return res;
          }
          if (!(draft && o.method === 'PUT')) return real(url, o);
          if (n.lateDone) await n.lateDone;
          if (n.fail502 > 0) {
            n.fail502--;
            n.puts.push({mode: 'fail502', names: JSON.parse(o.body).doc.rooms.map((r) => r.name)});
            return new Response('{"error": "bad gateway"}', {status: 502, headers: {'Content-Type': 'application/json'}});
          }
          const mode = (n.queue && n.queue.length) ? n.queue.shift() : n.mode;
          n.puts.push({mode, names: JSON.parse(o.body).doc.rooms.map((r) => r.name)});
          n.mode = 'pass';
          // 'held': hangs for the client; the test commits it later with
          // __net.release() (a slow server finishing whenever it does).
          if (mode === 'held') {
            const held = Object.assign({}, o, {signal: undefined});
            n.release = () => real(url, held).then((r) => { n.lateStatus = r.status; return r.status; });
            return hang(o);
          }
          if (mode === '429') {
            return new Response('{"error": "slow down"}', {status: 429, headers: {'Content-Type': 'application/json'}});
          }
          if (mode === '502') {
            await new Promise((r) => setTimeout(r, n.slowMs));
            return new Response('{"error": "bad gateway"}', {status: 502, headers: {'Content-Type': 'application/json'}});
          }
          if (mode === 'neterr') { await new Promise((r) => setTimeout(r, n.slowMs)); throw new TypeError('Failed to fetch'); }
          if (mode === 'stall-landed') { await real(url, Object.assign({}, o, {signal: undefined})); return hang(o); }
          if (mode === 'stall-lost') return hang(o);
          if (mode === 'late') { n.late = Object.assign({}, o, {signal: undefined}); return hang(o); }
          if (mode === 'lost-answer') { await real(url, Object.assign({}, o, {signal: undefined})); throw new TypeError('Failed to fetch'); }
          const res = await real(url, o);
          n.statuses = (n.statuses || []).concat([res.status]);
          return res;
        };
    """
    SAVE_JS = """
        const st = document.getElementById('bdhStatus');
        return {state: BDHEditor.saveStateNow, dirty: !!Store.S.dirty,
                unsaved: !!(window.FPSMain && FPSMain.unsaved && FPSMain.unsaved()),
                status: st ? st.textContent : null, puts: window.__net ? window.__net.puts : [],
                gets: window.__net ? window.__net.gets : 0,
                statuses: window.__net ? (window.__net.statuses || []) : [],
                lateStatus: window.__net ? (window.__net.lateStatus || null) : null,
                banner: (document.querySelector('#xov .banner') || {}).textContent || null,
                names: Store.floor().rooms.map((r) => r.name)};
    """

    def _save_state(self):
        return self.browser.execute_script(self.SAVE_JS)

    def _rename(self, name):
        self.browser.execute_script(
            "Store.mutate(() => { Store.floor().rooms[0].name = arguments[0]; }, 'rename room')", name)

    def _draft_names(self):
        return [r["name"] for r in store.draft().doc["rooms"]]

    def _open_one_room(self):
        doc = self.rooms_doc([("Den", 0, 0, 10, 10)])
        self._write_draft(doc)
        self.open_editor(1440, 900)
        self._wait_project()
        self._settled()

    def test_a_failed_save_keeps_the_work_and_retries(self):
        """Reviewer: a failed request dropped the queued save. A network
        error or a 5xx keeps the pending work, says "Draft not saved —
        retrying" and retries with backoff until the latest edit is saved."""
        from selenium.webdriver.support.ui import WebDriverWait
        self._open_one_room()
        b = self.browser
        b.execute_script("if (API.timing) { API.timing.retryBaseMs = 1500 }")
        for mode in ("502", "neterr"):
            with self.subTest(failure=mode):
                b.execute_script(self.NET_JS, mode)
                b.execute_script("window.__net.slowMs = 800")
                first, queued = "Den " + mode + " 1", "Den " + mode + " 2"
                self._rename(first)
                WebDriverWait(b, 5).until(lambda br: len(br.execute_script(self.SAVE_JS)["puts"]) >= 1)
                self._rename(queued)   # made while the failing save is out
                WebDriverWait(b, 5).until(lambda br: br.execute_script(self.SAVE_JS)["state"] == "retrying")
                s = self._save_state()
                self.assertIn("Draft not saved \u2014 retrying", s["status"] or "", s)
                self.assertTrue(s["unsaved"] and s["dirty"], s)
                self._settled(timeout=15)
                s = self._save_state()
                self.assertEqual(self._draft_names(), [queued], "the queued edit wasn't saved: %r" % s)
                self.assertFalse(s["unsaved"], s)
                self.assertGreaterEqual(len(s["puts"]), 2, s)

    def test_a_stalled_save_meets_its_deadline_and_recovers(self):
        """Reviewer: a request that never answered blocked the queue for good.
        Each save has a deadline; then the draft is read back: if the save
        landed the editor carries on, if not it sends again. Neither is
        taken for a conflict."""
        self._open_one_room()
        b = self.browser
        b.execute_script("if (API.timing) { API.timing.saveDeadlineMs = 1500; API.timing.retryBaseMs = 500 }")
        with self.subTest(stall="landed"):
            b.execute_script(self.NET_JS, "stall-landed")
            self._rename("Den landed")
            self._settled(timeout=15)
            s = self._save_state()
            self.assertEqual(self._draft_names(), ["Den landed"], s)
            self.assertIsNone(s["banner"], "a save that landed was taken for a conflict: %r" % s)
            self.assertGreaterEqual(s["gets"], 1, "the draft wasn't read back after the deadline: %r" % s)
            self.assertFalse(s["unsaved"], s)
        with self.subTest(stall="lost"):
            b.execute_script(self.NET_JS, "stall-lost")
            self._rename("Den lost")
            self._settled(timeout=15)
            s = self._save_state()
            self.assertEqual(self._draft_names(), ["Den lost"], s)
            self.assertIsNone(s["banner"], s)
            self.assertEqual([p["mode"] for p in s["puts"]], ["stall-lost", "pass"], s)
            # Still saving normally afterwards.
            self._rename("Den after")
            self._settled(timeout=10)
            self.assertEqual(self._draft_names(), ["Den after"])

    def _elsewhere(self, name):
        """Another editor (a second tab, an assistant) writes the draft."""
        d = store.draft()
        doc = json.loads(json.dumps(d.doc))
        doc["rooms"][0]["name"] = name
        store.save_draft(doc, d.revision)

    def test_a_real_conflict_is_never_retried_and_stops_autosave(self):
        """A 409 for a draft someone else wrote is a conflict: never retried,
        the reload banner shows and the local work stays. Reviewer: an edit
        after it started autosave again. Further edits stay local, with no
        requests, until a reload."""
        from selenium.webdriver.support.ui import WebDriverWait
        self._open_one_room()
        b = self.browser
        b.execute_script("if (API.timing) { API.timing.retryBaseMs = 300 }")
        b.execute_script(self.NET_JS, "pass")
        self._elsewhere("Den elsewhere")
        self._rename("Den here")
        WebDriverWait(b, 5).until(lambda br: br.execute_script(self.SAVE_JS)["state"] == "stale")
        time.sleep(3)
        s = self._save_state()
        self.assertEqual(len(s["puts"]), 1, "a conflict was sent again: %r" % s)
        self.assertIn("changed in another window", s["banner"] or "", s)
        self.assertEqual(s["names"], ["Den here"], "the local work was dropped: %r" % s)
        self.assertEqual(self._draft_names(), ["Den elsewhere"], s)
        self.assertTrue(s["unsaved"], s)
        with self.subTest(after="an edit after the conflict"):
            self._rename("Den again")
            time.sleep(2.5)   # well past the 600 ms debounce and the retry base
            s = self._save_state()
            self.assertEqual(len(s["puts"]), 1, "an edit after a conflict sent a save: %r" % s)
            self.assertEqual(s["state"], "stale", s)
            self.assertEqual(s["names"], ["Den again"], s)
            self.assertEqual(self._draft_names(), ["Den elsewhere"], s)
            blocked = b.execute_script(
                "const ev = new Event('beforeunload', {cancelable: true}); window.dispatchEvent(ev); return ev.defaultPrevented")
            self.assertTrue(blocked, "leaving after a conflict isn't guarded")

    def test_a_late_commit_of_our_own_save_is_not_a_conflict(self):
        """Reviewer: save A timed out, the read-back still showed the old
        revision, then A committed, and the next save got a 409 that was
        reported as a conflict. A 409 is checked against every payload this
        editor sent whose outcome it never heard: if the draft holds one,
        it's ours, and the latest edit is sent on top of it."""
        from selenium.webdriver.support.ui import WebDriverWait
        self._open_one_room()
        b = self.browser
        b.execute_script("if (API.timing) { API.timing.saveDeadlineMs = 1500; API.timing.retryBaseMs = 400 }")
        for mode, how in (("late", "commits after the read-back"), ("lost-answer", "answer lost")):
            with self.subTest(save=how):
                b.execute_script(self.NET_JS, mode)
                first, latest = "Den %s 1" % mode, "Den %s 2" % mode
                self._rename(first)
                WebDriverWait(b, 5).until(lambda br: len(br.execute_script(self.SAVE_JS)["puts"]) >= 1)
                self._rename(latest)   # made while A's outcome is unknown
                self._settled(timeout=20)
                s = self._save_state()
                self.assertIsNone(s["banner"], "our own late save was taken for a conflict: %r" % s)
                self.assertEqual(self._draft_names(), [latest], "the latest edit wasn't saved on top: %r" % s)
                self.assertFalse(s["unsaved"], s)
                self.assertIn(409, s["statuses"], "the case didn't produce the 409 it is about: %r" % s)
                if mode == "late":
                    self.assertEqual(s["lateStatus"], 200, "A never committed: %r" % s)
                # Still saving normally afterwards.
                self._rename("Den after " + mode)
                self._settled(timeout=10)
                self.assertEqual(self._draft_names(), ["Den after " + mode])
    def test_undo_to_the_saved_plan_waits_for_a_save_in_doubt(self):
        """Reviewer: save A timed out, the user undid back to the saved plan,
        the read-back still showed the old revision, then A committed. The
        editor took the undo for a no-op, said Saved and dropped the leave
        guard, and the server kept the undone move. While a save of ours is
        in doubt nothing is a no-op: the server must end on the undone plan,
        and the guard stays up until it does."""
        self._open_one_room()
        b = self.browser
        # One save first, so the base is the adapter's own output and the
        # undo below is byte-for-byte the saved document.
        self._rename("Den saved")
        self._settled()
        b.execute_script("if (API.timing) { API.timing.saveDeadlineMs = 1500; API.timing.retryBaseMs = 400 }")
        b.execute_script(self.NET_JS, "late")
        self._rename("Den moved")
        from selenium.webdriver.support.ui import WebDriverWait
        WebDriverWait(b, 5).until(lambda br: len(br.execute_script(self.SAVE_JS)["puts"]) >= 1)
        b.execute_script("Store.undo()")
        self.assertEqual(self._save_state()["names"], ["Den saved"])
        self.assertTrue(b.execute_script(
            "return JSON.stringify(BDHAdapter.fromFps(Store.S.project, API.state.doc, {})) === JSON.stringify(API.state.doc)"),
            "the undo isn't the saved document, so this doesn't test the no-op path")
        end = time.time() + 20
        while time.time() < end:
            s = self._save_state()
            if not s["unsaved"]:
                self.assertEqual(self._draft_names(), ["Den saved"],
                                 "the guard dropped while the server held the undone move: %r" % s)
                break
            time.sleep(0.05)
        else:
            self.fail("never settled: %r" % self._save_state())
        time.sleep(2)   # anything still in doubt would have landed by now
        s = self._save_state()
        self.assertEqual(s["lateStatus"], 200, "A never committed, so the case wasn't exercised: %r" % s)
        self.assertEqual(self._draft_names(), ["Den saved"], "the server kept the undone move: %r" % s)
        self.assertFalse(s["unsaved"], s)
        self.assertEqual(s["state"], "clean", s)
        self.assertIsNone(s["banner"], s)
        self.assertEqual(b.execute_script("return API.unknownSaves().length"), 0)

    def test_repeated_failures_keep_a_bounded_record(self):
        """Reviewer: thirty 502s left thirty copies of the payload. A retry of
        the same payload is the same entry and at most a few distinct ones
        are kept; the final save still lands."""
        self._open_one_room()
        b = self.browser
        b.execute_script("if (API.timing) { API.timing.retryBaseMs = 20; API.timing.retryMaxMs = 40 }")
        b.execute_script(self.NET_JS, "pass")
        b.execute_script("""
            window.__net.fail502 = 30; window.__maxUnknown = 0;
            window.__sampler = setInterval(() => {
              window.__maxUnknown = Math.max(window.__maxUnknown, API.unknownSaves().length);
            }, 5);""")
        last = None
        for k in range(8):
            last = "Den %d" % k
            self._rename(last)
            time.sleep(0.25)
        from selenium.webdriver.support.ui import WebDriverWait
        WebDriverWait(b, 20).until(lambda br: br.execute_script("return window.__net.fail502") == 0)
        self._settled(timeout=20)
        s = self._save_state()
        mx = b.execute_script("clearInterval(window.__sampler); return window.__maxUnknown")
        self.assertGreaterEqual(len([p for p in s["puts"] if p["mode"] == "fail502"]), 30, s)
        self.assertLessEqual(mx, 3, "%d payloads were kept for retries" % mx)
        self.assertEqual(b.execute_script("return API.unknownSaves().length"), 0)
        self.assertEqual(self._draft_names(), [last], s)
        self.assertFalse(s["unsaved"], s)

    def test_a_save_the_server_refuses_keeps_the_work_and_undo_recovers(self):
        """A plan the editor lets through but the server refuses (here a
        room of 210 corners; the limit is 200): a plain message, the work
        kept and still dirty, and Undo saves again."""
        from selenium.webdriver.support.ui import WebDriverWait
        self._open_one_room()
        b = self.browser
        b.execute_script(self.NET_JS, "pass")
        b.execute_script("""
            window.__toasts = [];
            const t = Panels.toast;
            Panels.toast = (m, e) => { window.__toasts.push(String(m)); return t(m, e); };
            const pts = [];
            for (let i = 0; i < 210; i++) {
              const a = 2 * Math.PI * i / 210;
              pts.push([Math.round((40 + 30 * Math.cos(a)) * 1000) / 1000, Math.round((40 + 30 * Math.sin(a)) * 1000) / 1000]);
            }
            Store.mutate(() => { Store.floor().rooms.push({
              id: 'round', name: 'Round', shape: 'poly', rect: null, points: pts, floor: 'default',
              outdoor: false, noLabel: false, chip_at: null, chip_rotate: 0, part_of: null}); }, 'draw shape');""")
        WebDriverWait(b, 10).until(lambda br: br.execute_script(self.SAVE_JS)["state"] == "error")
        s = self._save_state()
        self.assertIn(400, s["statuses"], s)
        toasts = b.execute_script("return window.__toasts")
        said = [t for t in toasts if t.startswith("Not saved")]
        self.assertTrue(said, "no message for the refused save: %r" % toasts)
        self.assertNotRegex(said[-1], r"\$\.|\[object|undefined", said[-1])
        self.assertEqual(s["names"], ["Den", "Round"], "the local work was dropped: %r" % s)
        self.assertTrue(s["unsaved"] and s["dirty"], s)
        self.assertEqual(self._draft_names(), ["Den"])
        b.execute_script("Store.undo()")
        self._settled(timeout=10)
        self._rename("Den after")
        self._settled(timeout=10)
        s = self._save_state()
        self.assertEqual(self._draft_names(), ["Den after"], s)
        self.assertFalse(s["unsaved"], s)
        self.assertEqual(s["state"], "clean", s)

    def test_a_refused_retry_keeps_the_earlier_save_in_doubt(self):
        """Reviewer: PUT A timed out, its identical retry got a 429 and the
        refusal deleted the shared record while A could still land. Undo
        then took the no-op path and said Saved; A committed and the server
        held the undone change. A refusal resolves only its own attempt: A
        stays in doubt, the undo goes fenced, and A can't land on top."""
        from selenium.webdriver.support.ui import WebDriverWait
        self._open_one_room()
        b = self.browser
        self._rename("Den saved")   # the base is the adapter's own output
        self._settled()
        b.execute_script("if (API.timing) { API.timing.saveDeadlineMs = 1500; API.timing.retryBaseMs = 300 }")
        b.execute_script(self.NET_JS, "pass")
        b.execute_script("window.__net.queue = ['held', '429']")
        self._rename("Den moved")
        WebDriverWait(b, 15).until(lambda br: len(br.execute_script(self.SAVE_JS)["puts"]) >= 2)
        WebDriverWait(b, 5).until(lambda br: br.execute_script(self.SAVE_JS)["state"] == "error")
        s = self._save_state()
        self.assertEqual([p["mode"] for p in s["puts"]], ["held", "429"], s)
        self.assertEqual(s["puts"][0]["names"], s["puts"][1]["names"], "the retry wasn't identical: %r" % s)
        self.assertTrue(s["unsaved"], s)
        b.execute_script("Store.undo()")
        self.assertEqual(self._save_state()["names"], ["Den saved"])
        self.assertTrue(b.execute_script(
            "return JSON.stringify(BDHAdapter.fromFps(Store.S.project, API.state.doc, {})) === JSON.stringify(API.state.doc)"),
            "the undo isn't the saved document, so this doesn't test the no-op path")
        end = time.time() + 15
        while time.time() < end:
            s = self._save_state()
            if not s["unsaved"]:
                break
            self.assertEqual(self._draft_names(), ["Den saved"], s)
            time.sleep(0.05)
        else:
            self.fail("never settled: %r" % self._save_state())
        # A commits only now, after the editor said Saved.
        status = b.execute_async_script("const done = arguments[0]; window.__net.release().then(done)")
        time.sleep(0.5)
        s = self._save_state()
        self.assertEqual(self._draft_names(), ["Den saved"],
                         "A landed on top of the undo (it got %s): %r" % (status, s))
        self.assertEqual(status, 409, "A should have found its base gone: %r" % s)
        self.assertFalse(s["unsaved"], s)

    def test_close_and_leaving_wait_for_the_save_to_be_acknowledged(self):
        """Reviewer: Close didn't warn while a save was in flight (the
        indicator reads Saving…, not dirty). Close and leaving the page are
        guarded until the latest edit has been acknowledged."""
        self._open_one_room()
        b = self.browser
        b.execute_script("if (API.timing) { API.timing.saveDeadlineMs = 60000 }")
        b.execute_script(self.NET_JS, "stall-lost")
        b.execute_script("window.__asked = []; window.bdh = window.bdh || {}; window.bdh.confirm = (m) => { window.__asked.push(m); return Promise.resolve(false); }")
        self._rename("Den pending")
        from selenium.webdriver.support.ui import WebDriverWait
        WebDriverWait(b, 5).until(lambda br: br.execute_script(self.SAVE_JS)["state"] == "saving")
        url = b.current_url
        b.execute_script("document.getElementById('bdhClose').click()")
        time.sleep(0.5)
        self.assertEqual(b.current_url, url, "Close left with a save in flight")
        asked = b.execute_script("return window.__asked")
        self.assertEqual(len(asked), 1, "Close didn't ask with a save in flight: %r" % self._save_state())
        blocked = b.execute_script(
            "const ev = new Event('beforeunload', {cancelable: true}); window.dispatchEvent(ev); return ev.defaultPrevented")
        self.assertTrue(blocked, "leaving the page isn't guarded with a save in flight")


@tag("selenium")
class GuestPhoneBrowserTests(StaticLiveServerTestCase):
    """The guest plan on a 390 px phone, in a real browser."""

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
        p = Doc()
        doc = p.build()
        self.garden = U()
        doc["floors"].append({"id": self.garden, "name": "Garden", "order": 3, "kind": "outside"})
        lamp = U()
        doc["devices"].append({"id": lamp, "entity_id": "light.garden_path", "label": "Garden path",
                               "icon": None, "kind": "light", "floor": self.garden, "counts_as": "outside",
                               "in_floor_off": False, "hidden": False, "in_more_controls": False})
        doc["pins"].append({"id": U(), "device": lamp, "floor": self.garden, "x": 60, "y": 40})
        dimmer = U()
        doc["devices"].append({"id": dimmer, "entity_id": "light.garden_string", "label": "String lights",
                               "icon": None, "kind": "light", "floor": self.garden, "counts_as": "outside",
                               "in_floor_off": False, "hidden": False, "in_more_controls": False})
        doc["pins"].append({"id": U(), "device": dimmer, "floor": self.garden, "x": 300, "y": 200})
        d = store.ensure_draft()
        store.publish(store.save_draft(doc, d.revision).revision)
        self.doc = doc
        ha = FakeHA({"light.garden_path": {"state": "off", "attributes": {}},
                     "light.garden_string": on(**DIMMABLE, brightness=200),
                     "light.garden_a": on(), "light.garden_b": {"state": "off", "attributes": {}},
                     "light.garden_c": on(),
                     CATALOG_LIGHT: on(**DIMMABLE, brightness=128)})
        self.ha = ha
        patcher = patch("device_control.plan_views.get_entity_states", side_effect=ha)
        patcher.start()
        self.addCleanup(patcher.stop)
        call = patch("device_control.plan_views.call_service", return_value=(True, None))
        self.call = call.start()
        self.addCleanup(call.stop)

    def test_a_pin_outside_every_room_is_tappable_on_the_phone_overview(self):
        """A garden light on an Outside floor with no rooms has no room to
        zoom into: its dot takes a tap directly (48 px hit area) and opens
        its sheet. Dots inside rooms stay inert; the room is the target."""
        from selenium.webdriver.common.by import By
        from selenium.webdriver.support.ui import WebDriverWait
        b = self.browser
        b.execute_cdp_cmd("Emulation.setDeviceMetricsOverride", {
            "width": 390, "height": 844, "deviceScaleFactor": 1, "mobile": True})
        self.addCleanup(b.execute_cdp_cmd, "Emulation.clearDeviceMetricsOverride", {})
        self._open_guest(b)
        wait = WebDriverWait(b, 15)
        wait.until(lambda x: x.execute_script("return document.querySelectorAll('.dcp-layer .dcp-btn').length > 0"))
        inside = b.execute_script(
            "return [...document.querySelectorAll('.dcp-layer .dcp-btn')].map(e => e.className)")
        self.assertTrue(inside and all("dot" in c and "loose" not in c for c in inside), inside)
        # Found and clicked in one script: the segment re-renders on each poll.
        wait.until(lambda x: x.execute_script(self.OUTSIDE_JS))
        wait.until(lambda x: x.execute_script("return document.querySelectorAll('.dcp-btn.dot.loose').length == 2"))
        r = b.execute_script("""
            const out = [];
            document.querySelectorAll('.dcp-btn.dot.loose').forEach(btn => {
              const r = btn.getBoundingClientRect(), cx = r.left + r.width / 2, cy = r.top + r.height / 2;
              const hit = (dx, dy) => {
                const e = document.elementFromPoint(cx + dx, cy + dy);
                return !!e && (e === btn || btn.contains(e));
              };
              out.push({label: btn.getAttribute('aria-label') || btn.title || '',
                        hidden: btn.getAttribute('aria-hidden'), tab: btn.tabIndex,
                        drawn: r.width, edge: hit(23, 0) && hit(-23, 0) && hit(0, 23) && hit(0, -23),
                        outside: hit(30, 30)});
            });
            return out;""")
        for x in r:
            self.assertIsNone(x["hidden"], x)
            self.assertGreaterEqual(x["tab"], 0, x)
            self.assertLess(x["drawn"], 48, x)
            self.assertTrue(x["edge"], "the hit area is under 48 px: %s" % x)
            self.assertFalse(x["outside"], x)
        # Tap the off garden light: its sheet opens (on/off, no slider) and
        # nothing is switched by the tap itself.
        lamp = b.execute_script(
            "return [...document.querySelectorAll('.dcp-btn.dot.loose')]"
            ".find(e => (e.getAttribute('aria-label') || '').includes('Garden path'))")
        self.assertIsNotNone(lamp)
        lamp.click()
        panel = wait.until(lambda x: x.find_element(By.CSS_SELECTOR, ".dcp-panel"))
        self.assertIn("Garden path", panel.text)
        self.assertIn("Turn on", panel.text)
        self.assertFalse(b.find_elements(By.CSS_SELECTOR, ".dcp-panel .dcp-slider"))
        rect = b.execute_script("return document.querySelector('.dcp-panel').getBoundingClientRect().toJSON()")
        self.assertGreater(rect["bottom"], 844 - 40)  # a sheet along the bottom
        self.call.assert_not_called()
        b.find_element(By.XPATH, "//button[contains(@class,'dcp-panel-btn') and text()='Turn on']").click()
        wait.until(lambda x: self.call.call_count == 1)
        self.assertEqual(self.call.call_args.args[:3], ("light", "turn_on", "light.garden_path"))
        # The dimmable light opens its dimmer sheet.
        b.execute_script("document.querySelector('.dcp-stage').click()")
        dim = b.execute_script(
            "return [...document.querySelectorAll('.dcp-btn.dot.loose')]"
            ".find(e => !(e.getAttribute('aria-label') || '').includes('Garden path'))")
        dim.click()
        wait.until(lambda x: x.find_elements(By.CSS_SELECTOR, ".dcp-panel .dcp-slider"))

    OUTSIDE_JS = """
        const s = [...document.querySelectorAll('.dcp-seg-btn')].find(e => e.textContent.trim() === 'Outside');
        if (!s) return false; s.click(); return true;"""
    # A real tap at a point: the element there gets a click with coordinates
    # (SVG elements have no .click(), and the room tap reads clientX/Y).
    CLICK_AT_JS = """
        const e = document.elementFromPoint(arguments[0], arguments[1]);
        e.dispatchEvent(new MouseEvent('click', {bubbles: true, cancelable: true, view: window,
                                                 clientX: arguments[0], clientY: arguments[1]}));"""

    def _heater_outside(self):
        """The deck heaters on the Outside floor (no rooms: a dot that takes a
        tap), switched through a fake auto-off: a guest's on is due at 8:25 PM."""
        import datetime as dt
        from zoneinfo import ZoneInfo
        heater_eid = "switch.patio_deck_heaters"
        at = dt.datetime(2026, 11, 27, 20, 25, tzinfo=ZoneInfo("America/Vancouver"))
        tz = override_settings(TIME_ZONE="America/Vancouver")
        tz.enable()
        self.addCleanup(tz.disable)
        heater = self._dev(heater_eid)
        for d in self.doc["devices"]:
            if d["id"] == heater:
                d.update(floor=self.garden, counts_as="outside", label="Deck heaters")
        for p in self.doc["pins"]:
            if p["device"] == heater:
                p.update(floor=self.garden, x=180, y=120)
        store.publish(store.save_draft(self.doc, store.ensure_draft().revision).revision)
        self.ha.states[heater_eid] = {"state": "off", "attributes": {}}
        due = {}

        def call(domain, service, eid, *a, **k):
            if eid == heater_eid:
                self.ha.states[eid] = on() if service == "turn_on" else {"state": "off", "attributes": {}}
            return True, None

        def after(eid, turn_on, admin=False, minutes=None, snap=None):
            due.clear()
            if turn_on and not admin:
                due[eid] = at
                return at
            return None
        self.call.side_effect = call
        # No broker here: the deadline store is the dict above.
        for p in (patch("device_control.appliances.after_switch", side_effect=after),
                  patch("device_control.appliances.pending", side_effect=lambda: dict(due))):
            p.start()
            self.addCleanup(p.stop)
        return heater_eid, heater

    SUM_UNTIL_JS = ("const e = document.querySelector('.dcp-summary .dcp-sum-until');"
                    " return e && e.offsetParent !== null ? e.textContent.trim() : null;")

    def test_a_heater_sheet_says_when_it_goes_off(self):
        """#76 review: on a phone, a guest's Turn on in the deck heaters'
        sheet shows when they go off ("On until 8:25 PM"), not just "On",
        and the sheet says so again when it's closed and reopened (from the
        states poll)."""
        import time

        from selenium.webdriver.support.ui import WebDriverWait
        heater_eid, heater = self._heater_outside()
        b = self._phone()
        self._open_guest(b)
        wait = WebDriverWait(b, 15)
        wait.until(lambda x: x.execute_script(self.OUTSIDE_JS))
        sel = '.dcp-layer .dcp-btn[data-device="%s"]' % heater

        def tap_heater():
            wait.until(lambda x: x.execute_script("return !!document.querySelector(arguments[0])", sel))
            time.sleep(0.4)  # the segment's switch has settled
            r = b.execute_script("return document.querySelector(arguments[0]).getBoundingClientRect().toJSON()",
                                 sel)
            b.execute_script(self.CLICK_AT_JS, r["left"] + r["width"] / 2, r["top"] + r["height"] / 2)
            wait.until(lambda x: x.execute_script(self.PANEL_NAME_JS) == "Deck heaters")

        value = "const v = document.querySelector('.dcp-panel .dcp-panel-value'); return v && v.textContent.trim();"
        tap_heater()
        self.assertEqual(b.execute_script(value), "Off")
        wait.until(lambda x: x.execute_script(
            "const b = [...document.querySelectorAll('.dcp-panel .dcp-panel-btn')]"
            ".find(e => e.textContent.trim() === 'Turn on'); if (!b) return false; b.click(); return true;"))
        wait.until(lambda x: x.execute_script(value) == "On until 8:25 PM")
        self.assertEqual(self.call.call_args.args[:3], ("switch", "turn_on", heater_eid))
        # Closed and reopened after the next poll: still says when.
        b.execute_script("document.querySelector('.dcp-stage').click()")
        wait.until(lambda x: not x.execute_script(self.PANEL_NAME_JS))
        time.sleep(3)  # act's follow-up poll (2.5 s) has repainted from the server
        tap_heater()
        self.assertEqual(b.execute_script(value), "On until 8:25 PM")
        if os.environ.get("DC_SHOTS"):
            time.sleep(4.5)  # any toast gone
            self._shots("5_plan_phone_panel_390x844.png")

    def test_the_wall_summary_says_when_the_heaters_go_off(self):
        """#76 UX: on the wall a tap toggles the heaters with no panel, so
        while a guest's timer runs the summary card says "Deck heaters on
        until 8:25 PM" (after the toast has gone, and from the states poll),
        and nothing once they're off. The button's title says it too."""
        import time

        from selenium.webdriver.support.ui import WebDriverWait
        heater_eid, heater = self._heater_outside()
        b = self.browser
        b.execute_cdp_cmd("Emulation.setDeviceMetricsOverride", {
            "width": 1920, "height": 1080, "deviceScaleFactor": 1, "mobile": False})
        self.addCleanup(b.execute_cdp_cmd, "Emulation.clearDeviceMetricsOverride", {})
        self._open_guest(b)
        wait = WebDriverWait(b, 15)
        wait.until(lambda x: x.execute_script(self.OUTSIDE_JS))
        sel = '.dcp-layer .dcp-btn[data-device="%s"]' % heater
        wait.until(lambda x: x.execute_script("return !!document.querySelector(arguments[0])", sel))
        self.assertIsNone(b.execute_script(self.SUM_UNTIL_JS))
        time.sleep(0.4)
        b.execute_script("document.querySelector(arguments[0]).click()", sel)
        wait.until(lambda x: x.execute_script(self.SUM_UNTIL_JS) == "Deck heaters on until 8:25 PM")
        self.assertEqual(self.call.call_args.args[:3], ("switch", "turn_on", heater_eid))
        self.assertEqual(b.execute_script("return document.querySelector(arguments[0]).title", sel),
                         "Deck heaters: On until 8:25 PM")
        time.sleep(4.5)  # the toast and act's follow-up poll are done: still there
        self.assertEqual(b.execute_script(self.SUM_UNTIL_JS), "Deck heaters on until 8:25 PM")
        self._shots("5_plan_wall_summary_1920x1080.png")
        # Off: the line goes.
        self.ha.states[heater_eid] = {"state": "off", "attributes": {}}
        b.execute_script("document.querySelector(arguments[0]).click()", sel)
        wait.until(lambda x: x.execute_script(self.SUM_UNTIL_JS) is None)

    def test_heaters_left_on_with_their_timer_unsaved_keep_their_time(self):
        """#76 UX: a guest's on whose timer couldn't be saved, and whose off
        again failed too. The deadline is kept in memory, so the plan still
        shows "On until 8:25 PM" (wall summary and title, the phone sheet)
        and the toast asks the guest to be sure and turn them off."""
        import datetime as dt
        import time
        from zoneinfo import ZoneInfo

        from selenium.webdriver.support.ui import WebDriverWait

        from device_control import appliances
        heater_eid, heater = self._heater_outside()
        at = dt.datetime(2026, 11, 27, 20, 25, tzinfo=ZoneInfo("America/Vancouver"))
        due = {}

        def switch_timed(eid, on, admin, send, undo=None):
            ok, err = send(on)
            if not on:
                due.clear()
                return ok, err, None
            due[eid] = at  # the off again failed: memory keeps the deadline
            return False, appliances.TimerError(appliances.NO_TIMER_STILL_ON, eid, at), at
        for p in (patch("device_control.plan_views.appliances.switch_timed", side_effect=switch_timed),
                  patch("device_control.appliances.pending", side_effect=lambda: dict(due))):
            p.start()
            self.addCleanup(p.stop)
        said = ("Deck heaters: they're on and should still turn off at 8:25 PM, but the auto-off timer "
                "couldn't be saved. To be sure, please turn them off when you're done.")
        record = """
            window.__toasts = [];
            if (window.bdh && typeof bdh.toast === 'function') {
                const o = bdh.toast; bdh.toast = function (m) { __toasts.push(String(m)); return o.apply(this, arguments); };
            }
            new MutationObserver(() => { const t = document.getElementById('dcp-toast');
                if (t && t.classList.contains('show')) __toasts.push(t.textContent); })
              .observe(document.body, {subtree: true, childList: true, attributes: true, characterData: true});"""
        sel = '.dcp-layer .dcp-btn[data-device="%s"]' % heater
        value = "const v = document.querySelector('.dcp-panel .dcp-panel-value'); return v && v.textContent.trim();"
        for width, height in ((1920, 1015), (390, 844)):
            with self.subTest(width=width):
                due.clear()
                self.ha.states[heater_eid] = {"state": "off", "attributes": {}}
                b = self.browser
                b.execute_cdp_cmd("Emulation.setDeviceMetricsOverride", {
                    "width": width, "height": height, "deviceScaleFactor": 1, "mobile": width <= 600})
                self.addCleanup(b.execute_cdp_cmd, "Emulation.clearDeviceMetricsOverride", {})
                # A fresh test browser's page can come up without its session
                # cookie (the hub's 403 "csrf"): load it again until it posts.
                for _ in range(4):
                    self._open_guest(b)
                    wait = WebDriverWait(b, 15)
                    wait.until(lambda x: x.execute_script(self.OUTSIDE_JS))
                    wait.until(lambda x: x.execute_script("return !!document.querySelector(arguments[0])", sel))
                    time.sleep(0.4)
                    b.execute_script(record)
                    if width > 600:
                        b.execute_script("document.querySelector(arguments[0]).click()", sel)
                    else:
                        r = b.execute_script(
                            "return document.querySelector(arguments[0]).getBoundingClientRect().toJSON()", sel)
                        b.execute_script(self.CLICK_AT_JS, r["left"] + r["width"] / 2, r["top"] + r["height"] / 2)
                        wait.until(lambda x: x.execute_script(self.PANEL_NAME_JS) == "Deck heaters")
                        wait.until(lambda x: x.execute_script(
                            "const b = [...document.querySelectorAll('.dcp-panel .dcp-panel-btn')]"
                            ".find(e => e.textContent.trim() === 'Turn on'); if (!b) return false; b.click(); return true;"))
                    toast = wait.until(lambda x: x.execute_script("return __toasts.join(' | ')"))
                    if "csrf" not in toast:
                        break
                self.assertIn(said, toast)
                if width > 600:
                    wait.until(lambda x: x.execute_script(self.SUM_UNTIL_JS) == "Deck heaters on until 8:25 PM")
                    self.assertEqual(b.execute_script("return document.querySelector(arguments[0]).title", sel),
                                     "Deck heaters: On until 8:25 PM")
                else:
                    wait.until(lambda x: x.execute_script(value) == "On until 8:25 PM")
                if os.environ.get("DC_SHOTS"):
                    time.sleep(0.6)  # the toast has faded in
                    self._shots("6_plan_still_on_error_%dx%d.png" % (width, height))
                time.sleep(3)  # act's follow-up poll has repainted from the server: still there
                if width > 600:
                    self.assertEqual(b.execute_script(self.SUM_UNTIL_JS), "Deck heaters on until 8:25 PM")
                else:
                    self.assertEqual(b.execute_script(value), "On until 8:25 PM")

    # ── #60: a shade's position slider; #61: Mirror ─────────────────────

    def _wide(self):
        b = self.browser
        b.execute_cdp_cmd("Emulation.setDeviceMetricsOverride", {
            "width": 1920, "height": 1080, "deviceScaleFactor": 1, "mobile": False})
        self.addCleanup(b.execute_cdp_cmd, "Emulation.clearDeviceMetricsOverride", {})
        # Mirror is remembered per screen; every test starts unmirrored
        # (any page on the origin clears it; the plan loads in _open_guest).
        b.get(self.live_server_url + "/")
        b.execute_script("localStorage.clear()")
        return b

    def _dev(self, entity):
        return next(d["id"] for d in self.doc["devices"] if d["entity_id"] == entity)

    def _shots(self, name):
        out = os.environ.get("DC_SHOTS")
        if out:
            self.browser.save_screenshot(os.path.join(out, name))

    # The shade's button on its window (the one at the top wall), clicked.
    OPEN_SHADE_JS = """
        const bs = [...document.querySelectorAll('.dcp-layer .dcp-btn[data-device="' + arguments[0] + '"]')]
          .filter(e => e.style.display !== 'none');
        if (!bs.length) return false;
        bs.sort((a, b) => a.getBoundingClientRect().top - b.getBoundingClientRect().top);
        bs[0].click(); return true;"""
    SHADE_PANEL_JS = """
        const p = document.querySelector('.dcp-panel');
        if (!p) return null;
        const s = p.querySelector('.dcp-slider');
        return {name: p.querySelector('.dcp-panel-name').textContent.trim(),
                value: p.querySelector('.dcp-panel-value').textContent.trim(),
                buttons: [...p.querySelectorAll('.dcp-panel-btn')].map(e => e.textContent.trim()),
                slider: s && {now: s.getAttribute('aria-valuenow'), min: s.getAttribute('aria-valuemin'),
                              label: s.getAttribute('aria-label')}};"""

    def test_a_shade_that_reports_a_position_gets_a_position_slider(self):
        """#60: a positionable cover (supported_features 15, the Lutron
        shades) shows the light's slider at its reported position, above
        Up / Stop / Down; dragging it sends set_position with that value."""
        from selenium.webdriver.common.action_chains import ActionChains
        from selenium.webdriver.support.ui import WebDriverWait
        self.ha.states["cover.living_shade"] = {"state": "open", "attributes": {
            "supported_features": 15, "current_position": 40}}
        b = self._wide()
        self._open_guest(b)
        wait = WebDriverWait(b, 15)
        shade = self._dev("cover.living_shade")
        wait.until(lambda x: x.execute_script(self.OPEN_SHADE_JS, shade))
        panel = wait.until(lambda x: x.execute_script(self.SHADE_PANEL_JS))
        self.assertEqual(panel["value"], "40% open", panel)
        self.assertEqual(panel["buttons"], ["Up", "Stop", "Down"], panel)
        self.assertEqual(panel["slider"], {"now": "40", "min": "0", "label": "Position"}, panel)
        # bdh-ux: the track's ends are named, outside it (its 96 x 200 touch
        # area is the light's), and the legend says what the slider does.
        # This plan is wide and shallow: the panel stays on it, the track
        # giving up height (never under 120) rather than running off.
        ends = b.execute_script(self.SLIDER_ENDS_JS)
        self.assertEqual([e["text"] for e in ends["ends"]], ["Fully open", "Closed"], ends)
        self.assertLessEqual(ends["ends"][0]["bottom"], ends["track"]["top"] + 0.5, ends)
        self.assertGreaterEqual(ends["ends"][1]["top"], ends["track"]["bottom"] - 0.5, ends)
        self.assertEqual(round(ends["track"]["width"]), 96, ends)
        self.assertTrue(120 <= round(ends["track"]["height"]) <= 200, ends)
        self.assertGreaterEqual(ends["panel"]["top"], ends["stage"]["top"] - 0.5, ends)
        self.assertLessEqual(ends["panel"]["bottom"], ends["stage"]["bottom"] + 0.5, ends)
        self.assertEqual(b.execute_script(self.LEGEND_SLIDER_JS), "Drag the slider to set how far the shade opens.")
        self._shots("i60-positionable-1920.png")
        self.call.assert_not_called()
        # Press three quarters of the way up the track and let go.
        track = b.find_element("css selector", ".dcp-panel .dcp-slider")
        h = track.size["height"]
        ActionChains(b).move_to_element_with_offset(track, 0, -round(h * 0.25)).click_and_hold().release().perform()
        wait.until(lambda x: self.call.call_count == 1)
        self.assertEqual(self.call.call_args.args[:3], ("cover", "set_cover_position", "cover.living_shade"))
        pos = self.call.call_args.kwargs["extra_data"]["position"]
        self.assertTrue(72 <= pos <= 78, pos)
        # The panel shows the chosen position until HA reports back.
        self.assertEqual(b.execute_script(self.SHADE_PANEL_JS)["value"], "%d%% open" % pos)
        # The keys step it too (and 0, fully down, is a position). Each step
        # redraws the panel (as the light's does), so focus the new slider.
        for _ in range(10):
            b.execute_script("""const s = document.querySelector('.dcp-panel .dcp-slider'); s.focus();
                s.dispatchEvent(new KeyboardEvent('keydown', {key: 'ArrowDown', bubbles: true, cancelable: true}))""")
        wait.until(lambda x: self.call.call_args.kwargs.get("extra_data") == {"position": 0})
        # Up / Stop / Down are still there and still work.
        b.execute_script("""[...document.querySelectorAll('.dcp-panel .dcp-panel-btn')]
            .find(e => e.textContent.trim() === 'Stop').click()""")
        wait.until(lambda x: self.call.call_args.args[1] == "stop_cover")

    def test_a_shade_that_cannot_be_positioned_gets_no_slider(self):
        """#60: a cover without the position feature (supported_features 11,
        the deck roller shades) keeps Up / Stop / Down only."""
        from selenium.webdriver.support.ui import WebDriverWait
        self.ha.states["cover.living_shade"] = {"state": "closed", "attributes": {"supported_features": 11}}
        b = self._wide()
        self._open_guest(b)
        wait = WebDriverWait(b, 15)
        wait.until(lambda x: x.execute_script(self.OPEN_SHADE_JS, self._dev("cover.living_shade")))
        panel = wait.until(lambda x: x.execute_script(self.SHADE_PANEL_JS))
        self.assertEqual(panel["value"], "Down", panel)
        self.assertEqual(panel["buttons"], ["Up", "Stop", "Down"], panel)
        self.assertIsNone(panel["slider"], panel)
        # No slider anywhere on this plan, so the legend doesn't mention one.
        self.assertIsNone(b.execute_script(self.LEGEND_SLIDER_JS))
        self.assertNotIn("part way", b.execute_script("return document.querySelector('.dcp-legend').textContent"))
        self._shots("i60-not-positionable-1920.png")
        b.execute_script("""[...document.querySelectorAll('.dcp-panel .dcp-panel-btn')]
            .find(e => e.textContent.trim() === 'Up').click()""")
        wait.until(lambda x: self.call.call_count == 1)
        self.assertEqual(self.call.call_args.args[:3], ("cover", "open_cover", "cover.living_shade"))
        self.assertNotIn("position", self.call.call_args.kwargs.get("extra_data") or {})

    SLIDER_ENDS_JS = """
        const p = document.querySelector('.dcp-panel'), r = (e) => e.getBoundingClientRect().toJSON();
        return {ends: [...p.querySelectorAll('.dcp-slider-end')].map(e => Object.assign(r(e), {text: e.textContent.trim()})),
                track: r(p.querySelector('.dcp-slider')), panel: r(p), stage: r(p.parentNode)};"""
    # The legend's slider line, if it is shown.
    LEGEND_SLIDER_JS = """
        const e = document.querySelector('.dcp-legend-slider');
        return e && !e.hidden && e.getClientRects().length ? e.textContent.trim() : null;"""

    def _hold_across_a_poll(self, track_css, dy):
        """Press on a slider, hold it through a states poll (which repaints
        the plan and its panel), then drag `dy` px and let go."""
        from selenium.webdriver.common.action_chains import ActionChains
        from selenium.webdriver.support.ui import WebDriverWait
        b = self.browser
        track = b.find_element("css selector", track_css)
        ActionChains(b).move_to_element(track).click_and_hold().perform()
        n = len(self.ha.calls)
        WebDriverWait(b, 12, poll_frequency=0.05).until(lambda x: len(self.ha.calls) > n)
        time.sleep(0.5)   # the poll's answer lands and the plan repaints
        self.assertTrue(b.execute_script("return arguments[0].isConnected", track),
                        "the poll rebuilt the panel under the finger")
        ActionChains(b).move_by_offset(0, dy).release().perform()
        time.sleep(0.8)

    def test_a_slider_drag_held_through_a_poll_sends_one_command(self):
        """Reviewer on #60: a poll during a drag rebuilt the open panel and
        dropped the slider holding the pointer, so the drag ended with no
        command at all. The track under the finger stays mounted through the
        poll; letting go sends exactly one command. The light's slider (the
        same code) is held the same way."""
        from selenium.webdriver.support.ui import WebDriverWait
        self.ha.states["cover.living_shade"] = {"state": "open", "attributes": {
            "supported_features": 15, "current_position": 40}}
        b = self._wide()
        self._open_guest(b)
        wait = WebDriverWait(b, 15)
        wait.until(lambda x: x.execute_script(self.OPEN_SHADE_JS, self._dev("cover.living_shade")))
        wait.until(lambda x: x.execute_script(self.SHADE_PANEL_JS))
        self._hold_across_a_poll(".dcp-panel .dcp-slider", -60)
        sent = [c for c in self.call.call_args_list if c.args[1] == "set_cover_position"]
        self.assertEqual(len(sent), 1, self.call.call_args_list)
        self.assertGreater(sent[0].kwargs["extra_data"]["position"], 40)
        self.assertEqual(self.call.call_count, 1, self.call.call_args_list)
        # The dimmable string lights in the garden, the same way.
        b.execute_script("document.querySelector('.dcp-stage').click()")
        wait.until(lambda x: x.execute_script(self.OUTSIDE_JS))
        string = self._dev("light.garden_string")
        wait.until(lambda x: x.execute_script(
            "const e = document.querySelector('.dcp-layer .dcp-btn[data-device=\"' + arguments[0] + '\"]');"
            " if (!e) return false; e.click(); return true;", string))
        wait.until(lambda x: x.execute_script("return !!document.querySelector('.dcp-panel .dcp-slider')"))
        self.call.reset_mock()
        self._hold_across_a_poll(".dcp-panel .dcp-slider", 40)
        self.assertEqual(self.call.call_count, 1, self.call.call_args_list)
        self.assertEqual(self.call.call_args.args[:3], ("light", "turn_on", "light.garden_string"))
        self.assertIn("brightness_pct", self.call.call_args.kwargs.get("extra_data") or {})

    def test_a_refused_position_rolls_back_and_says_why(self):
        """Reviewer on #60: when HA refuses set_position, the panel goes back
        to the shade's last reported position and a message says so."""
        from selenium.webdriver.common.action_chains import ActionChains
        from selenium.webdriver.support.ui import WebDriverWait
        self.ha.states["cover.living_shade"] = {"state": "open", "attributes": {
            "supported_features": 15, "current_position": 40}}
        self.call.return_value = (False, "The shade didn't respond")
        b = self._wide()
        self._open_guest(b)
        wait = WebDriverWait(b, 15)
        wait.until(lambda x: x.execute_script(self.OPEN_SHADE_JS, self._dev("cover.living_shade")))
        wait.until(lambda x: x.execute_script(self.SHADE_PANEL_JS))
        # The plan view hands its messages to the hub (bdh.toast), which
        # draws them; outside the hub it draws its own. Record either.
        b.execute_script("""
            window.__toasts = [];
            if (window.bdh && typeof bdh.toast === 'function') {
                const o = bdh.toast; bdh.toast = function (m) { __toasts.push(String(m)); return o.apply(this, arguments); };
            }
            new MutationObserver(() => { const t = document.getElementById('dcp-toast');
                if (t && t.classList.contains('show')) __toasts.push(t.textContent); })
              .observe(document.body, {subtree: true, childList: true, attributes: true, characterData: true});""")
        track = b.find_element("css selector", ".dcp-panel .dcp-slider")
        ActionChains(b).move_to_element_with_offset(track, 0, -round(track.size["height"] * 0.25)).click_and_hold().release().perform()
        wait.until(lambda x: self.call.call_count == 1)
        self.assertEqual(self.call.call_args.args[1], "set_cover_position")
        toast = wait.until(lambda x: x.execute_script("return __toasts.join(' | ')"))
        self.assertIn("Shade: not responding right now", toast)
        panel = wait.until(lambda x: (lambda p: p if p and p["value"] == "40% open" else None)(x.execute_script(self.SHADE_PANEL_JS)))
        self.assertEqual(panel["slider"]["now"], "40", panel)
        # The rebuilt panel is fitted again: it stays on this short plan.
        ends = b.execute_script(self.SLIDER_ENDS_JS)
        self.assertLessEqual(ends["panel"]["bottom"], ends["stage"]["bottom"] + 0.5, ends)
        self.assertTrue(120 <= round(ends["track"]["height"]) <= 200, ends)
        self._shots("r4-refused-position-1920.png")

    # Where everything sits: each device's buttons (layer coordinates),
    # each room name, and any mirrored transform on a name, an icon or
    # anything above them.
    VIEW_JS = """
        const layer = document.querySelector('.dcp-layer').getBoundingClientRect();
        const flipped = e => { for (; e && e.nodeType === 1; e = e.parentNode) {
            const t = getComputedStyle(e).transform;
            if (t && t !== 'none') { const m = new DOMMatrix(t); if (m.a < 0 || m.d < 0) return true; } } return false; };
        const btns = [...document.querySelectorAll('.dcp-layer .dcp-btn[data-device]')]
          .filter(e => e.style.display !== 'none').map(e => { const r = e.getBoundingClientRect();
            return {device: e.dataset.device, x: r.left + r.width / 2 - layer.left, y: r.top + r.height / 2 - layer.top,
                    cx: r.left + r.width / 2, cy: r.top + r.height / 2,
                    flipped: flipped(e) || flipped(e.querySelector('svg'))}; });
        const names = [...document.querySelectorAll('.dcp-room-name')].filter(e => !e.hidden).map(e => {
            const r = e.getBoundingClientRect();
            return {text: e.textContent, x: r.left + r.width / 2 - layer.left, y: r.top + r.height / 2 - layer.top,
                    flipped: flipped(e)}; });
        const row = (axis) => document.querySelector('.dcp-mirror[data-axis="' + axis + '"]');
        const plan = document.getElementById('dc-plan');
        return {width: layer.width, height: layer.height, btns: btns, names: names,
                rooms: [...document.querySelectorAll('.dcp-rooms .dcp-room')].map(e => { const q = e.getBoundingClientRect();
                    return [q.left - layer.left, q.right - layer.left]; }),
                roomsY: [...document.querySelectorAll('.dcp-rooms .dcp-room')].map(e => { const q = e.getBoundingClientRect();
                    return [q.top - layer.top, q.bottom - layer.top]; }),
                flip: (() => { const f = document.querySelector('.dcp-flip'), t = f && f.transform.baseVal.consolidate();
                    return t ? [t.matrix.a, t.matrix.d] : null; })(),
                state: row('h').querySelector('.dcp-mirror-state').textContent.trim(),
                stateV: row('v').querySelector('.dcp-mirror-state').textContent.trim(),
                stateColour: getComputedStyle(row('h').querySelector('.dcp-mirror-state')).color,
                mutedColour: getComputedStyle(document.querySelector('.dcp-seg-btn:not(.active)')).color,
                mirrored: plan.classList.contains('dcp-mirrored'),
                axes: [plan.classList.contains('dcp-mirror-h'), plan.classList.contains('dcp-mirror-v')],
                stored: localStorage.getItem('dc.plan.mirror'),
                pressed: row('h').getAttribute('aria-pressed'), pressedV: row('v').getAttribute('aria-pressed'),
                rows: [...document.querySelectorAll('.dcp-mirror-card .dcp-mirror')].map(e => e.textContent.trim())};"""
    # "Flip horizontally" and "Flip vertically" in the Mirror plan card (#72).
    MIRROR_JS = "document.querySelector('.dcp-mirror[data-axis=\"h\"]').click()"
    MIRROR_V_JS = "document.querySelector('.dcp-mirror[data-axis=\"v\"]').click()"

    def test_mirror_flips_the_plan_but_not_its_text_and_taps_hit_the_right_device(self):
        """#61: Mirror flips the plan left to right on this screen only. Pins
        and the shade on its window move with the drawing, names and icons
        stay readable, a tap on a mirrored pin acts on that pin's device, it
        survives a reload, and the plan itself is untouched."""
        from selenium.webdriver.support.ui import WebDriverWait
        self.ha.states["switch.patio_deck_heaters"] = {"state": "off", "attributes": {}}
        self.ha.states["cover.living_shade"] = {"state": "open", "attributes": {"supported_features": 11}}
        rev = store.published().revision
        b = self._wide()
        self.addCleanup(lambda: b.execute_script("try { localStorage.clear() } catch (e) {}"))
        self._open_guest(b)
        wait = WebDriverWait(b, 15)
        before = b.execute_script(self.VIEW_JS)
        self.assertFalse(before["mirrored"])
        self.assertEqual(before["pressed"], "false")
        self.assertIsNone(before["flip"], "the drawing is flipped before Mirror is on")
        # bdh-ux: Off is said in words, in the text colour, not the muted
        # colour a dimmed (disabled-looking) tab has.
        self.assertEqual(before["state"], "Off")
        self.assertNotEqual(before["stateColour"], before["mutedColour"], before)
        self._shots("i61-normal-1920.png")
        b.execute_script(self.MIRROR_JS)
        wait.until(lambda x: x.execute_script(self.VIEW_JS)["mirrored"])
        after = b.execute_script(self.VIEW_JS)
        self.assertEqual((json.loads(after["stored"]), after["pressed"], after["state"]), ({"h": True, "v": False}, "true", "On"))
        self.assertEqual((after["axes"], after["pressedV"], after["stateV"]), ([True, False], "false", "Off"))
        # The SVG drawing itself is flipped (x scaled by -1, y untouched), and
        # every room is drawn at the mirror image of where it was.
        self.assertEqual(after["flip"], [-1, 1], after["flip"])
        w = before["width"]
        self.assertEqual(len(before["rooms"]), len(after["rooms"]))
        for (l0, r0), (l1, r1) in zip(before["rooms"], after["rooms"]):
            self.assertAlmostEqual(l1, w - r0, delta=2)
            self.assertAlmostEqual(r1, w - l0, delta=2)
        self._shots("i61-mirrored-1920.png")
        # Every device's button lands on the mirror image of where it was
        # (pins one button's width either way for the layout's nudges; the
        # shade on its window exactly).
        shade = self._dev("cover.living_shade")
        self.assertEqual(sorted(x["device"] for x in before["btns"]), sorted(x["device"] for x in after["btns"]))
        for dev in {x["device"] for x in before["btns"]}:
            was = sorted((round(w - x["x"]), round(x["y"])) for x in before["btns"] if x["device"] == dev)
            now = sorted((round(x["x"]), round(x["y"])) for x in after["btns"] if x["device"] == dev)
            tol = 2 if dev == shade else 64
            for (wx, wy), (nx, ny) in zip(was, now):
                self.assertLessEqual(abs(wx - nx), tol, (dev, was, now))
                self.assertLessEqual(abs(wy - ny), tol, (dev, was, now))
        # Names: swapped sides, never drawn mirrored; nor is any icon.
        names = lambda v: {n["text"]: n["x"] for n in v["names"]}  # noqa: E731
        self.assertLess(names(before)["Living"], names(before)["Office"])
        self.assertGreater(names(after)["Living"], names(after)["Office"])
        for x in after["names"] + after["btns"]:
            self.assertFalse(x["flipped"], x)
        # A tap at the heater's mirrored spot switches the heater, not a neighbour.
        heater = self._dev("switch.patio_deck_heaters")
        spot = next(x for x in after["btns"] if x["device"] == heater)
        b.execute_script(self.CLICK_AT_JS, spot["cx"], spot["cy"])
        wait.until(lambda x: self.call.call_count == 1)
        self.assertEqual(self.call.call_args.args[:3], ("switch", "turn_on", "switch.patio_deck_heaters"))
        # And the shade on its mirrored window opens that shade's panel.
        spot = min((x for x in after["btns"] if x["device"] == shade), key=lambda x: x["y"])
        b.execute_script(self.CLICK_AT_JS, spot["cx"], spot["cy"])
        self.assertEqual(wait.until(lambda x: x.execute_script(self.PANEL_NAME_JS)), "Shade")
        # Remembered on this screen; off again clears it. The plan never changed.
        self._open_guest(b)
        self.assertTrue(b.execute_script(self.VIEW_JS)["mirrored"])
        b.execute_script(self.MIRROR_JS)
        wait.until(lambda x: not x.execute_script(self.VIEW_JS)["mirrored"])
        self.assertIsNone(b.execute_script(self.VIEW_JS)["stored"])
        self.assertEqual(store.published().revision, rev)

    def _set_mirror(self, b, h, v):
        """Click the Mirror plan card's toggles until it shows (h, v)."""
        from selenium.webdriver.support.ui import WebDriverWait
        now = b.execute_script(self.VIEW_JS)["axes"]
        if now[0] != h:
            b.execute_script(self.MIRROR_JS)
        if now[1] != v:
            b.execute_script(self.MIRROR_V_JS)
        WebDriverWait(b, 15).until(lambda x: x.execute_script(self.VIEW_JS)["axes"] == [h, v])

    def test_mirror_plan_flips_either_way_or_both_with_text_upright_and_lines_on_their_buttons(self):
        """#72: the Mirror plan card's two toggles flip the plan left to right,
        top to bottom, or both. At each of the four settings the drawing has
        that flip, every room and pin lands on its mirror image, names and
        icons stay upright, a moved shade's line ends on the shade's own
        button, a tap hits the right device, the setting is saved, and an
        open panel closes when the plan flips. The plan itself is untouched."""
        import math
        from selenium.webdriver.support.ui import WebDriverWait
        self.ha.states["switch.patio_deck_heaters"] = {"state": "off", "attributes": {}}
        self.ha.states["cover.living_shade"] = {"state": "open", "attributes": {"supported_features": 11}}
        shade, heater = self._dev("cover.living_shade"), self._dev("switch.patio_deck_heaters")
        doc = json.loads(json.dumps(self.doc))
        op = next(o for o in doc["openings"] if o["device"] == shade)
        op["shade_offset"] = {"x": 48, "y": 60}
        self._republish(doc)
        rev = store.published().revision
        b = self._wide()
        self.addCleanup(lambda: b.execute_script("try { localStorage.clear() } catch (e) {}"))
        self._open_guest(b)
        wait = WebDriverWait(b, 15)
        base = b.execute_script(self.VIEW_JS)
        self.assertEqual(base["rows"], ["Flip horizontallyOff", "Flip verticallyOff"])
        self.assertEqual((base["axes"], base["flip"], base["stored"]), ([False, False], None, None))
        W, H = base["width"], base["height"]
        taps = 0
        for h, v, shot in [(True, False, "h"), (False, True, "v"), (True, True, "hv"), (False, False, "none")]:
            with self.subTest(h=h, v=v):
                # A shade's panel is open; flipping the plan closes it.
                spot = next(x for x in b.execute_script(self.VIEW_JS)["btns"] if x["device"] == shade)
                b.execute_script(self.CLICK_AT_JS, spot["cx"], spot["cy"])
                self.assertEqual(wait.until(lambda x: x.execute_script(self.PANEL_NAME_JS)), "Shade")
                self._set_mirror(b, h, v)
                self.assertFalse(b.execute_script(self.PANEL_NAME_JS), "a panel stayed open over the flipped plan")
                now = b.execute_script(self.VIEW_JS)
                onoff = lambda x: "On" if x else "Off"  # noqa: E731
                self.assertEqual((now["state"], now["stateV"], now["pressed"], now["pressedV"]),
                                 (onoff(h), onoff(v), str(h).lower(), str(v).lower()))
                self.assertEqual(now["mirrored"], h or v)
                self.assertEqual(json.loads(now["stored"]) if now["stored"] else None,
                                 {"h": h, "v": v} if (h or v) else None)
                # The drawing's own flip, and every room at its mirror image.
                self.assertEqual(now["flip"], [-1 if h else 1, -1 if v else 1] if (h or v) else None)
                mx = lambda x: W - x if h else x  # noqa: E731
                my = lambda y: H - y if v else y  # noqa: E731
                for (l0, r0), (l1, r1) in zip(base["rooms"], now["rooms"]):
                    self.assertAlmostEqual(l1, min(mx(l0), mx(r0)), delta=2)
                    self.assertAlmostEqual(r1, max(mx(l0), mx(r0)), delta=2)
                for (t0, b0), (t1, b1) in zip(base["roomsY"], now["roomsY"]):
                    self.assertAlmostEqual(t1, min(my(t0), my(b0)), delta=2)
                    self.assertAlmostEqual(b1, max(my(t0), my(b0)), delta=2)
                # Pins at their mirror image, give or take the layout's nudges:
                # a pin nudged off a neighbour goes the same way (up first)
                # however the plan is flipped, so flipped it can sit two
                # nudges (a button and its gap, each) from the exact image.
                for dev in {x["device"] for x in base["btns"]}:
                    was = sorted((round(mx(x["x"])), round(my(x["y"]))) for x in base["btns"] if x["device"] == dev)
                    got = sorted((round(x["x"]), round(x["y"])) for x in now["btns"] if x["device"] == dev)
                    self.assertEqual(len(was), len(got), dev)
                    for (wx, wy), (nx, ny) in zip(was, got):
                        self.assertLessEqual(math.hypot(wx - nx, wy - ny), 2 * 64 + 4, (h, v, dev, was, got))
                # Names and icons upright: nothing on them or above them is flipped.
                self.assertTrue(now["names"])
                for x in now["names"] + now["btns"]:
                    self.assertFalse(x["flipped"], (h, v, x))
                if h:
                    nm = {n["text"]: n["x"] for n in now["names"]}
                    self.assertGreater(nm["Living"], nm["Office"])
                # The moved shade's line: from its window to the shade's own
                # button, off to the side the flips put it.
                ln = wait.until(lambda x: x.execute_script(self.LEADER_JS, op["id"]))
                mine = [(x["cx"], x["cy"]) for x in now["btns"] if x["device"] == shade]
                near = min(math.hypot(x - ln["button"][0], y - ln["button"][1]) for x, y in mine)
                self.assertLess(near, 2, (h, v, ln, mine))
                self.assertEqual(ln["button"][0] < ln["window"][0], h, (h, v, ln))
                self.assertEqual(ln["button"][1] < ln["window"][1], v, (h, v, ln))
                if shot != "none":
                    self._shots("i72-mirror-%s-1920.png" % shot)
                # A tap on the heater where it now is switches the heater.
                spot = next(x for x in now["btns"] if x["device"] == heater)
                b.execute_script(self.CLICK_AT_JS, spot["cx"], spot["cy"])
                taps += 1
                wait.until(lambda x: self.call.call_count == taps)
                self.assertEqual(self.call.call_args.args[2], "switch.patio_deck_heaters")
        self.assertEqual(store.published().revision, rev)

    def test_mirror_plan_reads_an_old_screens_setting_and_ignores_junk(self):
        """#72: a screen mirrored before this change saved "1": it opens
        flipped left to right only, and the setting is rewritten in the new
        form. A saved {"h", "v"} is read back as is; anything else is both
        off (left as it was until a toggle is used)."""
        b = self._wide()
        self.addCleanup(lambda: b.execute_script("try { localStorage.clear() } catch (e) {}"))
        cases = [("1", [True, False], {"h": True, "v": False}),
                 ('{"h":false,"v":true}', [False, True], {"h": False, "v": True}),
                 ('{"h":true,"v":true}', [True, True], {"h": True, "v": True}),
                 ("0", [False, False], None), ("true", [False, False], None), ('{"h":"yes"}', [False, False], None),
                 ("[1]", [False, False], None), ("not json", [False, False], None)]
        for raw, axes, saved in cases:
            with self.subTest(raw=raw):
                b.execute_script("localStorage.setItem('dc.plan.mirror', arguments[0])", raw)
                self._open_guest(b)
                got = b.execute_script(self.VIEW_JS)
                self.assertEqual(got["axes"], axes)
                self.assertEqual(got["mirrored"], any(axes))
                self.assertEqual((got["state"], got["stateV"]), tuple("On" if a else "Off" for a in axes))
                self.assertEqual(got["flip"], [-1 if axes[0] else 1, -1 if axes[1] else 1] if any(axes) else None)
                if saved is None:
                    self.assertEqual(got["stored"], raw)
                else:
                    self.assertEqual(json.loads(got["stored"]), saved)
        # The first toggle replaces a junk value.
        b.execute_script(self.MIRROR_V_JS)
        self.assertEqual(json.loads(b.execute_script(self.VIEW_JS)["stored"]), {"h": False, "v": True})

    # The Mirror plan card's shape and the legend's place on the screen.
    CARD_FIT_JS = """
        const c = document.querySelector('.dcp-mirror-card'), r = c.getBoundingClientRect();
        const rows = [...c.querySelectorAll('.dcp-mirror')].map(e => e.getBoundingClientRect());
        const t = c.querySelector('.dcp-mirror-title'), hint = c.querySelector('.dcp-mirror-hint');
        const side = document.querySelector('.dcp-side'), lg = document.querySelector('.dcp-legend');
        return {height: r.height, label: c.getAttribute('aria-label'), titleShown: !!(t && t.offsetParent),
                rows: rows.map(q => [Math.round(q.left), Math.round(q.top), Math.round(q.width), Math.round(q.height)]),
                hintLines: Math.round(hint.getBoundingClientRect().height / parseFloat(getComputedStyle(hint).lineHeight)),
                hintCut: hint.scrollWidth > hint.clientWidth + 1,
                namesCut: [...c.querySelectorAll('.dcp-mirror-name')].map(n => n.scrollWidth > n.clientWidth + 1
                    || n.getBoundingClientRect().height > 1.5 * parseFloat(getComputedStyle(n).lineHeight)),
                // Room between each label's text and its On/Off pill (negative = overlap).
                pillRoom: [...c.querySelectorAll('.dcp-mirror')].map(e => {
                    const n = e.querySelector('.dcp-mirror-name'), rg = document.createRange();
                    rg.selectNodeContents(n);
                    return e.querySelector('.dcp-mirror-state').getBoundingClientRect().left - rg.getBoundingClientRect().right; }),
                pageScrolls: document.scrollingElement.scrollHeight > innerHeight + 1,
                legendBottom: lg.getBoundingClientRect().bottom, legendShown: !!lg.offsetParent,
                sideBottom: side.getBoundingClientRect().bottom, sideScrolls: side.scrollHeight > side.clientHeight + 1,
                vh: innerHeight};"""

    def test_mirror_card_is_compact_on_the_wall_so_the_legend_fits_and_stacks_on_a_phone(self):
        """#72 UX: on the 1920x1080 wall screen the Mirror plan card is about
        96 px: the two 56 px toggles side by side, equal width, 8 px apart,
        "Changes this screen only." on one line under them, no visible
        heading (the group is still named "Mirror plan"). The whole legend
        then fits on the screen with no scrolling. A phone keeps the stacked
        rows under a heading."""
        b = self._wide()
        self.addCleanup(lambda: b.execute_script("try { localStorage.clear() } catch (e) {}"))
        self._open_guest(b)
        for h, v in [(False, False), (True, True)]:
            with self.subTest(h=h, v=v):
                self._set_mirror(b, h, v)
                fit = b.execute_script(self.CARD_FIT_JS)
                self.assertEqual(fit["label"], "Mirror plan")
                self.assertFalse(fit["titleShown"], fit)
                (lh, th, wh, hh), (lv, tv, wv, hv) = fit["rows"]
                self.assertEqual((th, hh, hv), (tv, 56, 56), fit)
                self.assertLessEqual(abs(wh - wv), 1, fit)
                self.assertEqual(lv - (lh + wh), 8, fit)
                self.assertEqual((fit["hintLines"], fit["hintCut"]), (1, False), fit)
                self.assertEqual(fit["namesCut"], [False, False], fit)   # one line each, nothing cut off
                self.assertTrue(all(x >= 4 for x in fit["pillRoom"]), fit)   # clear of its On/Off pill
                self.assertFalse(fit["pageScrolls"], fit)
                self.assertLessEqual(fit["height"], 100, fit)
                self.assertTrue(fit["legendShown"], fit)
                self.assertLessEqual(fit["legendBottom"], fit["vh"], fit)
                self.assertLessEqual(fit["legendBottom"], fit["sideBottom"] + 0.5, fit)
                self.assertFalse(fit["sideScrolls"], fit)
        self._shots("i72-settings-card-r2-1920.png")
        # Tablet widths (a 360 px side column) and a phone: stacked rows,
        # each label on one line and clear of its pill. A phone adds a heading.
        for w, ht, mobile in [(1180, 820, False), (1280, 800, False), (390, 844, True)]:
            with self.subTest(width=w):
                b.execute_cdp_cmd("Emulation.setDeviceMetricsOverride", {
                    "width": w, "height": ht, "deviceScaleFactor": 1, "mobile": mobile})
                self._open_guest(b)
                fit = b.execute_script(self.CARD_FIT_JS)
                self.assertEqual(fit["titleShown"], mobile, fit)
                (lh, th, wh, _), (lv, tv, wv, _) = fit["rows"]
                self.assertEqual((lh, wh), (lv, wv), fit)
                self.assertGreater(tv, th, fit)
                self.assertEqual(fit["namesCut"], [False, False], fit)
                self.assertTrue(all(x >= 4 for x in fit["pillRoom"]), fit)
                if w == 1180:
                    self._shots("i72-settings-card-r3-1180.png")

    # The shade's line back to its window, in screen px: each end, from the
    # SVG's own transform (so Mirror's flip is in it).
    LEADER_JS = """
        const l = document.querySelector('.dcp-leader[data-opening="' + arguments[0] + '"]');
        if (!l) return null;
        const m = l.getScreenCTM(), p = (x, y) => { const q = new DOMPoint(x, y).matrixTransform(m); return [q.x, q.y]; };
        const g = (k) => l[k].baseVal.value;
        const s = getComputedStyle(l);
        return {window: p(g('x1'), g('y1')), button: p(g('x2'), g('y2')), events: s.pointerEvents, width: s.strokeWidth};"""

    def test_a_moved_shade_button_draws_where_the_editor_put_it_with_a_line_to_its_window(self):
        """#67: a shade button the editor moved off its window draws at that
        spot in Controls, with a thin line back to the window's middle that
        never takes a tap. Mirror flips it with the pins. A tap on the button
        opens the shade."""
        import math
        from selenium.webdriver.support.ui import WebDriverWait
        self.ha.states["cover.living_shade"] = {"state": "open", "attributes": {"supported_features": 11}}
        shade = self._dev("cover.living_shade")
        op = next(o for o in self.doc["openings"] if o["device"] == shade)
        b = self._wide()
        self.addCleanup(lambda: b.execute_script("try { localStorage.clear() } catch (e) {}"))
        self._open_guest(b)
        spot = lambda: b.execute_script(  # noqa: E731
            "const l = document.querySelector('.dcp-layer').getBoundingClientRect();"
            " return [...document.querySelectorAll('.dcp-layer .dcp-btn[data-device=\"' + arguments[0] + '\"]')]"
            ".filter(e => e.style.display !== 'none').map(e => { const r = e.getBoundingClientRect();"
            " return [r.left + r.width / 2, r.top + r.height / 2]; });", shade)
        before = spot()
        self.assertIsNone(b.execute_script(self.LEADER_JS, op["id"]))
        doc = json.loads(json.dumps(self.doc))
        next(o for o in doc["openings"] if o["id"] == op["id"])["shade_offset"] = {"x": 48, "y": 60}
        self._republish(doc)
        self._open_guest(b)
        wait = WebDriverWait(b, 15)
        for mirrored in (False, True):
            if mirrored:
                b.execute_script(self.MIRROR_JS)
                wait.until(lambda x: x.execute_script(self.VIEW_JS)["mirrored"])
            ln = wait.until(lambda x: x.execute_script(self.LEADER_JS, op["id"]))
            self.assertEqual(ln["events"], "none", ln)
            self.assertLessEqual(float(ln["width"].rstrip("px")), 2, ln)
            # The line runs from the window to one of the shade's buttons, and
            # that button is the window's: it moved down and to the right (left
            # when mirrored) of where it was.
            now = spot()
            hit = min(now, key=lambda c: math.hypot(c[0] - ln["button"][0], c[1] - ln["button"][1]))
            self.assertLess(math.hypot(hit[0] - ln["button"][0], hit[1] - ln["button"][1]), 2, (ln, now))
            self.assertGreater(ln["button"][1], ln["window"][1] + 10, ln)
            if mirrored:
                self.assertLess(ln["button"][0], ln["window"][0] - 10, ln)
            else:
                self.assertGreater(ln["button"][0], ln["window"][0] + 10, ln)
                self.assertNotIn([round(hit[0]), round(hit[1])], [[round(x), round(y)] for x, y in before])
            self._shots("i67-controls%s-1920.png" % ("-mirrored" if mirrored else ""))
            # A tap on the moved button opens the shade.
            b.execute_script(self.CLICK_AT_JS, hit[0], hit[1])
            self.assertEqual(wait.until(lambda x: x.execute_script(self.PANEL_NAME_JS)), "Shade")
            b.execute_script("document.querySelector('.dcp-stage').click()")
            wait.until(lambda x: not x.execute_script(self.PANEL_NAME_JS))

    def test_every_icon_draws_as_itself_on_the_guest_page(self):
        """#71: on the guest page itself (the wall screen), every glyph in
        glyphs.json draws as itself, whether the device was saved with it or
        left on its suggestion (icon null), not the plain ceiling light."""
        from selenium.webdriver.support.ui import WebDriverWait
        doc, expect = every_icon_doc()
        for d in doc["devices"]:
            lit = d["entity_id"].split(".")[1].startswith("sug_") and d["kind"] != "shade"
            self.ha.states[d["entity_id"]] = on() if lit else {
                "state": "closed" if d["kind"] == "shade" else "off", "attributes": {}}
        self._republish(doc)
        b = self._wide()
        self._open_guest(b)
        WebDriverWait(b, 15).until(lambda x: x.execute_script(
            "return document.querySelectorAll('.dcp-layer .dcp-btn[data-device]').length") >= len(expect))
        got = b.execute_script("""
            const glyph = (name) => { const t = document.createElement('div'); t.innerHTML = BDHPlanIcons.svg(name, '');
                                      return t.firstChild.innerHTML; };
            const want = Object.fromEntries(Object.entries(arguments[0]).map(([d, g]) => [d, glyph(g)]));
            return [...document.querySelectorAll('.dcp-layer .dcp-btn[data-device]')].map((b) => ({
              device: b.dataset.device, ok: b.querySelector('svg.dcp-ico').innerHTML === want[b.dataset.device],
              ceiling: b.querySelector('svg.dcp-ico').innerHTML === glyph('ceiling')}));""", expect)
        self.assertEqual(sorted(x["device"] for x in got), sorted(expect))
        bad = [(expect[x["device"]], x) for x in got if not x["ok"]]
        self.assertEqual(bad, [], "these draw the wrong glyph")
        self.assertEqual(sum(x["ceiling"] for x in got), 2, "only the two ceiling lights draw the ceiling glyph")
        self._shots("i71-guest-every-icon-1920.png")

    def test_a_moved_shade_button_nudged_off_a_neighbour_keeps_its_line_on_it(self):
        """Reviewer on #67: a shade button dragged onto the deck heater's pin
        is nudged clear of it by the layout, and its line ended where it was
        saved: on the heater's button. The line ends on the shade's own
        button as laid out, mirrored or not."""
        import math
        from selenium.webdriver.support.ui import WebDriverWait
        self.ha.states["cover.living_shade"] = {"state": "open", "attributes": {"supported_features": 11}}
        self.ha.states["switch.patio_deck_heaters"] = {"state": "off", "attributes": {}}
        shade, heater = self._dev("cover.living_shade"), self._dev("switch.patio_deck_heaters")
        doc = json.loads(json.dumps(self.doc))
        op = next(o for o in doc["openings"] if o["device"] == shade)
        V = {v["id"]: v for v in doc["vertices"]}
        e = next(x for x in doc["edges"] if x["id"] == op["edge"])
        a, c = V[e["v1"]], V[e["v2"]]
        ln_ = math.hypot(c["x"] - a["x"], c["y"] - a["y"])
        mx, my = a["x"] + (c["x"] - a["x"]) * op["offset"] / ln_, a["y"] + (c["y"] - a["y"]) * op["offset"] / ln_
        hp = next(p for p in doc["pins"] if p["device"] == heater)
        self.assertEqual(hp["floor"], e["floor"])
        # Saved a few inches off the heater's pin: the two can't both draw there.
        op["shade_offset"] = {"x": round(hp["x"] - mx) + 4, "y": round(hp["y"] - my)}
        self._republish(doc)
        b = self._wide()
        self.addCleanup(lambda: b.execute_script("try { localStorage.clear() } catch (e) {}"))
        self._open_guest(b)
        wait = WebDriverWait(b, 15)
        centres = lambda dev: b.execute_script(  # noqa: E731
            "return [...document.querySelectorAll('.dcp-layer .dcp-btn[data-device=\"' + arguments[0] + '\"]')]"
            ".filter(e => e.style.display !== 'none').map(e => { const r = e.getBoundingClientRect();"
            " return [r.left + r.width / 2, r.top + r.height / 2, r.width]; });", dev)
        for mirrored in (False, True):
            if mirrored:
                b.execute_script(self.MIRROR_JS)
                wait.until(lambda x: x.execute_script(self.VIEW_JS)["mirrored"])
            ln = wait.until(lambda x: x.execute_script(self.LEADER_JS, op["id"]))
            mine, theirs = centres(shade), centres(heater)
            self.assertEqual(len(theirs), 1, theirs)
            hx, hy, hw = theirs[0]
            # The layout did move the two apart (else this tests nothing)...
            self.assertGreater(math.hypot(ln["button"][0] - hx, ln["button"][1] - hy), hw / 2, (mirrored, ln, theirs))
            # ...and the line ends on a shade button, not on the heater.
            near = min(math.hypot(x - ln["button"][0], y - ln["button"][1]) for x, y, _ in mine)
            self.assertLess(near, 2, (mirrored, ln, mine, theirs))

    # Every tappable pin on screen: its hit box (the element, or the loose
    # dot's ::before) is at least 48x48 px, and the pin at its own centre and
    # at eight points 23 px out is the pin itself (nothing else covers it).
    HIT_JS = """
        const out = [];
        document.querySelectorAll('.dcp-layer .dcp-btn').forEach(btn => {
          if (!btn.getClientRects().length || getComputedStyle(btn).pointerEvents === 'none') return;
          const r = btn.getBoundingClientRect(), cx = r.left + r.width / 2, cy = r.top + r.height / 2;
          const pre = getComputedStyle(btn, '::before');
          const w = Math.max(r.width, pre.content !== 'none' ? parseFloat(pre.width) || 0 : 0);
          const h = Math.max(r.height, pre.content !== 'none' ? parseFloat(pre.height) || 0 : 0);
          const at = (x, y) => { const e = document.elementFromPoint(x, y); return !!e && (e === btn || btn.contains(e)); };
          // Eight points on a 46 px circle: a round 48 px pin and a square
          // 48 px box both have to own all of them.
          const miss = [];
          for (let k = 0; k < 8; k++) {
            const x = cx + 23 * Math.cos(k * Math.PI / 4), y = cy + 23 * Math.sin(k * Math.PI / 4);
            if (!at(x, y)) { const e = document.elementFromPoint(x, y);
              miss.push(k + ':' + (e ? e.tagName + '.' + (e.getAttribute('class') || '') : 'none')); }
          }
          out.push({label: btn.getAttribute('aria-label') || '', cx: cx, cy: cy, w: w, h: h,
                    cluster: btn.classList.contains('dcp-cluster'), dead: btn.classList.contains('dead'),
                    centre: at(cx, cy), corners: !miss.length, miss: miss});
        });
        return out;"""

    def assert_hit_boxes(self, hits, gap=8):
        self.assertTrue(hits, "no tappable pins")
        for x in hits:
            self.assertGreaterEqual(x["w"], 48, x)
            self.assertGreaterEqual(x["h"], 48, x)
            self.assertTrue(x["centre"], "another hit area covers this pin: %s" % x)
            self.assertTrue(x["corners"], "the 48x48 hit box is covered or cut off: %s" % x)
        for a in hits:
            for b2 in hits:
                if a is not b2:
                    covered = abs(a["cx"] - b2["cx"]) < b2["w"] / 2 and abs(a["cy"] - b2["cy"]) < b2["h"] / 2
                    self.assertFalse(covered, "%s's hit area covers %s's centre" % (b2["label"], a["label"]))
        for i, a in enumerate(hits):
            for b2 in hits[i + 1:]:
                apart = max(abs(a["cx"] - b2["cx"]) - (a["w"] + b2["w"]) / 2,
                            abs(a["cy"] - b2["cy"]) - (a["h"] + b2["h"]) / 2)
                self.assertGreaterEqual(apart, gap - 0.5, "hit areas closer than %d px: %s / %s" % (gap, a, b2))

    STATES_READY_JS = ("const r = document.getElementById('dc-plan');"
                       " return !!r && r.dataset.states === 'ready';")

    def _open_guest(self, b, timeout=15):
        """Load the guest page and wait until the first HA state response has
        been applied. Every test that measures or taps pins goes through
        here: before the states arrive a pin is "checking" (a tap opens its
        sheet and switches nothing), and a fixture device that isn't in
        FakeHA turns "not responding" when they land, so measuring or
        tapping earlier races that response."""
        from selenium.webdriver.support.ui import WebDriverWait
        b.get(self.live_server_url + reverse("device_control"))
        WebDriverWait(b, timeout).until(lambda x: x.execute_script(self.STATES_READY_JS))

    def _phone(self):
        b = self.browser
        b.execute_cdp_cmd("Emulation.setDeviceMetricsOverride", {
            "width": 390, "height": 844, "deviceScaleFactor": 1, "mobile": True})
        self.addCleanup(b.execute_cdp_cmd, "Emulation.clearDeviceMetricsOverride", {})
        return b

    def test_close_and_coincident_loose_pins_keep_their_own_hit_areas(self):
        """Loose phone dots are laid out like full pins: 8 px between 48 px
        hit areas, and two pins at the same spot are pulled apart, so a tap
        on any dot opens that dot's sheet, never a neighbour's."""
        from selenium.webdriver.common.by import By
        from selenium.webdriver.support.ui import WebDriverWait
        doc = copy.deepcopy(self.doc)
        for ent, label, x, y in (("light.garden_a", "Lantern A", 60, 40),     # same spot as Garden path
                                 ("light.garden_b", "Lantern B", 60, 40),     # and again
                                 ("light.garden_c", "Lantern C", 63, 42)):    # 3 plan units away
            dev = U()
            doc["devices"].append({"id": dev, "entity_id": ent, "label": label, "icon": None, "kind": "light",
                                   "floor": self.garden, "counts_as": "outside", "in_floor_off": False,
                                   "hidden": False, "in_more_controls": False})
            doc["pins"].append({"id": U(), "device": dev, "floor": self.garden, "x": x, "y": y})
        d = store.ensure_draft()
        store.publish(store.save_draft(doc, d.revision).revision)
        b = self._phone()
        self._open_guest(b)
        wait = WebDriverWait(b, 15)
        wait.until(lambda x: x.execute_script(self.OUTSIDE_JS))
        wait.until(lambda x: x.execute_script("return document.querySelectorAll('.dcp-btn.dot.loose').length == 5"))
        hits = b.execute_script(self.HIT_JS)
        self.assertEqual(len(hits), 5, hits)
        self.assert_hit_boxes(hits)
        # Every dot inside the stage, and a tap on each opens its own sheet.
        stage = b.execute_script("return document.querySelector('.dcp-stage').getBoundingClientRect().toJSON()")
        for x in hits:
            self.assertGreaterEqual(x["cx"] - 24, stage["left"] - 0.5, x)
            self.assertLessEqual(x["cx"] + 24, stage["right"] + 0.5, x)
            self.assertGreaterEqual(x["cy"] - 24, stage["top"] - 0.5, x)
            self.assertLessEqual(x["cy"] + 24, stage["bottom"] + 0.5, x)
        for x in hits:
            name = x["label"].split(":")[0]
            b.execute_script(self.CLICK_AT_JS, x["cx"], x["cy"])
            # Read in one script: the sheet re-renders when states refresh.
            self.assertEqual(wait.until(lambda br: br.execute_script(self.PANEL_NAME_JS)), name)
            b.execute_script("document.querySelector('.dcp-stage').click()")
            wait.until(lambda br: not br.find_elements(By.CSS_SELECTOR, ".dcp-panel"))
        self.call.assert_not_called()

    def test_zoomed_room_pins_have_48px_hit_areas(self):
        """Phone, room zoomed: every pin is a full button, 48x48 or larger."""
        from selenium.webdriver.common.by import By
        from selenium.webdriver.support.ui import WebDriverWait
        b = self._phone()
        self._open_guest(b)
        wait = WebDriverWait(b, 15)
        wait.until(lambda x: x.execute_script("return document.querySelectorAll('.dcp-layer .dcp-btn.dot').length > 0"))
        # Tap the room under a dot (dots inside rooms take no taps).
        r = b.execute_script("return document.querySelector('.dcp-layer .dcp-btn.dot').getBoundingClientRect().toJSON()")
        b.execute_script(self.CLICK_AT_JS, r["left"] + r["width"] / 2, r["top"] + r["height"] / 2)
        wait.until(lambda x: x.find_elements(By.CSS_SELECTOR, ".dcp-layer .dcp-btn:not(.dot)"))
        self.assert_hit_boxes(b.execute_script(self.HIT_JS))

    def _add_lights(self, doc, floor, spots, prefix):
        """Lights at the given plan spots, alternately on and off in FakeHA.
        Returns their labels."""
        labels = []
        for k, (x, y) in enumerate(spots):
            dev, ent, label = U(), "light.%s_%d" % (prefix.lower(), k), "%s %d" % (prefix, k)
            doc["devices"].append({"id": dev, "entity_id": ent, "label": label, "icon": None, "kind": "light",
                                   "floor": floor, "counts_as": "inside", "in_floor_off": False,
                                   "hidden": False, "in_more_controls": False})
            doc["pins"].append({"id": U(), "device": dev, "floor": floor, "x": x, "y": y})
            self.ha.states[ent] = on() if k % 2 else {"state": "off", "attributes": {}}
            labels.append(label)
        return labels

    PANEL_NAME_JS = "const n = document.querySelector('.dcp-panel .dcp-panel-name'); return n && n.textContent.trim();"

    def _reach_everything(self, b, wait, entities):
        """Tap every visible pin. A device pin opens that device's sheet; a
        cluster pin opens its picker, and each row there opens that row's
        device. Returns the device names reached; checks no cluster tap or
        picker row switched anything. entities maps entity_id to label."""
        from selenium.webdriver.common.by import By
        reached = []
        close = "document.querySelector('.dcp-stage').click()"
        for x in b.execute_script(self.HIT_JS):
            if not x["cluster"]:
                if x["dead"]:
                    continue    # not in FakeHA: a tap only says so (fixture devices)
                # A device pin does what the legend says (an off light turns
                # on): the tap reaches this pin's device, by its sheet or by
                # the switch it sends. Only cluster taps must switch nothing.
                self.call.reset_mock()
                b.execute_script(self.CLICK_AT_JS, x["cx"], x["cy"])
                try:
                    wait.until(lambda br: br.find_elements(By.CSS_SELECTOR, ".dcp-panel") or self.call.called)
                except Exception:
                    raise AssertionError((x, b.execute_script(
                        "const e = document.elementFromPoint(arguments[0], arguments[1]);"
                        "return [e && String(e.className && e.className.baseVal || e.className),"
                        " e && e.closest('.dcp-btn') && e.closest('.dcp-btn').getAttribute('aria-label'),"
                        " document.body.innerText.slice(-400)]", x["cx"], x["cy"])))
                name = x["label"].split(":")[0]
                if self.call.called:
                    self.assertEqual(self.call.call_count, 1)
                    self.assertEqual(entities[self.call.call_args.args[2]], name, x)
                else:
                    self.assertEqual(b.execute_script(self.PANEL_NAME_JS), name)
                reached.append(name)
                if b.find_elements(By.CSS_SELECTOR, ".dcp-panel"):
                    b.execute_script(close)
                    wait.until(lambda br: not br.find_elements(By.CSS_SELECTOR, ".dcp-panel"))
                self.call.reset_mock()
                continue
            b.execute_script(self.CLICK_AT_JS, x["cx"], x["cy"])
            wait.until(lambda br: br.find_elements(By.CSS_SELECTOR, ".dcp-picker .dcp-pick-row"))
            rows = b.execute_script("""
                return [...document.querySelectorAll('.dcp-picker .dcp-pick-row')].map(r => {
                  const q = r.getBoundingClientRect();
                  return {id: r.dataset.pick, h: q.height, w: q.width,
                          name: r.querySelector('.dcp-sheet-name').textContent,
                          state: r.querySelector('.dcp-sheet-state').textContent,
                          icon: !!r.querySelector('.dcp-pick-ic svg')};
                });""")
            self.assertEqual(len(rows), int(x["label"].split(" ")[0]), (x, rows))
            for row in rows:
                self.assertGreaterEqual(row["h"], 48, row)
                self.assertTrue(row["icon"], row)
                self.assertRegex(row["state"], r"^(On|Off|Not responding right now)\b", row)
            rows = [r for r in rows if r["state"] != "Not responding right now"]
            b.execute_script("document.querySelector('.dcp-picker .dcp-sheet-close').click()")
            wait.until(lambda br: not br.find_elements(By.CSS_SELECTOR, ".dcp-picker"))
            self.call.assert_not_called()
            for row in rows:
                b.execute_script(self.CLICK_AT_JS, x["cx"], x["cy"])
                wait.until(lambda br: br.find_elements(By.CSS_SELECTOR, ".dcp-picker .dcp-pick-row"))
                b.execute_script("document.querySelector('.dcp-picker [data-pick=\"' + arguments[0] + '\"]').click()", row["id"])
                reached.append(wait.until(lambda br: br.execute_script(self.PANEL_NAME_JS)))
                self.assertFalse(b.find_elements(By.CSS_SELECTOR, ".dcp-picker"))
                b.execute_script(close)
                wait.until(lambda br: not br.find_elements(By.CSS_SELECTOR, ".dcp-panel"))
                self.call.assert_not_called()
        return reached

    def test_dense_pins_spread_in_two_dimensions_or_cluster_with_a_picker(self):
        """Reviewer: ten pins at one spot ended up 23 px apart (the old
        layout pushed along one axis). At 390 px, on the overview (dots
        outside every room) and in a zoomed room: 2, 5 and 10 pins at one
        spot plus a ring of near pins. Every device is reachable by its own
        pin or through a cluster's picker, no visible pin's hit area covers
        another pin's centre, every hit area is 48x48 or more, and no
        cluster tap or picker row switches anything (a device pin does what
        the legend says, and its tap reaches that device)."""
        import math
        from selenium.webdriver.support.ui import WebDriverWait
        ring = lambda cx, cy, r: [(round(cx + r * math.cos(k * math.pi / 3)), round(cy + r * math.sin(k * math.pi / 3)))
                                  for k in range(6)]
        for mirrored, n, where in [(m, n, w) for m in (False, True) for n in (2, 5, 10) for w in ("overview", "zoomed")]:
            with self.subTest(mirrored=mirrored, n=n, where=where):
                self.call.reset_mock()
                doc = copy.deepcopy(self.doc)
                if where == "overview":
                    floor = self.garden
                    names = self._add_lights(doc, floor, [(180, 120)] * n, "Dense")
                    names += self._add_lights(doc, floor, ring(110, 170, 5), "Ring")
                    names += ["Garden path", "String lights"]
                else:
                    floor = doc["floors"][0]["id"]
                    names = self._add_lights(doc, floor, [(70, 40)] * n, "Dense")
                    names += self._add_lights(doc, floor, ring(40, 85, 5), "Ring")
                d = store.ensure_draft()
                store.publish(store.save_draft(doc, d.revision).revision)
                b = self._phone()
                # Mirror on and off (reviewer on #61: mirrored, a zoomed
                # room's pins could land under the "Whole floor" button).
                b.get(self.live_server_url + "/")
                b.execute_script("localStorage.clear(); if (arguments[0]) localStorage.setItem('dc.plan.mirror', '1')", mirrored)
                self._open_guest(b)
                self.assertEqual(b.execute_script(
                    "return document.getElementById('dc-plan').classList.contains('dcp-mirrored')"), mirrored)
                wait = WebDriverWait(b, 15)
                if where == "overview":
                    wait.until(lambda x: x.execute_script(self.OUTSIDE_JS))
                    wait.until(lambda x: x.execute_script(
                        "return [...document.querySelectorAll('.dcp-layer .dcp-btn.loose')]"
                        ".filter(e => e.getClientRects().length).length > 0 && "
                        "!!document.querySelector('.dcp-btn[aria-label^=\"Dense 0\"]')"))
                else:
                    wait.until(lambda x: x.execute_script("return document.querySelectorAll('.dcp-layer .dcp-btn.dot').length > 0"))
                    # Tap Living under a dense dot (dots inside rooms pass the tap to the room).
                    pt = b.execute_script("""
                        const r = document.querySelector('.dcp-btn.dot[aria-label^="Dense 0"]').getBoundingClientRect();
                        return [r.left + r.width / 2, r.top + r.height / 2];""")
                    b.execute_script(self.CLICK_AT_JS, pt[0], pt[1])
                    wait.until(lambda x: x.execute_script("return !!document.querySelector('.dcp-layer .dcp-btn:not(.dot)')"))
                hits = b.execute_script(self.HIT_JS)
                self.assert_hit_boxes(hits)
                if where == "zoomed":
                    back = b.execute_script("return document.querySelector('.dcp-back').getBoundingClientRect().toJSON()")
                    self.assertGreater(back["width"], 0, "no Whole floor button in a zoomed room")
                    for h in hits:
                        clear = (h["cx"] + h["w"] / 2 <= back["left"] or h["cx"] - h["w"] / 2 >= back["right"] or
                                 h["cy"] + h["h"] / 2 <= back["top"] or h["cy"] - h["h"] / 2 >= back["bottom"])
                        self.assertTrue(clear, "a pin's hit area is under the Whole floor button: %r %r" % (h, back))
                    if mirrored and n == 10 and os.environ.get("DC_SHOTS"):
                        b.save_screenshot(os.path.join(os.environ["DC_SHOTS"], "r2-phone-390-mirrored-zoomed.png"))
                if n == 10:
                    self.assertTrue(any(h["cluster"] for h in hits), "10 at one spot fit no 3x3 grid: a cluster")
                if n == 2 and where == "overview":
                    # Two at one spot spread in open space (the zoomed room is
                    # already crowded by the fixture's own pins).
                    self.assertFalse(any(h["cluster"] and "Dense" in h["label"] for h in hits), hits)
                if n == 10 and where == "zoomed" and not mirrored and os.environ.get("DC_SHOTS"):
                    b.save_screenshot(os.path.join(os.environ["DC_SHOTS"], "phone-390-cluster-zoomed.png"))
                reached = self._reach_everything(b, wait, {d["entity_id"]: d["label"] for d in doc["devices"] if d["entity_id"]})
                self.assertEqual(len(reached), len(set(reached)), reached)
                self.assertTrue(set(names) <= set(reached), sorted(set(names) - set(reached)))
                if n == 10 and where == "overview" and not mirrored:
                    self._open_picker_shot(b, wait)

    def _open_picker_shot(self, b, wait):
        """Leave a 390 px shot of the cluster picker for bdh-ux when asked to."""
        out = os.environ.get("DC_SHOTS")
        if not out:
            return
        from selenium.webdriver.common.by import By
        os.makedirs(out, exist_ok=True)
        b.save_screenshot(os.path.join(out, "phone-390-cluster-overview.png"))
        n = b.execute_script("""
            const cs = [...document.querySelectorAll('.dcp-cluster')].filter(c => c.getClientRects().length);
            cs.sort((p, q) => q._devices.length - p._devices.length);
            cs[0].click();
            return cs[0]._devices.length;""")
        wait.until(lambda br: len(br.find_elements(By.CSS_SELECTOR, ".dcp-picker .dcp-pick-row")) == n)
        b.save_screenshot(os.path.join(out, "phone-390-cluster-picker.png"))
        b.execute_script("document.querySelector('.dcp-picker .dcp-pick-row').click()")
        wait.until(lambda br: br.find_element(By.CSS_SELECTOR, ".dcp-panel"))
        b.save_screenshot(os.path.join(out, "phone-390-cluster-picked.png"))
        b.execute_script("document.querySelector('.dcp-stage').click()")
        self.call.assert_not_called()

    def _republish(self, doc):
        d = store.ensure_draft()
        return store.publish(store.save_draft(doc, d.revision).revision)

    def _open_biggest_cluster(self, b, wait):
        from selenium.webdriver.common.by import By
        n = b.execute_script("""
            const cs = [...document.querySelectorAll('.dcp-cluster')].filter(c => c.getClientRects().length);
            cs.sort((p, q) => q._devices.length - p._devices.length);
            cs[0].click();
            return cs[0]._devices.length;""")
        wait.until(lambda br: len(br.find_elements(By.CSS_SELECTOR, ".dcp-picker .dcp-pick-row")) == n)

    LABELS_JS = """return [...document.querySelectorAll('.dcp-layer .dcp-btn')]
        .filter(e => e.getClientRects().length).map(e => e.getAttribute('aria-label') || '').join('|');"""

    def test_a_new_plan_closes_open_pickers_and_sheets_and_stale_commands_get_409(self):
        """Reviewer: a picker or sheet left open across a plan change could
        control a device ID now bound to another entity, under its old
        label. A new plan closes every open picker and sheet, and a command
        always carries the revision its device was drawn from, so a stale
        one gets a 409 and nothing reaches Home Assistant."""
        from selenium.webdriver.common.by import By
        from selenium.webdriver.support.ui import WebDriverWait
        doc = copy.deepcopy(self.doc)
        self._add_lights(doc, self.garden, [(180, 120)] * 10, "Dense")
        target = next(d for d in doc["devices"] if d["label"] == "Dense 0")   # off, not dimmable
        self.ha.states["light.rebound"] = {"state": "off", "attributes": {}}
        rebound = copy.deepcopy(doc)
        dev = next(d for d in rebound["devices"] if d["id"] == target["id"])
        dev["entity_id"], dev["label"] = "light.rebound", "Rebound lamp"
        pick = "document.querySelector('.dcp-picker [data-pick=\"' + arguments[0] + '\"]').click()"
        turn_on = """const b = [...document.querySelectorAll('.dcp-panel .dcp-panel-btn')]
                       .find(x => x.textContent.trim() === 'Turn on');
                     if (b) b.click(); return !!b;"""
        rebound_shown = lambda x: "Rebound lamp" in x.execute_script(self.LABELS_JS)
        for when in ("picker open", "sheet open"):
            with self.subTest(when=when):
                self._republish(doc)
                self.call.reset_mock()
                b = self._phone()
                self._open_guest(b)
                wait = WebDriverWait(b, 20)
                wait.until(lambda x: x.execute_script(self.OUTSIDE_JS))
                wait.until(lambda x: x.find_elements(By.CSS_SELECTOR, ".dcp-cluster"))
                self._open_biggest_cluster(b, wait)
                if when == "picker open":
                    # The plan changes while the picker is open; the poll sees it.
                    self._republish(rebound)
                    wait.until(rebound_shown)
                    stale = b.find_elements(By.CSS_SELECTOR, ".dcp-picker")
                    if stale:   # the old code left it open: act through it
                        b.execute_script(pick, target["id"])
                        if b.find_elements(By.CSS_SELECTOR, ".dcp-panel"):
                            b.execute_script(turn_on)
                        time.sleep(1)
                    self.call.assert_not_called()
                    self.assertFalse(stale, "the picker outlived its plan")
                else:
                    # The device's sheet is open from the picker; the plan
                    # changes and the guest acts before the poll sees it.
                    b.execute_script(pick, target["id"])
                    wait.until(lambda x: x.find_elements(By.CSS_SELECTOR, ".dcp-panel"))
                    self._republish(rebound)
                    acted = b.execute_script(turn_on)
                    # Either the 409 (stale revision) reloads the plan, or the
                    # poll got there first and closed the sheet.
                    wait.until(rebound_shown)
                    self.assertFalse(b.find_elements(By.CSS_SELECTOR, ".dcp-panel"), acted)
                time.sleep(1)
                self.call.assert_not_called()
                self.assertFalse(b.find_elements(By.CSS_SELECTOR, ".dcp-picker, .dcp-sheet-back"))

    # Every room name on the guest plan: its box, its room's box (screen px,
    # through the plan SVG's own transform), whether it is shown and whether
    # all four corners of a shown name are inside its own room.
    NAMES_JS = """
        const root = document.getElementById('dc-plan');
        const m = root.querySelector('.dcp-svg').getScreenCTM();
        const P = (p) => ({x: m.a * p.x + m.c * p.y + m.e, y: m.b * p.x + m.d * p.y + m.f});
        const inside = (p, pts) => { let r = false;
          for (let i = 0, j = pts.length - 1; i < pts.length; j = i++) { const a = pts[i], c = pts[j];
            if ((a.y > p.y) !== (c.y > p.y) && p.x < (c.x - a.x) * (p.y - a.y) / (c.y - a.y) + a.x) r = !r; }
          return r; };
        // The whole rectangle, not just its corners: in an L-shaped or
        // notched room a wall can cross between corners that are all inside.
        const cr = (o, a, b) => (a.x - o.x) * (b.y - o.y) - (a.y - o.y) * (b.x - o.x);
        const sgnx = (p1, p2, q1, q2) => { const d1 = cr(q1, q2, p1), d2 = cr(q1, q2, p2), d3 = cr(p1, p2, q1), d4 = cr(p1, p2, q2);
          return d1 * d2 < 0 && d3 * d4 < 0; };
        const rectIn = (l, t, r, b, pts) => {
          const cs = [{x: l, y: t}, {x: r, y: t}, {x: r, y: b}, {x: l, y: b}];
          if (!cs.every((c) => inside(c, pts))) return false;
          for (let i = 0, j = pts.length - 1; i < pts.length; j = i++) { const a = pts[i], c = pts[j];
            if (a.x > l && a.x < r && a.y > t && a.y < b) return false;
            for (let k = 0; k < 4; k++) if (sgnx(a, c, cs[k], cs[(k + 1) % 4])) return false; }
          return true; };
        return [...root.querySelectorAll('.dcp-room-name')].map((n) => {
          const pts = n._room.pts.map(P), xs = pts.map((p) => p.x), ys = pts.map((p) => p.y);
          const shown = !n.hidden && n.getClientRects().length > 0;
          const was = n.hidden; n.hidden = false; const w = n.offsetWidth, h = n.offsetHeight; n.hidden = was;
          const r = n.getBoundingClientRect(), e = 0.5;
          return {name: n._room.name, shown, w, h,
                  roomW: Math.max(...xs) - Math.min(...xs), roomH: Math.max(...ys) - Math.min(...ys),
                  inside: !shown || rectIn(r.left + e, r.top + e, r.right - e, r.bottom - e, pts),
                  // Would the name, centred on the room's label point, fit?
                  atFits: (() => { const a = P(n._room.at); return rectIn(a.x - w / 2, a.y - h / 2, a.x + w / 2, a.y + h / 2, pts); })(),
                  atCorners: (() => { const a = P(n._room.at);
                    return [[-1, -1], [1, -1], [1, 1], [-1, 1]].every(([sx, sy]) => inside({x: a.x + sx * w / 2, y: a.y + sy * h / 2}, pts)); })(),
                  centre: P({x: (Math.min(...n._room.pts.map((p) => p.x)) + Math.max(...n._room.pts.map((p) => p.x))) / 2,
                             y: (Math.min(...n._room.pts.map((p) => p.y)) + Math.max(...n._room.pts.map((p) => p.y))) / 2})};
        });"""

    def test_a_room_name_wider_than_its_room_is_left_out(self):
        """#47: a name with no spot fully inside its room was still drawn at
        its least-bad spot, over the next room, where it pushed that room's
        own name away. Sun Peaks: Garage Storage (10'6" x 6'6") beside
        Laundry / Ski Room (16' x 14'6"). A shown name is always wholly
        inside its own room; one that fits nowhere in it is left out, as one
        a pin covers is; the neighbour keeps its name."""
        from selenium.webdriver.support.ui import WebDriverWait
        doc = EditorBrowserTests.rooms_doc(
            [("Garage Storage", 0, 0, 10.5, 6.5), ("Laundry / Ski Room", 10.5, 0, 16, 14.5),
             ("Great room", 26.5, 0, 30, 20)],
            pins=[("light.garage_storage", 5.25, 3.25), ("light.laundry", 18.5, 7.25), ("light.great_room", 41.5, 10)])
        for ent in ("light.garage_storage", "light.laundry", "light.great_room"):
            self.ha.states[ent] = {"state": "off", "attributes": {}}
        self._republish(doc)
        b = self.browser
        sizes = ((1920, 1080, False), (1440, 900, False), (390, 844, True))
        squeezed, fits = [], []
        for w, h, mobile in sizes:
            with self.subTest(width=w):
                b.execute_cdp_cmd("Emulation.setDeviceMetricsOverride", {
                    "width": w, "height": h, "deviceScaleFactor": 1, "mobile": mobile})
                self.addCleanup(b.execute_cdp_cmd, "Emulation.clearDeviceMetricsOverride", {})
                self._open_guest(b)
                time.sleep(0.3)   # the ResizeObserver layout
                views = [("whole floor", b.execute_script(self.NAMES_JS))]
                if mobile:
                    # Zoomed into the laundry room, Garage Storage is drawn larger.
                    c = next(n["centre"] for n in views[0][1] if n["name"].startswith("Laundry"))
                    b.execute_script(self.CLICK_AT_JS, c["x"], c["y"])
                    WebDriverWait(b, 10).until(lambda x: x.execute_script(
                        "return document.getElementById('dc-plan').classList.contains('dcp-zoomed')"))
                    time.sleep(0.3)
                    views.append(("zoomed", b.execute_script(self.NAMES_JS)))
                for where, names in views:
                    by = {n["name"]: n for n in names}
                    for n in names:
                        self.assertTrue(n["inside"], "%s is drawn outside its room at %d px (%s): %r" % (n["name"], w, where, n))
                    g = by["Garage Storage"]
                    if g["w"] > g["roomW"] or g["h"] > g["roomH"]:
                        squeezed.append((w, where))
                        self.assertFalse(g["shown"], "Garage Storage is wider than its room and still shown: %r" % g)
                    # The neighbour keeps its own name whenever it fits there.
                    lr = by["Laundry / Ski Room"]
                    if not mobile and lr["w"] + 8 < lr["roomW"]:
                        fits.append((w, where))
                        self.assertTrue(lr["shown"], "Laundry lost its name at %d px: %r" % (w, names))
                if os.environ.get("DC_SHOTS"):
                    b.save_screenshot(os.path.join(os.environ["DC_SHOTS"], "b5-room-names-%d.png" % w))
        self.assertIn((1920, "whole floor"), squeezed, "the test plan no longer squeezes Garage Storage at 1920 px")
        self.assertIn((1920, "whole floor"), fits, "the test plan no longer gives Laundry room for its name at 1920 px")

    def test_a_room_name_never_crosses_a_wall_of_a_notched_room(self):
        """Reviewer (#47): the fit checked only the name's four corners, so in
        an L-shaped or notched room (the Sun Peaks Entry) a name whose corners
        are all inside could still sit across a wall between them. Here a
        2 ft slot cuts into the middle of a room, right where its name would
        go: the name moves clear of it (or is left out), never across it."""
        doc = EditorBrowserTests.rooms_doc(
            [("Entry", [(0, 0), (14, 0), (14, 6), (16, 6), (16, 0), (30, 0), (30, 12), (0, 12)]),
             ("Hall", 30, 0, 10, 12),
             ("Ell", [(0, 12), (10, 12), (10, 18), (24, 18), (24, 24), (0, 24)])],
            pins=[("light.entry", 4, 10), ("light.hall", 35, 6), ("light.ell", 4, 21)])
        for ent in ("light.entry", "light.hall", "light.ell"):
            self.ha.states[ent] = {"state": "off", "attributes": {}}
        self._republish(doc)
        b = self.browser
        crossed = []
        for w, h, mobile in ((1920, 1080, False), (1440, 900, False), (390, 844, True)):
            with self.subTest(width=w):
                b.execute_cdp_cmd("Emulation.setDeviceMetricsOverride", {
                    "width": w, "height": h, "deviceScaleFactor": 1, "mobile": mobile})
                self.addCleanup(b.execute_cdp_cmd, "Emulation.clearDeviceMetricsOverride", {})
                self._open_guest(b)
                time.sleep(0.3)   # the ResizeObserver layout
                names = b.execute_script(self.NAMES_JS)
                for n in names:
                    self.assertTrue(n["inside"], "%s crosses a wall of its room at %d px: %r" % (n["name"], w, n))
                entry = next(n for n in names if n["name"] == "Entry")
                if entry["atCorners"] and not entry["atFits"]:
                    crossed.append(w)
                if os.environ.get("DC_SHOTS"):
                    b.save_screenshot(os.path.join(os.environ["DC_SHOTS"], "b5-notched-%d.png" % w))
        # The slot really is where the name would go, with its corners all inside.
        self.assertIn(1920, crossed, "the test plan's slot no longer cuts the Entry name at 1920 px")

    def _square_room(self, doc, floor, name, x0, y0, side):
        pts = [(x0, y0), (x0 + side, y0), (x0 + side, y0 + side), (x0, y0 + side)]
        vs = [{"id": U(), "floor": floor, "x": x, "y": y} for x, y in pts]
        es = [{"id": U(), "floor": floor, "v1": vs[k]["id"], "v2": vs[(k + 1) % 4]["id"], "kind": "wall"}
              for k in range(4)]
        doc["vertices"] += vs
        doc["edges"] += es
        doc["rooms"].append({"id": U(), "floor": floor, "name": name, "outdoor": False,
                             "loop": [{"edge": e["id"], "reversed": False} for e in es]})

    def test_zooming_into_a_room_shows_none_of_another_rooms_pins(self):
        """Reviewer: room zoom pulled pins from other rooms into view (they
        were clamped to the stage edge or counted in a cluster). Two
        well-separated rooms: zoomed into either, only its own pins show,
        and no cluster counts the other room's devices."""
        from selenium.webdriver.support.ui import WebDriverWait
        doc = copy.deepcopy(self.doc)
        floor = U()
        for f in doc["floors"]:
            f["order"] += 1
        doc["floors"].insert(0, {"id": floor, "name": "Annex", "order": 0, "kind": "indoor"})
        self._square_room(doc, floor, "Den", 0, 0, 100)
        self._square_room(doc, floor, "Studio", 400, 0, 100)
        den = self._add_lights(doc, floor, [(30, 30), (70, 30), (50, 70), (50, 50), (50, 50)], "Den")
        studio = self._add_lights(doc, floor, [(430, 30), (470, 30), (450, 70), (450, 50), (450, 50)], "Studio")
        self._republish(doc)
        for mine, other in ((den, studio), (studio, den)):
            with self.subTest(room=mine[0].split()[0]):
                b = self._phone()
                self._open_guest(b)
                wait = WebDriverWait(b, 15)
                # On the Annex floor (its tab, if it isn't the one shown).
                wait.until(lambda x: x.execute_script(
                    "const sel = '.dcp-btn.dot[aria-label^=\"' + arguments[0] + '\"]';"
                    "if (document.querySelector(sel)) return true;"
                    "const t = [...document.querySelectorAll('#dc-plan button')].find(e => e.textContent.trim() === 'Annex');"
                    "if (t) t.click(); return false;", mine[0]))
                r = b.execute_script(
                    "return document.querySelector('.dcp-btn.dot[aria-label^=\"' + arguments[0] + '\"]').getBoundingClientRect().toJSON()",
                    mine[0])
                b.execute_script(self.CLICK_AT_JS, r["left"] + r["width"] / 2, r["top"] + r["height"] / 2)
                wait.until(lambda x: x.execute_script("return !!document.querySelector('.dcp-layer .dcp-btn:not(.dot)')"))
                hits = b.execute_script(self.HIT_JS)
                self.assert_hit_boxes(hits)
                shown = " | ".join(h["label"] for h in hits)
                for name in other:
                    self.assertNotIn(name, shown)
                # Each of this room's devices is shown, alone or in a count.
                for name in mine:
                    self.assertIn(name, shown)
                if os.environ.get("DC_SHOTS") and mine is den:
                    b.save_screenshot(os.path.join(os.environ["DC_SHOTS"], "phone-390-zoom-den-only.png"))

    def test_a_tap_before_the_first_states_switches_nothing(self):
        """Reviewer: a tap before the first state response treated "unknown"
        as off and sent Turn on. Until a device's state is known its pin is
        neutral ("checking"), a tap opens its sheet with no on/off action
        and sends nothing, and the floor summary doesn't claim the lights
        are off. When the states arrive the open sheet fills in and taps
        behave as the legend says again."""
        import threading
        from selenium.webdriver.common.by import By
        from selenium.webdriver.support.ui import WebDriverWait
        doc = copy.deepcopy(self.doc)
        floor = doc["floors"][0]["id"]
        lamp = U()
        doc["devices"].append({"id": lamp, "entity_id": "light.reading", "label": "Reading lamp", "icon": None,
                               "kind": "light", "floor": floor, "counts_as": "inside", "in_floor_off": True,
                               "hidden": False, "in_more_controls": False})
        doc["pins"].append({"id": U(), "device": lamp, "floor": floor, "x": 100, "y": 100})
        self.ha.states["light.reading"] = {"state": "off", "attributes": {}}
        self._republish(doc)
        gate = threading.Event()
        self.addCleanup(gate.set)

        def held(*a, **k):
            gate.wait(30)
            return self.ha(*a, **k)
        p = patch("device_control.plan_views.get_entity_states", side_effect=held)
        p.start()
        self.addCleanup(p.stop)
        b = self._phone()
        b.get(self.live_server_url + reverse("device_control"))   # not _open_guest: the states are held
        wait = WebDriverWait(b, 15)
        dot = '.dcp-btn.dot[aria-label^="Reading lamp"]'
        full = '.dcp-layer .dcp-btn:not(.dot)[aria-label^="Reading lamp"]'
        rect = "return document.querySelector(arguments[0]).getBoundingClientRect().toJSON()"
        wait.until(lambda x: x.execute_script("return !!document.querySelector(arguments[0])", dot))
        self.assertEqual(b.execute_script("return document.getElementById('dc-plan').dataset.states"), "loading")
        cls = b.execute_script("return document.querySelector(arguments[0]).className", dot).split()
        self.assertIn("pending", cls)
        self.assertNotIn("on", cls)
        head = b.execute_script("return document.querySelector('.dcp-sum-head').textContent")
        self.assertIn("Checking lights", head)
        self.assertNotIn("All lights off", head)
        self.assertFalse(b.execute_script("return document.querySelector('.dcp-floor-off').disabled"))
        # Zoom into the room and tap the lamp: its sheet, no command.
        r = b.execute_script(rect, dot)
        b.execute_script(self.CLICK_AT_JS, r["left"] + r["width"] / 2, r["top"] + r["height"] / 2)
        wait.until(lambda x: x.execute_script("return !!document.querySelector(arguments[0])", full))
        self.assertIn("pending", b.execute_script("return document.querySelector(arguments[0]).className", full).split())
        r = b.execute_script(rect, full)
        b.execute_script(self.CLICK_AT_JS, r["left"] + r["width"] / 2, r["top"] + r["height"] / 2)
        self.assertEqual(wait.until(lambda x: x.execute_script(self.PANEL_NAME_JS)), "Reading lamp")
        panel = b.execute_script("return document.querySelector('.dcp-panel').textContent")
        self.assertIn("Checking", panel)
        self.assertFalse(b.find_elements(By.CSS_SELECTOR, ".dcp-panel .dcp-panel-btn, .dcp-panel .dcp-slider"))
        time.sleep(1)
        self.call.assert_not_called()
        # The states arrive: the open sheet offers the action, and a tap on
        # the (off) lamp turns it on as the legend says.
        gate.set()
        wait.until(lambda x: x.execute_script(self.STATES_READY_JS))
        wait.until(lambda x: x.execute_script(
            "return [...document.querySelectorAll('.dcp-panel .dcp-panel-btn')].some(e => e.textContent.trim() === 'Turn on')"))
        self.call.assert_not_called()
        self.assertNotIn("pending", b.execute_script("return document.querySelector(arguments[0]).className", full).split())
        b.execute_script("document.querySelector('.dcp-stage').click()")
        wait.until(lambda x: not x.find_elements(By.CSS_SELECTOR, ".dcp-panel"))
        r = b.execute_script(rect, full)
        b.execute_script(self.CLICK_AT_JS, r["left"] + r["width"] / 2, r["top"] + r["height"] / 2)
        wait.until(lambda x: self.call.call_count == 1)
        self.assertEqual(self.call.call_args.args[:3], ("light", "turn_on", "light.reading"))


    def _lamp_doc(self, entity, label, state):
        """The fixture plus one plain light in Living, clear of the others."""
        doc = copy.deepcopy(self.doc)
        floor = doc["floors"][0]["id"]
        lamp = U()
        doc["devices"].append({"id": lamp, "entity_id": entity, "label": label, "icon": None,
                               "kind": "light", "floor": floor, "counts_as": "inside", "in_floor_off": True,
                               "hidden": False, "in_more_controls": False})
        doc["pins"].append({"id": U(), "device": lamp, "floor": floor, "x": 100, "y": 100})
        self.ha.states[entity] = {"state": state, "attributes": {}}
        return doc, lamp

    RECT_JS = "return document.querySelector(arguments[0]).getBoundingClientRect().toJSON()"
    EXISTS_JS = "return !!document.querySelector(arguments[0])"
    CLASSES_JS = "return document.querySelector(arguments[0]).className.split(' ')"
    PANEL_BUTTONS = ".dcp-panel .dcp-panel-btn, .dcp-panel .dcp-slider"

    def _tap_pin(self, b, wait, label):
        """Zoom into the room under the light's dot (if not zoomed yet) and
        tap its pin. Returns the pin's selector."""
        dot = '.dcp-btn.dot[aria-label^="%s"]' % label
        full = '.dcp-layer .dcp-btn:not(.dot)[aria-label^="%s"]' % label
        if not b.execute_script(self.EXISTS_JS, full):
            wait.until(lambda x: x.execute_script(self.EXISTS_JS, dot))
            r = b.execute_script(self.RECT_JS, dot)
            b.execute_script(self.CLICK_AT_JS, r["left"] + r["width"] / 2, r["top"] + r["height"] / 2)
            wait.until(lambda x: x.execute_script(self.EXISTS_JS, full))
        r = b.execute_script(self.RECT_JS, full)
        b.execute_script(self.CLICK_AT_JS, r["left"] + r["width"] / 2, r["top"] + r["height"] / 2)
        return full

    def _close_panel(self, b, wait):
        from selenium.webdriver.common.by import By
        b.execute_script("document.querySelector('.dcp-stage').click()")
        wait.until(lambda x: not x.find_elements(By.CSS_SELECTOR, ".dcp-panel"))

    def test_a_failed_first_states_read_leaves_devices_unactionable(self):
        """Reviewer: a failed first states request turned "Checking…" into
        Off with a Turn on button. With no known state a failed read leaves
        the device unactionable: the open sheet says "Not responding right
        now" with no on/off action, the pin stays neutral, nothing is sent,
        and the normal poll retries."""
        import threading
        from selenium.webdriver.common.by import By
        from selenium.webdriver.support.ui import WebDriverWait
        from .ha_client import HAError
        doc, _ = self._lamp_doc("light.reading", "Reading lamp", "off")
        self._republish(doc)
        gate, mode = threading.Event(), {"fail": True}
        self.addCleanup(gate.set)

        def held(*a, **k):
            gate.wait(30)
            if mode["fail"]:
                raise HAError("down")
            return self.ha(*a, **k)
        p = patch("device_control.plan_views.get_entity_states", side_effect=held)
        p.start()
        self.addCleanup(p.stop)
        b = self._phone()
        b.get(self.live_server_url + reverse("device_control"))   # not _open_guest: the states are held
        wait = WebDriverWait(b, 15)
        pin = self._tap_pin(b, wait, "Reading lamp")
        self.assertEqual(wait.until(lambda x: x.execute_script(self.PANEL_NAME_JS)), "Reading lamp")
        self.assertIn("Checking", b.execute_script("return document.querySelector('.dcp-panel').textContent"))
        self.assertFalse(b.find_elements(By.CSS_SELECTOR, self.PANEL_BUTTONS))
        # The read fails (HA isn't answering: the states route says 502).
        gate.set()
        wait.until(lambda x: x.execute_script("return document.getElementById('dc-plan').dataset.states === 'down'"))
        wait.until(lambda x: "Not responding" in x.execute_script(
            "return (document.querySelector('.dcp-panel') || {}).textContent || ''"))
        self.assertFalse(b.find_elements(By.CSS_SELECTOR, self.PANEL_BUTTONS))
        self.assertIn("pending", b.execute_script(self.CLASSES_JS, pin))
        self.assertNotIn("on", b.execute_script(self.CLASSES_JS, pin))
        head = b.execute_script("return document.querySelector('.dcp-sum-head').textContent")
        self.assertNotIn("All lights off", head)
        # A tap on the pin now says so and sends nothing.
        self._close_panel(b, wait)
        self._tap_pin(b, wait, "Reading lamp")
        time.sleep(1)
        self.assertFalse(b.find_elements(By.CSS_SELECTOR, self.PANEL_BUTTONS))
        self.call.assert_not_called()
        # HA answers again: the normal poll picks it up and taps work.
        mode["fail"] = False
        WebDriverWait(b, 20).until(lambda x: x.execute_script(self.STATES_READY_JS))
        self.assertNotIn("pending", b.execute_script(self.CLASSES_JS, pin))
        self.call.assert_not_called()
        if b.find_elements(By.CSS_SELECTOR, ".dcp-panel"):
            self._close_panel(b, wait)
        self._tap_pin(b, wait, "Reading lamp")
        wait.until(lambda x: self.call.call_count == 1)
        self.assertEqual(self.call.call_args.args[:3], ("light", "turn_on", "light.reading"))

    def test_a_late_states_response_for_an_old_plan_is_dropped(self):
        """Reviewer: a late states response for revision N filled revision
        N+1's cache and marked it ready. Hold N's read, publish N+1 with the
        same device ID bound to another entity, let the page load N+1, then
        release N's response: the device stays unknown, the page isn't
        ready and a tap sends nothing. When N+1's states arrive, taps work
        on the new entity."""
        import threading
        from selenium.webdriver.common.by import By
        from selenium.webdriver.support.ui import WebDriverWait
        doc, lamp = self._lamp_doc("light.reading", "Reading lamp", "on")   # on, not dimmable: a tap would switch it off
        old_rev = self._republish(doc).revision
        rebound = copy.deepcopy(doc)
        dev = next(d for d in rebound["devices"] if d["id"] == lamp)
        dev["entity_id"], dev["label"] = "light.rebound", "Rebound lamp"
        self.ha.states["light.rebound"] = {"state": "off", "attributes": {}}
        gate_old, gate_new, old_answered = threading.Event(), threading.Event(), threading.Event()
        self.addCleanup(gate_old.set)
        self.addCleanup(gate_new.set)

        def held(ids, *a, **k):
            ids = list(ids)
            if "light.reading" in ids:
                gate_old.wait(30)
                try:
                    return self.ha(ids, *a, **k)
                finally:
                    old_answered.set()
            if "light.rebound" in ids:
                gate_new.wait(30)
            return self.ha(ids, *a, **k)
        p = patch("device_control.plan_views.get_entity_states", side_effect=held)
        p.start()
        self.addCleanup(p.stop)
        b = self._phone()
        b.get(self.live_server_url + reverse("device_control"))   # not _open_guest: the states are held
        wait = WebDriverWait(b, 15)
        wait.until(lambda x: x.execute_script(self.EXISTS_JS, '.dcp-btn.dot[aria-label^="Reading lamp"]'))
        # N+1 is published; a second states request (for N) gets the 409 and
        # the page loads N+1 while N's first read is still out.
        new_rev = self._republish(rebound).revision
        self.assertGreater(new_rev, old_rev)
        b.execute_script("document.dispatchEvent(new Event('visibilitychange'))")
        wait.until(lambda x: x.execute_script(self.EXISTS_JS, '.dcp-btn[aria-label^="Rebound lamp"]'))
        # N's response lands now.
        gate_old.set()
        self.assertTrue(old_answered.wait(10))
        time.sleep(1.5)
        root = b.execute_script("const r = document.getElementById('dc-plan'); return [r.dataset.states, r.dataset.statesRev || null]")
        self.assertEqual(root, ["loading", None])
        pin = self._tap_pin(b, wait, "Rebound lamp")
        self.assertEqual(wait.until(lambda x: x.execute_script(self.PANEL_NAME_JS)), "Rebound lamp")
        self.assertIn("pending", b.execute_script(self.CLASSES_JS, pin))
        self.assertFalse(b.find_elements(By.CSS_SELECTOR, self.PANEL_BUTTONS))
        time.sleep(1)
        self.call.assert_not_called()
        # N+1's states arrive: the sheet offers the new entity's action.
        gate_new.set()
        wait.until(lambda x: x.execute_script(self.STATES_READY_JS))
        self.assertEqual(b.execute_script("return document.getElementById('dc-plan').dataset.statesRev"), str(new_rev))
        wait.until(lambda x: x.execute_script(
            "return [...document.querySelectorAll('.dcp-panel .dcp-panel-btn')].some(e => e.textContent.trim() === 'Turn on')"))
        self.call.assert_not_called()
        self._close_panel(b, wait)
        self._tap_pin(b, wait, "Rebound lamp")
        wait.until(lambda x: self.call.call_count == 1)
        self.assertEqual(self.call.call_args.args[:3], ("light", "turn_on", "light.rebound"))

class GuestBrowserTestLoadsTests(TestCase):
    """Every guest browser test loads the page through _open_guest (which
    waits for the first states), except the one that holds them back."""

    def test_guest_page_loads_go_through_the_helper(self):
        src = open(__file__, encoding="utf-8").read()
        body = src.split("class GuestPhoneBrowserTests", 1)[1].split("class GuestBrowserTestLoadsTests", 1)[0]
        raw = [ln.strip() for ln in body.splitlines() if 'reverse("device_control")' in ln and ".get(" in ln]
        helper = [ln for ln in raw if "states are held" not in ln]
        self.assertEqual(len(helper), 1, raw)   # _open_guest itself; the rest hold the states on purpose
        self.assertGreaterEqual(len(raw), 2, raw)

class EditorBrowserTestWritesTests(TestCase):
    """An editor browser test that writes the draft itself does it with no
    editor open (_write_draft / _leave_editor): an open editor's autosave
    landing between the read and the write made it Stale on CI. _elsewhere
    writes under an open editor on purpose (a conflict)."""

    def test_editor_tests_write_the_draft_with_no_editor_open(self):
        import re
        src = open(__file__, encoding="utf-8").read()
        body = src.split("class EditorBrowserTests", 1)[1].split("class GuestPhoneBrowserTests", 1)[0]
        bad = []
        for fn in re.split(r"\n    def ", body)[1:]:
            name = fn.split("(", 1)[0]
            if name in ("_write_draft", "_elsewhere"):
                continue
            for m in re.finditer(r"store\.save_draft\(", fn):
                before = fn[:m.start()]
                if "self._leave_editor()" not in before and "self._write_draft(" not in before:
                    bad.append(name)
        self.assertEqual(bad, [])
        self.assertIn("def _elsewhere", body)