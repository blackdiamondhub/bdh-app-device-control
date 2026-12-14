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
  // 7. Wall kinds per side. Office's west side is the shared part of
  //    Living's east side (b -> c). Opening it in Office opens just that
  //    piece; Living's own east side, unchanged, does not win it back.
  {
    const p = A.toFps(clone(doc));
    const office = roomFps(p, doc.rooms[1].id), living = roomFps(p, doc.rooms[0].id);
    check('sides: every side starts as wall', office.bdh.sides.every((k) => k === 'wall') && living.bdh.sides.every((k) => k === 'wall'),
      canon(office.bdh.sides) + canon(living.bdh.sides));
    check('sides: no boundary overrides for plain walls', p.floors[0].boundaries.length === 0, canon(p.floors[0].boundaries));
    const shared = A.sharedSides(p.floors[0], office, 3);
    check('sides: Office west is shared with Living', shared.length === 1 && shared[0].room === living, canon(shared.map((s) => s.index)));
    // Partly shared wall: the span says which part, so an opening on the
    // unshared part is not named as facing the other room.
    const ls = A.sharedSides(p.floors[0], living, 1);
    check('sides: shared span covers only the shared part', ls.length === 1 && ls[0].t1 - ls[0].t0 > 0.45 && ls[0].t1 - ls[0].t0 < 0.55,
      canon(ls.map((s) => [s.t0, s.t1])));
    check('facingRoom: opening on the shared part faces Office', A.facingRoom(p.floors[0], living, { edge: 1, at: 1, w: 2 }) === office);
    check('facingRoom: opening on the unshared part faces nobody', A.facingRoom(p.floors[0], living, { edge: 1, at: 7, w: 2 }) === null);
    // Validator errors read as plain words: the thing's own name, a field
    // word, never a JSON path or schema term.
    {
    const pd = { devices: [{ id: 'd1', label: 'Kitchen lights' }], pins: [{ device: 'd1' }], rooms: [{ name: 'Office' }] };
    const cases = [
      ['$.devices[0].entity_id', 'a shade can\'t be linked to light.*', 'Kitchen lights (Home Assistant entity) a shade can\'t be linked to light.*.'],
      ['$.pins[0].device', 'is not a device in this plan', 'Kitchen lights pin (device) is not a device in this plan.'],
      ['$.rooms[0].name', 'must not be empty', 'Office needs a name.'],
      ['$.rooms[0].loop', 'crosses itself or has no area', 'Office (outline) crosses itself or has no area.'],
      ['$.devices[0].id', 'must be a lower-case UUID', 'Kitchen lights: the editor sent something the hub didn\u2019t expect. Reload and try again.'],
      ['$.furniture[4].kind', 'must be one of sofa, bed', 'Furniture: the editor sent something the hub didn\u2019t expect. Reload and try again.'],
      ['$.rooms', 'edge 0b3c1f6e-1d2a-4c3b-9a8e-7f6d5c4b3a21 belongs to 3 rooms; at most 2 can share a wall', 'A wall belongs to 3 rooms; at most 2 can share a wall.'],
    ];
    for (const [path, err, want] of cases) {
      const got = A.plainError(path, err, pd);
      check('plainError ' + path, got === want, got);
      check('plainError no path in ' + path, !/\$|\[\d+\]|_id\b|UUID/.test(got.replace(/light\.\*/, '')), got);
    }
    }
    office.bdh.sides[3] = 'open';
    const d = save(p, clone(doc));
    const bc = d.edges.find((e) => e.id === edgeByVerts(doc, V['120,0'], V['120,60']).id);
    const cd = d.edges.find((e) => e.id === edgeByVerts(doc, V['120,60'], V['120,120']).id);
    check('sides: shared piece opens', bc && bc.kind === 'open', bc && bc.kind);
    check('sides: the rest of Living east stays wall', cd && cd.kind === 'wall', cd && cd.kind);
    const rest = clone(d); rest.edges.find((e) => e.id === bc.id).kind = 'wall';
    check('sides: nothing else changes', canon(rest) === canon(doc), firstDiff(rest, doc));
    const p2 = A.toFps(clone(d));
    const l2 = roomFps(p2, doc.rooms[0].id), o2 = roomFps(p2, doc.rooms[1].id);
    check('sides: Living east now mixed', l2.bdh.sides[1] === null, canon(l2.bdh.sides));
    check('sides: Office west reads open', o2.bdh.sides[3] === 'open', canon(o2.bdh.sides));
    const bnd = p2.floors[0].boundaries;
    check('sides: open side drawn as a threshold', bnd.some((b) => b.room === o2.id && b.edge === 3 && b.type === 'threshold' && b.from === undefined), canon(bnd));
    check('sides: mixed side drawn piecewise', bnd.some((b) => b.room === l2.id && b.edge === 1 && b.type === 'threshold' && b.from === 0 && b.to === 5), canon(bnd));
    check('sides: sideBoundaries rebuilds the same', canon(A.sideBoundaries(p2.floors[0])) === canon(bnd), canon(A.sideBoundaries(p2.floors[0])));
    // A half wall, both rooms changed together, round-trips.
    o2.bdh.sides[3] = 'half';
    const d3 = save(p2, clone(d));
    check('sides: half wall saved', d3.edges.find((e) => e.id === bc.id).kind === 'half');
    const d4 = save(A.toFps(clone(d3)), clone(d3));
    check('sides: no-op save after a side change is identical', canon(d4) === canon(d3), firstDiff(d4, d3));
  }
  // 8. Devices with no pin (More controls only) live in project.bdhLoose.
  {
    const p = A.toFps(clone(doc));
    const ids = p.bdhLoose.map((x) => x.id).sort();
    check('loose: More-controls and unplaced devices listed', canon(ids) === canon([doc.devices[2].id, doc.devices[3].id].sort()), canon(ids));
    check('loose: shade on its window is not loose', !ids.includes(doc.devices[4].id));
    // Removed from the list: the device goes.
    const p1 = A.toFps(clone(doc));
    p1.bdhLoose = p1.bdhLoose.filter((x) => x.label !== 'Nopin');
    const d1 = save(p1, clone(doc));
    check('loose: removed device is gone', !d1.devices.some((x) => x.label === 'Nopin'));
    check('loose: More device kept', d1.devices.some((x) => x.label === 'More' && x.in_more_controls));
    // Added to the list: a new More-controls device.
    const p2 = A.toFps(clone(doc));
    const nid = A.uuidFrom('test:new-more');
    p2.bdhLoose.push({ id: nid, entity_id: 'light.new_more', label: 'New', icon: 'bogus', kind: 'light', floor: doc.floors[0].id,
      counts_as: 'inside', in_floor_off: false, hidden: false, in_more_controls: true });
    const d2 = save(p2, clone(doc));
    const n = d2.devices.find((x) => x.id === nid);
    check('loose: new device added', n && n.in_more_controls && n.entity_id === 'light.new_more', canon(n));
    check('loose: unknown icon dropped', n && n.icon === null, n && n.icon);
    const again = save(A.toFps(clone(d2)), clone(d2));
    check('loose: survives another save', canon(again) === canon(d2), firstDiff(again, d2));
    // Placing a loose device: it gets a pin and keeps its id.
    const p3 = A.toFps(clone(doc));
    const more = p3.bdhLoose.find((x) => x.label === 'More');
    p3.bdhLoose = p3.bdhLoose.filter((x) => x !== more);
    p3.floors[0].items.push({ id: 'placed', kind: 'fixture', type: 'spot', at: [3, 3], room: null, entity: more.entity_id,
      name: more.label, props: { bdh: { device: more.id, kind: 'light', in_more_controls: true } } });
    const d3 = save(p3, clone(doc));
    check('loose: placed device keeps its id', d3.pins.some((x) => x.device === more.id) && d3.devices.filter((x) => x.id === more.id).length === 1);
  }
  // 9. Mirrored furniture round-trips; the board is open-ended; room names
  //    are plain.
  {
    const m = clone(doc); m.furniture[0].mirror = true;
    const p = A.toFps(clone(m));
    const sofa = p.floors[0].items.find((x) => x.kind === 'furniture');
    check('mirror: carried to the editor', sofa && sofa.props.bdh && sofa.props.bdh.mirror === true, canon(sofa && sofa.props));
    const d = save(p, clone(m));
    check('mirror: saved', d.furniture[0].mirror === true);
    check('labels: plain, no counts', p.chips && p.chips.style === 'plain' && p.chips.counts === false, canon(p.chips));
    const ext = p.floors[0].extent;
    check('extent: margin past the drawing', ext.w >= 20 + 30 && ext.h >= 10 + 30, canon(ext));
    check('rooms: plain floor fill', p.floors[0].rooms.every((r) => r.flooring === 'plain'), p.floors[0].rooms.map((r) => r.flooring).join());
  }
  // Variants of the fixture used below.
  const U = (s) => A.uuidFrom('adapter-test:' + s);
  const ea = edgeByVerts(doc, V['0,120'], V['0,0']);
  // Living's west side (e -> a) as two walls meeting at a corner in the
  // middle of the side, which no other room uses: a half wall and a wall.
  const mixedWall = (src, kinds) => {
    const m = clone(src);
    const mid = { id: U('mid'), floor: m.floors[0].id, x: 0, y: 60 };
    m.vertices.push(mid);
    const e1 = { id: U('em'), floor: m.floors[0].id, v1: V['0,120'], v2: mid.id, kind: (kinds || ['half'])[0] };
    const e2 = { id: U('ma'), floor: m.floors[0].id, v1: mid.id, v2: V['0,0'], kind: (kinds || ['half', 'wall'])[1] || 'wall' };
    m.edges = m.edges.filter((e) => e.id !== ea.id).concat([e1, e2]);
    const living = m.rooms[0];
    const i = living.loop.findIndex((s) => s.edge === ea.id);
    living.loop.splice(i, 1, { edge: e1.id, reversed: false }, { edge: e2.id, reversed: false });
    return m;
  };
  // A second window on Living's south wall under the same shade.
  const sharedShade = (src) => {
    const m = clone(src);
    const shade = m.devices.find((d) => d.kind === 'shade');
    const de = edgeByVerts(m, V['120,120'], V['0,120']);
    m.openings.push({ id: U('win2'), edge: de.id, offset: 60, width: 36, kind: 'window', hinge: 'start', swing: 'left',
      opens_into: null, device: shade.id });
    return m;
  };
  const noop = (name, src) => {
    let d;
    try { d = save(A.toFps(clone(src)), clone(src)); } catch (e) { fails.push(name + ' threw: ' + e.message); return null; }
    check(name + ': no-op save is identical', canon(d) === canon(src), firstDiff(d, src));
    return d;
  };
  // 10. A wall split in the middle of a side keeps its pieces and kinds
  //     (reviewer: a mixed wall lost its half-wall piece).
  {
    const m = mixedWall(doc);
    const d = noop('mixed wall', m);
    if (d) {
      check('mixed wall: half piece kept', d.edges.some((e) => e.id === U('em') && e.kind === 'half'));
      check('mixed wall: middle corner kept', d.vertices.some((v) => v.id === U('mid')));
      // Moving Living's west side keeps the split at the same fraction.
      const p = A.toFps(clone(m));
      const living = roomFps(p, doc.rooms[0].id);
      check('mixed wall: drawn piecewise', p.floors[0].boundaries.some((b) => b.room === living.id && b.type === 'wall_half' && b.from !== undefined),
        canon(p.floors[0].boundaries));
      living.rect = [living.rect[0] - 2, living.rect[1], living.rect[2] + 2, living.rect[3]];
      const moved = save(p, clone(m));
      const em = moved.edges.find((e) => e.id === U('em'));
      const mid = moved.vertices.find((v) => v.id === U('mid'));
      check('mixed wall: moved side keeps its half piece', em && em.kind === 'half', canon(em));
      check('mixed wall: split moves with the side', mid && mid.x === -24 && mid.y === 60, canon(mid));
      // Making the whole side one kind in the editor applies to both pieces.
      const p2 = A.toFps(clone(m));
      const l2 = roomFps(p2, doc.rooms[0].id);
      const west = A.fpsEdges(A.fpsPoints(l2)).findIndex((fe) => fe.a[0] === 0 && fe.b[0] === 0);
      check('mixed wall: side reads mixed', l2.bdh.sides[west] === null, canon(l2.bdh.sides));
      l2.bdh.sides[west] = 'open';
      const all = save(p2, clone(m));
      check('mixed wall: whole side set', ['em', 'ma'].every((k) => (all.edges.find((e) => e.id === U(k)) || {}).kind === 'open'));
    }
  }
  // 11. One shade over two windows stays one device (reviewer: it split
  //     into two).
  {
    const m = sharedShade(doc);
    const d = noop('shared shade', m);
    if (d) {
      const shades = d.devices.filter((x) => x.kind === 'shade');
      check('shared shade: one device', shades.length === 1, canon(shades.map((x) => x.id)));
      check('shared shade: both windows on it', d.openings.filter((o) => o.device === shades[0].id).length === 2);
      // Renaming it on the second window renames the one device.
      const p = A.toFps(clone(m));
      const ops = p.floors[0].openings.filter((o) => o.bdh && o.bdh.shade);
      ops[1].bdh.shade.label = 'Big shade';
      const r = save(p, clone(m));
      check('shared shade: edit on either window wins', r.devices.filter((x) => x.kind === 'shade').map((x) => x.label).join() === 'Big shade',
        r.devices.filter((x) => x.kind === 'shade').map((x) => x.label).join());
    }
  }
  // 12. Deleting the last pin or window of a More-controls device keeps it
  //     in More controls (reviewer: the generic delete dropped it).
  {
    const m = clone(doc);
    const light = m.devices.find((x) => x.label === 'Light');
    const shade = m.devices.find((x) => x.kind === 'shade');
    const heater = m.devices.find((x) => x.label === 'Heater');
    light.in_more_controls = true;
    shade.in_more_controls = true;
    const before = A.toFps(clone(m));
    const after = clone(before);
    const fl = after.floors[0];
    fl.items = fl.items.filter((it) => !(it.props && it.props.bdh && [light.id, heater.id, shade.id].includes(it.props.bdh.device)));
    fl.openings = fl.openings.filter((o) => !(o.bdh && o.bdh.shade));
    const kept = A.keepMoreControls(before, after);
    check('more: light and shade kept', canon(kept.sort()) === canon([light.id, shade.id].sort()), canon(kept));
    const d = save(after, clone(m));
    const l2 = d.devices.find((x) => x.id === light.id), s2 = d.devices.find((x) => x.id === shade.id);
    check('more: light still in More controls', l2 && l2.in_more_controls && !d.pins.some((p) => p.device === light.id), canon(l2));
    check('more: shade still in More controls', s2 && s2.in_more_controls && s2.kind === 'shade' && !d.openings.some((o) => o.device === shade.id), canon(s2));
    check('more: a device not in More controls goes', !d.devices.some((x) => x.id === heater.id));
    check('more: guests still reach them', store_guest(d).has(light.id) && store_guest(d).has(shade.id));
    check('more: nothing kept twice', A.keepMoreControls(before, after).length === 0);
  }
  // 14. Deleting a device's last pin when that pin is on another floor
  //     keeps the device's saved home floor (reviewer: it took the pin's
  //     floor, moving the light into the other floor's Floor off).
  {
    const m = clone(doc);
    const main = m.floors[0].id, upper = m.floors[1].id;
    const light = m.devices.find((x) => x.label === 'Light');
    light.in_more_controls = true;
    light.in_floor_off = true;
    for (const p of m.pins) if (p.device === light.id) p.floor = upper;
    const before = A.toFps(clone(m));
    const after = clone(before);
    for (const f of after.floors) f.items = f.items.filter((it) => !(it.props && it.props.bdh && it.props.bdh.device === light.id));
    A.keepMoreControls(before, after);
    const loose = (after.bdhLoose || []).find((l) => l.id === light.id);
    check('home floor: loose entry keeps the saved floor', loose && loose.floor === main, canon(loose));
    const d = save(after, clone(m));
    const l2 = d.devices.find((x) => x.id === light.id);
    check('home floor: device keeps the saved floor', l2 && l2.floor === main && l2.in_more_controls, canon(l2));
    // A device placed in this session (no saved floor) takes its pin's floor.
    const fresh = clone(before);
    const it = fresh.floors[1].items.find((x) => x.props && x.props.bdh && x.props.bdh.device === light.id);
    delete it.props.bdh.floor;
    const after2 = clone(fresh);
    for (const f of after2.floors) f.items = f.items.filter((x) => !(x.props && x.props.bdh && x.props.bdh.device === light.id));
    A.keepMoreControls(fresh, after2);
    const loose2 = (after2.bdhLoose || []).find((l) => l.id === light.id);
    check('home floor: unsaved device takes its pin floor', loose2 && loose2.floor === upper, canon(loose2));
  }
  // 15. The home floor holds within one session, whatever order the pins
  //     go in (reviewer: a light placed on the main floor and pinned again
  //     upstairs, autosaved, then both pins deleted, moved to the upper
  //     floor's Floor off). The editor stamps the home floor on every pin
  //     when the device is first placed (bdh-editor placing / addPin); here
  //     the project is never reloaded between saves, like the editor.
  {
    const perms = (xs) => (xs.length <= 1 ? [xs] : xs.flatMap((x, i) => perms(xs.slice(0, i).concat(xs.slice(i + 1))).map((p) => [x].concat(p))));
    const base = A.toFps(clone(doc));
    const main = base.floors[0].id, upper = base.floors[1].id;
    const tmpl = base.floors[0].items.find((x) => x.props && x.props.bdh && x.props.bdh.kind === 'light');
    const dev = '6f1d2c3b-4a5e-4f60-8a7b-9c0d1e2f3a4b';
    const pin = (id, at) => {
      const it = clone(tmpl);
      it.id = id; it.at = at; it.entity = 'light.fresh_lamp'; it.name = 'Fresh lamp';
      it.props.bdh = { device: dev, kind: 'light', icon: null, floor: main, counts_as: 'inside', in_floor_off: true,
        hidden: false, in_more_controls: true };
      return it;
    };
    const pins = [['p-main', 0], ['p-up-1', 1], ['p-up-2', 1]];
    for (const order of perms(pins.map((p) => p[0]))) {
      const name = 'home floor (' + order.join(' > ') + ')';
      let P = clone(base);
      pins.forEach(([id, fl], k) => P.floors[fl].items.push(pin(id, [tmpl.at[0] + k, tmpl.at[1]])));
      let saved = save(clone(P), clone(doc));   // autosave after placing
      let ok = true;
      for (const id of order) {
        const before = clone(P);
        for (const f of P.floors) f.items = f.items.filter((x) => x.id !== id);
        A.keepMoreControls(before, P);
        saved = save(clone(P), saved);          // autosave after each delete
        const d = saved.devices.find((x) => x.id === dev || x.entity_id === 'light.fresh_lamp');
        if (!d || d.floor !== main || !d.in_more_controls || !d.in_floor_off) {
          check(name + ' after deleting ' + id, false, canon(d)); ok = false; break;
        }
      }
      if (!ok) continue;
      const loose = (P.bdhLoose || []).filter((l) => l.entity_id === 'light.fresh_lamp');
      check(name + ': one loose entry on the home floor', loose.length === 1 && loose[0].floor === main, canon(loose));
    }
    // The admin changing the home floor on purpose (setDevice with a floor)
    // is the one way it moves.
    const P = clone(base);
    pins.forEach(([id, fl], k) => P.floors[fl].items.push(pin(id, [tmpl.at[0] + k, tmpl.at[1]])));
    for (const f of P.floors) for (const it of f.items) if (it.props && it.props.bdh && it.props.bdh.device === dev) it.props.bdh.floor = upper;
    const moved = save(P, clone(doc)).devices.find((x) => x.entity_id === 'light.fresh_lamp');
    check('home floor: an explicit change moves it', moved && moved.floor === upper, canon(moved));
  }
  // 16. New rooms, doors, windows, furniture and pins in a later session
  //     get ids of their own (#33). The editor's raw ids ('room_11', 'op1',
  //     'l1', 'f1') are unique only among what it holds; reopened objects
  //     come back as UUIDs, so the next session hands the same raw ids out
  //     again. Within one session the ids hold from save to save.
  {
    const allIds = (d) => [].concat(...['floors', 'vertices', 'edges', 'rooms', 'openings', 'furniture', 'devices', 'pins']
      .map((k) => (d[k] || []).map((x) => x.id)));
    const twice = (d) => { const seen = new Set(), out = []; for (const id of allIds(d)) { if (seen.has(id)) out.push(id); seen.add(id); } return out; };
    const addNew = (p, n) => {
      const f = p.floors[0];
      const x = 30 + n * 10;
      f.rooms.push({ id: 'room_11', name: 'Hall ' + n, shape: 'rect', rect: [x, 0, 8, 6], points: null, flooring: 'plain',
        flooringOptions: {}, outdoor: false });
      f.openings.push({ id: 'op1', type: 'door', room: 'room_11', wall: 's', edge: 2, at: x + 2, w: 2.75 });
      f.openings.push({ id: 'op2', type: 'window', room: 'room_11', wall: 'n', edge: 0, at: x + 2, w: 3 });
      f.items.push({ id: 'l1', kind: 'fixture', type: 'spot', at: [x + 4, 3], room: null, entity: 'light.hall_' + n, name: 'Hall ' + n, props: {} });
      f.items.push({ id: 'f1', kind: 'furniture', type: 'sofa', at: [x + 1, 1], room: null, props: { w: 3, h: 2, rot: 0 } });
    };
    const session = () => { if (A._test.newSession) A._test.newSession(); };
    session();
    const p1 = A.toFps(clone(doc));
    addNew(p1, 1);
    let s1;
    try { s1 = save(p1, clone(doc)); } catch (e) { fails.push('sessions: first save threw: ' + e.message); }
    if (s1) {
      check('sessions: first session has no id twice', !twice(s1).length, canon(twice(s1)));
      // The same session's next autosave keeps the new objects' ids.
      const again = save(p1, clone(s1));
      check('sessions: ids hold within a session', canon(again) === canon(s1), firstDiff(again, s1));
      session();   // close the editor and open it again
      const p2 = A.toFps(clone(s1));
      addNew(p2, 2);
      let s2;
      try { s2 = save(p2, clone(s1)); } catch (e) { fails.push('sessions: second save threw: ' + e.message); }
      if (s2) {
        check('sessions: second session has no id twice', !twice(s2).length, canon(twice(s2)));
        check('sessions: both halls saved', s2.rooms.filter((r) => /^Hall /.test(r.name)).length === 2, canon(s2.rooms.map((r) => r.name)));
        check('sessions: every door and window saved', s2.openings.length === doc.openings.length + 4, String(s2.openings.length));
        check('sessions: both lights saved as their own devices',
          new Set(s2.devices.filter((d) => /^light\.hall_/.test(d.entity_id)).map((d) => d.id)).size === 2);
      }
    }
  }
  // 17. Wall letters on an L-shaped room come from the room's inside, not
  //     its bounding box (#27): the top of the low arm is a north wall and
  //     the step up from it a west wall. Both windings agree.
  {
    const L = [[26, 35.5], [30.5, 35.5], [30.5, 31], [40, 31], [40, 42.5], [26, 42.5]];
    const want = ['n', 'w', 'n', 'e', 's', 'w'];
    const got = A.fpsEdges(L).map((e) => e.wall);
    check('L walls: lettered from inside', canon(got) === canon(want), canon(got));
    const rev = A.fpsEdges(L.slice().reverse()).map((e) => e.wall);
    const wantRev = want.slice().reverse();   // edge i of the reversed outline is edge n-2-i, reversed
    wantRev.push(wantRev.shift());
    check('L walls: same letters wound the other way', canon(rev) === canon(wantRev), canon(rev));
    // A door on the long south wall (edge 4) saves onto that wall.
    const m = { schema_version: 1, floors: [{ id: U('Lf'), name: 'L', order: 0, kind: 'indoor' }], vertices: [], edges: [], rooms: [],
      openings: [], furniture: [], devices: [], pins: [] };
    const p = A.toFps(m);
    p.floors[0].rooms.push({ id: 'entry', name: 'Entry', shape: 'poly', rect: null, points: L.map((q) => q.slice()), flooring: 'plain', outdoor: false });
    p.floors[0].openings.push({ id: 'op1', type: 'door', room: 'entry', wall: 's', edge: 4, at: 35.5, w: 2.75 });
    let d = null;
    try { d = save(p, clone(m)); } catch (e) { fails.push('L door threw: ' + e.message); }
    if (d) {
      const o = d.openings[0], e = d.edges.find((x) => x.id === o.edge);
      const ys = e ? [e.v1, e.v2].map((v) => d.vertices.find((x) => x.id === v).y) : [];
      check('L door: on the long south wall', ys.length === 2 && ys.every((y) => y === 42.5 * 12), canon(ys));
    }
  }
  // 18. A pin outside every room of a floor that has rooms counts as
  //     outside by default (#36); one inside an indoor room stays inside.
  {
    const m = { schema_version: 1, floors: [{ id: U('Of'), name: 'O', order: 0, kind: 'indoor' }], vertices: [], edges: [], rooms: [],
      openings: [], furniture: [], devices: [], pins: [] };
    const p = A.toFps(m);
    const f = p.floors[0];
    f.rooms.push({ id: 'liv', name: 'Living', shape: 'rect', rect: [0, 0, 10, 10], points: null, flooring: 'plain', outdoor: false });
    f.items.push({ id: 'l1', kind: 'fixture', type: 'spot', at: [5, 5], room: null, entity: 'light.in', name: 'In', props: {} });
    f.items.push({ id: 'l2', kind: 'fixture', type: 'spot', at: [5, -3], room: null, entity: 'light.porch', name: 'Porch', props: {} });
    let d = null;
    try { d = save(p, clone(m)); } catch (e) { fails.push('outside pin threw: ' + e.message); }
    if (d) {
      const ca = (eid) => (d.devices.find((x) => x.entity_id === eid) || {}).counts_as;
      check('outside pin: past the walls counts as outside', ca('light.porch') === 'outside', String(ca('light.porch')));
      check('outside pin: in an indoor room counts as inside', ca('light.in') === 'inside', String(ca('light.in')));
      // Reviewer: Floor off followed the floor's kind, so the porch light
      // was labelled Outside and still turned off with the floor.
      const off = (eid) => (d.devices.find((x) => x.entity_id === eid) || {}).in_floor_off;
      check('outside pin: not in Floor off', off('light.porch') === false, String(off('light.porch')));
      check('outside pin: an indoor light is in Floor off', off('light.in') === true, String(off('light.in')));
    }
  }
  // 19. A fireplace is its own type at its own size, not FPS's round fire
  //     pit (#35), both ways.
  {
    const lib = A.filterLibrary({ types: { 'furniture.fire_pit': { label: 'Fire pit', kind: 'furniture', category: 'furniture',
      render: { shape: 'fire_pit' }, defaults: { w: 4, h: 4, rot: 0 } } }, categories: [] });
    const t = lib.types['furniture.fireplace'];
    check('fireplace: in the library', !!t);
    if (t) {
      check('fireplace: drawn as a fireplace', t.render.shape === 'fireplace', canon(t.render));
      check('fireplace: 5 x 1.5 ft by default', t.defaults.w === 5 && t.defaults.h === 1.5, canon(t.defaults));
    }
    const m = { schema_version: 1, floors: [{ id: U('Ff'), name: 'F', order: 0, kind: 'indoor' }], vertices: [], edges: [], rooms: [],
      openings: [], furniture: [], devices: [], pins: [] };
    const p = A.toFps(m);
    p.floors[0].items.push({ id: 'f1', kind: 'furniture', type: 'fireplace', at: [2, 2], room: null, props: { w: 5, h: 1.5, rot: 90 } });
    let d = null;
    try { d = save(p, clone(m)); } catch (e) { fails.push('fireplace threw: ' + e.message); }
    const fu = d && d.furniture[0];
    check('fireplace: saves as a fireplace at its size', !!fu && fu.kind === 'fireplace' && fu.w === 60 && fu.h === 18 && fu.rotation === 90, canon(fu));
    if (fu) {
      const back = A.toFps(d).floors[0].items.find((it) => it.kind === 'furniture');
      check('fireplace: opens as a fireplace', !!back && back.type === 'fireplace' && back.props.w === 5 && back.props.h === 1.5, canon(back));
    }
  }
  // 20. New doors and windows start at real sizes in whole inches (#32),
  //     and a width set in inches saves as exactly that many inches.
  {
    const ow = (k, w) => ({ props: { w, h: 6.75 } });
    const b = A.filterBoundaries({ openingTypes: { door: ow('door', 2.75), door_double: ow('d', 5.5), door_sliding: ow('s', 5), window: ow('w', 3), opening: ow('o', 5) } });
    const inches = (k) => b.openingTypes[k] && Math.round(b.openingTypes[k].props.w * 12 * 1000) / 1000;
    check('widths: a new door is 32 in', inches('door') === 32, String(inches('door')));
    check('widths: a new window is 36 in', inches('window') === 36, String(inches('window')));
    for (const k of Object.keys(b.openingTypes)) check('widths: ' + k + ' starts at whole inches', Number.isInteger(inches(k)), String(inches(k)));
    check('widths: the other props are kept', b.openingTypes.door.props.h === 6.75, canon(b.openingTypes.door.props));
    const p = A.toFps(clone(doc));
    const f = p.floors[0];
    f.rooms.push({ id: 'room_w', name: 'Widths', shape: 'rect', rect: [80, 0, 10, 8], points: null, flooring: 'plain', flooringOptions: {}, outdoor: false });
    f.openings.push({ id: 'opw', type: 'door', room: 'room_w', wall: 's', edge: 2, at: 82, w: 32 / 12 });
    let d = null;
    try { d = save(p, clone(doc)); } catch (e) { fails.push('widths: save threw: ' + e.message); }
    const oldIds = new Set(doc.openings.map((x) => x.id));
    const o = d && d.openings.find((x) => !oldIds.has(x.id));
    check('widths: a 2 ft 8 in door saves as 32 in', !!o && o.width === 32, canon(o));
  }
  // 21. A side shared with two rooms is in two pieces, each its own kind
  //     (#34): the hall is open to the entry and has a railing (half wall)
  //     above the stairs. Both stick after saving and reopening.
  {
    const m = { schema_version: 1, floors: [{ id: U('Fs'), name: 'F', order: 0, kind: 'indoor' }], vertices: [], edges: [], rooms: [],
      openings: [], furniture: [], devices: [], pins: [] };
    const p = A.toFps(m);
    const pf = p.floors[0];
    const rect = (id, name, x, y, w, hh) => ({ id, name, shape: 'rect', rect: [x, y, w, hh], points: null, flooring: 'plain', flooringOptions: {}, outdoor: false });
    const hall = rect('room_h', 'Hall', 30.5, 31, 25, 4.5), entry = rect('room_e', 'Entry', 26, 35.5, 14, 7), stairs = rect('room_s', 'Stairs', 40, 35.5, 15.5, 7);
    pf.rooms.push(hall, entry, stairs);
    const sideOf = (r, w) => A.fpsEdges(A.fpsPoints(r)).find((e) => e.wall === w).index;
    const hs = sideOf(hall, 's'), es = sideOf(entry, 'n'), ss = sideOf(stairs, 'n');
    const hp = A.sidePieces(pf, hall, hs);
    check('split sides: the hall\'s south side is in two pieces', hp.length === 2 &&
      hp.map((q) => q.rooms.map((r) => r.name).join()).join('|') === 'Entry|Stairs', canon(hp.map((q) => [q.from, q.to, q.rooms.map((r) => r.name)])));
    const ep = A.sidePieces(pf, entry, es);
    check('split sides: the entry\'s north side is outside, then the hall', ep.length === 2 && !ep[0].rooms.length && ep[1].rooms[0] === hall,
      canon(ep.map((q) => [q.from, q.to])));
    // The order of the report: hall all open, then the stairs' railing, then
    // the entry's stretch open again.
    A.setSideKind(pf, hall, hs, -Infinity, Infinity, 'open');
    A.setSideKind(pf, stairs, ss, -Infinity, Infinity, 'half');
    const eHall = A.sidePieces(pf, entry, es).find((q) => q.rooms.length);
    A.setSideKind(pf, entry, es, eHall.from, eHall.to, 'open');
    check('split sides: the hall reads open then half', canon(A.sidePieces(pf, hall, hs).map((q) => q.kind)) === canon(['open', 'half']),
      canon(hall.bdh));
    check('split sides: the entry\'s outside stretch stays a wall', A.sidePieces(pf, entry, es)[0].kind === 'wall', canon(entry.bdh));
    check('split sides: drawn as two pieces', pf.boundaries.some((b) => b.room === 'room_h' && b.from === 30.5 && b.to === 40 && b.type === 'threshold') &&
      pf.boundaries.some((b) => b.room === 'room_h' && b.from === 40 && b.to === 55.5 && b.type === 'wall_half'), canon(pf.boundaries));
    let d = null;
    try { d = save(p, clone(m)); } catch (e) { fails.push('split sides: save threw: ' + e.message); }
    if (d) {
      const vx = new Map(d.vertices.map((v) => [v.id, v]));
      const at = (x0, x1, y) => d.edges.find((e) => { const a = vx.get(e.v1), b = vx.get(e.v2);
        return a.y === y && b.y === y && Math.min(a.x, b.x) === x0 && Math.max(a.x, b.x) === x1; });
      const k = (x0, x1) => { const e = at(x0 * 12, x1 * 12, 426); return e ? e.kind : 'missing'; };
      check('split sides: hall-entry saved open', k(30.5, 40) === 'open', k(30.5, 40));
      check('split sides: hall-stairs saved half', k(40, 55.5) === 'half', k(40, 55.5));
      check('split sides: entry\'s outside stretch saved a wall', k(26, 30.5) === 'wall', k(26, 30.5));
      // Reopen: the pieces come back, and an untouched save changes nothing.
      if (A._test.newSession) A._test.newSession();
      const p2 = A.toFps(clone(d));
      const h2 = p2.floors[0].rooms.find((r) => r.name === 'Hall');
      check('split sides: reopened pieces', canon(A.sidePieces(p2.floors[0], h2, sideOf(h2, 's')).map((q) => q.kind)) === canon(['open', 'half']),
        canon(h2.bdh));
      const again = save(p2, clone(d));
      check('split sides: a reopened save is unchanged', canon(again) === canon(d), firstDiff(again, d));
      // Pick one kind for the whole side again: the pieces go.
      A.setSideKind(p2.floors[0], h2, sideOf(h2, 's'), -Infinity, Infinity, 'wall');
      check('split sides: one kind again', h2.bdh.sides[sideOf(h2, 's')] === 'wall' && !h2.bdh.parts[sideOf(h2, 's')], canon(h2.bdh));
    }
  }
  // 22. A new floor gets an identity of its own (reviewer on #33): never
  //     one made from its name or place, which a floor deleted and added
  //     again in the same page, or in a later session, would repeat.
  {
    const ids = new Set();
    for (let i = 0; i < 200; i++) ids.add(A.newId());
    check('new ids: all different', ids.size === 200, String(ids.size));
    check('new ids: valid UUIDs', [...ids].every((x) => A.isId(x)), [...ids].find((x) => !A.isId(x)));
    check('new ids: not a name-made id', !A.isId('floor_2') && !ids.has(A.uuidFrom('floor_2')));
  }
  // 23. Split-side kinds move with the rooms (reviewer on #34): the hall,
  //     entry and stairs moved together keep open to the entry and a
  //     railing above the stairs on the same stretches; a room that moves
  //     away takes its stretch's kind with it, and a kind never lands on a
  //     stretch facing another neighbour.
  {
    const m = { schema_version: 1, floors: [{ id: U('Fm'), name: 'F', order: 0, kind: 'indoor' }], vertices: [], edges: [], rooms: [],
      openings: [], furniture: [], devices: [], pins: [] };
    const p = A.toFps(m);
    const pf = p.floors[0];
    const rect = (id, name, x, y, w, hh) => ({ id, name, shape: 'rect', rect: [x, y, w, hh], points: null, flooring: 'plain', flooringOptions: {}, outdoor: false });
    const hall = rect('room_h', 'Hall', 30.5, 31, 25, 4.5), entry = rect('room_e', 'Entry', 26, 35.5, 14, 7), stairs = rect('room_s', 'Stairs', 40, 35.5, 15.5, 7);
    pf.rooms.push(hall, entry, stairs);
    const sideOf = (r, w) => A.fpsEdges(A.fpsPoints(r)).find((e) => e.wall === w).index;
    const hs = sideOf(hall, 's'), es = sideOf(entry, 'n');
    const hOpen = A.sidePieces(pf, hall, hs).find((q) => q.rooms[0] === entry);
    A.setSideKind(pf, hall, hs, hOpen.from, hOpen.to, 'open');
    const hHalf = A.sidePieces(pf, hall, hs).find((q) => q.rooms[0] === stairs);
    A.setSideKind(pf, hall, hs, hHalf.from, hHalf.to, 'half');
    const kinds = (f, r, i) => A.sidePieces(f, r, i).map((q) => q.kind + '@' + q.from + '-' + q.to + ':' + q.rooms.map((x) => x.name).join());
    check('moved sides: set', canon(kinds(pf, hall, hs)) === canon(['open@30.5-40:Entry', 'half@40-55.5:Stairs']), canon(kinds(pf, hall, hs)));
    for (const r of [hall, entry, stairs]) r.rect[0] += 10;
    A.placeSideKinds(p);
    check('moved sides: the hall keeps its kinds', canon(kinds(pf, hall, hs)) === canon(['open@40.5-50:Entry', 'half@50-65.5:Stairs']), canon(kinds(pf, hall, hs)));
    check('moved sides: the entry\'s outside stretch stays a wall', canon(kinds(pf, entry, es)) === canon(['wall@36-40.5:', 'open@40.5-50:Hall']), canon(kinds(pf, entry, es)));
    check('moved sides: drawn where the rooms are', pf.boundaries.some((b) => b.room === 'room_h' && b.from === 40.5 && b.to === 50 && b.type === 'threshold') &&
      pf.boundaries.some((b) => b.room === 'room_h' && b.from === 50 && b.to === 65.5 && b.type === 'wall_half') &&
      !pf.boundaries.some((b) => b.room === 'room_h' && b.from === 30.5), canon(pf.boundaries));
    const savedKinds = (d, y) => {
      const vx = new Map(d.vertices.map((v) => [v.id, v]));
      const out = {};
      for (const e of d.edges) {
        const a = vx.get(e.v1), b = vx.get(e.v2);
        if (a.y !== y * 12 || b.y !== y * 12) continue;
        const k = Math.min(a.x, b.x) / 12 + '-' + Math.max(a.x, b.x) / 12;
        out[k] = (out[k] || []).concat(e.kind);
      }
      return out;
    };
    let d = null;
    try { d = save(p, clone(m)); } catch (e) { fails.push('moved sides: save threw: ' + e.message); }
    if (d) {
      const k = savedKinds(d, 35.5);
      const all = (s, kind) => Array.isArray(k[s]) && k[s].length > 0 && k[s].every((x) => x === kind);
      check('moved sides: saved on the right stretches', Object.keys(k).length === 3 && all('36-40.5', 'wall') && all('40.5-50', 'open') && all('50-65.5', 'half'), canon(k));
    }
    // Reopened and moved again, then the stairs move away on their own: the
    // hall's stretch over where they were is a plain outside wall, not a
    // railing carried over, and the entry's opening stays put.
    if (d) {
      if (A._test.newSession) A._test.newSession();
      const p2 = A.toFps(clone(d));
      const f2 = p2.floors[0];
      const h2 = f2.rooms.find((r) => r.name === 'Hall'), e2 = f2.rooms.find((r) => r.name === 'Entry'), s2 = f2.rooms.find((r) => r.name === 'Stairs');
      for (const r of [h2, e2, s2]) r.rect[1] -= 5;
      A.placeSideKinds(p2);
      const hs2 = sideOf(h2, 's');
      check('moved sides: reopened and moved again', canon(kinds(f2, h2, hs2)) === canon(['open@40.5-50:Entry', 'half@50-65.5:Stairs']), canon(kinds(f2, h2, hs2)));
      s2.rect[1] += 20;
      A.placeSideKinds(p2);
      check('moved sides: the stairs moved away', canon(kinds(f2, h2, hs2)) === canon(['open@40.5-50:Entry', 'wall@50-65.5:']), canon(kinds(f2, h2, hs2)));
      let d2 = null;
      try { d2 = save(p2, clone(d)); } catch (e) { fails.push('moved sides: second save threw: ' + e.message); }
      if (d2) {
        const k = savedKinds(d2, 30.5);
        check('moved sides: saved after the stairs moved', k['40.5-50'] && k['40.5-50'].every((x) => x === 'open') && canon(k['50-65.5']) === canon(['wall'])
          && canon(k['36-40.5']) === canon(['wall']), canon(k));
      }
    }
  }
  // 24. A door's width is held to its stretch of a side (reviewer on #32):
  //     where the side meets another room's corner a save makes two walls,
  //     and a door must fit on one.
  {
    const m = { schema_version: 1, floors: [{ id: U('Fw'), name: 'F', order: 0, kind: 'indoor' }], vertices: [], edges: [], rooms: [],
      openings: [], furniture: [], devices: [], pins: [] };
    const pf = A.toFps(m).floors[0];
    const rect = (id, name, x, y, w, hh) => ({ id, name, shape: 'rect', rect: [x, y, w, hh], points: null, flooring: 'plain', flooringOptions: {}, outdoor: false });
    const hall = rect('room_h', 'Hall', 30.5, 31, 25, 4.5), entry = rect('room_e', 'Entry', 26, 35.5, 14, 7), stairs = rect('room_s', 'Stairs', 40, 35.5, 15.5, 7);
    pf.rooms.push(hall, entry, stairs);
    const sideOf = (r, w) => A.fpsEdges(A.fpsPoints(r)).find((e) => e.wall === w).index;
    const span = (r, w, at) => canon(A.openingSpan(pf, r, { edge: sideOf(r, w), at, w: 32 / 12 }));
    check('door span: the hall\'s stretch with the entry', span(hall, 's', 37) === canon({ lo: 30.5, hi: 40, len: 9.5 }), span(hall, 's', 37));
    check('door span: the hall\'s stretch with the stairs', span(hall, 's', 45) === canon({ lo: 40, hi: 55.5, len: 15.5 }), span(hall, 's', 45));
    check('door span: the entry\'s outside stretch', span(entry, 'n', 27) === canon({ lo: 26, hi: 30.5, len: 4.5 }), span(entry, 'n', 27));
    check('door span: a side with no corners on it', span(entry, 's', 30) === canon({ lo: 26, hi: 40, len: 14 }), span(entry, 's', 30));
  }
  // 25. A reopened plan moved as a group keeps working (reviewer on #34):
  //     the hall, entry and stairs saved with a door near the join, then
  //     reopened and moved 2 ft along the shared wall. The cut at the join
  //     moves with the rooms; a cut left at the old join split the door in
  //     two and every later save was refused.
  {
    const m = { schema_version: 1, floors: [{ id: U('Fg'), name: 'F', order: 0, kind: 'indoor' }], vertices: [], edges: [], rooms: [],
      openings: [], furniture: [], devices: [], pins: [] };
    const p = A.toFps(m);
    const pf = p.floors[0];
    const rect = (id, name, x, y, w, hh) => ({ id, name, shape: 'rect', rect: [x, y, w, hh], points: null, flooring: 'plain', flooringOptions: {}, outdoor: false });
    const hall = rect('room_h', 'Hall', 30.5, 31, 25, 4.5), entry = rect('room_e', 'Entry', 26, 35.5, 14, 7), stairs = rect('room_s', 'Stairs', 40, 35.5, 15.5, 7);
    pf.rooms.push(hall, entry, stairs);
    const sideOf = (r, w) => A.fpsEdges(A.fpsPoints(r)).find((e) => e.wall === w).index;
    pf.openings.push({ id: 'op_join', type: 'door', room: 'room_h', wall: 's', edge: sideOf(hall, 's'), at: 37, w: 2.5 });
    const xsOn = (d, y) => { const vx = new Map(d.vertices.map((v) => [v.id, v])); const xs = new Set();
      for (const e of d.edges) { const a = vx.get(e.v1), b = vx.get(e.v2); if (a.y === y * 12 && b.y === y * 12) { xs.add(a.x / 12); xs.add(b.x / 12); } }
      return [...xs].sort((a, b) => a - b); };
    let d = null;
    try { d = save(p, clone(m)); } catch (e) { fails.push('group move: first save threw: ' + e.message); }
    if (d) {
      if (A._test.newSession) A._test.newSession();
      const p2 = A.toFps(clone(d));
      const f2 = p2.floors[0];
      for (const r of f2.rooms) r.rect[0] += 2;
      for (const o of f2.openings) o.at += 2;
      A.placeSideKinds(p2);
      let d2 = null;
      try { d2 = save(p2, clone(d)); } catch (e) { fails.push('group move: save after the move threw: ' + e.message); }
      if (d2) {
        check('group move: the join moved with the rooms', canon(xsOn(d2, 35.5)) === canon([28, 32.5, 42, 57.5]), canon(xsOn(d2, 35.5)));
        const o = d2.openings[0], e = o && d2.edges.find((x) => x.id === o.edge);
        const vx = new Map(d2.vertices.map((v) => [v.id, v]));
        check('group move: the door is on the hall-entry wall', !!e && Math.min(vx.get(e.v1).x, vx.get(e.v2).x) === 32.5 * 12 &&
          Math.max(vx.get(e.v1).x, vx.get(e.v2).x) === 42 * 12, canon(e));
        // A later, unrelated edit still saves.
        if (A._test.newSession) A._test.newSession();
        const p3 = A.toFps(clone(d2));
        p3.floors[0].rooms.find((r) => r.name === 'Hall').name = 'Upper hall';
        try { save(p3, clone(d2)); } catch (e2) { fails.push('group move: a later rename threw: ' + e2.message); }
      }
      // Same move without a fresh reopen in between: the reopened project
      // itself, moved a second time, then renamed.
      for (const r of f2.rooms) r.rect[0] += 2;
      for (const o of f2.openings) o.at += 2;
      f2.rooms.find((r) => r.name === 'Hall').name = 'Hall 2';
      try { save(p2, clone(d)); } catch (e) { fails.push('group move: a second move and rename threw: ' + e.message); }
    }
  }
  // 26. The width the editor allows is the width a save accepts (reviewer
  //     on #32): one resolver for both, also for a cut in the middle of a
  //     side after its room moved across that side.
  {
    const m = { schema_version: 1, floors: [{ id: U('Fx'), name: 'F', order: 0, kind: 'indoor' }], vertices: [], edges: [], rooms: [],
      openings: [], furniture: [], devices: [], pins: [] };
    const p = A.toFps(m);
    const pf = p.floors[0];
    const rect = (id, name, x, y, w, hh) => ({ id, name, shape: 'rect', rect: [x, y, w, hh], points: null, flooring: 'plain', flooringOptions: {}, outdoor: false });
    pf.rooms.push(rect('room_h', 'Hall', 30.5, 31, 25, 4.5), rect('room_e', 'Entry', 26, 35.5, 14, 7), rect('room_s', 'Stairs', 40, 35.5, 15.5, 7));
    const sideOf = (r, w) => A.fpsEdges(A.fpsPoints(r)).find((e) => e.wall === w).index;
    pf.openings.push({ id: 'op_w', type: 'door', room: 'room_h', wall: 's', edge: sideOf(pf.rooms[0], 's'), at: 37, w: 2.5 });
    let d = null;
    try { d = save(p, clone(m)); } catch (e) { fails.push('one resolver: first save threw: ' + e.message); }
    const trySave = (pp, prev) => { try { save(pp, clone(prev)); return true; } catch (e) { return false; } };
    if (d) {
      // (a) The hall moved off the other two: its south side is whole.
      if (A._test.newSession) A._test.newSession();
      const p2 = A.toFps(clone(d));
      const f2 = p2.floors[0], h2 = f2.rooms.find((r) => r.name === 'Hall'), o2 = f2.openings[0];
      h2.rect[1] -= 5;
      const s2 = A.openingSpan(f2, h2, o2);
      check('one resolver: moved off, the whole side', canon(s2) === canon({ lo: 30.5, hi: 55.5, len: 25 }), canon(s2));
      o2.at = s2.lo; o2.w = s2.len;
      check('one resolver: moved off, the full width saves', trySave(p2, d));
      // (b) Only the hall left, with the cut at the old join: the cut is
      //     the hall's own and moves with it. Span and save agree on it.
      const d3 = clone(d);
      d3.rooms = d3.rooms.filter((r) => r.name === 'Hall');
      if (A._test.newSession) A._test.newSession();
      const p3 = A.toFps(d3);
      const f3 = p3.floors[0], h3 = f3.rooms[0], o3 = f3.openings[0];
      check('one resolver: the hall keeps its own cut', (h3.bdh.splits || []).length === 1, canon(h3.bdh.splits));
      h3.rect[1] -= 5;
      const s3 = A.openingSpan(f3, h3, o3);
      check('one resolver: moved across, the cut moved with the hall', canon(s3) === canon({ lo: 30.5, hi: 40, len: 9.5 }), canon(s3));
      o3.at = s3.lo; o3.w = s3.len;
      check('one resolver: the clamped width saves', trySave(p3, d3));
      o3.w = s3.len + 2 / 12;
      check('one resolver: wider than the stretch is refused', !trySave(p3, d3));
    }
  }
  // 27. A plan saved by 2.7.0b3 opens and saves again (reviewer on #32):
  //     the save checks openings in inches against the walls it builds,
  //     with the server's 1 in allowance, never against rounded feet. The
  //     fixture is v2.7.0b3's own fromFps output for a 121 in room with a
  //     36 in window ending at inch 122 (testdata gen: room [0,0,121/12,10],
  //     window at 86/12, w 3); b3 and the server accept it.
  {
    const b3 = {"schema_version":1,"floors":[{"id":"6f1c0a52-3d1e-4c7a-9b0e-2a7d5c1e9f01","name":"Main floor","order":0,"kind":"indoor"}],"vertices":[{"id":"7e01040d-b216-4577-a35d-24fd59195a3b","floor":"6f1c0a52-3d1e-4c7a-9b0e-2a7d5c1e9f01","x":0,"y":0},{"id":"e0fe3d03-f379-4271-a896-c6f38f42dcf5","floor":"6f1c0a52-3d1e-4c7a-9b0e-2a7d5c1e9f01","x":121,"y":0},{"id":"3a07a8e2-8306-445c-ad84-1bd29c8fc840","floor":"6f1c0a52-3d1e-4c7a-9b0e-2a7d5c1e9f01","x":121,"y":120},{"id":"851058b8-032e-4596-a1bb-baa8b3d2a1fa","floor":"6f1c0a52-3d1e-4c7a-9b0e-2a7d5c1e9f01","x":0,"y":120}],"edges":[{"id":"851d7574-09be-452a-a780-2b84af16ca9e","floor":"6f1c0a52-3d1e-4c7a-9b0e-2a7d5c1e9f01","v1":"7e01040d-b216-4577-a35d-24fd59195a3b","v2":"e0fe3d03-f379-4271-a896-c6f38f42dcf5","kind":"wall"},{"id":"f8c2766a-5433-4050-acce-f37a2788ff2c","floor":"6f1c0a52-3d1e-4c7a-9b0e-2a7d5c1e9f01","v1":"e0fe3d03-f379-4271-a896-c6f38f42dcf5","v2":"3a07a8e2-8306-445c-ad84-1bd29c8fc840","kind":"wall"},{"id":"539eb04a-1517-4560-a69a-af7a395d53fc","floor":"6f1c0a52-3d1e-4c7a-9b0e-2a7d5c1e9f01","v1":"3a07a8e2-8306-445c-ad84-1bd29c8fc840","v2":"851058b8-032e-4596-a1bb-baa8b3d2a1fa","kind":"wall"},{"id":"187b6654-5b3b-438a-a6f8-0f04191c21be","floor":"6f1c0a52-3d1e-4c7a-9b0e-2a7d5c1e9f01","v1":"851058b8-032e-4596-a1bb-baa8b3d2a1fa","v2":"7e01040d-b216-4577-a35d-24fd59195a3b","kind":"wall"}],"rooms":[{"id":"02be8115-aa6a-42b7-ab84-9da53e9f30e3","floor":"6f1c0a52-3d1e-4c7a-9b0e-2a7d5c1e9f01","name":"Den","loop":[{"edge":"851d7574-09be-452a-a780-2b84af16ca9e","reversed":false},{"edge":"f8c2766a-5433-4050-acce-f37a2788ff2c","reversed":false},{"edge":"539eb04a-1517-4560-a69a-af7a395d53fc","reversed":false},{"edge":"187b6654-5b3b-438a-a6f8-0f04191c21be","reversed":false}],"outdoor":false}],"openings":[{"id":"6efa7c29-68f0-4ad3-af08-a1f91de67c9f","edge":"851d7574-09be-452a-a780-2b84af16ca9e","offset":104,"width":36,"kind":"window","hinge":"start","swing":"left","opens_into":null,"device":null}],"furniture":[],"devices":[],"pins":[]};
    if (A._test.newSession) A._test.newSession();
    const p = A.toFps(clone(b3));
    let d = null;
    try { d = save(p, clone(b3)); } catch (e) { fails.push('b3 plan: reopened save threw: ' + e.message); }
    if (d) check('b3 plan: a reopened save is unchanged', canon(d) === canon(b3), firstDiff(d, b3));
    p.floors[0].rooms[0].name = 'Study';
    let d2 = null;
    try { d2 = save(p, clone(b3)); } catch (e) { fails.push('b3 plan: rename threw: ' + e.message); }
    if (d2) check('b3 plan: the window is kept as it was', canon(d2.openings.map((o) => [o.offset, o.width])) === canon([[104, 36]]), canon(d2.openings));
    // 2 in past the room's own corner: refused, and not blamed on a room
    // that isn't there.
    const o = p.floors[0].openings[0];
    o.w = 38 / 12; o.at = 86 / 12;
    let msg = '';
    try { save(p, clone(b3)); } catch (e) { msg = e.message; }
    check('b3 plan: 2 in past its wall is refused', /runs past the end of its wall/.test(msg) && !/another room/.test(msg), msg || 'saved');
  }
  // 28. A door across a corner where another room meets the wall is still
  //     refused, and says so.
  {
    const m = { schema_version: 1, floors: [{ id: U('Fc'), name: 'F', order: 0, kind: 'indoor' }], vertices: [], edges: [], rooms: [],
      openings: [], furniture: [], devices: [], pins: [] };
    const p = A.toFps(m);
    const pf = p.floors[0];
    const rect = (id, name, x, y, w, hh) => ({ id, name, shape: 'rect', rect: [x, y, w, hh], points: null, flooring: 'plain', flooringOptions: {}, outdoor: false });
    pf.rooms.push(rect('room_h', 'Hall', 30.5, 31, 25, 4.5), rect('room_e', 'Entry', 26, 35.5, 14, 7), rect('room_s', 'Stairs', 40, 35.5, 15.5, 7));
    const sideOf = (r, w) => A.fpsEdges(A.fpsPoints(r)).find((e) => e.wall === w).index;
    pf.openings.push({ id: 'op_x', type: 'door', room: 'room_h', wall: 's', edge: sideOf(pf.rooms[0], 's'), at: 38, w: 4 });
    let msg = '';
    try { save(p, clone(m)); } catch (e) { msg = e.message; }
    check('shared corner: a door across the join is refused', /crosses a corner where another room meets the wall/.test(msg), msg || 'saved');
  }
  // 29. A plan made by this editor always saves again after reopening, even
  //     with an opening pushed right to the end of its wall (the 1 in edge
  //     of the server's allowance), and the editor's clamp never allows a
  //     width the save refuses.
  for (const win of [120.3, 120.5, 121, 121.4, 121.6, 121.96]) {
    const m = { schema_version: 1, floors: [{ id: U('Fw' + win), name: 'F', order: 0, kind: 'indoor' }], vertices: [], edges: [], rooms: [],
      openings: [], furniture: [], devices: [], pins: [] };
    if (A._test.newSession) A._test.newSession();
    const p = A.toFps(clone(m));
    const pf = p.floors[0];
    const r = { id: 'room_d', name: 'Den', shape: 'rect', rect: [0.37, 0.21, win / 12, 10], points: null, flooring: 'plain', flooringOptions: {}, outdoor: false };
    pf.rooms.push(r);
    const edge = A.fpsEdges(A.fpsPoints(r)).find((e) => e.wall === 'n').index;
    const tag = 'b4 plan ' + win + ' in: ';
    for (const [name, want] of [['to the end', 3], ['whole wall', 99]]) {
      const op = { id: 'op_w', type: 'window', room: 'room_d', wall: 'n', edge, at: 0, w: 3 };
      const s = A.openingSpan(pf, r, op);
      // The editor's own clamp (bdh-editor setWidth): whole inches, inside
      // the stretch, pushed to its far end.
      op.w = Math.min(want, Math.floor(s.len * 12 + 1e-6) / 12);
      op.at = Math.round((s.hi - op.w) * 10000) / 10000;
      pf.openings = [op];
      let d = null;
      try { d = save(p, clone(m)); } catch (e) { fails.push(tag + name + ': first save threw: ' + e.message); continue; }
      if (A._test.newSession) A._test.newSession();
      const q = A.toFps(clone(d));
      q.floors[0].rooms[0].name = 'Study';
      let d2 = null;
      try { d2 = save(q, clone(d)); } catch (e) { fails.push(tag + name + ': reopen + rename threw: ' + e.message); continue; }
      check(tag + name + ': the opening is kept', canon(d2.openings.map((o) => [o.offset, o.width])) === canon(d.openings.map((o) => [o.offset, o.width])), canon(d2.openings));
      check(tag + name + ': renamed', d2.rooms[0].name === 'Study', d2.rooms[0].name);
    }
  }
  // 13. Property-style: varied valid documents come back unchanged from a
  //     no-op round trip.
  {
    let seed = 7;
    const rnd = () => { seed = (seed * 1103515245 + 12345) & 0x7fffffff; return seed / 0x7fffffff; };
    const pick = (xs) => xs[Math.floor(rnd() * xs.length)];
    const ICONS = [null].concat(A.ICON_NAMES);
    for (let n = 0; n < 40; n++) {
      let m = clone(doc);
      if (rnd() < 0.5) m = mixedWall(m, [pick(['half', 'open', 'wall']), pick(['half', 'open', 'wall'])]);
      if (rnd() < 0.5) m = sharedShade(m);
      for (const e of m.edges) if (rnd() < 0.3) e.kind = pick(['wall', 'half', 'open']);
      for (const f of m.furniture) { f.rotation = pick([0, 90, 180, 270]); f.mirror = rnd() < 0.5; }
      for (const d of m.devices) {
        if (d.kind !== 'shade') d.icon = pick(ICONS);
        d.counts_as = pick(['inside', 'outside']);
        d.in_floor_off = d.kind === 'light' ? rnd() < 0.5 : false;
        const flag = pick(['', 'hidden', 'more']);
        d.hidden = flag === 'hidden';
        d.in_more_controls = flag === 'more';
      }
      if (rnd() < 0.5) m.floors[1].kind = 'outside';
      if (rnd() < 0.3) m.floors[0].wall_screen = { x: 12 + Math.floor(rnd() * 90), y: 12 + Math.floor(rnd() * 90) };
      if (rnd() < 0.3) m.rooms[1].outdoor = true;
      if (rnd() < 0.3) m.rooms[0].name = 'Great room ' + n;
      noop('variant ' + n, m);
    }
  }
  return fails;
  // The guest set as the server computes it (store.guest_devices), enough
  // for these checks: linked, not hidden, and pinned, on a window or in
  // More controls.
  function store_guest(d) {
    const placed = new Set(d.pins.map((p) => p.device).concat(d.openings.map((o) => o.device).filter(Boolean)));
    return new Set(d.devices.filter((x) => x.entity_id && !x.hidden && (placed.has(x.id) || x.in_more_controls)).map((x) => x.id));
  }
}
if (typeof module !== 'undefined') module.exports = adapterTests;
