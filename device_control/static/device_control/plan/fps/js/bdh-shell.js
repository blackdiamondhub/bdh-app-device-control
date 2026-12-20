/* BlackDiamondHub editor frame (design v3): floor tabs, undo/redo and
 * Edit/Preview in the top bar; the left rail and its palettes (Rooms, Doors
 * and windows, Furniture, Home Assistant devices); the Floors window; the
 * trace photo; the wall-screen marker; the Snap menu and the status bar; the
 * toolbar over the selected thing; and the first-run "Draw your home" card.
 * bdh-editor.js owns the status, Publish and the properties panels. Not part
 * of Floorplan Studio; see FORK.md.
 *
 * Loaded before store.js, canvas.js, panels.js and main.js; everything here
 * runs from ready(), which main.js calls (through BDHEditor.ready) once the
 * plan and the Home Assistant entity list have loaded. */
(function () {
  'use strict';

  const $ = (id) => document.getElementById(id);
  const S = () => Store.S;
  const UI = () => window.BDHUI;
  const E = () => window.BDHEditor;
  const lc = (s) => String(s || '').toLowerCase();

  /* ---------- shell state ---------- */

  let rail = 'rooms';          // rooms | openings | furniture | devices
  let trace = false;           // the trace photo panel and its handles
  let pend = null;             // a device or shade waiting to be placed
  let stairs = false;          // the Doors tool is placing stairs
  let preview = false;
  let started = true;          // false until the first floor is created
  let palOpen = false, inspOpen = false;   // tablet only: the panels are drawers
  let chips = { light: true, shade: true, fan: true };
  let devSeg = 'not_placed';   // not_placed | on_plan | attention
  let query = '';
  let found = null;            // server search results for `query`
  let devFloor = 'all';        // On plan: a floor id, or all (#55)
  let devRoom = 'all';         // On plan: a room id, or all
  let devArea = 'all';         // Not placed: a Home Assistant area, '' for none, or all
  let furnCat = 'all', furnQuery = '';
  let losing = [];             // guests lose these on publish (from the check)
  let roomTile = 'rect';

  const tablet = () => window.innerWidth <= 1300;
  const floor = () => Store.floor();

  /* ---------- the top bar ---------- */

  function paintFloors() {
    const nav = $('xfloors');
    if (!nav) return;
    const { h, ic } = UI();
    const fl = S().project.floors || [];
    const ordered = fl.filter((f) => !(f.bdh && f.bdh.kind === 'outside')).concat(fl.filter((f) => f.bdh && f.bdh.kind === 'outside'));
    nav.replaceChildren(...ordered.map((f) => h('button', { type: 'button', class: f.bdh && f.bdh.kind === 'outside' ? 'out' : null,
      'aria-pressed': String(f.id === S().activeFloorId), onclick: () => showFloor(f.id) }, f.name || 'Floor')),
    h('button', { type: 'button', class: 'add', 'aria-label': 'Floors', title: 'Add or arrange floors', html: ic('plus'), onclick: floorsWindow }));
    nav.hidden = !started;
    fitNav();
  }
  /* The top bar takes two rows when one row doesn't fit: a floor tab would be
   * cut short or scrolled out of sight, or the bar's own items run past its
   * edge. Measured, not a breakpoint (UX on #38): the floor names, the save
   * state and the number of floors all change what fits. The one-row layout
   * is tried first every time, so a wider window or a shorter name goes back
   * to one row. */
  function fitNav() {
    const bar = $('xnav'), fl = $('xfloors'), b = document.body;
    if (!bar || !fl) return;
    b.classList.remove('xnav-two');
    const tabs = !fl.hidden && fl.scrollWidth > fl.clientWidth + 1;
    const over = bar.scrollWidth > bar.clientWidth + 1;
    b.classList.toggle('xnav-two', tabs || over);
  }
  let fitQueued = false;
  function queueFit() {
    if (fitQueued) return;
    fitQueued = true;
    requestAnimationFrame(() => { fitQueued = false; fitNav(); });
  }
  function showFloor(id) {
    if (id === S().activeFloorId) return;
    S().activeFloorId = id;
    Store.select(null);
    Store.emit('floor');
    paintAll();
  }

  function paintUndo() {
    const u = $('bdhUndo'), r = $('bdhRedo');
    if (u) u.disabled = !Store.canUndo() || preview;
    if (r) r.disabled = !Store.canRedo() || preview;
  }

  let previewView = null;   // the mounted guest view while previewing
  // While previewing, everything but the preview and the Edit/Preview switch
  // is inert: out of the tab order, deaf to clicks and hidden from assistive
  // tech, so no key or tap reaches the editor under the preview.
  let inerted = [], focusBack = null;
  function isolate(keep) {
    for (const k of keep) {
      for (let n = k; n && n.parentElement && n !== document.body; n = n.parentElement) {
        for (const s of n.parentElement.children) {
          if (s === n || s.inert || keep.some((x) => s.contains(x))) continue;
          if (/^(SCRIPT|TEMPLATE|DIALOG|STYLE|LINK)$/.test(s.tagName) || s.id === 'toast') continue;
          s.inert = true;
          inerted.push(s);
        }
      }
    }
  }
  function release() {
    inerted.forEach((e) => { e.inert = false; });
    inerted = [];
  }
  function setPreview(on) {
    if (on) stopDrags();
    if (on && (S().dirty || E().saveStateNow !== 'clean')) { UI().toast('Wait for the draft to save, then preview it.', true); return; }
    const was = preview;
    if (on && !was) focusBack = document.activeElement;
    release();
    preview = on;
    $('bdhModeEdit').setAttribute('aria-pressed', String(!on));
    $('bdhModePreview').setAttribute('aria-pressed', String(on));
    const ws = document.querySelector('.workspace');
    const old = ws.querySelector('.pvwrap');
    if (previewView) { previewView.destroy(); previewView = null; }
    if (old) old.remove();
    if (on) {
      const { h, btn, ic } = UI();
      // The guest view of the draft, drawn in this page by plan-view.js (the
      // same code and data as the Lights tab). Never an iframe: on a hub the
      // proxy sends "frame-ancestors <hub>" with every app page, and this
      // page (on the app's own origin) is then an ancestor the frame refuses.
      const r = $('fpe-root').dataset;
      const plan = h('div', { class: 'dcp', 'data-preview': '1', 'data-plan-url': r.planUrl, 'data-states-url': r.statesUrl,
        'data-action-url': r.actionUrl, 'data-floor-off-url': r.floorOffUrl, 'data-csrf': csrfToken(),
        role: 'region', 'aria-label': 'Guest view of your draft' });
      // The banner is a row of its own above the plan, so it never covers a control.
      const back = btn('pbtn pri', 'edit', 'Back to editing', () => setPreview(false));
      const wrap = h('div', { class: 'pvwrap' },
        h('div', { class: 'pvbar' }, h('span', { class: 'pvic', html: ic('eye') }), h('span', { class: 'pvtx' }, 'Preview of your draft. Taps work the real devices.'),
          back),
        h('div', { class: 'pvbody' }, plan));
      ws.append(wrap);
      previewView = window.BDHPlanView.mount(plan);
      isolate([wrap, document.querySelector('.xmode')].filter(Boolean));
      back.focus();
    } else if (was) {
      const f = focusBack;
      focusBack = null;
      const ok = f && f.isConnected && f !== document.body && !f.closest('[inert]');
      (ok ? f : $('bdhModePreview')).focus();
    }
    paintUndo();
  }
  function csrfToken() {
    const i = document.querySelector('#fpe-root input[name=csrfmiddlewaretoken]');
    return i ? i.value : '';
  }

  /* ---------- the rail ---------- */

  const MODES = [['rooms', 'Rooms', 'room'], ['openings', 'Doors &amp;<br>windows', 'door'], ['furniture', 'Furniture', 'sofa'], ['devices', 'Devices', 'bulb']];
  function paintRail() {
    const { h, ic } = UI();
    const r = $('xrail');
    const kids = MODES.map(([k, label, icon]) => h('button', { type: 'button', 'aria-pressed': String(rail === k && !trace && (!tablet() || palOpen)),
      disabled: !started && k !== 'rooms', html: ic(icon) + '<span>' + label + '</span>', onclick: () => pickRail(k) }));
    kids.push(h('div', { class: 'grow' }));
    kids.push(h('button', { type: 'button', disabled: !started, html: ic('layers') + '<span>Floors</span>', onclick: floorsWindow }));
    kids.push(h('button', { type: 'button', disabled: !started, 'aria-pressed': String(trace), html: ic('picture') + '<span>Trace<br>photo</span>', onclick: () => (trace ? closeTrace() : openTrace()) }));
    r.replaceChildren(...kids);
  }
  function pickRail(k) {
    if (trace) closeTrace(true);
    if (tablet() && rail === k && palOpen) { palOpen = false; paintAll(); return; }
    if (rail !== k) {
      stopPlacing(true);
      if (S().tool !== 'select') Store.setTool('select');
      stairs = false;
    }
    rail = k;
    palOpen = true;
    paintAll();
  }

  /* ---------- palettes ---------- */

  const TH = {
    rect: '<rect x="10" y="6" width="38" height="28" rx="1"/>',
    poly: '<path d="M10 6h26v12h12v16H10z"/>',
    door: '<path d="M8 34h42" stroke-width="3"/><path d="M14 34V10"/><path d="M14 10a24 24 0 0 1 24 24" stroke-dasharray="3 2"/>',
    door_double: '<path d="M6 34h46" stroke-width="3"/><path d="M10 34V16M48 34V16"/><path d="M10 16a18 18 0 0 1 18 18M48 16a18 18 0 0 0-18 18" stroke-dasharray="3 2"/>',
    door_sliding: '<path d="M6 22h46" stroke-width="3"/><path d="M8 18h26M24 26h26" stroke="#7cc4ff"/>',
    opening: '<path d="M6 22h12M40 22h12" stroke-width="3"/><path d="M18 22h22" stroke-dasharray="2 3"/>',
    window: '<path d="M6 22h8M44 22h8" stroke-width="3"/><path d="M14 22h30" stroke="#7cc4ff" stroke-width="2.5"/>',
    stairs: '<rect x="10" y="8" width="38" height="24"/><path d="M16 8v24M22 8v24M28 8v24M34 8v24M40 8v24"/><path d="M14 20h28m-5-4 5 4-5 4"/>',
    sofa: '<rect x="4" y="10" width="50" height="22" rx="4"/><path d="M4 16h50M10 16v16M48 16v16"/>',
    armchair: '<rect x="17" y="8" width="24" height="24" rx="5"/><path d="M17 26h24"/>',
    coffee_table: '<rect x="12" y="12" width="34" height="16" rx="2"/>',
    rug: '<rect x="6" y="6" width="46" height="28" stroke-dasharray="3 2"/>',
    dining_table: '<rect x="16" y="10" width="26" height="20" rx="2"/><rect x="9" y="13" width="5" height="5" rx="1"/><rect x="9" y="22" width="5" height="5" rx="1"/><rect x="44" y="13" width="5" height="5" rx="1"/><rect x="44" y="22" width="5" height="5" rx="1"/>',
    island: '<rect x="8" y="8" width="42" height="16" rx="2"/><circle cx="16" cy="31" r="3"/><circle cx="29" cy="31" r="3"/><circle cx="42" cy="31" r="3"/>',
    counter: '<path d="M6 6h46v8H14v20H6z"/>',
    bed: '<rect x="12" y="4" width="34" height="32" rx="2"/><rect x="16" y="7" width="11" height="6" rx="2"/><rect x="31" y="7" width="11" height="6" rx="2"/><path d="M12 16h34"/>',
    desk: '<rect x="8" y="8" width="42" height="14" rx="1"/><rect x="22" y="25" width="12" height="10" rx="3"/>',
    wc: '<rect x="21" y="4" width="16" height="8" rx="1"/><ellipse cx="29" cy="23" rx="8" ry="11"/>',
    basin: '<rect x="8" y="8" width="42" height="16" rx="1"/><ellipse cx="29" cy="16" rx="8" ry="5"/>',
    washer_unit: '<rect x="6" y="8" width="20" height="24" rx="2"/><circle cx="16" cy="20" r="6"/><rect x="32" y="8" width="20" height="24" rx="2"/><circle cx="42" cy="20" r="6"/>',
    fireplace: '<rect x="6" y="14" width="46" height="12"/><rect x="10" y="17" width="38" height="6" stroke-dasharray="2 2"/>',
    bbq: '<rect x="16" y="8" width="26" height="22" rx="3"/><path d="M20 14h18M20 19h18M20 24h18"/>',
    pool: '<rect x="9" y="5" width="40" height="30" rx="8"/><rect x="14" y="10" width="30" height="20" rx="6"/>',
    car: '<rect x="15" y="2" width="28" height="36" rx="6"/><path d="M18 12h22M18 30h22"/>',
  };
  const th = (k) => '<svg class="th" viewBox="0 0 58 40" aria-hidden="true">' + (TH[k] || '') + '</svg>';
  const FURN_CATS = [['all', 'All'], ['living', 'Living'], ['kitchen', 'Kitchen'], ['bed', 'Bed'], ['bath', 'Bath'], ['outdoor', 'Outdoor']];
  const FURN_LIST = [['sofa', 'living'], ['armchair', 'living'], ['coffee_table', 'living'], ['rug', 'living'], ['fireplace', 'living'],
    ['dining_table', 'kitchen'], ['island', 'kitchen'], ['counter', 'kitchen'], ['bed', 'bed'], ['desk', 'bed'],
    ['wc', 'bath'], ['basin', 'bath'], ['washer_unit', 'bath'], ['bbq', 'outdoor'], ['pool', 'outdoor'], ['car', 'outdoor']];

  function palHead(title) {
    const { h, btn } = UI();
    const box = $('xpalHd');
    box.replaceChildren(document.createTextNode(title));
    if (tablet()) box.append(btn('ib', 'x', '', () => { palOpen = false; paintAll(); }, { 'aria-label': 'Close' }));
    void h;
  }
  function tile(key, label, pressed, onclick, sub, drag) {
    const { h } = UI();
    const b = h('button', { type: 'button', class: 'tile', 'aria-pressed': String(!!pressed), html: th(key) + UI().esc(label), onclick });
    if (sub) b.append(h('span', { class: 'note' }, sub));
    if (drag) {
      b.draggable = true;
      b.addEventListener('dragstart', (ev) => { ev.dataTransfer.setData('application/x-fps-type', drag); ev.dataTransfer.effectAllowed = 'copy'; });
    }
    return b;
  }

  function paintPalette() {
    const bd = $('xpalBd');
    if (!bd) return;
    bd.replaceChildren();
    if (rail === 'rooms') palRooms(bd);
    else if (rail === 'openings') palOpenings(bd);
    else if (rail === 'furniture') palFurniture(bd);
    else palDevices(bd);
  }

  function palRooms(bd) {
    const { h, note } = UI();
    palHead('Rooms');
    const arm = (t) => {
      roomTile = t;
      Store.setTool(S().tool === t ? 'select' : t);
      if (tablet() && S().tool === t) palOpen = false;
      paintAll();
    };
    bd.append(h('div', { class: 'tiles' },
      tile('rect', 'Rectangle', S().tool === 'rect', () => arm('rect'), 'drag it out'),
      tile('poly', 'Any shape', S().tool === 'poly', () => arm('poly'), 'tap each corner')));
    bd.append(note('Draw a room against another one and they share that wall. Decks and patios are rooms too: set them to Outdoor.'));
    const rooms = (floor() && floor().rooms) || [];
    bd.append(h('div', { class: 'sech' }, 'On this floor (' + rooms.length + ')'));
    const sel = S().selection;
    bd.append(h('div', { class: 'list' }, rooms.map((r) => h('button', { type: 'button', class: 'li' + (sel && sel.kind === 'room' && sel.id === r.id ? ' cur' : ''),
      style: 'min-height:50px', onclick: () => { Store.setTool('select'); Store.select('room', r.id); if (tablet()) palOpen = false; paintAll(); } },
    h('div', { class: 'tx' }, r.name || 'Room'), r.outdoor ? h('span', { class: 'tag out' }, 'Outdoor') : null))));
    void roomTile;
  }

  const OPEN_TILES = [['door', 'Door'], ['door_double', 'Double door'], ['door_sliding', 'Sliding door'], ['opening', 'Opening'], ['window', 'Window'], ['stairs', 'Stairs']];
  function palOpenings(bd) {
    const { h, note, plural } = UI();
    palHead('Doors, windows, stairs');
    const armed = S().tool === 'aperture' ? (stairs ? 'stairs' : S().openingType) : null;
    const pick = (k) => {
      if (armed === k) { Store.setTool('select'); stairs = false; paintAll(); return; }
      stairs = k === 'stairs';
      S().openingType = stairs ? 'opening' : k;
      const sel = $('openingType');
      if (sel) sel.value = S().openingType;
      Store.setTool('aperture');
      if (tablet()) palOpen = false;
      paintAll();
    };
    bd.append(h('div', { class: 'tiles' }, OPEN_TILES.map(([k, label]) => tile(k, label, armed === k, () => pick(k)))));
    const name = (OPEN_TILES.find((t) => t[0] === armed) || [])[1];
    bd.append(note(armed ? '' : 'Pick one, then tap a wall to add it.'));
    if (armed) {
      const n = bd.lastChild;
      n.replaceChildren(h('b', null, name), ' is selected. Tap a wall to add one. It stays selected, so you can go straight on to the next wall.');
    }
    const ops = (floor() && floor().openings) || [];
    const count = {};
    for (const op of ops) { const k = E().opKind(op); count[k] = (count[k] || 0) + 1; }
    const words = { door: ['door'], double: ['double door'], sliding: ['sliding door'], opening: ['opening'], window: ['window'], stairs: ['stairs', 'stairs'] };
    bd.append(h('div', { class: 'sech' }, 'On this floor'),
      note(Object.keys(count).length ? Object.entries(count).map(([k, n]) => plural(n, ...(words[k] || [k]))).join(' \u00b7 ') : 'None yet.'));
  }

  function palFurniture(bd) {
    const { h, ic, note } = UI();
    palHead('Furniture');
    const inp = h('input', { type: 'text', placeholder: 'Search furniture', 'aria-label': 'Search furniture', value: furnQuery });
    inp.addEventListener('input', () => { furnQuery = inp.value; paintTiles(); });
    inp.addEventListener('keydown', (ev) => ev.stopPropagation());
    bd.append(h('div', { class: 'xsearch', html: ic('search') }, inp));
    bd.append(h('div', { class: 'chips' }, FURN_CATS.map(([k, label]) => h('button', { type: 'button', 'aria-pressed': String(furnCat === k),
      onclick: () => { furnCat = k; paintPalette(); } }, label))));
    const grid = h('div', { class: 'tiles t3' });
    bd.append(grid, note('Drag an item onto the plan, or tap it and then tap the plan. Guests see furniture as plain outlines.'));
    function paintTiles() {
      const q = lc(furnQuery).trim();
      const armed = S().tool === 'place' && S().armed && S().armed.kind === 'furniture' ? S().armed.type : null;
      grid.replaceChildren(...FURN_LIST.filter(([k, cat]) => (furnCat === 'all' || cat === furnCat)
        && (!q || lc(E().FURN_NAME[k]).includes(q))).map(([k]) => tile(k, E().FURN_NAME[k], armed === k, () => {
        if (armed === k) { Store.arm(null); paintAll(); return; }
        stopPlacing(true);
        Store.arm('furniture.' + k);
        if (tablet()) palOpen = false;
        paintAll();
      }, null, 'furniture.' + k)));
    }
    paintTiles();
  }

  /* The Home Assistant list: Lights, Shades and Fans; switches when searched for. */
  const CHIP_DOMAIN = { light: 'light', shade: 'cover', fan: 'fan' };
  function boundSet() {
    const set = new Set();
    for (const d of E().allDevices()) if (d.entity) set.add(d.entity);
    return set;
  }
  function attentionGroups() {
    const devs = E().allDevices();
    const bound = boundSet();
    return {
      missing: devs.filter((d) => d.status === 'missing'),
      unavailable: devs.filter((d) => d.status === 'unavailable'),
      unlinked: devs.filter((d) => !d.entity),
      losing: losing.filter((x) => !bound.has(x.entity_id)),
      hidden: devs.filter((d) => d.b.hidden),
    };
  }
  function attentionCount() {
    const g = attentionGroups();
    return g.missing.length + g.unavailable.length + g.losing.length;
  }

  function palDevices(bd) {
    const { h, ic, note, devRow, btn, plural } = UI();
    palHead('Home Assistant devices');
    const inp = h('input', { type: 'text', placeholder: 'Search name or entity', 'aria-label': 'Search devices', value: query });
    let t = null;
    inp.addEventListener('input', () => {
      query = inp.value;
      clearTimeout(t);
      t = setTimeout(async () => {
        const q = query.trim();
        found = q ? await E().searchEntities(q) : null;
        paintList();
      }, 220);
    });
    inp.addEventListener('keydown', (ev) => ev.stopPropagation());
    bd.append(h('div', { class: 'xsearch', html: ic('search') }, inp));
    bd.append(h('div', { class: 'chips' }, [['light', 'Lights'], ['shade', 'Shades'], ['fan', 'Fans']].map(([k, label]) => h('button', { type: 'button',
      'aria-pressed': String(chips[k]), onclick: () => { chips[k] = !chips[k]; paintPalette(); } }, label))));
    bd.append(note('Search to find switches and other devices.'));
    const segBox = h('div');
    const list = h('div', { class: 'list' });
    bd.append(segBox, list);
    if (!API.state.haOk) bd.prepend(h('div', { class: 'err' }, 'Home Assistant didn\u2019t answer, so the list may be empty. Placed devices keep their links.'));

    function entities() {
      const rows = found || S().entities || [];
      if (found) return rows;
      const doms = Object.keys(chips).filter((k) => chips[k]).map((k) => CHIP_DOMAIN[k]);
      return rows.filter((e) => doms.includes(e.domain || e.entity_id.split('.')[0]));
    }
    function paintList() {
      const bound = boundSet();
      const notPlaced = entities().filter((e) => !bound.has(e.entity_id));
      const devs = E().allDevices();
      const q = lc(query).trim();
      placeOptions();
      const onPlan = devs.filter((d) => (!q || lc(d.name).includes(q) || lc(d.entity).includes(q)) && inPlace(d));
      const att = attentionCount();
      segBox.replaceChildren(UI().seg([['not_placed', 'Not placed ' + notPlaced.length], ['on_plan', 'On plan ' + devs.length], ['attention', 'Attention ' + att]],
        devSeg, (v) => { devSeg = v; paintList(); }, 'Which devices'));
      list.replaceChildren();
      if (devSeg === 'not_placed') {
        // The Home Assistant area filter (#55); the areas come from the list
        // itself. A chosen area stays chosen while a search finds nothing
        // in it (#55 review); the list then says so.
        const areas = [...new Set(notPlaced.map((e) => e.area || ''))];
        if (devArea !== 'all' && !areas.includes(devArea)) areas.push(devArea);
        areas.sort((a, b) => (a ? 0 : 1) - (b ? 0 : 1) || a.localeCompare(b));
        if (areas.some(Boolean) || devArea !== 'all') {
          list.append(h('div', { class: 'xfilt one' }, filterSelect('Home Assistant area', [['all', 'All areas'], ...areas.map((a) => [a, a || 'No area'])],
            devArea, (v) => { devArea = v; paintList(); })));
        }
        const shown = notPlaced.filter((e) => devArea === 'all' || (e.area || '') === devArea);
        if (!notPlaced.length) list.append(note(q ? 'Nothing matches \u201c' + query + '\u201d.' : 'Every device in the list is on the plan.'));
        else if (!shown.length) list.append(note('Nothing in ' + (devArea || 'No area') + (q ? ' matches \u201c' + query + '\u201d' : ' is left to place') + '. Try All areas.'));
        for (const e of shown.slice(0, 80)) {
          const kind = E().kindForEntity(e);
          const armed = pend && pend.entity === e.entity_id;
          const d = { kind, entity: e.entity_id, name: e.name, icon: e.icon || 'switch', status: 'ok' };
          list.append(devRow(d, e.entity_id + (e.area ? ' \u00b7 ' + e.area : ''),
            armed ? h('span', { class: 'tag acc' }, 'Placing') : btn('ib', 'more', '', (ev) => { ev.stopPropagation(); deviceMenu(ev.currentTarget, e, kind); }, { 'aria-label': 'More for ' + e.name }),
            armed ? 'armed' : '', () => startPlacing(e, kind)));
        }
        if (shown.length > 80) list.append(note('+ ' + (shown.length - 80) + ' more. Search to narrow the list.'));
      } else if (devSeg === 'on_plan') {
        if (devs.length) list.append(placeFilters());
        const filtered = devFloor !== 'all' || devRoom !== 'all';
        if (!onPlan.length) list.append(note(!devs.length ? 'Nothing on the plan yet. Pick a device under Not placed.'
          : (q ? 'Nothing matches \u201c' + query + '\u201d' + (filtered ? ' here' : '') + '.' : 'Nothing here matches.') + (filtered ? ' Try All floors or All rooms.' : '')));
        for (const d of onPlan.slice(0, 120)) {
          const where = d.shade ? 'On a window' : plural(d.pins.length, 'pin');
          const sub = [where, d.b.counts_as === 'outside' ? 'Outside' : 'Inside', d.floor ? d.floor.name : null].filter(Boolean).join(' \u00b7 ');
          list.append(devRow(d, d.b.hidden ? 'Hidden \u00b7 ' + sub : sub, null, d.b.hidden ? 'muted' : '', () => showDevice(d.id, firstPinIn(d))));
        }
      } else {
        const g = attentionGroups();
        const sec = (title, items, row) => { if (!items.length) return; list.append(h('div', { class: 'sech' }, title + ' (' + items.length + ')')); items.forEach(row); };
        sec('Broken link', g.missing, (d) => list.append(devRow(d, d.entity, h('span', { class: 'tag warn' }, 'Missing'), 'sel', () => showDevice(d.id))));
        sec('Not responding', g.unavailable, (d) => list.append(devRow(d, 'Nothing to fix here', h('span', { class: 'tag amb' }, 'Not responding'), '', () => showDevice(d.id))));
        if (g.unlinked.length) {
          list.append(h('div', { class: 'sech' }, 'Not linked yet (' + g.unlinked.length + '). This is fine.'));
          g.unlinked.forEach((d) => list.append(devRow(d, null, h('span', { class: 'tag dim' }, 'Not linked'), '', () => showDevice(d.id))));
        }
        sec('Guests can\u2019t reach', g.losing, (x) => {
          const e = (S().entities || []).find((y) => y.entity_id === x.entity_id) || { entity_id: x.entity_id, name: x.name, icon: null };
          const kind = E().kindForEntity(e);
          list.append(devRow({ kind, entity: x.entity_id, name: x.name, icon: e.icon || (kind === 'shade' ? 'shade' : 'switch'), status: 'ok' }, 'Not placed',
            btn('pbtn sm', 'list', 'Add', (ev) => { ev.stopPropagation(); deviceMenu(ev.currentTarget, e, kind); })));
        });
        sec('Hidden', g.hidden, (d) => list.append(devRow(d, d.entity, btn('pbtn sm', 'eye', 'Unhide', (ev) => { ev.stopPropagation(); E().setDevice(d.id, { hidden: false }, 'unhide'); }), 'muted')));
        if (!list.children.length) list.append(note('Nothing needs attention.'));
      }
    }
    /* Where a device is, for the floor and room filters (#55): each pin's
     * floor and the room it stands in now (an item's saved room can be stale
     * after a move), a shade's window, or a loose device's home floor. */
    function pinPlace(p) {
      const at = p.item.at || [p.item.x, p.item.y];
      const r = at && at[0] != null ? PlanScene.roomAt(p.floor, at[0], at[1]) : null;
      return { floor: p.floor.id, room: r ? r.id : null };
    }
    function places(d) {
      const out = d.pins.map(pinPlace);
      if (d.shade) out.push({ floor: d.shade.floor.id, room: d.shade.op.room || null });
      if (!out.length && d.floor) out.push({ floor: d.floor.id, room: null });
      return out;
    }
    const placeMatch = (p) => (devFloor === 'all' || p.floor === devFloor) && (devRoom === 'all' || p.room === devRoom);
    function inPlace(d) {
      if (devFloor === 'all' && devRoom === 'all') return true;
      return places(d).some(placeMatch);
    }
    /* The pin a filtered row opens: the first one on the chosen floor and
     * in the chosen room, not just the device's first pin (#55 review). */
    function firstPinIn(d) {
      const p = d.pins.find((x) => placeMatch(pinPlace(x)));
      return p ? p.item.id : null;
    }
    /* The floors and the rooms on the chosen floor; a choice that no longer
     * exists (a floor or room deleted) goes back to All. Rooms are
     * [id, name, floor id]. */
    function placeOptions() {
      const floors = S().project.floors || [];
      if (devFloor !== 'all' && !floors.some((f) => f.id === devFloor)) devFloor = 'all';
      const rooms = [];
      for (const f of floors) {
        if (devFloor !== 'all' && f.id !== devFloor) continue;
        for (const r of f.rooms || []) rooms.push([r.id, r.name || 'Room', f.id]);
      }
      if (devRoom !== 'all' && !rooms.some(([id]) => id === devRoom)) devRoom = 'all';
      return { floors, rooms };
    }
    /* opts are [value, text] options, or [label, options] groups. */
    function filterSelect(label, opts, value, onpick) {
      const opt = ([v, t]) => h('option', { value: v, selected: v === value }, t);
      const s = h('select', { class: 'fld', 'aria-label': label },
        opts.map((o) => (Array.isArray(o[1]) ? h('optgroup', { label: o[0] }, o[1].map(opt)) : opt(o))));
      s.addEventListener('change', () => onpick(s.value));
      s.addEventListener('keydown', (ev) => ev.stopPropagation());
      return s;
    }
    function placeFilters() {
      const { floors, rooms } = placeOptions();
      /* With every floor shown the rooms sit under their floor's name, so a
       * room's own name is never cut to fit the floor's beside it (#55). */
      const grouped = devFloor === 'all' && floors.length > 1;
      const roomOpts = grouped
        ? floors.map((f) => [f.name || 'Floor', rooms.filter((r) => r[2] === f.id).map(([id, n]) => [id, n])]).filter((g) => g[1].length)
        : rooms.map(([id, n]) => [id, n]);
      return h('div', { class: 'xfilt' },
        filterSelect('Floor', [['all', 'All floors'], ...floors.map((f) => [f.id, f.name || 'Floor'])], devFloor, (v) => { devFloor = v; devRoom = 'all'; paintList(); }),
        filterSelect('Room', [['all', 'All rooms'], ...roomOpts], devRoom, (v) => {
          devRoom = v;
          // A room picked under All floors narrows the floor to its own.
          const r = rooms.find((x) => x[0] === v);
          if (r && devFloor === 'all') devFloor = r[2];
          paintList();
        }));
    }
    paintList();
  }

  /* The ⋯ menu on a device that isn't placed yet. */
  function deviceMenu(anchor, e, kind) {
    const { h, btn, note } = UI();
    closeMenu();
    const r = anchor.getBoundingClientRect();
    const m = h('div', { class: 'dmenu', role: 'menu' });
    const done = () => closeMenu();
    m.append(
      btn('', 'pin', kind === 'shade' ? 'Put it on a window' : 'Place on the plan', () => { done(); startPlacing(e, kind); }),
      btn('act', 'list', 'Add to More controls', () => { done(); addLoose(e, kind, { in_more_controls: true }); }),
      btn('', 'eyeoff', 'Hide from guests', () => { done(); addLoose(e, kind, { hidden: true }); }),
      note('More controls is a list beside the plan, for devices that aren\u2019t drawn.'));
    document.body.append(m);
    m.style.left = Math.min(r.right + 8, window.innerWidth - m.offsetWidth - 8) + 'px';
    m.style.top = Math.max(70, Math.min(r.top - 6, window.innerHeight - m.offsetHeight - 66)) + 'px';
    setTimeout(() => document.addEventListener('pointerdown', outside, true), 0);
    function outside(ev) { if (!m.contains(ev.target)) closeMenu(); }
    menu = { el: m, off: () => document.removeEventListener('pointerdown', outside, true) };
  }
  let menu = null;
  function closeMenu() { if (menu) { menu.off(); menu.el.remove(); menu = null; } }

  function addLoose(e, kind, flags) {
    const f = floor();
    E().rememberEntity(e);
    Store.mutate((P) => {
      P.bdhLoose = P.bdhLoose || [];
      P.bdhLoose.push(Object.assign({ id: E().newDeviceId(), kind, entity_id: e.entity_id, label: e.name || e.entity_id, icon: null,
        floor: f ? f.id : null, counts_as: 'inside', in_floor_off: false, hidden: false, in_more_controls: false }, flags));
    }, flags.hidden ? 'hide device' : 'more controls');
    UI().toast(flags.hidden ? (e.name || e.entity_id) + ' is hidden from guests.' : (e.name || e.entity_id) + ' is in More controls.');
    paintAll();
  }

  /* ---------- placing devices ---------- */

  function startPlacing(e, kind) {
    closeMenu();
    stopPlacing(true);
    E().rememberEntity(e);
    if (kind === 'shade') {
      pend = { shade: true, entity: e.entity_id, name: e.name || e.entity_id };
      Store.setTool('select');
      Store.select(null);
    } else {
      const icon = E().suggestedIcon(e.entity_id, kind, e.name || e.entity_id);
      pend = { entity: e.entity_id, name: e.name || e.entity_id, kind, icon };
      armFor(kind, icon);
    }
    if (tablet()) { palOpen = false; inspOpen = true; }
    paintAll();
  }
  function armFor(kind, icon) {
    const key = kind === 'light' ? 'fixture.' + (BDHAdapter.ICON_FIXTURE[icon] || 'spot') : BDHAdapter.KIND_TYPE[kind] || 'device.wall_switch';
    Store.arm(S().library.types[key] ? key : 'device.wall_switch');
  }
  function addPin(d) {
    stopPlacing(true);
    // A new pin keeps the device's home floor, whichever floor it goes on.
    pend = { addPin: true, entity: d.entity, name: d.name, kind: d.kind, icon: d.icon, device: d.b.device,
      b: Object.assign({}, d.b, { floor: d.b.floor || (d.floor && d.floor.id) || null }) };
    if (!pend.b.device) {
      // An old single pin without a device id gets one, so the pins share it.
      const id = E().newDeviceId();
      E().setDevice(d.id, { device: id }, 'device id');
      pend.b.device = id;
      pend.device = id;
    }
    armFor(d.kind, d.icon);
    paintAll();
  }
  function stopPlacing(quiet) {
    const had = !!pend;
    pend = null;
    if (S().tool === 'place') Store.arm(null);
    if (had && !quiet) paintAll();
  }
  /* An undo, redo or remote change can change or remove the device a pin is
   * armed for (#55): the next pin follows the device as it is now, so one
   * relay never becomes two devices of different kinds. A device whose pins
   * are all gone again stops an Add pin; a new device keeps placing. */
  function refreshPending() {
    if (!pend || pend.shade || !pend.device || S().tool !== 'place') return;
    const d = E().deviceById(pend.device);
    if (!d) { if (pend.addPin) stopPlacing(true); return; }
    Object.assign(pend, { entity: d.entity, name: d.name, kind: d.kind, icon: d.icon });
    if (pend.addPin) pend.b = Object.assign({}, d.b, { floor: d.b.floor || (d.floor && d.floor.id) || null });
    const key = d.kind === 'light' ? 'fixture.' + (BDHAdapter.ICON_FIXTURE[d.icon] || 'spot') : BDHAdapter.KIND_TYPE[d.kind] || 'device.wall_switch';
    if (!S().armed || S().armed.typeKey !== key) armFor(d.kind, d.icon);
  }
  function onSelection() {
    if (!pend || !pend.shade) return;
    const sel = S().selection;
    if (!sel || sel.kind !== 'opening') return;
    const op = Store.selected();
    if (!op) return;
    const k = E().opKind(op);
    if (k !== 'window' && k !== 'door' && k !== 'sliding' && k !== 'double') { UI().toast('Pick a window or a door for a shade.', true); return; }
    if (op.bdh && op.bdh.shade && op.bdh.shade.entity_id) { UI().toast('That window already has a shade.', true); return; }
    const e = { entity_id: pend.entity, name: pend.name };
    pend = null;
    E().bindShade(op, e);
    UI().toast(e.name + ' is on that ' + (k === 'window' ? 'window' : 'door') + '.');
    paintAll();
  }

  function showDevice(id, pinId) {
    const d = E().deviceById(id);
    if (!d) return;
    stopPlacing(true);
    if (trace) closeTrace(true);
    const pin = d.pins.find((p) => p.item.id === pinId) || d.pins[0];
    const where = pin || (d.shade ? { floor: d.shade.floor } : null);
    if (where && where.floor.id !== S().activeFloorId) { S().activeFloorId = where.floor.id; Store.emit('floor'); }
    if (pin) Store.select('item', pin.item.id);
    else if (d.shade) Store.select('opening', d.shade.op.id);
    else { rail = 'devices'; devSeg = 'attention'; palOpen = true; }
    if (tablet()) inspOpen = true;
    paintAll();
  }
  async function openAttention() {
    rail = 'devices';
    devSeg = 'attention';
    palOpen = true;
    await refreshLosing();
    paintAll();
  }
  async function refreshLosing() {
    // The check describes one saved revision (the server refuses a check
    // without one), so ask about the draft this window last saved.
    if (API.state.revision == null) return;
    try {
      const c = await API.req(API.url('checkUrl') + '?revision=' + encodeURIComponent(API.state.revision));
      losing = c.losing_access || [];
    } catch (e) { /* keep the last answer; 409 means another window saved since */ }
  }

  /* ---------- floors ---------- */

  function floorsWindow() {
    const { h, btn, ic, note, seg, plural } = UI();
    let where = 'below';
    UI().modal('Floors', (box, done) => {
      const listBox = h('div', { class: 'list' });
      const paint = () => {
        const fl = S().project.floors;
        listBox.replaceChildren(...fl.map((f, i) => {
          const c = { rooms: (f.rooms || []).length, devs: (f.items || []).filter((x) => x.kind !== 'furniture').length };
          const out = f.bdh && f.bdh.kind === 'outside';
          const inp = h('input', { type: 'text', value: f.name || '', 'aria-label': 'Floor name', maxlength: '60' });
          inp.addEventListener('keydown', (ev) => ev.stopPropagation());
          inp.addEventListener('change', () => { const v = inp.value.trim(); if (v && v !== f.name) Store.mutate(() => { f.name = v; }, 'rename floor'); paintFloors(); });
          const move = (by) => Store.mutate((P) => { const j = i + by; [P.floors[i], P.floors[j]] = [P.floors[j], P.floors[i]]; }, 'reorder floors');
          return h('div', { class: 'frow' + (f.id === S().activeFloorId ? ' cur' : '') + (out ? ' out' : '') },
            h('span', { class: 'grip', html: ic(out ? 'picture' : 'layers') }),
            h('div', { class: 'nm' }, inp),
            h('span', { class: 'meta' }, out ? 'Its own Outside tab' : plural(c.rooms, 'room') + ' \u00b7 ' + plural(c.devs, 'device')),
            btn('ib', 'up', '', () => { move(-1); paint(); }, { 'aria-label': 'Move up', disabled: i === 0 }),
            btn('ib', 'down', '', () => { move(1); paint(); }, { 'aria-label': 'Move down', disabled: i === fl.length - 1 }),
            btn('ib', 'trash', '', async () => {
              const n = (f.rooms || []).length + (f.items || []).length + (f.openings || []).length;
              const what = n ? ` and the ${plural(n, 'thing')} on it` : '';
              if (!(await window.BDHDialog.confirm(`Delete \u201c${f.name}\u201d${what}? Undo brings it back.`, { ok: 'Delete floor', danger: true }))) return;
              Store.mutate((P) => { P.floors = P.floors.filter((x) => x !== f); }, 'delete floor');
              if (S().activeFloorId === f.id) { S().activeFloorId = S().project.floors[0].id; Store.select(null); Store.emit('floor'); }
              paint(); paintAll();
            }, { 'aria-label': 'Delete ' + f.name, disabled: fl.length < 2 }));
        }));
      };
      paint();
      box.append(note('Top of the list is the top of the house. Guests see the floor tabs in this order; Outside floors come last.'), listBox, h('div', { class: 'hr' }),
        h('div', { class: 'sech' }, 'Add a floor'));
      const posBox = h('div');
      const paintPos = () => posBox.replaceChildren(seg([['above', 'At the top'], ['below', 'At the bottom']], where, (v) => { where = v; paintPos(); }, 'Where'));
      paintPos();
      const outsideExists = S().project.floors.some((f) => f.bdh && f.bdh.kind === 'outside');
      box.append(posBox, h('div', { class: 'row' },
        outsideExists ? null : btn('pbtn', 'picture', 'Add Outside', () => { addFloor('Outside', 'outside', 'below'); done(); }, { style: 'flex:1' }),
        btn('pbtn pri', 'plus', 'Add floor', () => { addFloor(null, 'indoor', where); done(); }, { style: 'flex:1' })));
    }, { width: tablet() ? 720 : 780 });
  }
  function addFloor(name, kind, where) {
    const fl = S().project.floors;
    const nm = name || 'Floor ' + (fl.filter((f) => !(f.bdh && f.bdh.kind === 'outside')).length + 1);
    /* A new floor gets its own UUID now, not a raw id the adapter derives a
     * UUID from. A raw id comes from the name ("floor_2"), so deleting a
     * floor and adding another in the same page gave the new floor the old
     * one's UUID, and anything still pointing at the deleted floor (a More
     * controls entry, a device's home floor) moved onto the unrelated new
     * one. Undo brings a deleted floor back with its UUID in the snapshot. */
    const id = BDHAdapter.newId();
    Store.mutate((P) => {
      const f = { id, name: nm, level_ft: 0, icon: 'mdi:floor-plan', extent: { w: 40, h: 40 }, grid: { size: 0.5, snap: true, reference: null },
        rooms: [], openings: [], boundaries: [], items: [], sun: null, popup: null, bdh: { kind, wall_screen: null, background: null } };
      if (where === 'above') P.floors.unshift(f); else P.floors.push(f);
    }, 'add floor');
    S().activeFloorId = id;
    Store.select(null);
    Store.emit('floor');
    paintAll();
  }

  /* ---------- first run ---------- */

  function startCard() {
    const { h, btn, ic } = UI();
    const ov = $('xov');
    let name = 'Main floor';
    const inp = h('input', { type: 'text', value: name, 'aria-label': 'Floor name', maxlength: '60' });
    inp.addEventListener('keydown', (ev) => ev.stopPropagation());
    inp.addEventListener('input', () => { name = inp.value; paintChips(); });
    const chipBox = h('div', { class: 'chips' });
    const paintChips = () => chipBox.replaceChildren(...['Main floor', 'Upper floor', 'Lower level', 'Basement'].map((n) => h('button', { type: 'button',
      'aria-pressed': String(n === name.trim()), onclick: () => { name = n; inp.value = n; paintChips(); } }, n)));
    paintChips();
    const card = h('div', { class: 'start', id: 'bdhStart' },
      h('div', { class: 'steps' }, ...['Floor', 'Rooms', 'Doors and windows', 'Furniture', 'Devices'].map((s, i) => h('span', { class: i === 0 ? 'cur' : null }, h('b', null, String(i + 1)), s))),
      h('h2', null, 'Draw your home'),
      h('p', null, 'Start with one floor. Draw each room as a simple box, add doors, windows and furniture, then put each light where it really is. It doesn\u2019t need to be to scale.'),
      h('div', { class: 'lbl' }, 'Name this floor'), inp, chipBox,
      btn('pbtn pri', 'plus', 'Create floor', () => {
        const f = S().project.floors[0];
        Store.mutate(() => {
          f.name = (name || '').trim() || 'Main floor'; f.bdh = { kind: 'indoor', wall_screen: null, background: null };
          // A floor's identity is made when the floor is, never from its name
          // or its place in the list (see addFloor).
          if (!BDHAdapter.isId(f.id)) { const was = f.id; f.id = BDHAdapter.newId(); if (S().activeFloorId === was) S().activeFloorId = f.id; }
        }, 'create floor');
        started = true;
        card.remove();
        document.body.classList.remove('xstarting');
        rail = 'rooms';
        palOpen = true;
        Store.setTool('rect');
        paintAll();
      }),
      h('div', { class: 'row note', html: ic('picture') + '<span>Have a drawing or photo of the plan? You can trace over it later. It\u2019s optional.</span>' }));
    document.body.classList.add('xstarting');
    ov.append(card);
  }

  /* ---------- trace photo ---------- */

  function openTrace() {
    stopDrags();
    stopPlacing(true);
    Store.select(null);
    if (S().tool !== 'select') Store.setTool('select');
    trace = true;
    if (tablet()) { inspOpen = true; palOpen = false; }
    paintAll();
    Canvas.paint();
  }
  function closeTrace(quiet) {
    stopDrags();
    trace = false;
    clearHandles();
    if (!quiet) { paintAll(); Canvas.paint(); }
  }
  const bgOf = (f) => (f && f.bdh && f.bdh.background) || null;

  function tracePanel(box, fl) {
    const { h, btn, ic, note, trow, lbl } = UI();
    const hd = h('div', { class: 'hd' }, 'Trace photo', btn('ib', 'x', '', () => closeTrace(), { 'aria-label': 'Close' }));
    const bd = h('div', { class: 'bd' });
    box.append(hd, bd);
    const bg = bgOf(fl);
    const file = h('input', { type: 'file', accept: 'image/jpeg,image/png', hidden: true });
    const err = h('div', { class: 'err', hidden: true });
    file.addEventListener('change', () => { if (file.files && file.files[0]) upload(file.files[0], fl, err); file.value = ''; });
    bd.append(file);
    if (!bg) {
      bd.append(btn('pbtn pri', 'upload', 'Choose a photo or plan', () => file.click()), err,
        note('A JPEG or PNG: a photo of a drawing, a sketch, or an estate agent\u2019s plan. It shows faintly under the grid while you draw. Guests never see it.'),
        note('Large photos are made smaller before they\u2019re sent.'));
      return;
    }
    bd.append(h('div', { class: 'li' }, h('span', { class: 'ic sq', style: 'border-radius:8px', html: ic('picture') }),
      h('span', { class: 'tx' }, 'Trace photo', h('small', null, 'Only you see it')),
      btn('pbtn sm', 'upload', 'Replace', () => file.click())), err);
    bd.append(note(bg.locked ? 'The picture is locked. Unlock it to move it.' : 'Drag the picture\u2019s corners on the plan until its walls line up with yours. Drag the middle to move it. It doesn\u2019t have to be exact.'));
    const set = (patch, what) => Store.mutate(() => Object.assign(fl.bdh.background, patch), what);
    const rot = Math.round((Number(bg.rotation) || 0) * 10) / 10;
    bd.append(lbl('Turn'), h('div', { class: 'row' },
      btn('ib', 'undo', '', () => set({ rotation: norm(rot - 1) }, 'turn photo'), { 'aria-label': 'Turn left 1 degree', disabled: !!bg.locked }),
      h('div', { class: 'fld', style: 'flex:1;justify-content:center' }, rot + '\u00b0'),
      btn('ib', 'redo', '', () => set({ rotation: norm(rot + 1) }, 'turn photo'), { 'aria-label': 'Turn right 1 degree', disabled: !!bg.locked }),
      btn('chipb', 'rotate', '90\u00b0', () => set({ rotation: norm(rot + 90) }, 'turn photo'), { disabled: !!bg.locked })));
    const op = Math.round((bg.opacity == null ? 0.35 : bg.opacity) * 100);
    const sld = h('input', { type: 'range', class: 'sld', min: '10', max: '90', step: '5', value: String(op), 'aria-label': 'How strong' });
    sld.addEventListener('input', () => { bg.opacity = Number(sld.value) / 100; Canvas.paint(); });
    sld.addEventListener('change', () => { const v = Number(sld.value) / 100; bg.opacity = op / 100; set({ opacity: v }, 'photo strength'); });
    bd.append(lbl('How strong \u00b7 ' + op + '%'), sld, h('div', { class: 'hr' }));
    bd.append(trow('Lock picture', 'Lock it once it lines up, so it can\u2019t move while you draw.', !!bg.locked, (on) => set({ locked: on }, 'lock photo')));
    bd.append(trow('Show picture', 'Hide it to check your drawing on its own.', bg.visible !== false, (on) => set({ visible: on }, 'show photo')));
    bd.append(btn('pbtn dng', 'trash', 'Remove picture', () => Store.mutate(() => { fl.bdh.background = null; }, 'remove photo')));
    bd.append(note('Guests never see the picture.'));
  }
  const norm = (a) => { let x = ((a % 360) + 360) % 360; if (x > 180) x -= 360; return Math.round(x * 10) / 10; };

  /* Shrink in the browser (canvas, at most 2048 px wide, JPEG) so the hub
   * never has to decode a 12 MP photo, then send the bytes. */
  const MAX_W = 2048, MAX_PX = 4200000, MAX_BYTES = 1500000;
  async function shrink(fileObj) {
    const url = URL.createObjectURL(fileObj);
    try {
      const img = await new Promise((res, rej) => { const i = new Image(); i.onload = () => res(i); i.onerror = () => rej(new Error('That file isn\u2019t a picture this browser can read.')); i.src = url; });
      let w = img.naturalWidth, hh = img.naturalHeight;
      let s = Math.min(1, MAX_W / w, Math.sqrt(MAX_PX / (w * hh)));
      w = Math.max(1, Math.round(w * s)); hh = Math.max(1, Math.round(hh * s));
      const cv = document.createElement('canvas');
      cv.width = w; cv.height = hh;
      const cx = cv.getContext('2d');
      cx.fillStyle = '#fff';
      cx.fillRect(0, 0, w, hh);
      cx.drawImage(img, 0, 0, w, hh);
      for (const q of [0.85, 0.75, 0.6, 0.45]) {
        const blob = await new Promise((res) => cv.toBlob(res, 'image/jpeg', q));
        if (blob && blob.size <= MAX_BYTES) return { blob, w, h: hh };
      }
      throw new Error('That picture is still too big after shrinking. Try a smaller one.');
    } finally { URL.revokeObjectURL(url); }
  }
  async function upload(fileObj, fl, err) {
    err.hidden = true;
    if (!/^image\/(jpeg|png)$/.test(fileObj.type)) { err.textContent = 'That file didn\u2019t upload. Use a JPEG or PNG.'; err.hidden = false; return; }
    let r;
    try {
      const s = await shrink(fileObj);
      r = await API.req(API.url('mediaUrl'), { method: 'POST', body: s.blob, headers: { 'Content-Type': 'image/jpeg' } });
    } catch (e) {
      err.textContent = 'That file didn\u2019t upload. ' + (e.message || '');
      err.hidden = false;
      return;
    }
    const old = bgOf(fl);
    const box = drawingBox(fl);
    const w = old ? old.w : Math.max(20, box ? box.w : 40);
    const hh = w * (r.height / r.width);
    Store.mutate(() => {
      E().fbdh(fl).background = Object.assign({ x: box ? box.x : 0, y: box ? box.y : 0, rotation: 0, opacity: 0.35, locked: false, visible: true },
        old ? { x: old.x, y: old.y, rotation: old.rotation, opacity: old.opacity } : {}, { media_id: r.media_id, w, h: hh, locked: false, visible: true });
    }, 'add photo');
  }
  function drawingBox(fl) {
    const xs = [], ys = [];
    for (const r of fl.rooms || []) for (const p of BDHAdapter.fpsPoints(r)) { xs.push(p[0]); ys.push(p[1]); }
    if (!xs.length) return null;
    return { x: Math.min(...xs), y: Math.min(...ys), w: Math.max(...xs) - Math.min(...xs), h: Math.max(...ys) - Math.min(...ys) };
  }

  /* The photo's corner handles and the wall-screen marker are page elements
   * over the plan, placed from plan feet with Canvas.screenOf. */
  let handles = [];
  function clearHandles() { for (const el of handles) el.remove(); handles = []; }
  function placeHandles() {
    clearHandles();
    if (preview) return;
    const fl = floor();
    if (!fl) return;
    const ovr = $('xov').getBoundingClientRect();
    const at = (x, y) => { const p = Canvas.screenOf(x, y); return p ? { x: p.x - ovr.left, y: p.y - ovr.top } : null; };
    const { h } = UI();
    const bg = bgOf(fl);
    if (trace && bg && !bg.locked && bg.visible !== false) {
      const c = [bg.x + bg.w / 2, bg.y + bg.h / 2];
      const rad = (Number(bg.rotation) || 0) * Math.PI / 180;
      const rotP = (x, y) => [c[0] + (x - c[0]) * Math.cos(rad) - (y - c[1]) * Math.sin(rad), c[1] + (x - c[0]) * Math.sin(rad) + (y - c[1]) * Math.cos(rad)];
      const corners = [[bg.x, bg.y], [bg.x + bg.w, bg.y], [bg.x + bg.w, bg.y + bg.h], [bg.x, bg.y + bg.h]].map((p) => rotP(p[0], p[1]));
      corners.forEach((p, i) => {
        const s = at(p[0], p[1]);
        if (!s) return;
        const el = h('div', { class: 'xh', style: `left:${s.x}px;top:${s.y}px`, 'aria-label': 'Photo corner', role: 'button' });
        /* BDH: a press doesn't resize: the grab offset is kept, and the
         * photo changes only once the pointer moves (a press 0.5 ft off a
         * corner used to snap the photo to the pointer with no undo step). */
        let off = null;
        dragEl(el, (ft, first) => {
          if (first) { off = [corners[i][0] - ft.x, corners[i][1] - ft.y]; return; }
          cornerDrag(fl, i, corners, { x: ft.x + off[0], y: ft.y + off[1] });
        }, 'resize photo');
        handles.push(el);
      });
      const m = at(c[0], c[1]);
      if (m) {
        const el = h('div', { class: 'xh move', style: `left:${m.x}px;top:${m.y}px`, 'aria-label': 'Move photo', role: 'button', html: UI().ic('hand') });
        let from = null, start = null;
        dragEl(el, (ft, first) => {
          const b = fl.bdh.background;
          if (first) { from = ft; start = [b.x, b.y]; return; }
          b.x = start[0] + ft.x - from.x; b.y = start[1] + ft.y - from.y;
        }, 'move photo');
        handles.push(el);
      }
      $('xov').append(...handles);
    }
    const ws = fl.bdh && fl.bdh.wall_screen;
    if (ws && !trace) {
      const s = at(ws[0], ws[1]);
      if (s) {
        const el = h('div', { class: 'xh ws', style: `left:${s.x}px;top:${s.y}px`, 'aria-label': 'Wall screen marker: drag to move', role: 'button', title: 'Drag to move the wall screen' });
        /* Moves by how far the pointer went, snapped on each axis on its own
         * (it used to jump its centre to the pointer and ignore the grid). */
        let grab = null, start = null;
        dragEl(el, (ft, first) => {
          if (first) { grab = ft; start = fl.bdh.wall_screen.slice(); return; }
          const dx = Store.snap(ft.x) - Store.snap(grab.x), dy = Store.snap(ft.y) - Store.snap(grab.y);
          fl.bdh.wall_screen = [Math.round((start[0] + dx) * 12) / 12, Math.round((start[1] + dy) * 12) / 12];
        }, 'move wall screen', () => fl.bdh.wall_screen.slice());
        handles.push(el);
        $('xov').append(el);
      }
    }
  }
  /* A photo corner resizes the photo about the opposite corner and keeps
   * its shape: the corner slides along the photo's own diagonal, to where
   * the pointer is nearest it, and never past the opposite corner. It used
   * to set the width and the height on their own, which stretched the
   * picture out of shape. `corners` are the photo's corners when the drag
   * began. */
  function cornerDrag(fl, i, corners, ft) {
    const b = fl.bdh.background;
    const o = corners[(i + 2) % 4], c0 = corners[i];
    const rad = (Number(b.rotation) || 0) * Math.PI / 180;
    const local = (x, y) => [x * Math.cos(-rad) - y * Math.sin(-rad), x * Math.sin(-rad) + y * Math.cos(-rad)];
    const [w0x, w0y] = local(c0[0] - o[0], c0[1] - o[1]);
    const w0 = Math.abs(w0x) || 1, h0 = Math.abs(w0y) || 1;
    const sx = w0x < 0 ? -1 : 1, sy = w0y < 0 ? -1 : 1;
    const [lx, ly] = local(ft.x - o[0], ft.y - o[1]);
    let s = (lx * sx * w0 + ly * sy * h0) / (w0 * w0 + h0 * h0);
    s = Math.max(s, 2 / Math.min(w0, h0));
    const w = w0 * s, hh = h0 * s;
    // The new centre: halfway from the opposite corner, in plan axes.
    const hx = sx * w / 2, hy = sy * hh / 2;
    const cx = o[0] + hx * Math.cos(rad) - hy * Math.sin(rad), cy = o[1] + hx * Math.sin(rad) + hy * Math.cos(rad);
    b.w = w; b.h = hh; b.x = cx - w / 2; b.y = cy - hh / 2;
  }
  /* Drag a handle: the plan follows live, and one undo step is recorded at
   * the end (the original is put back first, then changed through Store).
   * The handles are rebuilt whenever the plan repaints or scrolls, so the
   * element pressed may be gone before the pointer lifts, and its capture
   * with it. The drag therefore listens on the window, for its own pointer,
   * and every way it can end (up, cancel, a mouse back with no button down,
   * the window losing focus) goes through one finish: commit what moved,
   * then let autosave go. */
  let handleDrag = null;       // the handle drag in progress, see dragEl
  /* Preview, Publish and the trace photo change what a drag is editing or
   * hide it: any drag still going is finished first, as a pointerup would. */
  function stopDrags() {
    if (handleDrag) handleDrag.stop();
    if (window.Canvas && Canvas.settle && Canvas.busy()) Canvas.settle();
  }
  function dragEl(el, apply, what, snapshot) {
    el.addEventListener('pointerdown', (ev) => {
      ev.preventDefault();
      ev.stopPropagation();
      if (handleDrag) handleDrag.stop();
      const fl = floor();
      const before = snapshot ? snapshot() : JSON.parse(JSON.stringify(fl.bdh.background));
      const key = snapshot ? 'wall_screen' : 'background';
      const pid = ev.pointerId;
      try { el.setPointerCapture(pid); } catch (e) { /* fine: the window listens */ }
      Canvas.holdSave(true);
      apply(Canvas.feetAt(ev), true);
      let moved = false, done = false;
      const opts = { capture: true };
      const finish = () => {
        if (done) return;
        done = true;
        if (handleDrag === me) handleDrag = null;
        window.removeEventListener('pointermove', mv, opts);
        window.removeEventListener('pointerup', up, opts);
        window.removeEventListener('pointercancel', up, opts);
        window.removeEventListener('blur', finish);
        try {
          /* A floor that left the project with it (an undo, a project from
           * elsewhere) has nothing to commit to: the drag is dropped. */
          const alive = (S().project.floors || []).includes(fl);
          if (!moved || !alive) { placeHandles(); return; }
          const after = JSON.parse(JSON.stringify(fl.bdh[key]));
          fl.bdh[key] = before;
          Store.mutate(() => { fl.bdh[key] = after; }, what);
        } finally { Canvas.holdSave(false); }
      };
      const me = { stop: finish };
      handleDrag = me;
      const mv = (e2) => {
        if (e2.pointerId !== pid) return;
        if (e2.pointerType === 'mouse' && e2.buttons === 0) { finish(); return; }
        moved = true; apply(Canvas.feetAt(e2), false); Canvas.paint();
      };
      const up = (e2) => { if (e2.pointerId === pid) finish(); };
      window.addEventListener('pointermove', mv, opts);
      window.addEventListener('pointerup', up, opts);
      window.addEventListener('pointercancel', up, opts);
      window.addEventListener('blur', finish);
    });
  }
  function placeWallScreen() {
    const { h, btn, ic } = UI();
    const ov = $('xov');
    const cover = h('div', { class: 'xtap', 'aria-label': 'Tap where the wall screen hangs' });
    const coach = h('div', { class: 'coach', html: ic('screen') + '<span>Tap where the wall screen hangs.</span>' });
    coach.append(btn('pbtn', null, 'Cancel', () => { cover.remove(); coach.remove(); }));
    cover.addEventListener('pointerdown', (ev) => {
      ev.preventDefault();
      const ft = Canvas.feetAt(ev);
      cover.remove(); coach.remove();
      const fl = floor();
      Store.mutate(() => { E().fbdh(fl).wall_screen = [Math.round(ft.x * 12) / 12, Math.round(ft.y * 12) / 12]; }, 'place wall screen');
    });
    ov.append(cover, coach);
  }

  /* ---------- the toolbar over the selected thing ---------- */

  let tbEl = null;
  function placeToolbar() {
    if (tbEl) { tbEl.remove(); tbEl = null; }
    if (preview || trace || pend || dragging || S().multi.length > 1) return;
    const sel = S().selection;
    const it = sel && Store.selected();
    if (!it) return;
    const { h, btn } = UI();
    const b = (icon, label, fn, cls) => btn(cls || '', icon, label, fn);
    let kids = null;
    if (sel.kind === 'opening') {
      const k = E().opKind(it);
      if (k === 'door' || k === 'sliding' || k === 'double') {
        kids = [];
        if (k !== 'double') kids.push(b('flip', 'Flip hinge', () => Store.mutate(() => { it.hinge = it.hinge === 'end' ? 'start' : 'end'; }, 'door hinge'), 'act'));
        kids.push(b('flipv', 'Flip in/out', () => Store.mutate(() => { it.swing = it.swing === 'out' ? 'in' : 'out'; }, 'door swing'), 'act'));
      } else kids = [];
      kids.push(h('span', { class: 'sep' }), b('minus', 'Narrower', () => E().widen(it, -1)), b('plus', 'Wider', () => E().widen(it, 1)),
        h('span', { class: 'sep' }), b('trash', 'Delete', () => Canvas.deleteSelected(), 'dng'));
    } else if (sel.kind === 'room') {
      kids = [b('copy', 'Duplicate', () => Canvas.duplicateSelected()), h('span', { class: 'sep' }), b('trash', 'Delete', () => Canvas.deleteSelected(), 'dng')];
    } else if (sel.kind === 'item' && it.kind === 'furniture') {
      kids = [b('rotate', 'Turn 90\u00b0', () => Store.mutate(() => { it.props.rot = ((Math.round(Number(it.props.rot) || 0) + 90) % 360); }, 'turn')),
        b('flip', 'Mirror', () => Store.mutate(() => { it.props.bdh = Object.assign({}, it.props.bdh, { mirror: !(it.props.bdh && it.props.bdh.mirror) }); }, 'mirror')),
        b('copy', 'Duplicate', () => Canvas.duplicateSelected()), h('span', { class: 'sep' }), b('trash', 'Delete', () => Canvas.deleteSelected(), 'dng')];
    } else if (sel.kind === 'item') {
      const bb = (it.props && it.props.bdh) || {};
      const d = E().deviceById(bb.device || 'item:' + it.id);
      if (!d) return;
      kids = [b('plus', 'Add pin', () => addPin(d)), b('link', 'Entity', () => pickEntity(d)), b('shapes', 'Icon', () => E().iconPicker(d)),
        b('list', 'More controls', () => E().setDevice(d.id, { in_more_controls: !d.b.in_more_controls }, 'more controls'), d.b.in_more_controls ? 'act' : ''),
        b(d.b.hidden ? 'eye' : 'eyeoff', d.b.hidden ? 'Unhide' : 'Hide', () => E().setDevice(d.id, { hidden: !d.b.hidden }, 'hide')),
        h('span', { class: 'sep' }), b('trash', 'Remove', () => E().removeDevice(d.id, false), 'dng')];
    }
    if (!kids) return;
    const ovl = $('canvas').querySelector('#fps-overlay');
    const ovr = $('xov').getBoundingClientRect();
    let box = null;
    if (sel.kind === 'item' && it.kind !== 'furniture') {
      const p = Canvas.screenOf(it.at[0], it.at[1]);
      const r = E().pinRadius() + 8;
      if (p) box = { left: p.x - r, right: p.x + r, top: p.y - r, bottom: p.y + r };
    } else if (ovl) {
      const r = ovl.getBoundingClientRect();
      if (r.width || r.height) box = r;
    }
    if (!box) return;
    tbEl = h('div', { class: 'xtb', role: 'toolbar', 'aria-label': 'Selected item' }, ...kids);
    $('xov').append(tbEl);
    const w = tbEl.offsetWidth, hh = tbEl.offsetHeight;
    let x = (box.left + box.right) / 2 - ovr.left - w / 2;
    let y = box.top - ovr.top - hh - 14;
    if (y < 8) y = box.bottom - ovr.top + 14;
    const padL = tablet() && palOpen ? 330 : 0, padR = tablet() && inspOpen ? 350 : 0;
    x = Math.max(8 + padL, Math.min(ovr.width - w - 8 - padR, x));
    y = Math.max(8, Math.min(ovr.height - hh - 8, y));
    tbEl.style.left = x + 'px';
    tbEl.style.top = y + 'px';
  }
  function pickEntity(d) {
    const doms = d.kind === 'shade' ? ['cover'] : d.kind === 'light' ? ['light', 'switch'] : d.kind === 'fan' ? ['fan', 'switch'] : ['switch'];
    E().entityPicker('Entity for ' + (d.name || 'this device'), doms, (e) => E().setDevice(d.id, { entity: e.entity_id, name: d.entity ? d.name : (e.name || e.entity_id) }, 'link entity'));
  }
  let dragging = false;

  /* ---------- coach line over the plan ---------- */

  function paintCoach() {
    const ov = $('xov');
    const old = ov.querySelector('.coach.auto');
    if (old) old.remove();
    if (preview || !started) return;
    const { h, btn, ic, esc } = UI();
    let html = null, act = null, polyAct = null;
    if (pend && pend.shade) { html = ic('window') + '<span>Tap the window this shade covers.</span>'; act = ['Cancel', () => stopPlacing()]; }
    else if (pend) { html = ic('pin') + '<span>Placing <b>' + esc(pend.name) + '</b>. Tap where ' + (pend.kind === 'light' ? 'the light' : 'it') + ' is.</span>'; act = ['Done', () => stopPlacing()]; }
    else if (trace && bgOf(floor())) html = ic('picture') + '<span>Drag the corners until the photo\u2019s walls sit on yours.</span>';
    else if (S().tool === 'rect') html = ic('room') + '<span>Drag on the grid to draw a room.</span>';
    else if (S().tool === 'poly') {
      /* BDH: how to finish, in the words of the input in use, and as
       * Finish and Cancel buttons at every size. Finish is live from the
       * third corner and says why it isn't before then. */
      const touch = Canvas.usingTouch();
      html = ic('shape') + '<span data-poly-hint>' + (touch
        ? 'Tap the first corner again to close the room.'
        : 'Click the first corner again to close the room \u00b7 Enter to finish \u00b7 Esc to cancel.') + '</span>';
      const n = Canvas.polyCount ? Canvas.polyCount() : 0;
      const why = 'Add at least 3 corners';
      const problem = Canvas.polyProblem ? Canvas.polyProblem() : null;
      const fin = btn('pbtn pri', null, 'Finish', () => { Canvas.finishPoly(); });
      fin.disabled = n < 3;
      fin.dataset.polyFinish = '1';
      if (n < 3) { fin.title = why; fin.setAttribute('aria-describedby', 'poly-why'); }
      const can = btn('pbtn', null, 'Cancel', () => { Canvas.cancelPoly(); Store.setTool('select'); paintAll(); });
      can.dataset.polyCancel = '1';
      polyAct = n < 3 ? [h('span', { class: 'poly-why', id: 'poly-why', html: esc(why) }), fin, can] : [fin, can];
      if (problem) polyAct.unshift(h('span', { class: 'poly-why bad', role: 'alert', 'data-poly-problem': '', html: esc(problem) }));
    }
    else if (S().tool === 'aperture') html = ic(stairs ? 'layers' : 'door') + '<span>Tap a wall to add ' + (stairs ? 'stairs' : 'it') + '.</span>';
    else if (S().tool === 'place' && S().armed && S().armed.kind === 'furniture') html = ic('sofa') + '<span>Tap the plan to put it there. Tap again for another.</span>';
    if (!html) return;
    const c = h('div', { class: 'coach auto', html });
    /* BDH: an outline's own Finish and Cancel; `act` stays a [label, action] pair. */
    if (polyAct) { c.classList.add('poly-coach'); c.append(...polyAct); }
    else if (act) c.append(btn('pbtn pri', null, act[0], act[1]));
    else if (S().tool !== 'select') c.append(btn('pbtn', null, 'Done', () => { stairs = false; Store.setTool('select'); paintAll(); }));
    // Centre the bubble in the part of the plan a tablet drawer leaves visible.
    const padL = tablet() && palOpen ? 320 : 0;
    const padR = tablet() && document.body.classList.contains('insp-on') ? 340 : 0;
    if (padL || padR) {
      c.style.left = 'calc(50% + ' + ((padL - padR) / 2) + 'px)';
      c.style.maxWidth = 'calc(100% - ' + (padL + padR + 24) + 'px)';
      c.style.whiteSpace = 'normal';
    }
    ov.append(c);
  }

  /* ---------- the status bar ---------- */

  function paintStatusBar() {
    const { ic, h } = UI();
    const chip = $('bdhSnapChip');
    const on = S().view.snap !== false;
    chip.className = 'chipb' + (on ? ' on' : '');
    chip.innerHTML = ic('grid') + 'Snap \u00b7 ' + (on ? 'on' : 'off') + ' ' + ic('up');
    const hint = $('bdhHint');
    const legend = $('bdhLegend');
    const devMode = rail === 'devices' && !trace;
    if (tablet()) hint.innerHTML = ic('hand') + '<span>Two fingers to pan and zoom</span>';
    else hint.innerHTML = devMode ? '' : '<span>Sizes don\u2019t need to be exact. A rough match to the house is enough.</span>';
    legend.replaceChildren();
    if (devMode && !tablet()) {
      legend.append(h('span', { class: 'tag out' }, '\u25cf dot = outside'), h('span', { class: 'tag' }, 'dashed = not linked'),
        h('span', { class: 'tag warn' }, '! = missing'), h('span', { class: 'tag amb' }, 'amber = not responding'));
    }
    $('zoomOut').innerHTML = ic('minus');
    $('zoomIn').innerHTML = ic('plus');
    $('zoomFit').innerHTML = ic('fit') + 'Fit';
  }
  let snapPop = null;
  function snapMenu() {
    if (snapPop) { closeSnap(); return; }
    const { h, trow, seg, note } = UI();
    const chip = $('bdhSnapChip');
    const pop = h('div', { class: 'pop', role: 'dialog', 'aria-label': 'Snapping' });
    const paint = () => {
      const v = S().view;
      pop.replaceChildren(h('h4', null, 'Snapping'),
        trow('Grid', 'Corners land on the grid and line up with nearby walls', v.snap !== false, (on) => { v.snap = on; const t = $('snapToggle'); if (t) t.checked = on; paint(); paintStatusBar(); Panels.renderInspector(); }),
        seg([[0.5, '6 in'], [1, '1 ft'], [2, '2 ft']], v.gridSize || 0.5, (g) => { v.gridSize = g; const s = $('gridSize'); if (s) s.value = String(g); Canvas.paint(); paint(); }, 'Grid size'),
        trow('Furniture against walls', 'A piece pushed to a wall sits flush with it', v.hug !== false, (on) => { v.hug = on; paint(); }),
        trow('Show the grid', null, v.showGrid !== false, (on) => { v.showGrid = on; const g = $('gridToggle'); if (g) g.checked = on; Canvas.paint(); paint(); }),
        note('Furniture turns in 15\u00b0 steps. Doors and windows always sit on a wall. Rooms that touch share that wall.'));
    };
    paint();
    $('xov').append(pop);
    snapPop = pop;
    chip.setAttribute('aria-expanded', 'true');
    setTimeout(() => document.addEventListener('pointerdown', outside, true), 0);
    function outside(ev) { if (!pop.contains(ev.target) && !chip.contains(ev.target)) closeSnap(); }
    snapPop.off = () => document.removeEventListener('pointerdown', outside, true);
  }
  function closeSnap() {
    if (!snapPop) return;
    snapPop.off();
    snapPop.remove();
    snapPop = null;
    $('bdhSnapChip').setAttribute('aria-expanded', 'false');
  }

  /* ---------- layout ---------- */

  function paintPanels() {
    const b = document.body.classList;
    const hasFloor = !!floor() && started;
    if (tablet()) {
      const want = !!(S().selection || pend || trace);
      if (want && !inspSeen) inspOpen = true;
      inspSeen = want;
      b.toggle('pal-on', palOpen && started);
      b.toggle('insp-on', inspOpen && hasFloor && want);
    } else {
      b.toggle('pal-on', started);
      b.toggle('insp-on', hasFloor);
    }
  }
  let inspSeen = false;

  function paintAll() {
    if (!S().project) return;
    paintFloors();
    paintRail();
    paintPalette();
    paintPanels();
    paintStatusBar();
    paintUndo();
    paintCoach();
    Panels.renderInspector();
    /* With nothing selected the old item's toolbar goes now, not a frame
     * later: a tap that frame landed on its buttons, not the plan (CI: a
     * door's Delete over the next wall; #55). */
    if (tbEl && !S().selection) { tbEl.remove(); tbEl = null; }
    requestAnimationFrame(() => { placeHandles(); placeToolbar(); });
  }

  function closePanels() {
    inspOpen = false;
    if (tablet()) palOpen = false;
    paintAll();
  }

  /* ---------- palette width (#55) ---------- */
  /* Beside the plan (over 1300 px) the palette can be dragged wider to read
   * long names and entity ids. The width is this browser's, kept in
   * localStorage like the editor's other view choices; the tablet overlay
   * keeps its own width. */
  const PAL_KEY = 'bdh.editor.palWidth';
  const PAL_MIN = 330, PAL_MAX = 600;
  let palWidth = null;
  try { const v = parseInt(window.localStorage.getItem(PAL_KEY), 10); if (v > 0) palWidth = v; } catch (e) { /* default width */ }
  // Room for the rail, the inspector and a usable plan.
  const palCap = () => Math.max(PAL_MIN, Math.min(PAL_MAX, window.innerWidth - 84 - 390 - 520));
  const palClamp = (w) => Math.round(Math.max(PAL_MIN, Math.min(palCap(), w)));
  function applyPalWidth() {
    const root = document.documentElement.style;
    const grip = $('xpalGrip');
    if (tablet() || palWidth == null) root.removeProperty('--pal');
    else root.setProperty('--pal', palClamp(palWidth) + 'px');
    /* The legend shows from 1700 px with the default palette (the CSS rule
       below); a wider palette takes that room from the canvas, so the legend
       gives way at the same canvas width and the zoom buttons stay on screen. */
    document.body.classList.toggle('xpal-wide', !tablet() && palWidth != null && window.innerWidth - palClamp(palWidth) < 1700 - PAL_MIN);
    if (grip) {
      grip.setAttribute('aria-valuenow', String(tablet() ? 320 : palClamp(palWidth || PAL_MIN)));
      grip.setAttribute('aria-valuemax', String(palCap()));
    }
  }
  function setPalWidth(w, save) {
    palWidth = w == null ? null : palClamp(w);
    applyPalWidth();
    if (!save) return;
    try {
      if (palWidth == null) window.localStorage.removeItem(PAL_KEY);
      else window.localStorage.setItem(PAL_KEY, String(palWidth));
    } catch (e) { /* this session only */ }
  }
  function palGrip() {
    const { h } = UI();
    const g = h('div', { id: 'xpalGrip', class: 'xpalgrip', role: 'separator', tabindex: '0', 'aria-orientation': 'vertical',
      'aria-label': 'Side panel width', 'aria-valuemin': String(PAL_MIN), title: 'Drag to widen the list. Double-click for the usual width.' });
    let drag = null;
    g.addEventListener('pointerdown', (ev) => {
      if (ev.button) return;
      ev.preventDefault();
      g.setPointerCapture(ev.pointerId);
      drag = { x: ev.clientX, w: $('xpal').getBoundingClientRect().width };
      g.classList.add('drag');
    });
    g.addEventListener('pointermove', (ev) => { if (drag) setPalWidth(drag.w + ev.clientX - drag.x, false); });
    const stop = () => {
      if (!drag) return;
      drag = null;
      g.classList.remove('drag');
      setPalWidth(palWidth, true);
      requestAnimationFrame(() => { placeHandles(); placeToolbar(); });
    };
    g.addEventListener('pointerup', stop);
    g.addEventListener('pointercancel', stop);
    g.addEventListener('dblclick', () => setPalWidth(null, true));
    g.addEventListener('keydown', (ev) => {
      // From the width on screen: a saved width the window caps is not
      // where a first press starts (#55 review).
      const cur = palClamp(palWidth || PAL_MIN);
      const step = ev.shiftKey ? 64 : 16;
      let w = null;
      if (ev.key === 'ArrowLeft') w = cur - step;
      else if (ev.key === 'ArrowRight') w = cur + step;
      else if (ev.key === 'Home') w = PAL_MIN;
      else if (ev.key === 'End') w = PAL_MAX;
      else return;
      ev.preventDefault();
      ev.stopPropagation();
      setPalWidth(w, true);
    });
    return g;
  }

  /* ---------- wiring ---------- */

  function ready() {
    const { ic } = UI();
    $('bdhUndo').innerHTML = ic('undo');
    $('bdhRedo').innerHTML = ic('redo');
    $('bdhModeEdit').innerHTML = ic('edit') + '<span>Edit</span>';
    $('bdhModePreview').innerHTML = ic('eye') + '<span>Preview</span>';
    $('bdhCloseI').innerHTML = ic('x');
    $('bdhUndo').addEventListener('click', () => FPSMain.runAction('undo'));
    $('bdhRedo').addEventListener('click', () => FPSMain.runAction('redo'));
    $('bdhModeEdit').addEventListener('click', () => setPreview(false));
    $('bdhModePreview').addEventListener('click', () => setPreview(true));
    $('bdhSnapChip').addEventListener('click', snapMenu);
    document.addEventListener('keydown', (ev) => {
      if (ev.key !== 'Escape' || document.querySelector('.xmodal') || preview) return;
      if (menu) { closeMenu(); return; }
      if (snapPop) { closeSnap(); return; }
      if (pend) { stopPlacing(); return; }
      if (trace) { closeTrace(); return; }
      if (S().tool === 'rect' || S().tool === 'poly' || S().tool === 'aperture') { stairs = false; Store.setTool('select'); return; }
      if (tablet() && (palOpen || inspOpen)) closePanels();
    });

    // Our short furniture set: the hot tub is a 7 ft tub, not a pool.
    const pool = S().library.types['furniture.pool'];
    if (pool) { pool.label = 'Hot tub'; pool.defaults = Object.assign({}, pool.defaults, { w: 7, h: 7 }); }
    S().view.hug = S().view.hug !== false;

    const doc = API.state.doc || {};
    started = (doc.floors || []).length > 0;
    if (!started) startCard();
    else palOpen = !tablet();

    Store.on((reason) => {
      /* A handle drag is finished, on its own floor where it was last drawn,
       * before anything that swaps the floor or the project is acted on;
       * see dragEl. */
      if (handleDrag && (reason === 'floor' || reason === 'remote' || reason === 'project')) handleDrag.stop();
      if (reason === 'tool' && pend && !pend.shade && S().tool !== 'place') { pend = null; }
      // The palette's width tab sits over the plan's edge: while a tool is
      // armed (room, door, pin...) every tap there belongs to the plan.
      if (reason === 'tool') document.body.classList.toggle('xtool-armed', S().tool !== 'select');
      if (reason === 'project' || reason === 'remote') refreshPending();
      if (reason === 'selection') onSelection();
      if (reason === 'project' || reason === 'floor' || reason === 'selection' || reason === 'tool' || reason === 'remote') paintAll();
      else if (reason === 'view') requestAnimationFrame(() => { placeHandles(); placeToolbar(); });
    });
    /* An edit, an undo or redo, or a new project waits for a handle drag
     * still going to be committed first, so the snapshot holds it. */
    if (Store.beforeChange) Store.beforeChange(() => { if (handleDrag) handleDrag.stop(); });
    const scroller = $('canvasScroll');
    let st = null;
    scroller.addEventListener('scroll', () => {
      if (tbEl) tbEl.style.visibility = 'hidden';
      clearTimeout(st);
      st = setTimeout(() => { placeHandles(); placeToolbar(); }, 120);
    }, { passive: true });
    const svg = $('canvas');
    svg.addEventListener('pointerdown', () => { dragging = true; if (tbEl) tbEl.style.visibility = 'hidden'; });
    window.addEventListener('pointerup', () => { if (dragging) { dragging = false; requestAnimationFrame(placeToolbar); } });
    window.addEventListener('resize', () => { applyPalWidth(); paintAll(); });
    $('xpal').after(palGrip());
    applyPalWidth();
    /* The bar's width, and anything in it whose text changes (the save state,
     * a renamed floor), can change whether one row fits. */
    if (window.ResizeObserver) new ResizeObserver(queueFit).observe($('xnav'));
    new MutationObserver(queueFit).observe($('xnav'), { childList: true, subtree: true, characterData: true });
    if (document.fonts && document.fonts.ready) document.fonts.ready.then(queueFit);
    // BDH: the outline's corner count enables Finish in the coach bar.
    window.addEventListener('fps:poly', () => paintCoach());
    paintAll();
    requestAnimationFrame(() => Canvas.fit());
    if (started) refreshLosing();
  }

  window.BDHShell = {
    ready,
    stopDrags,
    refreshChrome: () => { if (S().project) paintUndo(); },
    // Preview covers the editor: its keyboard shortcuts must not act on the
    // draft behind it (an arrow on a preview slider nudged the selected room).
    previewing: () => preview,
    mode: () => (trace ? 'trace' : 'edit'),
    tracePanel,
    openTrace,
    placeWallScreen,
    pending: () => pend,
    addPin,
    stopPlacing: () => stopPlacing(false),
    apertureKind: () => (stairs && S().tool === 'aperture' ? 'stairs' : null),
    showDevice,
    openAttention,
    closePanels,
    _test: { cornerDrag, norm, startPlacing, addFloor },
  };
}());
