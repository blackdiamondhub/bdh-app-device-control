"""The floor plan document and its validator.

The document (schema version 1) is plain JSON. Coordinates are integers in
schematic inches. Every id is a client-made UUID string, unique across the
whole document.

    {
      "schema_version": 1,
      "floors":    [{id, name, order, kind, background?, wall_screen?: {x, y}}],
      "vertices":  [{id, floor, x, y}],
      "edges":     [{id, floor, v1, v2, kind}],
      "rooms":     [{id, floor, name, loop: [{edge, reversed}], outdoor}],
      "openings":  [{id, edge, offset, width, kind, hinge, swing, opens_into, device,
                     shade_offset?: {x, y}}],
      "furniture": [{id, floor, kind, x, y, w, h, rotation, mirror}],
      "devices":   [{id, entity_id, label, icon, kind, floor, counts_as,
                     in_floor_off, hidden, in_more_controls}],
      "pins":      [{id, device, floor, x, y}]
    }

``background`` is ``{media_id, x, y, w, h, rotation, opacity, locked,
visible}``. An opening's ``offset`` is the distance from the edge's ``v1``
to the opening's centre; ``hinge`` is the end the door hangs from, ``swing``
the side of the edge (looking from ``v1`` to ``v2``) it opens towards, and
``opens_into`` the room on that side, or null. A shade bound to an opening
(``device``) is drawn on it, so it needs no pin; ``shade_offset`` moves its
button off the opening's centre (inches, plan axes), so it travels with the
opening, and a thin line joins the two. Furniture ``x``/``y`` is
the centre; ``w`` runs along the piece before ``rotation`` (degrees,
clockwise), ``mirror`` flips it left to right.

:func:`validate` is the only way a document reaches the database. It is
strict: unknown keys, wrong types, out-of-range numbers, dangling
references and broken geometry are all refused with field paths, and the
caller keeps the stored document unchanged.
"""

import json
import math
import re

SCHEMA_VERSION = 1

# Bounds (design rev 2 §3).
MAX_DOC_BYTES = 1024 * 1024
MAX_FLOORS = 10
MAX_ROOMS = 300
MAX_ELEMENTS = 5000
MAX_STRING = 80
MAX_COORD = 100_000
MAX_LOOP = 200

FLOOR_KINDS = ("indoor", "outside")
EDGE_KINDS = ("wall", "open", "half")
OPENING_KINDS = ("door", "double", "sliding", "opening", "window", "stairs")
HINGES = ("start", "end")
SWINGS = ("left", "right")
DEVICE_KINDS = ("light", "shade", "fan", "heater", "switch")
COUNTS_AS = ("inside", "outside")
ICONS = (
    "ceiling", "pendant", "chandelier", "chandelier_ring", "sconce", "track", "strip", "stair", "lamp",
    "fireplace", "flood", "shade", "fan", "heater", "switch",
)
FURNITURE_KINDS = (
    "sofa", "sectional", "armchair", "coffee_table", "side_table", "dining_table",
    "round_table", "chair", "stool", "bench", "bed_king", "bed_queen", "bed_double",
    "bed_single", "bunk_bed", "crib", "nightstand", "dresser", "wardrobe", "desk",
    "bookshelf", "tv", "media_unit", "piano", "kitchen_island", "counter", "fridge",
    "range", "sink", "dishwasher", "toilet", "bathtub", "shower", "vanity", "washer",
    "dryer", "fireplace", "wood_stove", "stairs", "spiral_stairs", "pool_table",
    "ping_pong", "hot_tub", "bbq", "patio_table", "lounger", "rug", "plant",
    "ski_rack", "boot_dryer", "car",
)

# Which Home Assistant domains each device kind may be linked to (rev 3).
KIND_DOMAINS = {
    "light": ("light", "switch"),
    "shade": ("cover",),
    "fan": ("fan", "switch"),
    "heater": ("switch",),
    "switch": ("switch",),
}

