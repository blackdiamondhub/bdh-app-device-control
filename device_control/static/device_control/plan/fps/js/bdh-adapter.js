/* BlackDiamondHub: converts between a Floorplan Studio project (rooms first,
 * feet, openings filed under a room's edge) and the BDH plan document
 * (shared vertices and edges, schematic inches, UUIDs). Not part of
 * Floorplan Studio; see FORK.md.
 *
 * toFps(doc)           -> FPS project the editor can open
 * fromFps(project, doc) -> BDH document; `doc` is the last saved document,
 *                          used to keep what FPS has no place for (edge
 *                          kinds, photos, devices only in More controls,
 *                          shades bound to windows).
 */
window.BDHAdapter = (function () {
  'use strict';

  const IN = 12;                 // inches per foot
  const SNAP_IN = 2;             // corners closer than this are one corner
  const ON_EDGE_IN = 1.5;        // a corner this close to a wall splits it
  const UUID_RE = /^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$/;

  /* ---------- ids ---------- */

  // Four FNV-1a passes with different seeds: a stable UUID-shaped id from a
  // string, so the same FPS object gets the same BDH id on every save.
  function uuidFrom(s) {
    let out = '';
    for (const seed of [0x811c9dc5, 0x01000193, 0x5bd1e995, 0x27d4eb2f]) {
      let h = seed >>> 0;
      for (let i = 0; i < s.length; i++) { h ^= s.charCodeAt(i); h = Math.imul(h, 0x01000193) >>> 0; }
      out += h.toString(16).padStart(8, '0');
    }
    return out.slice(0, 8) + '-' + out.slice(8, 12) + '-4' + out.slice(13, 16) + '-a' + out.slice(17, 20) + '-' + out.slice(20, 32);
  }
  // New objects get short raw ids from the editor ('room_11', 'op1', 'l2'),
  // unique only among what the editor holds now. Every reopened object comes
  // back with its UUID, so a later session hands out the same raw ids again;
  // hashed alone they gave the UUIDs an earlier session's objects still have
  // and the save was refused as "used twice" (issue #33). A salt per page
  // keeps an id stable across the autosaves of one session and apart from
  // every other session's.
  const randomSalt = () => {
    const c = typeof globalThis !== 'undefined' && globalThis.crypto;
    if (c && c.getRandomValues) return Array.from(c.getRandomValues(new Uint32Array(4)), (n) => n.toString(16)).join('');
    return [0, 0, 0, 0].map(() => Math.floor(Math.random() * 0x100000000).toString(16)).join('');
  };
  let SALT = randomSalt();
  const salted = (s) => uuidFrom(SALT + ':' + s);
  const idFor = (raw, scope) => (UUID_RE.test(String(raw)) ? String(raw) : salted(scope + ':' + raw));
  // A fresh identity for an object the editor makes whose id must never be
  // derived again from a name or a counter (floors; see bdh-shell addFloor).
  const newId = () => {
    const c = typeof globalThis !== 'undefined' && globalThis.crypto;
    const n = c && c.getRandomValues ? Array.from(c.getRandomValues(new Uint32Array(4))) : [0, 0, 0, 0].map(() => Math.floor(Math.random() * 0x100000000));
    const h = n.map((x) => (x >>> 0).toString(16).padStart(8, '0')).join('');
    return h.slice(0, 8) + '-' + h.slice(8, 12) + '-4' + h.slice(13, 16) + '-a' + h.slice(17, 20) + '-' + h.slice(20, 32);
  };

  /* ---------- type tables ---------- */

  // FPS furniture type -> BDH furniture kind. Only these are offered in the
  // editor's library (see filterLibrary); the rest of FPS's catalogue has no
  // BDH kind to save as.
  const FURN = {
    bed: 'bed_queen', bed_single: 'bed_single', bunk: 'bunk_bed', wardrobe: 'wardrobe', dresser: 'dresser',
    nightstand: 'nightstand', sofa: 'sofa', sectional: 'sectional', armchair: 'armchair', recliner: 'armchair',
    ottoman: 'stool', coffee_table: 'coffee_table', side_table: 'side_table', console_table: 'side_table',
    tv_unit: 'media_unit', screen: 'tv', bookshelf: 'bookshelf', rug: 'rug', piano: 'piano', bench: 'bench',
    dining_table: 'dining_table', table: 'dining_table', round_table: 'round_table', chair: 'chair',
    counter: 'counter', bar_counter: 'counter', island: 'kitchen_island', hob: 'range', oven: 'range',
    fridge: 'fridge', sink: 'sink', washer_unit: 'washer', wc: 'toilet', basin: 'vanity', shower: 'shower',
    bathtub: 'bathtub', stairs: 'stairs', car: 'car', plant: 'plant', planter: 'plant', desk: 'desk',
    bbq: 'bbq', outdoor_kitchen: 'bbq', deck_chair: 'lounger', fire_pit: 'fireplace', pool_table: 'pool_table',
    table_tennis: 'ping_pong', crib: 'crib', pool: 'hot_tub',
  };
  // BDH kind -> FPS type, for kinds FPS has no exact type for.
  const FURN_BACK = {
    bed_king: 'bed', bed_double: 'bed', stool: 'ottoman', dishwasher: 'appliance_generic', dryer: 'washer_unit',
    wood_stove: 'fire_pit', spiral_stairs: 'stairs', patio_table: 'round_table', ski_rack: 'storage_rack',
    boot_dryer: 'storage_rack', media_unit: 'tv_unit', tv: 'screen',
  };
  FURN.appliance_generic = 'dishwasher';
  FURN.storage_rack = 'ski_rack';
  // A fireplace is a long, low box against a wall, at the size the admin
  // sets; FPS's fire_pit is a round outdoor pit (#35). `fireplace` is a
  // BDH type added to the library in filterLibrary.
  FURN.fireplace = 'fireplace';
  FURN_BACK.fireplace = 'fireplace';

  // FPS point items -> BDH device kind.
  const DEVICE_KIND = {
    'device.fan': 'fan', 'device.fan_exhaust': 'fan', 'device.heater': 'heater', 'device.radiator': 'heater',
    'device.towel_rail': 'heater', 'device.floor_heating': 'heater', 'device.curtain': 'shade',
    'device.blind': 'shade', 'device.shutter': 'shade', 'device.wall_switch': 'switch',
    'device.switch_module': 'switch', 'device.plug': 'switch',
  };
  // BDH icon -> FPS fixture type (so the editor draws something close).
  const ICON_FIXTURE = {
    ceiling: 'spot', pendant: 'pendant', chandelier: 'chandelier', chandelier_ring: 'chandelier', sconce: 'wall_washer', track: 'linear',
    strip: 'strip', stair: 'wall_washer', lamp: 'floor_lamp', fireplace: 'spot', flood: 'flood', switch: 'spot',
  };
  const KIND_TYPE = { fan: 'device.fan', heater: 'device.heater', shade: 'device.blind', switch: 'device.wall_switch' };
  const DEVICE_KINDS = ['light', 'shade', 'fan', 'heater', 'switch'];
  // The fixed icon set (schema.ICONS; test_plan checks they match).
  const ICON_NAMES = ['ceiling', 'pendant', 'chandelier', 'chandelier_ring', 'sconce', 'track', 'strip', 'stair', 'lamp', 'fireplace', 'flood',
    'shade', 'fan', 'heater', 'switch'];
  const LIGHT_ICON_NAMES = ICON_NAMES.slice(0, ICON_NAMES.indexOf('flood') + 1);
  const KIND_DEFAULT_ICON = { light: 'ceiling', shade: 'shade', fan: 'fan', heater: 'heater', switch: 'switch' };

  /* schema.guess_icon and schema.suggested_icon, from the server's keyword
   * table (the editor's boot carries schema.ICON_KEYWORDS): the icon a device
   * with no saved icon shows. The guest plan gets the same answer from the
   * server, so the editor and Controls never draw different icons (#71). */
  function iconGuesser(keywords) {
    const esc = (w) => w.replace(/[.*+?^${}()|[\]\\]/g, '\\$&');
    const res = (keywords || []).map(([icon, words]) =>
      [icon, new RegExp('(?:^|[^a-z0-9])(?:' + words.map(esc).join('|') + ')s?(?![a-z0-9])')]);
    function guess(name, area, eid) {
      const dom = eid ? String(eid).split('.')[0] : '';
      if (dom === 'cover') return 'shade';
      if (dom === 'fan') return 'fan';
      for (const text of [String(name || '').toLowerCase(), String(area || '').toLowerCase().replace(/_/g, ' ')]) {
        for (const [icon, rx] of res) if (rx.test(text)) return icon;
      }
      return dom === 'switch' ? 'switch' : 'ceiling';
    }
    function suggest(kind, label, eid) {
      const g = guess(label, '', eid);
      const pool = kind === 'light' ? LIGHT_ICON_NAMES : ICON_NAMES.slice(LIGHT_ICON_NAMES.length);
      return pool.includes(g) ? g : KIND_DEFAULT_ICON[kind] || 'switch';
    }
    return { guess, suggest };
  }

  // Opening kinds.
  const OPEN_TO_FPS = { door: 'door', double: 'door_double', sliding: 'door_sliding', opening: 'opening', window: 'window', stairs: 'opening' };
  function openingKind(fpsType) {
    if (fpsType === 'door_double' || fpsType === 'gate_double') return 'double';
    if (/sliding|pocket/.test(fpsType)) return 'sliding';
    if (/window|glaz|clerestory|skylight/.test(fpsType)) return 'window';
    if (fpsType === 'opening' || fpsType === 'arch') return 'opening';
    return 'door';
  }

  /* Trim FPS's library to what BDH can save: furniture with a BDH kind, all
   * light fixtures, and the fan/heater/shade/switch devices. */
  function filterLibrary(lib) {
    const types = {};
    for (const [key, t] of Object.entries(lib.types || {})) {
      const [kind, type] = [t.kind, key.split('.').slice(1).join('.')];
      if (kind === 'fixture' || (kind === 'furniture' && FURN[type]) || DEVICE_KIND[key]) types[key] = t;
    }
    const pit = types['furniture.fire_pit'];
    if (pit && !types['furniture.fireplace']) {
      types['furniture.fireplace'] = Object.assign({}, pit, { label: 'Fireplace', group: 'Living', render: { shape: 'fireplace' },
        defaults: Object.assign({}, pit.defaults, { w: 5, h: 1.5, rot: 0 }) });
    }
    const used = new Set(Object.values(types).map((t) => t.category).filter(Boolean));
    const categories = Array.isArray(lib.categories) ? lib.categories.filter((c) => used.has(c.id || c)) : lib.categories;
    const aliases = {};
    for (const [k, v] of Object.entries(lib.aliases || {})) if (types[v]) aliases[k] = v;
    return Object.assign({}, lib, { types, categories, aliases });
  }

  /* Only the doors and windows a BDH plan can hold, in plain words. Stairs
   * are an opening kind with no FPS type; the panel sets them. */
  const OPEN_LABEL = { door: 'Door', door_double: 'Double door', door_sliding: 'Sliding door', window: 'Window', opening: 'Opening (no door)' };
  /* New openings start at a common real size, in inches (#32): FPS's own
   * 2'9" door is not a size anyone buys. */
  const OPEN_DEFAULT_IN = { door: 32, door_double: 60, door_sliding: 72, window: 36, opening: 60 };
  function filterBoundaries(b) {
    const types = {};
    for (const [k, label] of Object.entries(OPEN_LABEL)) {
      const t = (b.openingTypes || {})[k];
      if (t) types[k] = Object.assign({}, t, { label, props: Object.assign({}, t.props, { w: OPEN_DEFAULT_IN[k] / 12 }) });
    }
    return Object.assign({}, b, { openingTypes: types });
  }

  /* ---------- geometry ---------- */

  const ft = (v) => v / IN;
  const inch = (v) => Math.round(v * IN);

  function signedArea(pts) {
    let a = 0;
    for (let i = 0; i < pts.length; i++) {
      const p = pts[i], q = pts[(i + 1) % pts.length];
      a += p[0] * q[1] - q[0] * p[1];
    }
    return a / 2;
  }

  function dropCollinear(pts) {
    const out = [];
    for (let i = 0; i < pts.length; i++) {
      const a = pts[(i - 1 + pts.length) % pts.length], p = pts[i], b = pts[(i + 1) % pts.length];
      const cross = (p[0] - a[0]) * (b[1] - p[1]) - (p[1] - a[1]) * (b[0] - p[0]);
      if (Math.abs(cross) > 1e-6) out.push(p);
    }
    return out.length >= 3 ? out : pts;
  }

  function inPoly(pt, pts) {
    let inside = false;
    for (let i = 0, j = pts.length - 1; i < pts.length; j = i++) {
      const [xi, yi] = pts[i], [xj, yj] = pts[j];
      if ((yi > pt[1]) !== (yj > pt[1]) && pt[0] < ((xj - xi) * (pt[1] - yi)) / (yj - yi) + xi) inside = !inside;
    }
    return inside;
  }

  // FPS room outline in feet (rect or poly; arcs are flattened by FPS itself,
  // so a curved wall arrives here as its chord).
  function fpsPoints(room) {
    if (room.shape === 'poly' && Array.isArray(room.points) && room.points.length > 2) {
      return room.points.map((p) => [p[0], p[1]]);
    }
    const [x, y, w, h] = room.rect || [0, 0, 1, 1];
    return [[x, y], [x + w, y], [x + w, y + h], [x, y + h]];
  }

  // FPS's own edge description (mirrors plan-scene.js roomEdgesOf). The
  // letter is the side of the room the wall is on, from the room's inside
  // (issue #27): on an L-shaped room the top of the low arm is a north wall
  // and the step up from it a west wall, though neither is on the bounding
  // box's top or left.
  function fpsEdges(pts) {
    const winding = signedArea(pts) < 0 ? -1 : 1;
    return pts.map((a, i) => {
      const b = pts[(i + 1) % pts.length];
      const horizontal = Math.abs(a[1] - b[1]) < 1e-6, vertical = Math.abs(a[0] - b[0]) < 1e-6;
      let wall = null;
      // Inward normal (screen y grows down): (-dy, dx) * winding.
      if (horizontal) wall = (b[0] - a[0]) * winding > 0 ? 'n' : 's';
      else if (vertical) wall = -(b[1] - a[1]) * winding > 0 ? 'w' : 'e';
      return { a, b, index: i, wall, horizontal, diagonal: !horizontal && !vertical };
    });
  }

  // Distance along an FPS edge -> point, using FPS's own convention: a
  // straight wall measures in plan coordinates, an angled one from its start.
  function fpsPointOn(e, t) {
    if (e.diagonal) {
      const len = Math.hypot(e.b[0] - e.a[0], e.b[1] - e.a[1]) || 1;
      const k = Math.max(0, Math.min(len, t)) / len;
      return [e.a[0] + (e.b[0] - e.a[0]) * k, e.a[1] + (e.b[1] - e.a[1]) * k];
    }
    return e.horizontal ? [t, e.a[1]] : [e.a[0], t];
  }
  function fpsParam(e, p) {
    if (e.diagonal) return Math.hypot(p[0] - e.a[0], p[1] - e.a[1]);
    return e.horizontal ? p[0] : p[1];
  }
  // A point lies on an FPS side (within half an inch-ish, in feet).
  function onSide(fe, p) {
    const dx = fe.b[0] - fe.a[0], dy = fe.b[1] - fe.a[1], ll = dx * dx + dy * dy;
    if (!ll) return false;
    const t = ((p[0] - fe.a[0]) * dx + (p[1] - fe.a[1]) * dy) / ll;
    if (t < -1e-3 || t > 1 + 1e-3) return false;
    return Math.abs((p[0] - fe.a[0]) * dy - (p[1] - fe.a[1]) * dx) / Math.sqrt(ll) <= ON_EDGE_IN / IN;
  }
  /* Where a room's mid-side corners (room.bdh.splits, from toFps) sit now,
   * in feet: [{ id, side, p }]. One answer for the save (fromFps cuts walls
   * there) and the editor (openingSpan clamps to the stretch between them).
   * A corner rides with its side: when the side only moved, it moves by
   * the same amount (reviewer on #34: kept at its old spot it cut a door
   * in two after the rooms were moved together); when one end stayed put,
   * it keeps its distance from that end; otherwise it keeps its fraction.
   * Dropped when the room's corner count changed or it would land on or
   * past an end. */
  function splitPoints(r) {
    const splits = r && r.bdh && Array.isArray(r.bdh.splits) ? r.bdh.splits : [];
    if (!splits.length) return [];
    const pts = fpsPoints(r), out = [], near = SNAP_IN / IN;
    const same = (p, q) => Math.abs(p[0] - q[0]) <= near && Math.abs(p[1] - q[1]) <= near;
    for (const s of splits) {
      if (!s || s.of !== pts.length || !(s.side >= 0 && s.side < pts.length)) continue;
      const a = pts[s.side], b = pts[(s.side + 1) % pts.length];
      const len = Math.hypot(b[0] - a[0], b[1] - a[1]);
      if (!(len > 0)) continue;
      const ux = (b[0] - a[0]) / len, uy = (b[1] - a[1]) / len;
      const old = [ft(Number(s.x)), ft(Number(s.y))];
      const e = Array.isArray(s.ends) && s.ends.length === 4 && s.ends.every(Number.isFinite)
        ? { a: [ft(s.ends[0]), ft(s.ends[1])], b: [ft(s.ends[2]), ft(s.ends[3])] } : null;
      let d = null;
      if (e && Number.isFinite(old[0]) && Number.isFinite(old[1])) {
        const da = Math.hypot(old[0] - e.a[0], old[1] - e.a[1]), db = Math.hypot(old[0] - e.b[0], old[1] - e.b[1]);
        const oldLen = Math.hypot(e.b[0] - e.a[0], e.b[1] - e.a[1]);
        if (Math.abs(oldLen - len) <= near || same(a, e.a)) d = da;      // moved, or the start stayed
        else if (same(b, e.b)) d = len - db;                              // the end stayed
        else if (oldLen > 0) d = len * (da / oldLen);
      } else if (Number.isFinite(old[0]) && Number.isFinite(old[1]) && onSide({ a, b }, old)) {
        d = (old[0] - a[0]) * ux + (old[1] - a[1]) * uy;                 // saved before ends were kept
      } else if (Number(s.t) > 0 && Number(s.t) < 1) {
        d = len * Number(s.t);
      }
      if (d === null || !(d > near && d < len - near)) continue;
      out.push({ id: s.id, side: s.side, p: [a[0] + ux * d, a[1] + uy * d] });
    }
    return out;
  }
  // BDH edge kind -> FPS boundary type the editor draws it with.
  const SIDE_TYPE = { open: 'threshold', half: 'wall_half' };
  const EDGE_KINDS = ['wall', 'open', 'half'];

  function inwardOf(e, pts) {
    const winding = signedArea(pts) < 0 ? -1 : 1;
    const dx = e.b[0] - e.a[0], dy = e.b[1] - e.a[1], l = Math.hypot(dx, dy) || 1;
    return [-dy / l * winding, dx / l * winding];
  }

  /* ---------- BDH -> FPS ---------- */

  function toFps(doc, name) {
    const V = new Map(doc.vertices.map((v) => [v.id, v]));
    const E = new Map(doc.edges.map((e) => [e.id, e]));
    const devById = new Map(doc.devices.map((d) => [d.id, d]));
    const floors = doc.floors.slice().sort((a, b) => a.order - b.order).map((f, fi) => {
      const rooms = [], openings = [], items = [], boundaries = [];
      const roomPts = new Map();
      const floorVerts = doc.vertices.filter((v) => v.floor === f.id);
      const cornersOf = new Map(doc.rooms.filter((r) => r.floor === f.id).map((r) => [r.id, dropCollinear(r.loop.map((s) => {
        const e = E.get(s.edge); const v = V.get(s.reversed ? e.v2 : e.v1); return [ft(v.x), ft(v.y)]; }))]));
      for (const r of doc.rooms.filter((r) => r.floor === f.id)) {
        let pts = r.loop.map((s) => { const e = E.get(s.edge); const v = V.get(s.reversed ? e.v2 : e.v1); return [ft(v.x), ft(v.y)]; });
        const loopVerts = r.loop.map((s) => { const e = E.get(s.edge); return V.get(s.reversed ? e.v2 : e.v1); });
        pts = dropCollinear(pts);
        roomPts.set(r.id, pts);
        const xs = pts.map((p) => p[0]), ys = pts.map((p) => p[1]);
        const isRect = pts.length === 4 && fpsEdges(pts).every((e) => !e.diagonal);
        const rect = [Math.min(...xs), Math.min(...ys), Math.max(...xs) - Math.min(...xs), Math.max(...ys) - Math.min(...ys)];
        // Plain fill (no wood stripes); outdoor rooms get the outdoor tone.
        const room = { id: r.id, name: r.name, shape: isRect ? 'rect' : 'poly', rect: isRect ? rect : null,
          points: isRect ? null : pts, flooring: 'plain',
          flooringOptions: { color: r.outdoor ? '@floorOutdoor' : '@floorDefault' }, master: null, ganged: false,
          outdoor: !!r.outdoor, noLabel: false, shortcuts: [] };
        // The BDH corner ids in FPS's own point order, so moving a corner
        // keeps its id (and so its walls' ids and kinds).
        room.bdh = { corners: fpsPoints(room).map((p) => {
          let best = null;
          for (const v of floorVerts) {
            const d = Math.hypot(ft(v.x) - p[0], ft(v.y) - p[1]);
            if (!best || d < best.d) best = { v, d };
          }
          return best && best.d * IN <= SNAP_IN ? best.v.id : null;
        }) };
        // The wall kind of each side (wall, open, half; null when a side is
        // in pieces of different kinds, each kept in bdh.parts as
        // { from, to, kind } along the side, #34), so the editor can show
        // and change it. sidesWas/partsWas are what was loaded, so a piece
        // the admin changed wins over a neighbour's unchanged piece when
        // both cover one shared wall.
        const segs = r.loop.map((s) => { const e = E.get(s.edge); const a = V.get(e.v1), b = V.get(e.v2);
          return { kind: e.kind || 'wall', a: [ft(a.x), ft(a.y)], b: [ft(b.x), ft(b.y)] }; });
        const fes = fpsEdges(fpsPoints(room));   // FPS's own side order
        room.bdh.parts = fes.map(() => null);
        room.bdh.sides = fes.map((fe) => {
          const on = segs.filter((s) => onSide(fe, s.a) && onSide(fe, s.b));
          const kinds = new Set(on.map((s) => s.kind));
          if (kinds.size <= 1) return on.length ? on[0].kind : 'wall';
          room.bdh.parts[fe.index] = on.map((s) => {
            const t1 = fpsParam(fe, s.a), t2 = fpsParam(fe, s.b);
            return { from: Math.min(t1, t2), to: Math.max(t1, t2), kind: s.kind };
          }).sort((p, q) => p.from - q.from);
          return null;
        });
        // Corners in the middle of a straight side (FPS has no such corner:
        // dropCollinear removed them) split it into walls of their own, for
        // example a half wall along part of a side. Kept with their ids and
        // where they sit along the side, so a save rebuilds the same walls.
        // A corner that is another room's corner is not kept: a save cuts
        // the side at every room's corners wherever those rooms are then,
        // so the cut follows the neighbour (reviewer on #34: a cut kept at
        // its old spot stayed behind when the rooms moved together and
        // split a door in two). The rest keep the side's ends as they were,
        // so they move with the room (splitPoints).
        const kept = new Set(pts.map((p) => p[0] + ',' + p[1]));
        const near = SNAP_IN / IN;
        const nbCorner = (p) => [...cornersOf].some(([id, cs]) => id !== r.id &&
          cs.some((c) => Math.abs(c[0] - p[0]) <= near && Math.abs(c[1] - p[1]) <= near));
        room.bdh.splits = [];
        for (const v of loopVerts) {
          const p = [ft(v.x), ft(v.y)];
          if (kept.has(p[0] + ',' + p[1]) || nbCorner(p)) continue;
          const fe = fes.find((s) => onSide(s, p));
          if (fe) room.bdh.splits.push({ id: v.id, x: v.x, y: v.y, side: fe.index, t: projT(fe, p), of: fes.length,
            ends: [inch(fe.a[0]), inch(fe.a[1]), inch(fe.b[0]), inch(fe.b[1])] });
        }
        rooms.push(room);
      }
      // The pieces were read in plan measure; anchor them to their side and
      // neighbour (sideFrame) now that every room of the floor is known.
      const pfNow = { rooms };
      for (const room of rooms) {
        room.bdh.parts = room.bdh.parts.map((list, i) => (list ? anchorParts(sideFrame(pfNow, room, i), list) : null));
        room.bdh.sidesWas = room.bdh.sides.slice();
        room.bdh.partsWas = JSON.parse(JSON.stringify(room.bdh.parts));
      }
      boundaries.push(...sideBoundaries(pfNow));
      for (const o of doc.openings) {
        const e = E.get(o.edge);
        if (!e || e.floor !== f.id) continue;
        const v1 = V.get(e.v1), v2 = V.get(e.v2);
        const L = Math.hypot(v2.x - v1.x, v2.y - v1.y) || 1;
        const ux = (v2.x - v1.x) / L, uy = (v2.y - v1.y) / L;
        const c = [ft(v1.x + ux * o.offset), ft(v1.y + uy * o.offset)];
        const owner = doc.rooms.find((r) => r.floor === f.id && r.loop.some((s) => s.edge === e.id));
        if (!owner) continue;
        const pts = roomPts.get(owner.id);
        const edges = fpsEdges(pts);
        let best = null;
        for (const fe of edges) {
          const dx = fe.b[0] - fe.a[0], dy = fe.b[1] - fe.a[1], ll = dx * dx + dy * dy || 1;
          const t = Math.max(0, Math.min(1, ((c[0] - fe.a[0]) * dx + (c[1] - fe.a[1]) * dy) / ll));
          const d = Math.hypot(fe.a[0] + dx * t - c[0], fe.a[1] + dy * t - c[1]);
          if (!best || d < best.d) best = { fe, d };
        }
        const fe = best.fe, w = ft(o.width);
        const at = fpsParam(fe, c) - w / 2;
        const op = { id: o.id, type: OPEN_TO_FPS[o.kind] || 'door', room: owner.id, wall: fe.wall || 'n', edge: fe.index,
          at, w, h: o.kind === 'window' ? 4 : 6.75, bdh: { kind: o.kind, shade: null } };
        const shade = o.device && devById.get(o.device);
        if (shade) op.bdh.shade = Object.assign(deviceFields(shade), { entity_id: shade.entity_id, label: shade.label });
        // A shade button moved off its window: feet from the window's middle.
        if (shade && o.shade_offset) op.bdh.shade.at = [ft(o.shade_offset.x), ft(o.shade_offset.y)];
        if (o.kind !== 'window' && o.kind !== 'opening') {
          // swing: BDH side of v1->v2 ("left" is (dy, -dx) on screen) vs the room's inside.
          const side = o.swing === 'left' ? [uy, -ux] : [-uy, ux];
          const inward = inwardOf(fe, pts);
          op.swing = side[0] * inward[0] + side[1] * inward[1] > 0 ? 'in' : 'out';
          const hingePt = o.hinge === 'end' ? [ft(v2.x), ft(v2.y)] : [ft(v1.x), ft(v1.y)];
          const s = fpsPointOn(fe, at), en = fpsPointOn(fe, at + w);
          op.hinge = Math.hypot(hingePt[0] - s[0], hingePt[1] - s[1]) <= Math.hypot(hingePt[0] - en[0], hingePt[1] - en[1]) ? 'start' : 'end';
        }
        openings.push(op);
      }
      for (const fu of doc.furniture.filter((x) => x.floor === f.id)) {
        const type = FURN_BACK[fu.kind] || Object.keys(FURN).find((k) => FURN[k] === fu.kind) || 'rect';
        const w = ft(fu.w), h = ft(fu.h);
        items.push({ id: fu.id, kind: 'furniture', type, at: [ft(fu.x) - w / 2, ft(fu.y) - h / 2], room: null, entity: null,
          name: null, props: { w, h, rot: fu.rotation || 0, bdh: { kind: fu.kind, mirror: !!fu.mirror } } });
      }
      for (const p of doc.pins.filter((x) => x.floor === f.id)) {
        const d = devById.get(p.device);
        if (!d) continue;
        const key = d.kind === 'light' ? 'fixture.' + (ICON_FIXTURE[d.icon] || 'spot') : (KIND_TYPE[d.kind] || 'device.wall_switch');
        const at = [ft(p.x), ft(p.y)];
        const room = rooms.find((r) => inPoly(at, roomPts.get(r.id)));
        items.push({ id: p.id, kind: key.split('.')[0], type: key.split('.')[1], at, room: room ? room.id : null,
          entity: d.entity_id || null, name: d.label, props: { bdh: deviceFields(d) } });
      }
      // Extent: open-ended. The drawing's box plus a wide margin, so there
      // is always room to draw past the last wall; it grows as the plan does.
      const xs = [], ys = [];
      for (const pts of roomPts.values()) for (const p of pts) { xs.push(p[0]); ys.push(p[1]); }
      for (const it of items) { xs.push(it.at[0]); ys.push(it.at[1]); }
      return { id: f.id, name: f.name, level_ft: fi * 10, icon: 'mdi:floor-plan',
        extent: openExtent(xs, ys),
        grid: { size: 0.5, snap: true, reference: null }, sun: null, popup: null, boundaries,
        rooms, openings, items, bdh: { kind: f.kind || 'indoor',
          wall_screen: f.wall_screen ? [ft(f.wall_screen.x), ft(f.wall_screen.y)] : null,
          background: f.background ? Object.assign({}, f.background, { x: ft(f.background.x), y: ft(f.background.y),
            w: ft(f.background.w), h: ft(f.background.h) }) : null } };
    });
    // Devices with no pin and no window: in More controls only (or hidden).
    const onOpening = new Set(doc.openings.map((o) => o.device).filter(Boolean));
    const pinned = new Set(doc.pins.map((p) => p.device));
    const bdhLoose = doc.devices.filter((d) => !pinned.has(d.id) && !onOpening.has(d.id)).map((d) => Object.assign({}, d));
    return { schemaVersion: 2, id: 'bdh-plan', name: name || 'Floor plan', units: 'ft', ppf: 22, origin: [34, 34],
      activeTheme: 'bdh', compass: { up: 'N', right: 'E', down: 'S', left: 'W' },
      chips: { style: 'plain', counts: false },
      dashboard: { autosave: true }, floors, bdhLoose, savedAt: null };
  }

  // The drawing area: never less than 60 ft square and always 30 ft past
  // the furthest thing drawn, so the board never reads as a fixed sheet.
  function openExtent(xs, ys) {
    const mx = xs.length ? Math.max(...xs) : 0, my = ys.length ? Math.max(...ys) : 0;
    return { w: Math.max(60, Math.ceil(mx) + 30), h: Math.max(60, Math.ceil(my) + 30) };
  }

  function deviceFields(d) {
    // `floor` is the device's home floor (Floor off, the More controls
    // sheet). A pin can sit on another floor; the home floor stays put.
    return { device: d.id, kind: d.kind, icon: d.icon == null ? null : d.icon, counts_as: d.counts_as,
      in_floor_off: d.in_floor_off, hidden: d.hidden, in_more_controls: d.in_more_controls, floor: d.floor || null };
  }

  /* ---------- FPS -> BDH ---------- */

  class Problem extends Error {}

  function fromFps(project, prev, opts) {
    opts = opts || {};
    prev = prev || { floors: [], vertices: [], edges: [], rooms: [], openings: [], furniture: [], devices: [], pins: [] };
    const floorIdsAll = new Set((project.floors || []).map((pf) => idFor(pf.id, 'floor')));
    // A device's home floor: the editor's (an FPS floor id), else the saved
    // one, else the floor this pin or window is on.
    const homeFloor = (mine, saved, here) => {
      const m = mine ? idFor(mine, 'floor') : null;
      if (m && floorIdsAll.has(m)) return m;
      return saved && floorIdsAll.has(saved) ? saved : here;
    };
    const byDevice = new Map();
    const prevFloor = new Map(prev.floors.map((f) => [f.id, f]));
    const prevVerts = prev.vertices;
    const prevVertIds = new Set(prevVerts.map((v) => v.id));
    const prevVById = new Map(prevVerts.map((v) => [v.id, v]));
    const pairKey = (x, y) => (x < y ? x + '|' + y : y + '|' + x);
    const prevEdgeByPair = new Map(prev.edges.map((e) => [pairKey(e.v1, e.v2), e]));
    const prevEdgeIds = new Set(prev.edges.map((e) => e.id));
    const usedEdgeIds = new Set();
    const claimed = new Set();
    const onSegment = (p, a, b) => {
      const dx = b.x - a.x, dy = b.y - a.y, ll = dx * dx + dy * dy;
      if (!ll) return false;
      const t = ((p.x - a.x) * dx + (p.y - a.y) * dy) / ll;
      return t >= -1e-6 && t <= 1 + 1e-6 && Math.abs((p.x - a.x) * dy - (p.y - a.y) * dx) / Math.sqrt(ll) <= ON_EDGE_IN;
    };
    // The old wall a new piece of wall lies along (a wall split by a new corner).
    const parentEdge = (fid, a, b) => prev.edges.find((e) => {
      const p1 = prevVById.get(e.v1), p2 = prevVById.get(e.v2);
      return e.floor === fid && p1 && p2 && onSegment(a, p1, p2) && onSegment(b, p1, p2);
    });
    const prevRoom = new Map(prev.rooms.map((r) => [r.id, r]));
    const prevOpening = new Map(prev.openings.map((o) => [o.id, o]));
    const prevDevice = new Map(prev.devices.map((d) => [d.id, d]));
    const out = { schema_version: 1, floors: [], vertices: [], edges: [], rooms: [], openings: [], furniture: [], devices: [], pins: [] };
    const devicesSeen = new Set();

    (project.floors || []).forEach((pf, order) => {
      const fid = idFor(pf.id, 'floor');
      const pfl = prevFloor.get(fid);
      const floor = { id: fid, name: (pf.name || 'Floor').slice(0, 80), order, kind: (pf.bdh && pf.bdh.kind) || (pfl && pfl.kind) || 'indoor' };
      const bg = pf.bdh && 'background' in pf.bdh ? pf.bdh.background : (pfl ? pfl.background : null);
      if (bg && pf.bdh && 'background' in pf.bdh) {
        floor.background = { media_id: bg.media_id, x: inch(bg.x), y: inch(bg.y), w: Math.max(1, inch(bg.w)),
          h: Math.max(1, inch(bg.h)), rotation: Math.round((Number(bg.rotation) || 0) * 10) / 10,
          opacity: Math.max(0, Math.min(1, Number(bg.opacity) || 0)), locked: !!bg.locked, visible: bg.visible !== false };
      } else if (bg) floor.background = bg;
      const ws = pf.bdh && pf.bdh.wall_screen;
      if (ws) floor.wall_screen = { x: inch(ws[0]), y: inch(ws[1]) };
      else if (pfl && pfl.wall_screen && !(pf.bdh && 'wall_screen' in pf.bdh)) floor.wall_screen = pfl.wall_screen;
      out.floors.push(floor);

      // 1. Corners: every room corner in inches, close ones merged.
      const verts = [];
      const vertexAt = (x, y) => {
        for (const v of verts) if (Math.abs(v.x - x) <= SNAP_IN && Math.abs(v.y - y) <= SNAP_IN) return v;
        const v = { id: null, floor: fid, x, y };
        verts.push(v);
        return v;
      };
      const rooms = (pf.rooms || []).map((r) => {
        const ptsFt = fpsPoints(r);
        let vs = ptsFt.map((p) => vertexAt(inch(p[0]), inch(p[1])));
        // Claim the corner ids the room carried (same corner count), else
        // reuse a previous corner at the same spot.
        const corners = r.bdh && Array.isArray(r.bdh.corners) && r.bdh.corners.length === vs.length ? r.bdh.corners : null;
        vs.forEach((v, i) => {
          if (v.id) return;
          const want = corners && corners[i];
          if (want && UUID_RE.test(want) && !claimed.has(want)) { v.id = want; claimed.add(want); }
        });
        vs = vs.filter((v, i) => v !== vs[(i + 1) % vs.length]);
        // Corners that split a straight side (room.bdh.splits, see toFps),
        // where splitPoints puts them now; dropped when the room's corners
        // changed. openingSpan cuts at the same points.
        if (vs.length === ptsFt.length) {
          for (const s of splitPoints(r)) {
            const v = vertexAt(inch(s.p[0]), inch(s.p[1]));
            if (!v.id && UUID_RE.test(String(s.id)) && !claimed.has(s.id)) { v.id = s.id; claimed.add(s.id); }
          }
        }
        return { r, ptsFt, vs };
      });
      for (const v of verts) {
        if (v.id) continue;
        const same = prevVerts.find((p) => p.floor === fid && !claimed.has(p.id) && Math.abs(p.x - v.x) <= SNAP_IN && Math.abs(p.y - v.y) <= SNAP_IN);
        if (same) { v.id = same.id; claimed.add(same.id); }
      }
      for (const v of verts) {
        if (v.id) continue;
        let id = uuidFrom(fid + ':v:' + v.x + ',' + v.y), n = 0;
        while (claimed.has(id) || prevVertIds.has(id)) id = uuidFrom(fid + ':v:' + v.x + ',' + v.y + ':' + (++n));
        v.id = id;
        claimed.add(id);
      }

      // 2. Walls: each room side split at every corner lying on it, so a
      //    wall two rooms share (even partly) becomes one shared edge. A
      //    wall between the same two corners as before keeps its id and
      //    kind; a piece of a wall that was split keeps the wall's kind.
      const edgeByPair = new Map();
      const edgeFor = (a, b) => {
        const key = a.id < b.id ? a.id + '|' + b.id : b.id + '|' + a.id;
        let e = edgeByPair.get(key);
        if (!e) {
          const old = prevEdgeByPair.get(key);
          if (old) e = { id: old.id, floor: fid, v1: old.v1, v2: old.v2, kind: old.kind };
          else {
            let id = uuidFrom(fid + ':e:' + key), n = 0;
            while (usedEdgeIds.has(id) || prevEdgeIds.has(id)) id = uuidFrom(fid + ':e:' + key + ':' + (++n));
            const parent = parentEdge(fid, a, b);
            e = { id, floor: fid, v1: a.id, v2: b.id, kind: parent ? parent.kind : 'wall' };
          }
          usedEdgeIds.add(e.id);
          edgeByPair.set(key, e);
        }
        return e;
      };
      const splitSide = (a, b) => {
        const dx = b.x - a.x, dy = b.y - a.y, ll = dx * dx + dy * dy;
        const between = [];
        for (const v of verts) {
          if (v === a || v === b) continue;
          const t = ((v.x - a.x) * dx + (v.y - a.y) * dy) / ll;
          if (t <= 1e-6 || t >= 1 - 1e-6) continue;
          const d = Math.abs((v.x - a.x) * dy - (v.y - a.y) * dx) / Math.sqrt(ll);
          if (d <= ON_EDGE_IN) between.push({ v, t });
        }
        between.sort((p, q) => p.t - q.t);
        const chain = [a, ...between.map((p) => p.v), b];
        const segs = [];
        for (let i = 0; i < chain.length - 1; i++) segs.push({ from: chain[i], to: chain[i + 1] });
        return segs;
      };

      const roomOut = [];
      for (const { r, vs } of rooms) {
        if (vs.length < 3) throw new Problem(`"${r.name || 'A room'}" is too small to save.`);
        const loop = [], sides = [];
        for (let i = 0; i < vs.length; i++) {
          const segs = splitSide(vs[i], vs[(i + 1) % vs.length]);
          const sideSegs = [];
          for (const s of segs) {
            const e = edgeFor(s.from, s.to);
            loop.push({ edge: e.id, reversed: e.v1 !== s.from.id });
            sideSegs.push({ e, from: s.from, to: s.to });
          }
          sides.push(sideSegs);
        }
        const rid = idFor(r.id, fid + ':room');
        // Same walls as before: keep the saved loop (start and direction).
        const old = prevRoom.get(rid);
        const sameWalls = old && old.loop.length === loop.length &&
          old.loop.every((s) => loop.some((n) => n.edge === s.edge && n.reversed === s.reversed));
        const room = { id: rid, floor: fid, name: (r.name || 'Room').slice(0, 80), loop: sameWalls ? old.loop : loop, outdoor: !!r.outdoor };
        out.rooms.push(room);
        roomOut.push({ r, room, sides });
      }
      // Wall kinds set per side, or per piece of a side (#34), in the
      // editor. Each wall takes the kind at its middle. Unchanged first,
      // then changed, so a piece the admin changed wins on a shared wall.
      const sideKind = (ro, i, pass) => {
        const b = ro.r.bdh || {};
        if (!Array.isArray(b.sides)) return;
        const frame = sideFrame(pf, ro.r, i);
        if (!frame) return;
        for (const s of ro.sides[i] || []) {
          const p = fpsParam(frame.fe, [ft((s.from.x + s.to.x) / 2), ft((s.from.y + s.to.y) / 2)]);
          const k = sideKindAt(b, i, p, false, frame);
          if (!k) continue;
          const changed = !Array.isArray(b.sidesWas) || sideKindAt(b, i, p, true, frame) !== k;
          if (changed === (pass === 1)) s.e.kind = k;
        }
      };
      for (const pass of [0, 1]) for (const ro of roomOut) ro.sides.forEach((_, i) => sideKind(ro, i, pass));
      const usedVerts = new Set();
      for (const e of edgeByPair.values()) { usedVerts.add(e.v1); usedVerts.add(e.v2); out.edges.push(e); }
      for (const v of verts) if (usedVerts.has(v.id)) out.vertices.push({ id: v.id, floor: fid, x: v.x, y: v.y });
      const vById = new Map(verts.map((v) => [v.id, v]));

      // 3. Openings: find the shared edge under the opening's centre.
      for (const op of pf.openings || []) {
        const ro = roomOut.find((x) => x.r.id === op.room);
        if (!ro) continue;
        const pts = fpsPoints(ro.r);
        const edges = fpsEdges(pts);
        const fe = (op.edge !== undefined && op.edge !== null) ? edges.find((e) => e.index === op.edge) : edges.find((e) => e.wall === op.wall);
        // BDH: an opening that can't be placed is refused, never dropped:
        // saving would lose a window (and the shade bound to it) silently.
        const roomName = ro.r.name || 'a room';
        if (!fe) throw new Problem(`A door or window in "${roomName}" is on a wall the room no longer has. Undo the last change, or delete the door or window and add it again.`);
        const w = Number(op.w) || 2.5;
        const c = fpsPointOn(fe, (Number(op.at) || 0) + w / 2);
        const cIn = [c[0] * IN, c[1] * IN];
        const side = ro.sides[fe.index] || [];
        let hit = null;
        // In inches against the walls just built, with the server's own
        // rule (plan/schema.py: a whole-inch offset on the wall, and up to
        // 1 in over either end): rounded feet never decide here (reviewer:
        // a b3 window 1 in past a 121 in wall was refused after reopening).
        for (const s of side) {
          const dx = s.to.x - s.from.x, dy = s.to.y - s.from.y, l = Math.hypot(dx, dy) || 1;
          const along = Math.round(((cIn[0] - s.from.x) * dx + (cIn[1] - s.from.y) * dy) / l);
          if (along >= 0 && along <= l) { hit = s; break; }
        }
        if (!hit) throw new Problem(`A door or window in "${roomName}" is no longer on its wall. Undo the last change, or move the door or window back onto the wall.`);
        const e = hit.e, v1 = vById.get(e.v1), v2 = vById.get(e.v2);
        const L = Math.hypot(v2.x - v1.x, v2.y - v1.y);
        const ux = (v2.x - v1.x) / L, uy = (v2.y - v1.y) / L;
        const offset = Math.max(0, Math.min(Math.round(L), Math.round((cIn[0] - v1.x) * ux + (cIn[1] - v1.y) * uy)));
        const width = Math.max(1, Math.round(w * IN));
        const overStart = offset - width / 2 < -1, overEnd = offset + width / 2 > L + 1;
        if (overStart || overEnd) {
          // "Another room" only when the corner it runs past is another
          // room's corner in the middle of this room's side.
          const own = (rooms.find((x) => x.r === ro.r) || { vs: [] }).vs;
          const shared = [overStart && v1, overEnd && v2].some((v) => v && !own.includes(v) && rooms.some((x) => x.r !== ro.r && x.vs.includes(v)));
          throw new Problem(shared
            ? `A door or window in "${roomName}" crosses a corner where another room meets the wall. Move it along the wall a little.`
            : `A door or window in "${roomName}" runs past the end of its wall. Make it narrower or move it along the wall.`);
        }
        const oid = idFor(op.id, fid + ':op');
        const old = prevOpening.get(oid);
        const kind = (op.bdh && op.bdh.kind && OPEN_TO_FPS[op.bdh.kind] === op.type) ? op.bdh.kind : openingKind(op.type);
        const o = { id: oid, edge: e.id, offset, width, kind, hinge: 'start', swing: 'left', opens_into: null, device: old ? old.device : null };
        // A shade bound in the opening panel (op.bdh.shade) is a device of
        // its own with no pin; null there means "unbound".
        if (op.bdh && 'shade' in op.bdh) {
          const sh = op.bdh.shade;
          if (!sh || !sh.entity_id) o.device = null;
          else if (sh.device && byDevice.has(sh.device) && byDevice.get(sh.device).kind === 'shade' &&
                   byDevice.get(sh.device).entity_id === sh.entity_id) {
            // One shade over two (or more) windows: one device. A window
            // whose copy of the shade's fields the admin changed wins over
            // an unchanged copy.
            const shared = byDevice.get(sh.device), was = prevDevice.get(sh.device) || {};
            for (const k of ['label', 'icon', 'counts_as', 'in_floor_off', 'hidden', 'in_more_controls']) {
              const v = k === 'label' ? String(sh.label || sh.entity_id).slice(0, 80) : sh[k];
              if (v !== undefined && v !== was[k] && shared[k] === was[k]) shared[k] = k === 'in_more_controls' ? !!v && !shared.hidden : v;
            }
            o.device = shared.id;
          } else {
            const did = sh.device && UUID_RE.test(sh.device) && !devicesSeen.has(sh.device) ? sh.device : uuidFrom(oid + ':shade');
            devicesSeen.add(did);
            const was = prevDevice.get(did) || {};
            const shadeDev = { id: did, entity_id: sh.entity_id, label: String(sh.label || sh.entity_id).slice(0, 80),
              icon: sh.icon === undefined ? (was.icon === undefined ? null : was.icon) : sh.icon,
              kind: 'shade', floor: homeFloor(sh.floor, was.floor, fid), counts_as: sh.counts_as === 'outside' ? 'outside' : 'inside', in_floor_off: !!sh.in_floor_off,
              hidden: !!sh.hidden, in_more_controls: !sh.hidden && !!sh.in_more_controls };
            out.devices.push(shadeDev);
            byDevice.set(did, shadeDev);   // a pin for the same shade joins it
            o.device = did;
          }
          // The shade's button moved off the window (#67): inches from the
          // window's middle, so it travels with the window.
          const sa = sh && Array.isArray(sh.at) ? sh.at.map((v) => Math.round((Number(v) || 0) * IN)) : null;
          if (o.device && sa && (sa[0] || sa[1])) o.shade_offset = { x: sa[0], y: sa[1] };
        } else if (old && old.shade_offset && o.device && o.device === old.device) {
          o.shade_offset = old.shade_offset;
        }
        if ((kind === 'window' || kind === 'opening') && old && old.kind === kind) {
          // Nothing in the editor sets these for a window: keep them as saved.
          o.hinge = old.hinge; o.swing = old.swing;
          o.opens_into = roomOut.some((x) => x.room.id === old.opens_into) ? old.opens_into : null;
        }
        if (kind !== 'window' && kind !== 'opening') {
          const inward = inwardOf(fe, pts);
          const intoRoom = (op.swing || 'in') !== 'out';
          const dir = intoRoom ? inward : [-inward[0], -inward[1]];
          // "left" of v1->v2 on screen is (uy, -ux).
          o.swing = dir[0] * uy + dir[1] * -ux > 0 ? 'left' : 'right';
          const s = fpsPointOn(fe, Number(op.at) || 0), en = fpsPointOn(fe, (Number(op.at) || 0) + w);
          const hp = (op.hinge || 'start') === 'end' ? en : s;
          const dv1 = Math.hypot(hp[0] * IN - v1.x, hp[1] * IN - v1.y), dv2 = Math.hypot(hp[0] * IN - v2.x, hp[1] * IN - v2.y);
          o.hinge = dv1 <= dv2 ? 'start' : 'end';
          if (intoRoom) o.opens_into = ro.room.id;
          else {
            const other = roomOut.find((x) => x !== ro && x.room.loop.some((s2) => s2.edge === e.id));
            o.opens_into = other ? other.room.id : null;
          }
        }
        out.openings.push(o);
      }

      // 4. Furniture and devices.
      for (const it of pf.items || []) {
        const key = it.kind + '.' + it.type;
        const props = it.props || {};
        const bdh = props.bdh || {};
        if (it.kind === 'furniture') {
          const mapped = FURN[it.type];
          if (!mapped) continue;
          const kind = bdh.kind && (FURN_BACK[bdh.kind] === it.type || FURN[it.type] === bdh.kind) ? bdh.kind : mapped;
          const w = Number(props.w) || 3, h = Number(props.h) || 3;
          out.furniture.push({ id: idFor(it.id, fid + ':furn'), floor: fid, kind,
            x: inch(it.at[0] + w / 2), y: inch(it.at[1] + h / 2), w: Math.max(1, inch(w)), h: Math.max(1, inch(h)),
            rotation: Math.round(((Number(props.rot) || 0) % 360 + 360) % 360), mirror: !!bdh.mirror });
          continue;
        }
        const kind = it.kind === 'fixture' ? 'light' : DEVICE_KIND[key];
        if (!kind) continue;
        const pin = { id: idFor(it.id, fid + ':pin'), device: null, floor: fid, x: inch(it.at[0]), y: inch(it.at[1]) };
        // A second pin for a device already seen (same entity): one device,
        // two pins.
        const again = bdh.device && byDevice.get(bdh.device);
        if (again && again.entity_id === (it.entity || null) && again.kind === kind) {
          pin.device = again.id;
          out.pins.push(pin);
          continue;
        }
        let did = bdh.device && UUID_RE.test(bdh.device) && !devicesSeen.has(bdh.device) ? bdh.device : null;
        for (let n = 0; !did || devicesSeen.has(did); n++) {
          // A pin with no device of its own: salted like any new id, so a
          // pin raw id reused in a later session can't take an earlier
          // session's device id (#33).
          did = UUID_RE.test(String(it.id)) && !n ? uuidFrom(fid + ':d:' + it.id) : salted(fid + ':d:' + it.id + (n ? ':' + n : ''));
        }
        devicesSeen.add(did);
        const old = prevDevice.get(did) || {};
        const room = roomOut.find((x) => inPoly(it.at, fpsPoints(x.r)));
        // A pin outside every room of a floor that has rooms is outdoors
        // too: a porch light past the front wall (#36).
        const outside = floor.kind === 'outside' || (room ? !!room.room.outdoor : roomOut.length > 0);
        const pick = (k, dflt) => (bdh[k] !== undefined ? bdh[k] : (old[k] !== undefined ? old[k] : dflt));
        let icon = pick('icon', null);
        if (icon && !ICON_NAMES.includes(icon)) icon = null;
        const shownIcon = icon || (it.entity && opts.guessIcon ? opts.guessIcon(it.entity) : null);
        const dev = {
          id: did, entity_id: it.entity || null, label: (it.name || old.label || 'Light').slice(0, 80),
          icon,
          kind: bdh.kind && bdh.kind === kind ? bdh.kind : kind,
          // The home floor travels with the pin (set when the device was
          // first placed, or loaded from the saved device), so it survives
          // deleting pins in any order within a session.
          floor: homeFloor(bdh.floor, old.floor, fid),
          counts_as: pick('counts_as', outside ? 'outside' : 'inside'),
          // Floor off follows what the light counts as, not the floor's
          // kind: a porch light past the walls of an indoor floor is outside
          // and stays out of Floor off (#36).
          in_floor_off: pick('in_floor_off', defaultInFloorOff(kind, shownIcon, pick('counts_as', outside ? 'outside' : 'inside') === 'outside' ? 'outside' : floor.kind)),
          hidden: pick('hidden', false),
          in_more_controls: pick('in_more_controls', false),
        };
        byDevice.set(did, dev);
        out.devices.push(dev);
        pin.device = did;
        out.pins.push(pin);
      }
    });

    // Devices with no pin and no window (More controls only, or hidden).
    // The editor keeps them in project.bdhLoose; an older session without
    // it carries them over from the previous document.
    const floorIds = new Set(out.floors.map((f) => f.id));
    const openingDevices = new Set(out.openings.map((o) => o.device).filter(Boolean));
    const wasOnOpening = new Set(prev.openings.map((o) => o.device).filter(Boolean));
    if (Array.isArray(project.bdhLoose)) {
      for (const d of project.bdhLoose) {
        if (!d || !UUID_RE.test(String(d.id)) || devicesSeen.has(d.id)) continue;
        const kind = DEVICE_KINDS.includes(d.kind) ? d.kind : 'light';
        const floor = homeFloor(d.floor, null, (out.floors[0] || {}).id);
        if (!floor) continue;
        let icon = d.icon == null ? null : d.icon;
        if (icon && !ICON_NAMES.includes(icon)) icon = null;
        out.devices.push({ id: d.id, entity_id: d.entity_id || null, label: String(d.label || d.entity_id || 'Device').slice(0, 80),
          icon, kind, floor, counts_as: d.counts_as === 'outside' ? 'outside' : 'inside',
          in_floor_off: !!d.in_floor_off, hidden: !!d.hidden, in_more_controls: !!d.in_more_controls && !d.hidden });
        devicesSeen.add(d.id);
      }
    }
    for (const d of prev.devices) {
      if (devicesSeen.has(d.id)) continue;
      if (Array.isArray(project.bdhLoose) && !openingDevices.has(d.id)) continue;   // the editor owns the loose list
      const pinned = prev.pins.some((p) => p.device === d.id);
      if (pinned && !openingDevices.has(d.id)) continue;   // its pin was deleted in the editor
      if (wasOnOpening.has(d.id) && !openingDevices.has(d.id)) continue;   // unbound from its window, or the window went
      if (d.floor && !floorIds.has(d.floor)) continue;
      out.devices.push(d);
      devicesSeen.add(d.id);
    }
    for (const o of out.openings) if (o.device && !devicesSeen.has(o.device)) o.device = null;
    // Floors in the same order as before keep their saved order numbers.
    const oldOrders = out.floors.map((f) => (prevFloor.get(f.id) || {}).order);
    if (oldOrders.every((n, i) => Number.isInteger(n) && (i === 0 || n > oldOrders[i - 1]))) {
      out.floors.forEach((f, i) => { f.order = oldOrders[i]; });
    }
    // Keep the saved order, so saving an unchanged plan writes the same
    // document; anything new goes after.
    for (const k of ['vertices', 'edges', 'rooms', 'openings', 'furniture', 'devices', 'pins']) {
      out[k] = orderLike(prev[k] || [], out[k]);
    }
    return out;
  }

  function orderLike(prevList, list) {
    const rank = new Map(prevList.map((x, i) => [x.id, i]));
    return list.map((x, i) => [x, rank.has(x.id) ? rank.get(x.id) : prevList.length + i])
      .sort((a, b) => a[1] - b[1]).map((p) => p[0]);
  }

  /* Floor off default (lead ruling): on for lights on an indoor floor; off
   * on an outside floor, for flood lights, and for anything not a light. */
  function defaultInFloorOff(kind, icon, floorKind) {
    return kind === 'light' && floorKind !== 'outside' && icon !== 'flood';
  }

  /* Split-side kinds (#34) are anchored to the room, not to the plan: each
   * piece in bdh.parts[i] is { from, to, kind, nb }, `from`/`to` measured
   * along side i from its start (`lo`, so moving the room moves them too)
   * and `nb` the id of the room across that stretch ('' for outside). A
   * stretch takes the kind of a piece stored against the same neighbour;
   * one whose neighbour has no stored piece (the rooms no longer meet the
   * way they did) is a plain wall. A kind is never carried over to a
   * stretch with a different neighbour, so moving rooms, together or one
   * at a time, can't put the hall's railing on the entry's opening. */
  function sideFrame(pf, r, i) {
    const fe = fpsEdges(fpsPoints(r))[i];
    if (!fe) return null;
    const pa = fpsParam(fe, fe.a), pb = fpsParam(fe, fe.b);
    const at = (t) => fpsParam(fe, [fe.a[0] + (fe.b[0] - fe.a[0]) * t, fe.a[1] + (fe.b[1] - fe.a[1]) * t]);
    const shared = pf ? sharedSides(pf, r, i).map((s) => {
      const p0 = at(Math.max(0, s.t0)), p1 = at(Math.min(1, s.t1));
      return { room: s.room, from: Math.min(p0, p1), to: Math.max(p0, p1) };
    }) : [];
    const nbAt = (p) => { const s = shared.find((x) => p >= x.from - 1e-6 && p <= x.to + 1e-6); return s ? String(s.room.id) : ''; };
    return { fe, lo: Math.min(pa, pb), hi: Math.max(pa, pb), shared, nbAt };
  }
  // The stored piece for a stretch: same neighbour, containing the spot
  // (or the nearest such piece: the neighbour slid along). null: none.
  function partFor(list, rel, nb) {
    const same = list.filter((q) => (q.nb || '') === nb);
    if (!same.length) return null;
    const hit = same.find((q) => rel >= q.from - 1e-6 && rel <= q.to + 1e-6);
    if (hit) return hit;
    const gap = (q) => (rel < q.from ? q.from - rel : rel - q.to);
    return same.slice().sort((a, b) => gap(a) - gap(b))[0];
  }
  // Pieces in plan measure ({from, to, kind}, as sidePieces gives them)
  // -> anchored pieces for bdh.parts.
  function anchorParts(frame, pieces) {
    return pieces.map((q) => ({ from: q.from - frame.lo, to: q.to - frame.lo, kind: q.kind,
      nb: frame.nbAt((q.from + q.to) / 2) }));
  }

  /* The boundary overrides for one FPS floor, rebuilt from each room's
   * bdh.sides and bdh.parts after the admin changes a side or moves a
   * room. */
  function sideBoundaries(pf) {
    const out = [];
    for (const r of pf.rooms || []) out.push(...roomBoundaries(r, pf));
    return out;
  }
  /* One room's overrides: a whole side, or each open or half piece of a
   * side split into pieces (bdh.parts, #34), where they are now. */
  function roomBoundaries(r, pf) {
    const out = [];
    const b = r.bdh || {};
    const sides = Array.isArray(b.sides) ? b.sides : [];
    sides.forEach((k, i) => {
      const parts = Array.isArray(b.parts) && k == null ? b.parts[i] : null;
      if (Array.isArray(parts) && parts.length) {
        for (const q of sidePieces(pf || { rooms: [r] }, r, i)) if (SIDE_TYPE[q.kind]) out.push({ room: r.id, edge: i, from: q.from, to: q.to, type: SIDE_TYPE[q.kind] });
      } else if (SIDE_TYPE[k]) out.push({ room: r.id, edge: i, type: SIDE_TYPE[k] });
    });
    return out;
  }
  /* The wall kind of side i at plan distance p along it (FPS's own measure,
   * fpsParam): its piece's kind when the side is in pieces, else the
   * side's. `was` reads what was loaded instead. `frame` is sideFrame()
   * for the side, which places the pieces; without it the side is taken
   * as having no neighbours. null: not known. */
  function sideKindAt(bdh, i, p, was, frame) {
    const b = bdh || {};
    const parts = was ? b.partsWas : b.parts, sides = was ? b.sidesWas : b.sides;
    const list = Array.isArray(parts) && Array.isArray(sides) && sides[i] == null ? parts[i] : null;
    if (Array.isArray(list)) {
      const lo = frame ? frame.lo : 0;
      const hit = partFor(list, p - lo, frame ? frame.nbAt(p) : '');
      if (!hit) return 'wall';
      return EDGE_KINDS.includes(hit.kind) ? hit.kind : null;
    }
    const k = Array.isArray(sides) ? sides[i] : null;
    return EDGE_KINDS.includes(k) ? k : null;
  }
  /* The pieces of side i of room r a kind can be set on (#34): cut where
   * each neighbour's shared stretch starts and ends, and where a stored
   * piece does if it still lies on its own neighbour's stretch. Each is
   * { from, to, len, kind, rooms } in FPS's measure, `rooms` the
   * neighbours across it (none: outside). */
  function sidePieces(pf, r, i) {
    const frame = sideFrame(pf, r, i);
    if (!frame) return [];
    const { lo, hi, shared } = frame;
    const cuts = [lo, hi];
    for (const s of shared) cuts.push(s.from, s.to);
    const parts = r.bdh && Array.isArray(r.bdh.parts) && Array.isArray(r.bdh.sides) && r.bdh.sides[i] == null ? r.bdh.parts[i] : null;
    if (Array.isArray(parts)) {
      for (const q of parts) {
        if (frame.nbAt(lo + (q.from + q.to) / 2) === (q.nb || '')) cuts.push(lo + q.from, lo + q.to);
      }
    }
    const xs = [...new Set(cuts.map((c) => Math.round(Math.max(lo, Math.min(hi, c)) * 1000) / 1000))].sort((a, b) => a - b);
    const out = [];
    for (let k = 0; k < xs.length - 1; k++) {
      const from = xs[k], to = xs[k + 1];
      if (to - from < 0.25) {   // slivers join the piece before
        if (out.length) out[out.length - 1].to = to;
        else if (k + 1 < xs.length - 1) xs[k + 1] = from;
        continue;
      }
      out.push({ from, to });
    }
    if (!out.length) out.push({ from: lo, to: hi });
    for (const q of out) {
      const mid = (q.from + q.to) / 2;
      q.len = q.to - q.from;
      q.kind = sideKindAt(r.bdh, i, mid, false, frame);
      q.rooms = shared.filter((s) => s.from <= mid + 1e-6 && s.to >= mid - 1e-6).map((s) => s.room);
    }
    return out;
  }
  /* Set the kind of side i of room r from `from` to `to` (FPS's measure),
   * and of the same stretch of every neighbour's side, which is the same
   * wall. A side whose pieces all match goes back to one kind. */
  function setSideKind(pf, r, i, from, to, kind) {
    const one = (room, idx, a, b) => {
      room.bdh = room.bdh || {};
      const n = fpsEdges(fpsPoints(room)).length;
      if (!Array.isArray(room.bdh.sides) || room.bdh.sides.length !== n) { room.bdh.sides = new Array(n).fill('wall'); room.bdh.parts = null; }
      const pieces = sidePieces(pf, room, idx);
      const kinds = pieces.map((q) => {
        const mid = (q.from + q.to) / 2;
        return mid >= a - 1e-6 && mid <= b + 1e-6 ? kind : (q.kind || 'wall');
      });
      if (!Array.isArray(room.bdh.parts) || room.bdh.parts.length !== n) room.bdh.parts = new Array(n).fill(null);
      if (kinds.every((k) => k === kinds[0])) { room.bdh.sides[idx] = kinds[0]; room.bdh.parts[idx] = null; }
      else {
        room.bdh.sides[idx] = null;
        room.bdh.parts[idx] = anchorParts(sideFrame(pf, room, idx), pieces.map((q, k) => ({ from: q.from, to: q.to, kind: kinds[k] })));
      }
    };
    one(r, i, from, to);
    const fe = fpsEdges(fpsPoints(r))[i];
    if (!fe) { pf.boundaries = sideBoundaries(pf); return; }
    const lo = Math.min(fpsParam(fe, fe.a), fpsParam(fe, fe.b)), hi = Math.max(fpsParam(fe, fe.a), fpsParam(fe, fe.b));
    from = Math.max(lo, from); to = Math.min(hi, to);
    const ptAt = (p) => (fe.diagonal ? fpsPointOn(fe, p) : fe.horizontal ? [p, fe.a[1]] : [fe.a[0], p]);
    for (const s of sharedSides(pf, r, i)) {
      const oe = fpsEdges(fpsPoints(s.room))[s.index];
      const p0 = fpsParam(oe, ptAt(from)), p1 = fpsParam(oe, ptAt(to));
      one(s.room, s.index, Math.min(p0, p1), Math.max(p0, p1));
    }
    pf.boundaries = sideBoundaries(pf);
  }
  /* The stretch of side `op.edge` of room r a door or window must fit in,
   * in op.at's measure: the side cut at every corner of any room on the
   * floor that lies on it (and the room's own mid-side corners), the same
   * cuts a save makes into walls. A save refuses an opening that crosses
   * one (#32), so its width is clamped to the stretch under its centre.
   * { lo, hi, len }, or null when the opening's side is unknown. */
  function openingSpan(pf, r, op) {
    const edges = fpsEdges(fpsPoints(r));
    const fe = Number.isInteger(op.edge) ? edges[op.edge] : edges.find((e) => e.wall === op.wall);
    if (!fe) return null;
    const pa = fpsParam(fe, fe.a), pb = fpsParam(fe, fe.b);
    const cuts = [Math.min(pa, pb), Math.max(pa, pb)];
    const onIt = (p) => { if (onSide(fe, p)) cuts.push(fpsParam(fe, p)); };
    // Every corner a save makes on the floor: each room's own corners and
    // the mid-side corners splitPoints resolves, the very points the save
    // splits walls at, so the clamp and the save can't disagree.
    for (const o of (pf && pf.rooms) || [r]) {
      if (o !== r) for (const p of fpsPoints(o)) onIt(p);
      for (const s of splitPoints(o)) onIt(s.p);
    }
    if (!(pf && pf.rooms || []).includes(r)) for (const s of splitPoints(r)) onIt(s.p);
    const xs = [...new Set(cuts.map((c) => Math.round(Math.max(cuts[0], Math.min(cuts[1], c)) * 10000) / 10000))].sort((a, b) => a - b);
    const mid = (Number(op.at) || 0) + (Number(op.w) || 2.5) / 2;
    let lo = xs[0], hi = xs[xs.length - 1];
    for (let k = 0; k < xs.length - 1; k++) if (mid >= xs[k] - 1e-6 && mid <= xs[k + 1] + 1e-6) { lo = xs[k]; hi = xs[k + 1]; break; }
    return { lo, hi, len: hi - lo };
  }
  /* After any edit: redraw every floor's wall kinds where the rooms are
   * now (a moved room takes its open and half walls with it). */
  function placeSideKinds(project) {
    for (const pf of (project && project.floors) || []) {
      if (!(pf.rooms || []).some((r) => r.bdh && Array.isArray(r.bdh.sides))) continue;
      const next = sideBoundaries(pf);
      if (JSON.stringify(next) !== JSON.stringify(pf.boundaries || [])) pf.boundaries = next;
    }
  }
  /* Rooms on the floor with a side lying along side i of room r (shared or
   * partly shared walls), as [{room, index}]. */
  function sharedSides(pf, r, i) {
    const fe = fpsEdges(fpsPoints(r))[i];
    const res = [];
    if (!fe) return res;
    for (const o of pf.rooms || []) {
      if (o === r) continue;
      fpsEdges(fpsPoints(o)).forEach((oe) => {
        const colinear = onLine(fe, oe.a) && onLine(fe, oe.b);
        if (!colinear) return;
        // overlapping, not just touching end to end
        const ta = projT(fe, oe.a), tb = projT(fe, oe.b);
        if (Math.min(Math.max(ta, tb), 1) - Math.max(Math.min(ta, tb), 0) > 1e-3) res.push({ room: o, index: oe.index, t0: Math.min(ta, tb), t1: Math.max(ta, tb) });
      });
    }
    return res;
  }
  /* One validator error in plain words. `path` is the server's JSON path
   * ("$.devices[3].entity_id"), `error` its message. Messages about the
   * document's shape mean an editor bug, not something the admin did, so
   * they get one plain line instead of schema words. */
  const PLAIN_THING = { floors: 'Floor', vertices: 'A corner', edges: 'A wall', rooms: 'Room', devices: 'Device',
    pins: 'A device pin', openings: 'A door or window', furniture: 'Furniture' };
  const PLAIN_FIELD = { entity_id: 'Home Assistant entity', loop: 'outline', edge: 'wall', media_id: 'photo',
    floor: 'floor', device: 'device', opens_into: 'opens into', name: 'name', label: 'name', icon: 'icon',
    kind: 'type', width: 'width', offset: 'position', x: 'position', y: 'position', w: 'width', h: 'depth',
    rotation: 'turn', counts_as: 'counts as', v1: 'corner', v2: 'corner' };
  const SHAPE_ERR = /UUID|known field|is required|must be (an object|a string|an integer|a number|true or false|a list|plain text|one of)|must not be empty|must be at most \d+ characters/;
  function plainError(path, error, doc) {
    const m = /^\$?\.?([a-z_]+)(?:\[(\d+)\])?(?:\.([a-z_0-9]+))?/.exec(path || '');
    const sec = m && m[1], idx = m && m[2] !== undefined ? Number(m[2]) : null, field = m && m[3];
    const o = sec && idx !== null && doc && Array.isArray(doc[sec]) ? doc[sec][idx] : null;
    let who = (o && (o.label || o.name)) || '';
    if (!who && o && sec === 'pins' && doc && Array.isArray(doc.devices)) {
      const d = doc.devices.find((x) => x.id === o.device);
      if (d && d.label) who = d.label + ' pin';
    }
    if (!who) who = (sec && PLAIN_THING[sec]) || 'The plan';
    if (error === 'must not be empty' && (field === 'name' || field === 'label')) return who + ' needs a name.';
    if (error && /characters$/.test(error) && (field === 'name' || field === 'label')) return who + '\u2019s name is too long.';
    if (!error || SHAPE_ERR.test(error)) return who + ': the editor sent something the hub didn\u2019t expect. Reload and try again.';
    error = error.replace(/\bedge [0-9a-f]{8}-[0-9a-f-]{27}\b/g, 'a wall');
    if (idx === null) return error.charAt(0).toUpperCase() + error.slice(1) + (/[.!?]$/.test(error) ? '' : '.');
    const f = field && PLAIN_FIELD[field];
    return who + (f ? ' (' + f + ')' : '') + ' ' + error + (/[.!?]$/.test(error) ? '' : '.');
  }
  // The room on the far side of an opening. A wall can be shared with
  // several rooms, each over part of it: pick the one at the opening's
  // centre, or none when the opening sits on an unshared part.
  function facingRoom(pf, r, op) {
    const edges = fpsEdges(fpsPoints(r));
    const fe = (op.edge !== undefined && op.edge !== null) ? edges.find((e) => e.index === op.edge) : edges.find((e) => e.wall === op.wall);
    if (!fe) return null;
    const sh = sharedSides(pf, r, fe.index);
    const c = fpsPointOn(fe, (Number(op.at) || 0) + (Number(op.w) || 2.5) / 2);
    const t = projT(fe, c);
    const hit = sh.find((s) => t >= s.t0 - 1e-3 && t <= s.t1 + 1e-3);
    return hit ? hit.room : null;
  }
  function projT(fe, p) {
    const dx = fe.b[0] - fe.a[0], dy = fe.b[1] - fe.a[1], ll = dx * dx + dy * dy || 1;
    return ((p[0] - fe.a[0]) * dx + (p[1] - fe.a[1]) * dy) / ll;
  }
  function onLine(fe, p) {
    const dx = fe.b[0] - fe.a[0], dy = fe.b[1] - fe.a[1], l = Math.hypot(dx, dy) || 1;
    return Math.abs((p[0] - fe.a[0]) * dy - (p[1] - fe.a[1]) * dx) / l <= ON_EDGE_IN / IN;
  }

  /* After an edit: a device listed in More controls whose last pin or
   * window went by a plain delete (Delete key, deleting a window or a room)
   * stays in More controls, as a loose entry. Taking a device off the plan
   * on purpose ("Remove from plan") skips this. `before` and `after` are FPS
   * projects; `after` is changed in place. Returns the ids kept. */
  function devicesIn(project) {
    const out = new Map();
    const floorIds = new Set((project.floors || []).map((f) => f.id));
    // The saved home floor when the item carries one; else the floor the
    // pin or window is on (a device placed in this session).
    const home = (b, f) => (b && b.floor && floorIds.has(b.floor) ? b.floor : f.id);
    for (const f of project.floors || []) {
      for (const it of f.items || []) {
        if (it.kind === 'furniture') continue;
        const b = (it.props && it.props.bdh) || {};
        const id = b.device || 'item:' + it.id;
        if (!out.has(id)) {
          out.set(id, { id, floor: home(b, f), entity_id: it.entity || null, label: it.name || it.entity || 'Device',
            kind: b.kind || (it.kind === 'fixture' ? 'light' : DEVICE_KIND[it.kind + '.' + it.type] || 'switch'), b });
        }
      }
      for (const op of f.openings || []) {
        const sh = op.bdh && op.bdh.shade;
        if (!sh || !sh.entity_id) continue;
        const id = sh.device || 'op:' + op.id;
        if (!out.has(id)) out.set(id, { id, floor: home(sh, f), entity_id: sh.entity_id, label: sh.label || sh.entity_id, kind: 'shade', b: sh });
      }
    }
    return out;
  }
  function keepMoreControls(before, after) {
    const was = devicesIn(before || {}), now = devicesIn(after || {});
    const loose = new Set((after.bdhLoose || []).map((l) => l.id));
    const kept = [];
    for (const [id, d] of was) {
      if (now.has(id) || loose.has(id) || !d.entity_id || !d.b.in_more_controls || d.b.hidden) continue;
      const lid = UUID_RE.test(id) ? id : salted('loose:' + id);
      if (loose.has(lid)) continue;
      after.bdhLoose = after.bdhLoose || [];
      after.bdhLoose.push({ id: lid, kind: d.kind, entity_id: d.entity_id, label: d.label,
        icon: d.b.icon == null ? null : d.b.icon, floor: d.floor, counts_as: d.b.counts_as === 'outside' ? 'outside' : 'inside',
        in_floor_off: !!d.b.in_floor_off, hidden: false, in_more_controls: true });
      loose.add(lid);
      kept.push(lid);
    }
    return kept;
  }

  /* ---------- outlines, checked as the server will ---------- */

  /* The server's polygon check (schema._polygon_ok), on whole inches:
   * 'duplicate', 'cross' or 'area' (in that order: a symmetric bow-tie
   * also sums to no area), or null. */
  function loopProblem(p) {
    const n = p.length;
    if (new Set(p.map((q) => q[0] + ',' + q[1])).size !== n) return 'duplicate';
    const orient = (a, b, c) => Math.sign((b[0] - a[0]) * (c[1] - a[1]) - (b[1] - a[1]) * (c[0] - a[0]));
    const onSeg = (a, b, c) => Math.min(a[0], b[0]) <= c[0] && c[0] <= Math.max(a[0], b[0]) && Math.min(a[1], b[1]) <= c[1] && c[1] <= Math.max(a[1], b[1]);
    const cross = (p1, p2, p3, p4) => {
      const o1 = orient(p1, p2, p3), o2 = orient(p1, p2, p4), o3 = orient(p3, p4, p1), o4 = orient(p3, p4, p2);
      if (o1 !== o2 && o3 !== o4) return true;
      return (o1 === 0 && onSeg(p1, p2, p3)) || (o2 === 0 && onSeg(p1, p2, p4)) || (o3 === 0 && onSeg(p3, p4, p1)) || (o4 === 0 && onSeg(p3, p4, p2));
    };
    for (let i = 0; i < n; i++) {
      for (let j = i + 1; j < n; j++) {
        if ((j + 1) % n === i || (i + 1) % n === j) continue;
        if (cross(p[i], p[(i + 1) % n], p[j], p[(j + 1) % n])) return 'cross';
      }
    }
    let area = 0;
    for (let i = 0; i < n; i++) area += p[i][0] * p[(i + 1) % n][1] - p[(i + 1) % n][0] * p[i][1];
    return area === 0 ? 'area' : null;
  }

  /* Every room's outline in a BDH document, walked like the server walks
   * it (the loop's edges, corner by corner), with what's wrong with it. */
  function roomLoops(doc) {
    const vs = new Map(doc.vertices.map((v) => [v.id, v]));
    const es = new Map(doc.edges.map((e) => [e.id, e]));
    return doc.rooms.map((r) => {
      const chain = r.loop.map((s) => { const e = es.get(s.edge); return e ? (s.reversed ? [e.v2, e.v1] : [e.v1, e.v2]) : null; });
      const ids = new Set(r.loop.map((s) => s.edge));
      const closed = chain.every((c, j) => c && vs.get(c[0]) && c[1] === (chain[(j + 1) % chain.length] || [])[0]);
      if (!closed || ids.size !== r.loop.length || chain.length < 3) return { id: r.id, floor: r.floor, points: null, problem: 'cross' };
      const points = chain.map((c) => [vs.get(c[0]).x, vs.get(c[0]).y]);
      return { id: r.id, floor: r.floor, points, problem: loopProblem(points) };
    });
  }

  /* Would `project` save with its room `roomId` (on `floorId`) as drawn?
   * Runs this adapter's own conversion (corners merged, rounded to the
   * inch, walls split) and the server's outline check on the result, so
   * the editor and the save can't disagree. null if it would; else
   * { kind: 'duplicate' | 'cross' | 'area', mine } or { message } for a
   * conversion that refused outright. */
  function checkRoom(project, prev, floorId, roomId) {
    let doc;
    try { doc = fromFps(project, prev, {}); } catch (e) {
      if (e instanceof Problem) return { message: e.message };
      throw e;
    }
    const rid = idFor(roomId, idFor(floorId, 'floor') + ':room');
    const bad = roomLoops(doc).filter((l) => l.problem);
    if (!bad.length) return null;
    const mine = bad.find((l) => l.id === rid);
    return { kind: (mine || bad[0]).problem, mine: !!mine };
  }

  return { toFps, fromFps, newId, isId: (s) => UUID_RE.test(String(s)), filterLibrary, filterBoundaries, OPEN_TO_FPS, uuidFrom, Problem, defaultInFloorOff, keepMoreControls,
    sideBoundaries, placeSideKinds, openingSpan, sharedSides, sidePieces, setSideKind, sideKindAt, facingRoom, plainError, fpsPoints, fpsEdges, EDGE_KINDS, ICON_NAMES, iconGuesser, ICON_FIXTURE, KIND_TYPE, DEVICE_KIND, FURN,
    loopProblem, roomLoops, checkRoom,
    _test: { dropCollinear, fpsEdges, signedArea, newSession: () => { SALT = randomSalt(); } } };
}());
