/* Round-trip tests for bdh-adapter.js (issue #22, durable ids).
 *
 * Run by test_plan.py, in node when it's installed and always in the
 * Selenium browser. Defines adapterTests(A, doc) -> list of failure
 * strings (empty when everything passes). `doc` is test_plan.Doc().build().
 */
function adapterTests(A, doc) {
  'use strict';
  const fails = [];
  const clone = (x) => JSON.parse(JSON.stringify(x));
  // The fixture's door swings into Living (swing "right" of b->c) but says
  // it opens into the Office; the adapter derives opens_into from the
  // swing, so start from the consistent version.
  doc = clone(doc);
  for (const o of doc.openings) if (o.kind === 'door') o.opens_into = doc.rooms[0].id;
  const canon = (x) => JSON.stringify(x, (k, v) => (v && typeof v === 'object' && !Array.isArray(v)
    ? Object.keys(v).sort().reduce((o, kk) => { o[kk] = v[kk]; return o; }, {}) : v));
  const check = (name, ok, detail) => { if (!ok) fails.push(name + (detail ? ': ' + detail : '')); };
  const save = (project, prev, opts) => A.fromFps(project, prev, opts);
  const firstDiff = (a, b) => {
    for (const k of Object.keys(a)) {
      if (canon(a[k]) !== canon(b[k])) {
        const la = a[k] || [], lb = b[k] || [];
        for (let i = 0; i < Math.max(la.length, lb.length); i++) {
          if (canon(la[i]) !== canon(lb[i])) return k + '[' + i + ']: ' + canon(la[i]) + ' vs ' + canon(lb[i]);
        }
        return k;
      }
    }
    return '';
  };
  const edgeByVerts = (d, a, b) => d.edges.find((e) => (e.v1 === a && e.v2 === b) || (e.v1 === b && e.v2 === a));
  const roomFps = (project, rid) => {
    for (const f of project.floors) for (const r of f.rooms) if (r.id === rid) return r;
    return null;
  };
  const V = {};
  for (const v of doc.vertices) V[v.x + ',' + v.y] = v.id;

  // 1. A no-op save writes the same document.
  let d1;
  try { d1 = save(A.toFps(clone(doc)), clone(doc)); } catch (e) { fails.push('no-op save threw: ' + e.message); return fails; }
  check('no-op save is identical', canon(d1) === canon(doc), firstDiff(d1, doc));
  const d2 = save(A.toFps(clone(d1)), clone(d1));
  check('second no-op save is identical', canon(d2) === canon(d1), firstDiff(d2, d1));

  // 2. Two pins for one device keep one device id.
  {
    const p = A.toFps(clone(doc));
    const items = p.floors[0].items;
    const lightId = doc.devices.find((d) => d.label === 'Light').id;
    const it = items.find((x) => x.props && x.props.bdh && x.props.bdh.device === lightId);
    items.push(Object.assign(clone(it), { id: 'second-pin', at: [it.at[0] + 3, it.at[1] + 1] }));
    const d = save(p, clone(doc));
    const devs = d.devices.filter((x) => x.entity_id === it.entity && x.label === 'Light');
    check('two pins: one device', devs.length === 1 && devs[0].id === lightId, JSON.stringify(devs.map((x) => x.id)));
    check('two pins: two pins on it', d.pins.filter((x) => x.device === lightId).length === 2);
    const again = save(A.toFps(clone(d)), clone(d));
    check('two pins survive another save', canon(again) === canon(d), firstDiff(again, d));
  }

  // 3. Moving a room corner keeps the edge ids and kinds, and the opening on
  //    a moved wall stays on it. Room A (Living) is 0..120 x 0..120 (inches);
  //    its west wall (e -> a) becomes a half wall, then the west side moves
  //    two feet further west.
  {
    const base = clone(doc);
    const west = edgeByVerts(base, V['0,120'], V['0,0']);
    const north = edgeByVerts(base, V['0,0'], V['120,0']);
    west.kind = 'half';
    const p = A.toFps(clone(base));
    const living = roomFps(p, doc.rooms[0].id);
    check('living is a rectangle in the editor', living && living.shape === 'rect');
    living.rect = [living.rect[0] - 2, living.rect[1], living.rect[2] + 2, living.rect[3]];
    const d = save(p, clone(base));
    const w2 = d.edges.find((e) => e.id === west.id);
    check('moved corner: west wall keeps its id', !!w2);
    check('moved corner: half wall stays half', w2 && w2.kind === 'half', w2 && w2.kind);
    check('moved corner: north wall keeps its id', d.edges.some((e) => e.id === north.id));
    const a2 = d.vertices.find((v) => v.id === V['0,0']);
    check('moved corner: corner keeps its id and moves', a2 && a2.x === -24 && a2.y === 0, JSON.stringify(a2));
    const win = d.openings.find((o) => o.kind === 'window');
    check('window stays on the moved wall', win && win.edge === north.id, win && win.edge);
    check('window stays where it was', win && win.offset === 84, win && win.offset);
    check('room keeps its id', d.rooms.some((r) => r.id === doc.rooms[0].id));

    // A new room whose corners land on the half wall splits it: every
    // piece is still a half wall.
    const p2 = A.toFps(clone(d));
    const fl = p2.floors[0];
    fl.rooms.push({ id: 'new-room', name: 'Closet', shape: 'rect', rect: [-6, 2.5, 4, 5], points: null,
      flooring: 'wood', master: null, ganged: false, outdoor: false, noLabel: false, shortcuts: [] });
    const d3 = save(p2, clone(d));
    const pieces = d3.edges.filter((e) => {
      const v1 = d3.vertices.find((v) => v.id === e.v1), v2 = d3.vertices.find((v) => v.id === e.v2);
      return v1.x === -24 && v2.x === -24 && Math.max(v1.y, v2.y) <= 120;
    });
    check('split wall: three pieces', pieces.length === 3, String(pieces.length));
    check('split wall: every piece is a half wall', pieces.every((e) => e.kind === 'half'),
      pieces.map((e) => e.kind).join(','));
  }

  // 4. Renaming a room keeps its id and walls.
  {
    const p = A.toFps(clone(doc));
    roomFps(p, doc.rooms[1].id).name = 'Den';
    const d = save(p, clone(doc));
    const r = d.rooms.find((x) => x.id === doc.rooms[1].id);
    check('renamed room keeps its id', r && r.name === 'Den');
    check('renamed room keeps its walls', r && canon(r.loop) === canon(doc.rooms[1].loop));
    const rest = clone(d); rest.rooms.find((x) => x.id === r.id).name = doc.rooms[1].name;
    check('renaming changes nothing else', canon(rest) === canon(doc), firstDiff(rest, doc));
  }

  // 5. Floor off defaults for a newly placed light (lead ruling).
  {
    const p = A.toFps(clone(doc));
    const fl = p.floors[0];
    const add = (id, entity, type) => fl.items.push({ id, kind: 'fixture', type: type || 'spot', at: [5, 5], room: null,
      entity, name: id, props: {} });
    add('n-ceiling', 'light.n_ceiling');
    add('n-flood', 'light.n_porch', 'flood');
    p.floors[1].bdh = { kind: 'outside' };
    p.floors[1].items.push({ id: 'n-deck', kind: 'fixture', type: 'spot', at: [5, 5], room: null, entity: 'light.n_deck',
      name: 'n-deck', props: {} });
    const guess = { 'light.n_ceiling': 'ceiling', 'light.n_porch': 'flood', 'light.n_deck': 'ceiling' };
    const d = save(p, clone(doc), { guessIcon: (e) => guess[e] || null });
    const by = (label) => d.devices.find((x) => x.label === label);
    check('indoor light defaults to floor off', by('n-ceiling') && by('n-ceiling').in_floor_off === true);
    check('flood light defaults to not floor off', by('n-flood') && by('n-flood').in_floor_off === false);
    check('outside-floor light defaults to not floor off', by('n-deck') && by('n-deck').in_floor_off === false);
    check('defaultInFloorOff: heaters never', A.defaultInFloorOff('heater', null, 'indoor') === false);
  }
  // 6. The floor's wall-screen marker survives a save, and removing it in
  //    the editor removes it.
  {
    const withWs = clone(doc);
    withWs.floors[0].wall_screen = { x: 24, y: 36 };
    const d = save(A.toFps(clone(withWs)), clone(withWs));
    check('wall screen kept', canon(d.floors[0].wall_screen) === canon({ x: 24, y: 36 }), canon(d.floors[0].wall_screen));
    const p = A.toFps(clone(withWs));
    p.floors[0].bdh.wall_screen = null;
    const gone = save(p, clone(withWs));
    check('wall screen removed', !gone.floors[0].wall_screen, canon(gone.floors[0].wall_screen));
  }
  return fails;
}
if (typeof module !== 'undefined') module.exports = adapterTests;