# Default icon guess. This table is the single source of truth (the bdh-ux
# README table was checked against it; make_icons.py only draws the glyphs).
# Rules run in order, first match wins. Words match whole words with an
# optional plural "s", in the device name first, then its area.
# Fan and heater words come before the light words, so "Porch fan" is a fan
# and "Patio heater" is a heater, not a flood light. The ring chandelier comes
# before the pendant, so "Ring pendant" is a ring chandelier. A bare "ring" is
# not a keyword: "Ring doorbell" is not a light.
ICON_KEYWORDS = (
    ("fan", ("fan", "exhaust")),
    ("heater", ("heater",)),
    ("chandelier_ring", ("ring chandelier", "ring pendant", "led ring")),
    ("pendant", ("pendant", "island")),
    ("chandelier", ("chandelier",)),
    ("sconce", ("sconce", "wall")),
    ("track", ("track",)),
    ("stair", ("stair", "stairs", "tread", "step")),
    ("strip", ("vanity", "shelf", "under-cabinet", "under cabinet", "strip", "cove")),
    ("lamp", ("lamp",)),
    ("fireplace", ("fireplace", "ember")),
    ("flood", ("flood", "exterior", "landscape", "porch")),
)
_ICON_RES = tuple(
    (icon, re.compile(r"(?<![a-z0-9])(" + "|".join(re.escape(w) for w in words) + r")s?(?![a-z0-9])"))
    for icon, words in ICON_KEYWORDS
)


def guess_icon(name, area="", entity_id=""):
    """Default icon for a newly linked device; the admin can change it."""
    domain = entity_domain(entity_id) if entity_id else ""
    if domain == "cover":
        return "shade"
    if domain == "fan":
        return "fan"
    for text in ((name or "").lower(), (area or "").lower().replace("_", " ")):
        for icon, rx in _ICON_RES:
            if rx.search(text):
                return icon
    return "switch" if domain == "switch" else "ceiling"


LIGHT_ICONS = ICONS[:ICONS.index("flood") + 1]
KIND_DEFAULT_ICON = {"light": "ceiling", "shade": "shade", "fan": "fan", "heater": "heater", "switch": "switch"}


def suggested_icon(kind, label="", entity_id=""):
    """The icon a device with no saved icon (``icon: null``, "Suggested")
    shows. The editor (bdh-adapter.js ``suggestIcon``) and the guest plan
    (``_guest_doc``) both use this rule, so the two never differ (#71)."""
    g = guess_icon(label, "", entity_id)
    pool = LIGHT_ICONS if kind == "light" else ICONS[len(LIGHT_ICONS):]
    return g if g in pool else KIND_DEFAULT_ICON.get(kind, "switch")


SECTIONS = ("floors", "vertices", "edges", "rooms", "openings", "furniture", "devices", "pins")

_UUID = re.compile(r"^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$")
_ENTITY = re.compile(r"^(light|switch|cover|fan)\.[a-z0-9_]{1,200}$")
# Text is shown as text only, but markup characters and control characters
# have no business in a room name either.
_BAD_TEXT = re.compile(r"[<>\x00-\x1f\x7f]")
# Labels are names, not links or scripts.
_URLISH = re.compile(r"(://|^\s*(javascript|data|vbscript):|www\.)", re.I)


class PlanInvalid(ValueError):
    """The document was refused. ``errors`` is a list of ``(path, message)``."""

    def __init__(self, errors):
        self.errors = list(errors)
        super().__init__("; ".join(f"{p}: {m}" for p, m in self.errors[:20]))

    def as_json(self):
        return [{"path": p, "error": m} for p, m in self.errors[:100]]


def empty_doc():
    return {"schema_version": SCHEMA_VERSION, **{s: [] for s in SECTIONS}}


def entity_domain(entity_id):
    return entity_id.split(".", 1)[0] if entity_id else None


def kind_allows(kind, entity_id):
    """True when a device of ``kind`` may be linked to ``entity_id``."""
    return entity_domain(entity_id) in KIND_DOMAINS.get(kind, ())


