/* BlackDiamondHub editor chrome around the Floorplan Studio port: the dark
 * theme, the top bar (status, Discard draft, Close, Publish), the Publish
 * check sheet, the guest fields on a device and the icon picker. Not part
 * of Floorplan Studio; see FORK.md. */
(function () {
  'use strict';

  const $ = (id) => document.getElementById(id);
  const esc = (s) => String(s == null ? '' : s).replace(/[&<>"']/g, (c) => ({ '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;' }[c]));
  const dialog = (msg, opts) => (window.bdh ? window.bdh.confirm(msg, opts) : Promise.resolve(false));
  /* The forked panels ask through this instead of the browser's native dialog. */
  window.BDHDialog = { confirm: dialog };

  /* ---------- theme: the approved dark look ---------- */

  const UI = {
    appBg: '#0f141c', panelBg: '#121925', panelBorder: '#2a3546', ink: '#e8eef5', inkSoft: '#9aa8bd',
    accent: '#5ba4e6', accentInk: '#06121f', danger: '#ff6b6b', railBg: '#0d131c', swatchRing: '#4a5d7a', scrim: '#000000',
  };
  const PLAN = {
    sheet: '#0b1018', floorWood: '#1a2333', floorTile: '#1a2333', floorMarble: '#1a2333', floorOutdoor: '#14242a',
    floorDefault: '#1a2333', wallThick: '#c5d0df', wallThin: '#7f8da3', aperture: '#0b1018', apertureGlass: '#7cc4ff',
    furnFill: '#1f2a3c', furnLine: '#566985', gridLine: '#151d2a', gridLineStrong: '#1c2636', roomLabel: '#9aa8bd',
    roomLabelHalo: '#0f141c', chipBg: '#121925', chipInk: '#e8eef5', chipBorder: '#33496b', handle: '#ffffff',
    lampWarm: '#ffc46b', lampRim: '#ffc46b', offFill: '#1a2433', offRim: '#6f8098', glyphOff: '#9aa8bd',
    deadFill: '#2a1a1f', deadRim: '#ff6b6b', glow: '#ffc46b', glowOpacity: 0.45, nightScrim: '#050912',
    annotationPin: '#5ba4e6', annotationInk: '#06121f',
  };
  window.BDHTheme = {
    themes(src) {
      const base = (src.themes && (src.themes.blueprint || Object.values(src.themes)[0])) || {};
      const bdh = JSON.parse(JSON.stringify(base));
      bdh.name = 'BDH dark';
      bdh.ui = Object.assign({}, bdh.ui, UI);
      bdh.plan = Object.assign({}, bdh.plan, PLAN);
      return { active: 'bdh', themes: { bdh } };
    },
  };

  /* ---------- top bar ---------- */

  const boot = JSON.parse(($('fpe-boot') || {}).textContent || '{}');
  let saveState = 'clean';

  function statusText() {
    const st = (API.state && API.state.status) || boot.status || {};
    if (saveState === 'saving') return ['saving', 'Saving…'];
    if (saveState === 'dirty') return ['saving', 'Saving…'];
    if (saveState === 'error') return ['bad', 'Not saved'];
    if (saveState === 'stale') return ['bad', 'Not saved · changed elsewhere'];
    if (!st.published) return ['draft', 'Draft saved · not published'];
    if (st.unpublished_changes) return ['draft', 'Draft saved · not published'];
    return ['ok', 'Published'];
  }

  function paintStatus() {
    const el = $('bdhStatus');
    if (!el) return;
    const [cls, text] = statusText();
    el.className = 'bdh-status ' + cls;
    el.innerHTML = '<span class="dot"></span><span>' + esc(text) + '</span>';
    const busy = saveState !== 'clean';
    $('bdhPublish').disabled = busy;
    const st = (API.state && API.state.status) || {};
    $('bdhDiscard').hidden = !st.unpublished_changes;
  }

  function toast(msg, isErr) {
    if (window.Panels && Panels.toast) Panels.toast(msg, isErr);
  }

  function saveFailed(e) {
    if (e.status === 409) {
      dialog('Someone else changed this draft since you opened it, so your last change wasn\u2019t saved.\n\nReload to get their version.', { ok: 'Reload', cancel: 'Not now', danger: false })
        .then((yes) => { if (yes) { Store.S.dirty = false; window.location.reload(); } });
      return;
    }
    if (e.status === 400 && e.body && e.body.errors) {
      const first = e.body.errors.slice(0, 3).map((x) => (x.path || '') + ' ' + (x.error || '')).join('; ');
      toast('Not saved: ' + first, true);
      return;
    }
    toast('Not saved: ' + e.message, true);
  }

  async function refreshStatus() {
    try {
      const r = await API.req(API.url('statusUrl'));
      API.state.status = r.status;
    } catch (e) { /* the next save brings it */ }
    paintStatus();
  }

  async function discard() {
    const yes = await dialog('Discard your draft? The editor goes back to the plan guests see now.', { ok: 'Discard draft', danger: true });
    if (!yes) return;
    try {
      await API.req(API.url('discardUrl'), { method: 'POST', body: JSON.stringify({ base_revision: API.state.revision }) });
      Store.S.dirty = false;
      window.location.reload();
    } catch (e) {
      if (e.status === 409) saveFailed(e); else toast('Couldn\u2019t discard: ' + e.message, true);
    }
  }

  async function close() {
    if (Store.S.dirty) {
      const yes = await dialog('Your last change isn\u2019t saved yet. Close anyway?', { ok: 'Close', danger: true });
      if (!yes) return;
      Store.S.dirty = false;
    }
    window.location.href = API.url('closeUrl');
  }

  /* ---------- Publish check sheet ---------- */

  function sheet(html) {
    const back = document.createElement('div');
    back.className = 'bdh-scrim';
    back.innerHTML = '<div class="bdh-sheet" role="dialog" aria-modal="true">' + html + '</div>';
    document.body.appendChild(back);
    back.addEventListener('click', (ev) => { if (ev.target === back || ev.target.closest('[data-close]')) back.remove(); });
    return back;
  }

  const row = (cls, mark, title, small) => '<div class="bdh-chk ' + cls + '"><span class="bx">' + mark + '</span><span class="tx">' + esc(title) + (small ? '<small>' + esc(small) + '</small>' : '') + '</span></div>';
  const names = (list, key) => list.slice(0, 6).map((x) => x[key || 'label']).join(', ') + (list.length > 6 ? ` and ${list.length - 6} more` : '');
  const plural = (n, one, many) => n + ' ' + (n === 1 ? one : many);

  async function publish() {
    if (Store.S.dirty) { toast('Wait for the draft to save, then publish.', true); return; }
    let c;
    try { c = await API.req(API.url('checkUrl')); } catch (e) { toast('Couldn\u2019t check the plan: ' + e.message, true); return; }
    const doc = API.state.doc || { floors: [], devices: [] };
    const placed = doc.devices.filter((d) => d.entity_id && !d.hidden).length;
    let body = '<h3>Publish the floor plan? <button class="bdh-ib" data-close aria-label="Close">\u2715</button></h3>'
      + '<p class="note">Guests on the wall screen and phones get this version straight away.</p>'
      + row('ok', '\u2713', `${plural(doc.floors.length, 'floor', 'floors')} \u00b7 ${plural(placed, 'device', 'devices')} linked`, '');
    if (!c.ha_ok) body += row('amb', '!', 'Home Assistant didn\u2019t answer, so links weren\u2019t checked', '');
    if (c.broken_links.length) body += row('bad', '!', `${plural(c.broken_links.length, 'device is', 'devices are')} missing in Home Assistant`, names(c.broken_links) + '. Guests see them greyed out as \u201cNot available\u201d.');
    if (c.losing_access.length) body += row('amb', '!', `${plural(c.losing_access.length, 'device', 'devices')} guests can use today won\u2019t be reachable after publishing`, names(c.losing_access, 'name') + '. Place them or add them to More controls.');
    if (c.not_placed.length) body += row('amb', '!', `${plural(c.not_placed.length, 'linked device isn\u2019t', 'linked devices aren\u2019t')} on the plan or in More controls`, names(c.not_placed) + '.');
    if (c.not_linked.length) body += row('dim', '\u2013', `${plural(c.not_linked.length, 'device isn\u2019t', 'devices aren\u2019t')} linked yet`, names(c.not_linked) + '. Guests won\u2019t see them until they\u2019re linked. That\u2019s fine.');
    const worry = c.broken_links.length || c.losing_access.length;
    body += '<div class="row"><span class="sp"></span><button class="bdh-btn" data-close>Back to editing</button>'
      + '<button class="bdh-btn pri" id="bdhPublishGo">' + (worry ? 'Publish anyway' : 'Publish') + '</button></div>';
    const s = sheet(body);
    s.querySelector('#bdhPublishGo').addEventListener('click', async () => {
      try {
        const r = await API.req(API.url('publishUrl'), { method: 'POST', body: JSON.stringify({ draft_revision: c.draft_revision }) });
        API.state.status = r.status;
        s.remove();
        paintStatus();
        toast('Published. Guests see this version now.');
      } catch (e) {
        s.remove();
        if (e.status === 409) {
          dialog('The draft changed after you opened this check, so nothing was published.\n\nReload to see the latest draft, then publish again.', { ok: 'Reload', cancel: 'Not now', danger: false })
            .then((yes) => { if (yes) { Store.S.dirty = false; window.location.reload(); } });
        } else if (e.status === 400) saveFailed(e);
        else toast('Couldn\u2019t publish: ' + e.message, true);
      }
    });
  }

  /* ---------- device fields and icon picker ---------- */

  const LIGHT_ICONS = ['ceiling', 'pendant', 'chandelier', 'sconce', 'track', 'strip', 'lamp', 'fireplace', 'flood'];
  const ICON_NAME = { ceiling: 'Ceiling', pendant: 'Pendant', chandelier: 'Chandelier', sconce: 'Sconce', track: 'Track', strip: 'Strip', lamp: 'Lamp', fireplace: 'Fireplace', flood: 'Flood' };

  function suggested(item) {
    const e = (Store.S.entities || []).find((x) => x.entity_id === item.entity);
    if (e && e.icon && LIGHT_ICONS.includes(e.icon)) return e.icon;
    return 'ceiling';
  }

  function bdhOf(item) {
    item.props = item.props || {};
    item.props.bdh = item.props.bdh || {};
    return item.props.bdh;
  }

  function set(item, patch, what) {
    Store.mutate(() => { Object.assign(bdhOf(item), patch); }, what);
  }

  function iconPicker(item) {
    const b = bdhOf(item);
    const sug = suggested(item);
    let pick = b.icon || sug;
    const label = item.name || item.entity || 'this light';
    const tiles = () => LIGHT_ICONS.map((g) => '<button class="bdh-ict" data-ic="' + g + '" aria-pressed="' + (g === pick) + '">'
      + (g === sug ? '<span class="sug">Suggested</span>' : '') + BDHPlanIcons.svg(g, 'gi') + ICON_NAME[g] + '</button>').join('');
    const s = sheet('<h3>Icon for ' + esc(label) + ' <button class="bdh-ib" data-close aria-label="Close">\u2715</button></h3>'
      + '<div class="bdh-icgrid">' + tiles() + '</div>'
      + '<div class="row"><button class="bdh-btn" id="bdhIcAuto">Use suggested (' + ICON_NAME[sug] + ')</button><span class="sp"></span>'
      + '<button class="bdh-btn" data-close>Cancel</button><button class="bdh-btn pri" id="bdhIcUse">Use ' + ICON_NAME[pick] + '</button></div>');
    const grid = s.querySelector('.bdh-icgrid');
    grid.addEventListener('click', (ev) => {
      const t = ev.target.closest('[data-ic]');
      if (!t) return;
      pick = t.dataset.ic;
      grid.querySelectorAll('[data-ic]').forEach((x) => x.setAttribute('aria-pressed', String(x.dataset.ic === pick)));
      s.querySelector('#bdhIcUse').textContent = 'Use ' + ICON_NAME[pick];
    });
    s.querySelector('#bdhIcAuto').addEventListener('click', () => { set(item, { icon: null }, 'icon'); s.remove(); });
    s.querySelector('#bdhIcUse').addEventListener('click', () => { set(item, { icon: pick }, 'icon'); s.remove(); });
  }

  function itemFields(box, item) {
    const b = bdhOf(item);
    const isLight = item.kind === 'fixture';
    const h = Panels.h;
    box.appendChild(h('div', { class: 'subhead' }, 'Guests'));
    if (isLight) {
      const cur = b.icon || suggested(item);
      const btn = h('button', { class: 'btn bdh-iconbtn', type: 'button', onclick: () => iconPicker(item) });
      btn.innerHTML = BDHPlanIcons.svg(cur, 'gi') + '<span>Icon: ' + esc(ICON_NAME[cur]) + (b.icon ? '' : ' (automatic)') + '</span>';
      box.appendChild(btn);
    }
    const tick = (key, label, dflt) => h('label', { class: 'inline bdh-tick' },
      h('input', { type: 'checkbox', checked: b[key] === undefined ? dflt : !!b[key],
        onchange: (e) => {
          const patch = { [key]: e.target.checked };
          if (key === 'hidden' && e.target.checked) patch.in_more_controls = false;
          if (key === 'in_more_controls' && e.target.checked) patch.hidden = false;
          set(item, patch, key);
        } }), ' ' + label);
    box.appendChild(tick('hidden', 'Hide from guests', false));
    box.appendChild(tick('in_more_controls', 'Also in More controls', false));
    if (isLight) {
      const fl = Store.floor && Store.floor();
      const dflt = BDHAdapter.defaultInFloorOff('light', b.icon || suggested(item), fl && fl.bdh ? fl.bdh.kind : 'indoor');
      box.appendChild(tick('in_floor_off', 'Turned off by \u201cAll off\u201d on this floor', dflt));
    }
    if (isLight) {
      const sel = h('select', { onchange: (e) => set(item, { counts_as: e.target.value }, 'counts as') },
        h('option', { value: 'inside', selected: b.counts_as !== 'outside' }, 'Inside light'),
        h('option', { value: 'outside', selected: b.counts_as === 'outside' }, 'Outside light'));
      box.appendChild(h('div', { class: 'field' }, h('label', {}, 'Counts as'), sel));
    }
  }

  /* ---------- inspector: only what a BDH plan holds ---------- */

  const KIND_OF = {
    'device.fan': 'fan', 'device.fan_exhaust': 'fan', 'device.heater': 'heater', 'device.radiator': 'heater',
    'device.towel_rail': 'heater', 'device.floor_heating': 'heater', 'device.curtain': 'shade',
    'device.blind': 'shade', 'device.shutter': 'shade', 'device.wall_switch': 'switch',
    'device.switch_module': 'switch', 'device.plug': 'switch',
  };
  const DOMAINS = (boot.kind_domains) || { light: ['light', 'switch'], shade: ['cover'], fan: ['fan', 'switch'], heater: ['switch'], switch: ['switch'] };
  const OPEN_KINDS = [['door', 'Door'], ['double', 'Double door'], ['sliding', 'Sliding door'], ['window', 'Window'], ['opening', 'Opening (no door)'], ['stairs', 'Stairs']];
  const SWINGS = new Set(['door', 'double']);

  function deviceKind(item) {
    return item.kind === 'fixture' ? 'light' : KIND_OF[item.kind + '.' + item.type] || null;
  }
  function entityName(id) {
    const e = (Store.S.entities || []).find((x) => x.entity_id === id);
    return e ? e.name : null;
  }
  const H = (...a) => Panels.h(...a);
  const title = (box, text) => box.appendChild(H('h2', {}, text));
  const sub = (box, text) => box.appendChild(H('div', { class: 'subhead' }, text));
  const fld = (label, control, hint) => Panels.field(label, control, hint);
  const num = (value, fn, step) => Panels.numInput(value, fn, step);
  const r2 = (v) => Math.round(v * 100) / 100;
  function delBtn(box, label) {
    box.appendChild(H('div', { class: 'bdh-actions' },
      H('button', { class: 'btn danger', type: 'button', onclick: () => Canvas.deleteSelected() }, label)));
  }
  function entityField(box, label, current, domains, onPick, onClear) {
    const name = current ? (entityName(current) || current) : 'Not linked';
    box.appendChild(H('div', { class: 'field' }, H('label', {}, label),
      H('div', { class: 'bdh-link' + (current ? '' : ' none') },
        H('span', { class: 'cur' }, name, current ? H('small', {}, current) : null),
        H('button', { class: 'btn', type: 'button', onclick: () => Panels.pickEntity({ domains }, (id) => {
          /* A typed id outside the allowed domains would be refused on save
           * and leave every later change unsaved, so it stops here. */
          if (!domains.includes(String(id).split('.')[0])) { toast(`Pick a ${domains.join(' or ')} entity.`, true); return; }
          onPick(id);
        }) }, current ? 'Change' : 'Link'),
        current ? H('button', { class: 'btn', type: 'button', onclick: onClear }, 'Unlink') : null)));
  }

  function floorPanel(box, floor) {
    title(box, 'Floor');
    box.appendChild(fld('Name', H('input', { type: 'text', value: floor.name, maxlength: 80,
      onchange: (e) => Store.mutate(() => { floor.name = e.target.value.trim() || floor.name; }, 'rename floor') })));
    const kind = (floor.bdh && floor.bdh.kind) || 'indoor';
    box.appendChild(fld('This floor is', H('select', {
      onchange: (e) => Store.mutate(() => { floor.bdh = Object.assign({}, floor.bdh, { kind: e.target.value }); }, 'floor kind'),
    }, H('option', { value: 'indoor', selected: kind === 'indoor' }, 'Indoors'),
       H('option', { value: 'outside', selected: kind === 'outside' }, 'Outside (deck, yard, garage)'))));
    box.appendChild(H('div', { class: 'field row' },
      H('div', {}, H('label', {}, 'Drawing area width (ft)'), num(floor.extent.w, (v) => Store.mutate(() => { floor.extent.w = Math.max(10, v || 40); }, 'extent'), 1)),
      H('div', {}, H('label', {}, 'Height (ft)'), num(floor.extent.h, (v) => Store.mutate(() => { floor.extent.h = Math.max(10, v || 40); }, 'extent'), 1))));
    box.appendChild(H('p', { class: 'hint' }, `${(floor.rooms || []).length} rooms \u00b7 ${(floor.openings || []).length} doors and windows \u00b7 ${(floor.items || []).length} things placed. Tap a room, wall opening or light to edit it.`));
    box.appendChild(H('div', { class: 'bdh-actions' }, H('button', { class: 'btn danger', type: 'button', onclick: async () => {
      if (!(await dialog(`Delete \u201c${floor.name}\u201d and everything on it?`, { ok: 'Delete floor', danger: true }))) return;
      Store.mutate(() => { Store.S.project.floors = Store.S.project.floors.filter((f) => f.id !== floor.id); }, 'delete floor');
      Store.S.activeFloorId = (Store.S.project.floors[0] || {}).id || null;
      Store.emit('floor');
    } }, 'Delete this floor')));
  }

  function roomPanel(box, room) {
    title(box, 'Room');
    box.appendChild(fld('Name', H('input', { type: 'text', value: room.name, maxlength: 80,
      onchange: (e) => Store.mutate(() => { room.name = e.target.value.trim(); }, 'rename room') })));
    box.appendChild(H('label', { class: 'inline bdh-tick' }, H('input', { type: 'checkbox', checked: !!room.outdoor,
      onchange: (e) => Store.mutate(() => { room.outdoor = e.target.checked; }, 'outdoor') }), ' Outdoors (lights here count as outside lights)'));
    box.appendChild(H('p', { class: 'hint' }, room.shape === 'rect'
      ? 'Drag a side or corner to resize. Rooms that touch share the wall.'
      : 'Drag a corner to reshape. Rooms that touch share the wall.'));
    delBtn(box, 'Delete room');
  }

  function openingPanel(box, op) {
    const b = op.bdh = op.bdh || {};
    const kind = b.kind && BDHAdapter.OPEN_TO_FPS[b.kind] === op.type ? b.kind
      : (Object.entries(BDHAdapter.OPEN_TO_FPS).find(([, t]) => t === op.type) || ['door'])[0];
    title(box, (OPEN_KINDS.find(([k]) => k === kind) || [0, 'Opening'])[1]);
    box.appendChild(fld('Kind', H('select', { onchange: (e) => Store.mutate(() => {
      const k = e.target.value;
      op.type = BDHAdapter.OPEN_TO_FPS[k];
      op.bdh = Object.assign({}, op.bdh, { kind: k });
      if (SWINGS.has(k)) { op.swing = op.swing || 'in'; op.hinge = op.hinge || 'start'; }
    }, 'opening kind') }, ...OPEN_KINDS.map(([k, l]) => H('option', { value: k, selected: k === kind }, l)))));
    box.appendChild(H('div', { class: 'field row' },
      H('div', {}, H('label', {}, 'Width (ft)'), num(r2(op.w || 3), (v) => Store.mutate(() => { op.w = Math.max(1, v || 3); }, 'width'), 0.25)),
      H('div', {}, H('label', {}, 'From corner (ft)'), num(r2(op.at || 0), (v) => Store.mutate(() => { op.at = Math.max(0, v || 0); }, 'position'), 0.25))));
    if (SWINGS.has(kind)) {
      box.appendChild(H('div', { class: 'bdh-row2' },
        H('button', { class: 'btn', type: 'button', onclick: () => Store.mutate(() => { op.swing = op.swing === 'out' ? 'in' : 'out'; }, 'flip swing') }, '\u21c5 Flip side'),
        H('button', { class: 'btn', type: 'button', onclick: () => Store.mutate(() => { op.hinge = op.hinge === 'end' ? 'start' : 'end'; }, 'flip hinge') }, '\u21c4 Flip hinge')));
    }
    if (kind !== 'stairs' && kind !== 'opening') {
      sub(box, 'Shade on this ' + (kind === 'window' ? 'window' : 'door'));
      const sh = b.shade || null;
      entityField(box, 'Shade', sh && sh.entity_id, DOMAINS.shade || ['cover'],
        (id) => Store.mutate(() => { op.bdh = Object.assign({}, op.bdh, { shade: Object.assign({ hidden: false, in_more_controls: false, counts_as: 'inside' }, sh, { entity_id: id, label: entityName(id) || id }) }); }, 'link shade'),
        () => Store.mutate(() => { op.bdh = Object.assign({}, op.bdh, { shade: null }); }, 'unlink shade'));
      if (sh && sh.entity_id) {
        box.appendChild(fld('Name guests see', H('input', { type: 'text', value: sh.label || '', maxlength: 80,
          onchange: (e) => Store.mutate(() => { op.bdh.shade = Object.assign({}, sh, { label: e.target.value.trim() || entityName(sh.entity_id) || sh.entity_id }); }, 'shade name') })));
        box.appendChild(H('p', { class: 'hint' }, 'Guests tap the square button in the middle of this window for Up, Stop and Down.'));
      }
    }
    delBtn(box, 'Delete');
  }

  function furniturePanel(box, item) {
    const t = (Store.S.library.types || {})['furniture.' + item.type] || {};
    const p = item.props = item.props || {};
    title(box, t.label || 'Furniture');
    box.appendChild(H('div', { class: 'field row' },
      H('div', {}, H('label', {}, 'Width (ft)'), num(r2(p.w || 3), (v) => Store.mutate(() => { p.w = Math.max(0.5, v || 3); }, 'width'), 0.25)),
      H('div', {}, H('label', {}, 'Depth (ft)'), num(r2(p.h || 3), (v) => Store.mutate(() => { p.h = Math.max(0.5, v || 3); }, 'depth'), 0.25))));
    box.appendChild(H('div', { class: 'bdh-row2' },
      H('button', { class: 'btn', type: 'button', onclick: () => Store.mutate(() => { p.rot = (((Number(p.rot) || 0) + 270) % 360); }, 'rotate') }, '\u21b6 Turn left'),
      H('button', { class: 'btn', type: 'button', onclick: () => Store.mutate(() => { p.rot = (((Number(p.rot) || 0) + 90) % 360); }, 'rotate') }, '\u21b7 Turn right')));
    box.appendChild(H('p', { class: 'hint' }, 'Drag it against a wall and it sits flush. Drag the round handle to turn it freely.'));
    delBtn(box, 'Delete');
  }

  function devicePanel(box, item, kind) {
    const b = bdhOf(item);
    const t = (Store.S.library.types || {})[item.kind + '.' + item.type] || {};
    title(box, kind === 'light' ? 'Light' : (t.label || kind));
    entityField(box, 'Home Assistant ' + (kind === 'light' ? 'light' : kind), item.entity, DOMAINS[kind] || ['switch'],
      (id) => Store.mutate(() => { item.entity = id; if (!item.name) item.name = entityName(id) || null; }, 'link'),
      () => Store.mutate(() => { item.entity = null; }, 'unlink'));
    box.appendChild(fld('Name guests see', H('input', { type: 'text', value: item.name || '', maxlength: 80,
      placeholder: entityName(item.entity) || 'e.g. Living room lights',
      onchange: (e) => Store.mutate(() => { item.name = e.target.value.trim() || null; }, 'label') })));
    if (!item.entity) box.appendChild(H('p', { class: 'hint bdh-warn' }, 'Not linked yet. Guests don\u2019t see it until it\u2019s linked.'));
    itemFields(box, item);
    delBtn(box, 'Delete');
  }

  function inspector(box, floor) {
    const sel = Store.selected();
    const k = Store.S.selection && Store.S.selection.kind;
    if (!sel) { floorPanel(box, floor); return true; }
    if (k === 'room') { roomPanel(box, sel); return true; }
    if (k === 'opening') { openingPanel(box, sel); return true; }
    if (k === 'item') {
      if (sel.kind === 'furniture') { furniturePanel(box, sel); return true; }
      const kind = deviceKind(sel);
      if (kind) { devicePanel(box, sel, kind); return true; }
    }
    return false;
  }

  /* ---------- furniture sits flush against a wall ----------
   *
   * FPS snaps a dragged item's corner to room outlines, which are wall
   * centrelines, so a sofa pushed to a wall ended half inside it. This
   * snaps each side of a square-on piece to the inner face of a nearby
   * straight wall instead. */
  function hug(item, nx, ny, walls, pxPerFt) {
    const p = item.props || {};
    const rot = (((Number(p.rot) || 0) % 360) + 360) % 360;
    if (rot % 90 || !walls) return { x: nx, y: ny, hit: false };
    const w = Number(p.w) || 3, h = Number(p.h) || 3;
    const sw = rot % 180 ? h : w, sh = rot % 180 ? w : h;
    const cx = nx + w / 2, cy = ny + h / 2;
    const L = cx - sw / 2, R = cx + sw / 2, T = cy - sh / 2, B = cy + sh / 2;
    const reach = 14 / (pxPerFt || 22);
    let bx = null, by = null;
    const take = (best, d) => (Math.abs(d) <= reach && (!best || Math.abs(d) < Math.abs(best)) ? d : best);
    for (const wl of walls) {
      if (!wl || wl.hub || !wl.a || !wl.b || !wl.band || !wl.normal) continue;
      const vert = Math.abs(wl.a[0] - wl.b[0]) < 1e-6, horiz = Math.abs(wl.a[1] - wl.b[1]) < 1e-6;
      if (vert) {
        const lo = Math.min(wl.a[1], wl.b[1]), hi = Math.max(wl.a[1], wl.b[1]);
        if (B <= lo || T >= hi) continue;
        const f = wl.band.map((o) => wl.a[0] + wl.normal[0] * o);
        bx = take(bx, Math.max(...f) - L);   // wall on the left: its right face
        bx = take(bx, Math.min(...f) - R);   // wall on the right: its left face
      } else if (horiz) {
        const lo = Math.min(wl.a[0], wl.b[0]), hi = Math.max(wl.a[0], wl.b[0]);
        if (R <= lo || L >= hi) continue;
        const f = wl.band.map((o) => wl.a[1] + wl.normal[1] * o);
        by = take(by, Math.max(...f) - T);
        by = take(by, Math.min(...f) - B);
      }
    }
    return { x: nx + (bx || 0), y: ny + (by || 0), hit: bx !== null || by !== null };
  }
  window.BDHSnap = { hug };

  /* ---------- wiring ---------- */

  function ready() {
    $('bdhPublish').addEventListener('click', publish);
    $('bdhDiscard').addEventListener('click', discard);
    $('bdhClose').addEventListener('click', close);
    paintStatus();
  }

  window.BDHEditor = {
    ready,
    inspector,
    itemFields,
    saveFailed,
    saveState(next) {
      const was = saveState;
      saveState = next;
      if (next === 'clean' && was !== 'clean') refreshStatus(); else paintStatus();
    },
  };
}());