class _Checker:
    def __init__(self, media_exists):
        self.errors = []
        self.media_exists = media_exists

    def err(self, path, message):
        if len(self.errors) < 200:
            self.errors.append((path, message))

    # --- primitive checks; each returns the value or None when it failed ---

    def obj(self, value, path, required, optional=()):
        if not isinstance(value, dict):
            self.err(path, "must be an object")
            return None
        ok = True
        for key in required:
            if key not in value:
                self.err(f"{path}.{key}", "is required")
                ok = False
        for key in value:
            if key not in required and key not in optional:
                self.err(f"{path}.{key}", "is not a known field")
                ok = False
        return value if ok else None

    def uuid(self, value, path):
        if not isinstance(value, str) or not _UUID.match(value):
            self.err(path, "must be a lower-case UUID")
            return None
        return value

    def text(self, value, path, allow_empty=False):
        if not isinstance(value, str):
            self.err(path, "must be a string")
            return None
        if len(value) > MAX_STRING:
            self.err(path, f"must be at most {MAX_STRING} characters")
            return None
        if not allow_empty and not value.strip():
            self.err(path, "must not be empty")
            return None
        if _BAD_TEXT.search(value) or _URLISH.search(value):
            self.err(path, "must be plain text")
            return None
        return value

    def integer(self, value, path, lo=-MAX_COORD, hi=MAX_COORD):
        if isinstance(value, bool) or not isinstance(value, int):
            self.err(path, "must be an integer")
            return None
        if not lo <= value <= hi:
            self.err(path, f"must be between {lo} and {hi}")
            return None
        return value

    def number(self, value, path, lo, hi):
        if isinstance(value, bool) or not isinstance(value, (int, float)) or not math.isfinite(value):
            self.err(path, "must be a number")
            return None
        if not lo <= value <= hi:
            self.err(path, f"must be between {lo} and {hi}")
            return None
        return value

    def boolean(self, value, path):
        if not isinstance(value, bool):
            self.err(path, "must be true or false")
            return None
        return value

    def enum(self, value, path, choices, nullable=False):
        if value is None and nullable:
            return None
        if value not in choices:
            self.err(path, "must be one of " + ", ".join(choices))
            return None
        return value


def _segments_cross(p1, p2, p3, p4):
    """True when segments p1-p2 and p3-p4 properly cross or overlap."""
    def orient(a, b, c):
        v = (b[0] - a[0]) * (c[1] - a[1]) - (b[1] - a[1]) * (c[0] - a[0])
        return (v > 0) - (v < 0)

    def on_seg(a, b, c):
        return min(a[0], b[0]) <= c[0] <= max(a[0], b[0]) and min(a[1], b[1]) <= c[1] <= max(a[1], b[1])

    o1, o2, o3, o4 = orient(p1, p2, p3), orient(p1, p2, p4), orient(p3, p4, p1), orient(p3, p4, p2)
    if o1 != o2 and o3 != o4:
        return True
    return ((o1 == 0 and on_seg(p1, p2, p3)) or (o2 == 0 and on_seg(p1, p2, p4))
            or (o3 == 0 and on_seg(p3, p4, p1)) or (o4 == 0 and on_seg(p3, p4, p2)))


def _polygon_ok(points):
    """A closed loop of points that doesn't touch or cross itself and has area."""
    n = len(points)
    if len(set(points)) != n:
        return False
    area = sum(points[i][0] * points[(i + 1) % n][1] - points[(i + 1) % n][0] * points[i][1]
               for i in range(n))
    if area == 0:
        return False
    for i in range(n):
        a1, a2 = points[i], points[(i + 1) % n]
        for j in range(i + 1, n):
            if j == i or (j + 1) % n == i or (i + 1) % n == j:
                continue  # neighbours share a corner
            if _segments_cross(a1, a2, points[j], points[(j + 1) % n]):
                return False
    return True


def validate(doc, media_exists=lambda media_id: False):
    """Check ``doc`` and return it. Raises :class:`PlanInvalid`.

    ``media_exists(media_id)`` says whether an uploaded photo exists.
    """
    try:
        size = len(json.dumps(doc, separators=(",", ":")).encode())
    except (TypeError, ValueError):
        raise PlanInvalid([("$", "is not JSON")])
    if size > MAX_DOC_BYTES:
        raise PlanInvalid([("$", f"is {size} bytes; the limit is {MAX_DOC_BYTES}")])

    c = _Checker(media_exists)
    root = c.obj(doc, "$", ("schema_version",) + SECTIONS)
    if root is None:
        raise PlanInvalid(c.errors)
    if doc["schema_version"] != SCHEMA_VERSION:
        raise PlanInvalid([("$.schema_version", f"must be {SCHEMA_VERSION}")])
    for section in SECTIONS:
        if not isinstance(doc[section], list):
            c.err(f"$.{section}", "must be a list")
    if c.errors:
        raise PlanInvalid(c.errors)
    total = sum(len(doc[s]) for s in SECTIONS)
    if total > MAX_ELEMENTS:
        raise PlanInvalid([("$", f"has {total} elements; the limit is {MAX_ELEMENTS}")])
    if len(doc["floors"]) > MAX_FLOORS:
        raise PlanInvalid([("$.floors", f"at most {MAX_FLOORS} floors")])
    if len(doc["rooms"]) > MAX_ROOMS:
        raise PlanInvalid([("$.rooms", f"at most {MAX_ROOMS} rooms")])

    ids = set()

    def new_id(value, path):
        if c.uuid(value, path) is None:
            return None
        if value in ids:
            c.err(path, "is used twice")
            return None
        ids.add(value)
        return value

    floors, vertices, edges, rooms, devices = {}, {}, {}, {}, {}

    for i, f in enumerate(doc["floors"]):
        p = f"$.floors[{i}]"
        if c.obj(f, p, ("id", "name", "order", "kind"), ("background", "wall_screen")) is None:
            continue
        fid = new_id(f["id"], p + ".id")
        c.text(f["name"], p + ".name")
        c.integer(f["order"], p + ".order", 0, 100)
        c.enum(f["kind"], p + ".kind", FLOOR_KINDS)
        # "You are here": where the wall screen hangs, at most one per floor
        # (the field holds one point). Only the BDH Display kiosk shows it.
        if f.get("wall_screen") is not None:
            wp = p + ".wall_screen"
            w = c.obj(f["wall_screen"], wp, ("x", "y"))
            if w is not None:
                c.integer(w["x"], wp + ".x")
                c.integer(w["y"], wp + ".y")
        if "background" in f and f["background"] is not None:
            bp = p + ".background"
            b = c.obj(f["background"], bp, ("media_id", "x", "y", "w", "h", "rotation", "opacity",
                                             "locked", "visible"))
            if b is not None:
                if c.uuid(b["media_id"], bp + ".media_id") and not media_exists(b["media_id"]):
                    c.err(bp + ".media_id", "is not an uploaded photo")
                c.integer(b["x"], bp + ".x")
                c.integer(b["y"], bp + ".y")
                c.integer(b["w"], bp + ".w", 1, MAX_COORD)
                c.integer(b["h"], bp + ".h", 1, MAX_COORD)
                c.number(b["rotation"], bp + ".rotation", -360, 360)
                c.number(b["opacity"], bp + ".opacity", 0, 1)
                c.boolean(b["locked"], bp + ".locked")
                c.boolean(b["visible"], bp + ".visible")
        if fid:
            floors[fid] = f

    def floor_ref(value, path):
        if c.uuid(value, path) is None:
            return None
        if value not in floors:
            c.err(path, "is not a floor in this plan")
            return None
        return value

    for i, v in enumerate(doc["vertices"]):
        p = f"$.vertices[{i}]"
        if c.obj(v, p, ("id", "floor", "x", "y")) is None:
            continue
        vid = new_id(v["id"], p + ".id")
        fl = floor_ref(v["floor"], p + ".floor")
        x, y = c.integer(v["x"], p + ".x"), c.integer(v["y"], p + ".y")
        if vid and fl and x is not None and y is not None:
            vertices[vid] = v

    pairs = set()
    for i, e in enumerate(doc["edges"]):
        p = f"$.edges[{i}]"
        if c.obj(e, p, ("id", "floor", "v1", "v2", "kind")) is None:
            continue
        eid = new_id(e["id"], p + ".id")
        fl = floor_ref(e["floor"], p + ".floor")
        c.enum(e["kind"], p + ".kind", EDGE_KINDS)
        ok = bool(eid and fl)
        for end in ("v1", "v2"):
            vid = e[end]
            if c.uuid(vid, f"{p}.{end}") is None:
                ok = False
            elif vid not in vertices:
                c.err(f"{p}.{end}", "is not a vertex in this plan")
                ok = False
            elif vertices[vid]["floor"] != e["floor"]:
                c.err(f"{p}.{end}", "is on another floor")
                ok = False
        if not ok:
            continue
        if e["v1"] == e["v2"]:
            c.err(p, "starts and ends at the same vertex")
            continue
        a, b = vertices[e["v1"]], vertices[e["v2"]]
        if (a["x"], a["y"]) == (b["x"], b["y"]):
            c.err(p, "has no length")
            continue
        pair = frozenset((e["v1"], e["v2"]))
        if pair in pairs:
            c.err(p, "duplicates another edge between the same corners")
            continue
        pairs.add(pair)
        edges[eid] = e

    def edge_len(e):
        a, b = vertices[e["v1"]], vertices[e["v2"]]
        return math.hypot(b["x"] - a["x"], b["y"] - a["y"])

    rooms_per_edge = {}
    for i, r in enumerate(doc["rooms"]):
        p = f"$.rooms[{i}]"
        if c.obj(r, p, ("id", "floor", "name", "loop", "outdoor")) is None:
            continue
        rid = new_id(r["id"], p + ".id")
        fl = floor_ref(r["floor"], p + ".floor")
        c.text(r["name"], p + ".name", allow_empty=True)
        c.boolean(r["outdoor"], p + ".outdoor")
        loop = r["loop"]
        if not isinstance(loop, list) or not 3 <= len(loop) <= MAX_LOOP:
            c.err(p + ".loop", f"must list 3 to {MAX_LOOP} edges")
            continue
        points, seen, ok = [], set(), bool(rid and fl)
        for j, step in enumerate(loop):
            sp = f"{p}.loop[{j}]"
            if c.obj(step, sp, ("edge", "reversed")) is None:
                ok = False
                continue
            if c.boolean(step["reversed"], sp + ".reversed") is None:
                ok = False
            eid = step["edge"]
            if c.uuid(eid, sp + ".edge") is None:
                ok = False
            elif eid not in edges:
                c.err(sp + ".edge", "is not an edge in this plan")
                ok = False
            elif edges[eid]["floor"] != r["floor"]:
                c.err(sp + ".edge", "is on another floor")
                ok = False
            elif eid in seen:
                c.err(sp + ".edge", "is used twice in this room")
                ok = False
            else:
                seen.add(eid)
        if not ok:
            continue
        chain = []
        for step in loop:
            e = edges[step["edge"]]
            chain.append((e["v2"], e["v1"]) if step["reversed"] else (e["v1"], e["v2"]))
        if any(chain[j][1] != chain[(j + 1) % len(chain)][0] for j in range(len(chain))):
            c.err(p + ".loop", "is not a closed chain of edges")
            continue
        points = [(vertices[s]["x"], vertices[s]["y"]) for s, _ in chain]
        if not _polygon_ok(points):
            c.err(p + ".loop", "crosses itself or has no area")
            continue
        for eid in seen:
            rooms_per_edge.setdefault(eid, []).append(rid)
        rooms[rid] = r
    for eid, rids in rooms_per_edge.items():
        if len(rids) > 2:
            c.err("$.rooms", f"edge {eid} belongs to {len(rids)} rooms; at most 2 can share a wall")

    # Devices before openings and pins, which point at them.
    for i, d in enumerate(doc["devices"]):
        p = f"$.devices[{i}]"
        if c.obj(d, p, ("id", "entity_id", "label", "icon", "kind", "floor", "counts_as",
                        "in_floor_off", "hidden", "in_more_controls")) is None:
            continue
        did = new_id(d["id"], p + ".id")
        c.text(d["label"], p + ".label")
        kind = c.enum(d["kind"], p + ".kind", DEVICE_KINDS)
        c.enum(d["icon"], p + ".icon", ICONS, nullable=True)
        c.enum(d["counts_as"], p + ".counts_as", COUNTS_AS)
        c.boolean(d["in_floor_off"], p + ".in_floor_off")
        hidden = c.boolean(d["hidden"], p + ".hidden")
        more = c.boolean(d["in_more_controls"], p + ".in_more_controls")
        if d["floor"] is not None:
            floor_ref(d["floor"], p + ".floor")
        eid = d["entity_id"]
        if eid is not None:
            if not isinstance(eid, str) or not _ENTITY.match(eid):
                c.err(p + ".entity_id", "must be a light, switch, cover or fan entity id")
            elif kind and not kind_allows(kind, eid):
                c.err(p + ".entity_id", f"a {kind} can't be linked to {entity_domain(eid)}.*")
        if hidden and more:
            c.err(p, "can't be both hidden and in More controls")
        if more and kind == "light" and d["floor"] is None:
            c.err(p + ".floor", "a light in More controls needs a home floor")
        if did:
            devices[did] = d

    for i, o in enumerate(doc["openings"]):
        p = f"$.openings[{i}]"
        if c.obj(o, p, ("id", "edge", "offset", "width", "kind", "hinge", "swing", "opens_into",
                        "device"), ("shade_offset",)) is None:
            continue
        new_id(o["id"], p + ".id")
        c.enum(o["kind"], p + ".kind", OPENING_KINDS)
        c.enum(o["hinge"], p + ".hinge", HINGES)
        c.enum(o["swing"], p + ".swing", SWINGS)
        into = o["opens_into"]
        if into is not None and c.uuid(into, p + ".opens_into") and into not in rooms:
            c.err(p + ".opens_into", "is not a room in this plan")
        width = c.integer(o["width"], p + ".width", 1, MAX_COORD)
        offset = c.integer(o["offset"], p + ".offset", 0, 2 * MAX_COORD)
        eid = o["edge"]
        if c.uuid(eid, p + ".edge") is None:
            pass
        elif eid not in edges:
            c.err(p + ".edge", "is not an edge in this plan")
        elif width is not None and offset is not None:
            length = edge_len(edges[eid])
            if offset - width / 2 < -1 or offset + width / 2 > length + 1:
                c.err(p, "doesn't fit on its wall")
        dev = o["device"]
        if dev is not None:
            if c.uuid(dev, p + ".device") is None:
                pass
            elif dev not in devices:
                c.err(p + ".device", "is not a device in this plan")
            elif devices[dev]["kind"] != "shade":
                c.err(p + ".device", "only a shade can be bound to a window or door")
        if o.get("shade_offset") is not None:
            sp = p + ".shade_offset"
            so = c.obj(o["shade_offset"], sp, ("x", "y"))
            if so is not None:
                c.integer(so["x"], sp + ".x", -MAX_COORD, MAX_COORD)
                c.integer(so["y"], sp + ".y", -MAX_COORD, MAX_COORD)
            if dev is None:
                c.err(sp, "only a window or door with a shade has a shade button to move")

    for i, f in enumerate(doc["furniture"]):
        p = f"$.furniture[{i}]"
        if c.obj(f, p, ("id", "floor", "kind", "x", "y", "w", "h", "rotation", "mirror")) is None:
            continue
        new_id(f["id"], p + ".id")
        floor_ref(f["floor"], p + ".floor")
        c.enum(f["kind"], p + ".kind", FURNITURE_KINDS)
        c.integer(f["x"], p + ".x")
        c.integer(f["y"], p + ".y")
        c.integer(f["w"], p + ".w", 1, MAX_COORD)
        c.integer(f["h"], p + ".h", 1, MAX_COORD)
        c.number(f["rotation"], p + ".rotation", 0, 360)
        c.boolean(f["mirror"], p + ".mirror")

    for i, pin in enumerate(doc["pins"]):
        p = f"$.pins[{i}]"
        if c.obj(pin, p, ("id", "device", "floor", "x", "y")) is None:
            continue
        new_id(pin["id"], p + ".id")
        floor_ref(pin["floor"], p + ".floor")
        c.integer(pin["x"], p + ".x")
        c.integer(pin["y"], p + ".y")
        if c.uuid(pin["device"], p + ".device") and pin["device"] not in devices:
            c.err(p + ".device", "is not a device in this plan")

    if c.errors:
        raise PlanInvalid(c.errors)
    return doc


def media_ids(doc):
    """The photo ids a (validated) document refers to."""
    return {f["background"]["media_id"] for f in (doc or {}).get("floors", [])
            if isinstance(f, dict) and f.get("background")}
